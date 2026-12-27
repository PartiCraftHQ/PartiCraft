"""Isolated Python runtime and Unicode-safe paths for CUDA's native compiler.

Windows NVRTC cannot open non-ASCII include paths. A verified directory junction
gives the bundled runtime an ASCII alias, without copying modules or changing
the project path. User Python packages are never imported.
"""
import os
import sys
import hashlib
import re
from pathlib import Path


def _ascii_junction(target: Path) -> Path:
    # The isolated CAD worker receives a reduced environment and loads its
    # own native modules from Unicode-capable paths.
    if os.name != 'nt' or str(target).isascii() or 'LOCALAPPDATA' not in os.environ:
        return target
    import _winapi
    import ctypes
    _cache = Path(os.environ['LOCALAPPDATA']) / 'Tianix' / 'runtime-links'
    _cache.mkdir(parents=True, exist_ok=True)
    if not str(_cache).isascii():
        _buffer = ctypes.create_unicode_buffer(32768)
        ctypes.windll.kernel32.GetShortPathNameW(str(_cache), _buffer, len(_buffer))
        if _buffer.value and _buffer.value.isascii():
            _cache = Path(_buffer.value)
        elif 'PUBLIC' in os.environ:
            _cache = Path(os.environ['PUBLIC']) / 'Documents' / 'Tianix-runtime-links'
            _cache.mkdir(parents=True, exist_ok=True)
        else:
            return target
    _alias = _cache / hashlib.sha256(str(target).encode('utf8')).hexdigest()[:20]
    if os.path.lexists(_alias) and not _alias.exists():
        try:
            os.rmdir(_alias)
        except OSError:
            pass
    if not _alias.exists():
        try:
            _winapi.CreateJunction(str(target), str(_alias))
        except FileExistsError:
            pass
    if _alias.resolve() != target or not str(_alias).isascii():
        raise RuntimeError('PartiCraft runtime alias validation failed')
    return _alias


_runtime = Path(sys.executable).resolve().parents[1]
try:
    _alias = _ascii_junction(_runtime)
except (OSError, UnicodeError, RuntimeError):
    _alias = _runtime
_dll_handles = []
if _alias != _runtime:
    sys.path[:] = [str(_alias / Path(p).relative_to(_runtime))
                   if Path(p).is_relative_to(_runtime) else p for p in sys.path]

_cuda = _alias / 'cuda'
if _cuda.is_dir():
    os.environ['CUDA_PATH'] = str(_cuda)
    os.environ['PATH'] = str(_cuda / 'bin') + os.pathsep + os.environ.get('PATH', '')
    if hasattr(os, 'add_dll_directory'):
        _dll_handles.append(os.add_dll_directory(str(_cuda / 'bin')))

_cuda_root_env = os.environ.get('PARTICRAFT_CUDA_ROOT')
if _cuda_root_env:
    try:
        _cuda_root = Path(_cuda_root_env)
        _active_name = (_cuda_root / 'active').read_text(encoding='ascii').strip()
        _ext_cuda = _cuda_root / _active_name
        if re.fullmatch(r'cuda12-[a-f0-9]{32}', _active_name) and _ext_cuda.is_dir():
            _ext_alias = _ascii_junction(_ext_cuda.resolve(strict=True))
            if str(_ext_alias) not in sys.path:
                sys.path.insert(0, str(_ext_alias))
            _toolkit = _ext_alias / 'nvidia' / 'cuda_runtime'
            _nvrtc = _ext_alias / 'nvidia' / 'cuda_nvrtc'
            if _toolkit.is_dir():
                os.environ.setdefault('CUDA_PATH', str(_toolkit))
            _bins = [str(d) for d in (_toolkit / 'bin', _nvrtc / 'bin') if d.is_dir()]
            if _bins:
                os.environ['PATH'] = os.pathsep.join([*_bins, os.environ.get('PATH', '')])
                if hasattr(os, 'add_dll_directory'):
                    for _bin_dir in _bins:
                        _dll_handles.append(os.add_dll_directory(_bin_dir))
            os.environ.setdefault('CUPY_CACHE_IN_MEMORY', '1')
    except (OSError, UnicodeError, RuntimeError):
        pass

os.environ.setdefault('PYTHONUTF8', '1')
os.environ.setdefault('PYTHONIOENCODING', 'utf-8')
