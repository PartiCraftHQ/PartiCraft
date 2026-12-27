"""Dual-track discovery and process-level launch helpers for the closed Unified MPM Solver.

Open-source host packages (frontend-studio) never import private solver internals
(coupled_solver / mpmgpu / mpm / simhub / agent_interface). Instead they discover
either the precompiled closed-source binary capsule (`mpm-solver.exe`) or, in
internal sibling dev checkouts, `../unified-mpm-solver/main.py`, and talk to it
strictly across a subprocess / HTTP / MCP boundary.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import ctypes
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from uuid import uuid4

from .error_sanitize import sanitize_public_error_payload, sanitize_public_error_text
from .integration import ensure_loopback_no_proxy

SOLVER_CAPSULE_EXE_NAME = 'mpm-solver.exe'
LEGACY_CAPSULE_EXE_NAMES = ('particraft-solver-engine.exe', 'solver-engine.exe')
SOLVER_RELEASE_DIR_ENV = 'PARTICRAFT_SOLVER_RELEASE_DIR'
DEV_SOLVER_SOURCE_ENV = 'PARTICRAFT_DEV_SOLVER_SOURCE'
PUBLIC_CONTRACTS_REL = Path('contracts') / 'solver_public'
SHARED_CUDA_DOWNLOAD_SIZE_MB = 1571
MIN_CUDA_DRIVER_VERSION = 12000  # CUDA 12.0 (NVIDIA R525+)
_ACTIVE_CUDA_NAME_RE = re.compile(r'cuda12-[a-f0-9]{32}')
_CUDA_MISSING_ERROR_RE = re.compile(
    r'(?:CUDA_RUNTIME_MISSING|cuda_runtime_missing|cuda_setup_required|'
    r'dependency[-_]missing|cudart64_12|nvrtc64_120|nvrtc64_12|cublas64_12|'
    r'cusparse64_12|cusolver64_11|cufft64_11|No module named [\'"]cupy[\'"]|'
    r'Failed to load cupy|CuPy is not installed|Missing CUDA runtime)',
    re.IGNORECASE,
)
_ACTIVE_DLL_DIR_HANDLES: dict[str, object] = {}
_SINGLE_THREAD_BLAS_ENV = (
    ('OPENBLAS_NUM_THREADS', '1'),
    ('OMP_NUM_THREADS', '1'),
    ('MKL_NUM_THREADS', '1'),
    ('NUMEXPR_NUM_THREADS', '1'),
)
_BLOCKED_SUBPROCESS_TELEMETRY_PREFIXES = (
    'OTEL_INSTRUMENTATION_GENAI_',
    'OTEL_EXPORTER_',
    'OTEL_SDK_',
    'POSTHOG_',
    'PARTICRAFT_TELEMETRY_',
    'TIANIX_TELEMETRY_',
)


def _looks_like_studio_root(candidate: Path) -> bool:
    return (
        (candidate / PUBLIC_CONTRACTS_REL).is_dir()
        or (candidate / 'packages' / 'solver-sdk').is_dir()
        or (candidate / 'scripts' / 'sync-python-modules.py').is_file()
    )


def find_studio_root(
    hint: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    runtime_root: str | Path | None = None,
) -> Path | None:
    """Locate the frontend-studio root directory when running from source or dev runtime."""
    active_env = os.environ if env is None else env
    if hint is not None:
        return Path(hint).resolve()

    env_studio = (active_env.get('PARTICRAFT_STUDIO_ROOT') or '').strip()
    if env_studio:
        cand = Path(env_studio)
        if cand.is_dir():
            return cand.resolve()

    rt_raw = runtime_root if runtime_root is not None else active_env.get('PARTICRAFT_RUNTIME_ROOT')
    if rt_raw:
        rt_path = Path(rt_raw).resolve()
        if rt_path.name == 'runtime' and rt_path.parent.name == '.local':
            maybe_studio = rt_path.parent.parent
            if _looks_like_studio_root(maybe_studio):
                return maybe_studio

    here = Path(__file__).resolve()
    for parent in here.parents:
        if _looks_like_studio_root(parent):
            return parent
        if parent.name == '.local' and _looks_like_studio_root(parent.parent):
            return parent.parent
    return None


def find_public_contracts_dir(
    studio_root: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """Return `frontend-studio/contracts/solver_public` if present."""
    root = find_studio_root(studio_root, env=env)
    if root is None:
        return None
    contracts = root / PUBLIC_CONTRACTS_REL
    return contracts if contracts.is_dir() else None


def read_compatible_solver_version(
    studio_root: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Read the compatible solver contract version from `contracts/solver_public/VERSION`."""
    contracts_dir = find_public_contracts_dir(studio_root, env=env)
    if contracts_dir is None:
        return None
    version_file = contracts_dir / 'VERSION'
    try:
        text = version_file.read_text(encoding='utf-8').strip()
        return text or None
    except OSError:
        return None


def _is_dev_solver_source_enabled(env: Mapping[str, str]) -> bool:
    return (env.get(DEV_SOLVER_SOURCE_ENV) or '').strip() == '1'


def build_solver_not_installed_payload(
    *,
    studio_root: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    code: str = 'SOLVER_NOT_INSTALLED',
) -> dict:
    """Build a structured, public-safe guidance payload when no closed solver binary is installed."""
    compatible_version = read_compatible_solver_version(studio_root, env=env)
    version_hint = f'（兼容求解器契约版本 v{compatible_version}）' if compatible_version else ''
    error_code = 'solver_not_installed' if code == 'SOLVER_NOT_INSTALLED' else 'solver_entry_not_found'
    message = (
        f'未检测到已安装的官方闭源求解器二进制包（{SOLVER_CAPSULE_EXE_NAME}）{version_hint}。'
        '前处理建模、CAD 几何、网格划分与结果查看均无需求解器可独立使用；'
        f'如需本地求解，请安装对应版本的官方求解器胶囊至 third_party/mpm-solver-win64/{SOLVER_CAPSULE_EXE_NAME}，'
        f'或通过环境变量 PARTICRAFT_UNIFIED_SOLVER_ENTRY / {SOLVER_RELEASE_DIR_ENV} 指定可执行文件路径，'
        '也可通过 TIANIX_SOLVER_URL 配置远程算力服务地址。'
    )
    details: dict[str, object] = {
        'error_code': error_code,
        'expected_executable': SOLVER_CAPSULE_EXE_NAME,
        'env_overrides': ['PARTICRAFT_UNIFIED_SOLVER_ENTRY', SOLVER_RELEASE_DIR_ENV, 'TIANIX_SOLVER_URL'],
        'preprocessing_available': True,
        'requires_user_confirmation': False,
    }
    if compatible_version:
        details['compatible_solver_version'] = compatible_version
    return sanitize_public_error_payload(
        {
            'ok': False,
            'status': 'solver_not_installed',
            'code': code,
            'error_code': error_code,
            'returncode': -1,
            'compatible_solver_version': compatible_version,
            'requires_user_confirmation': False,
            'message': message,
            'summary': message,
            'details': details,
            'retryable': False,
        }
    )


def discover_unified_solver_entry(
    *,
    env: Mapping[str, str] | None = None,
    studio_root: str | Path | None = None,
    runtime_root: str | Path | None = None,
) -> Path | None:
    """Resolve the unified solver executable/entrypoint using strict public-first priority.

    Priority:
      1. Explicit `PARTICRAFT_UNIFIED_SOLVER_ENTRY` environment variable (if file exists).
      2. Precompiled closed-source binary capsule `mpm-solver.exe`:
         a. `<studio_root>/third_party/mpm-solver-win64/mpm-solver.exe`
         b. `<studio_root>/.local/runtime/unified-solver/mpm-solver.exe`
         c. `<runtime_root>/unified-solver/mpm-solver.exe` (and packaged aliases)
         d. Explicit `PARTICRAFT_SOLVER_RELEASE_DIR` (`<dir>/mpm-solver.exe` or `<dir>/mpm-solver-win64/mpm-solver.exe`)
      3. Opt-in internal development fallback ONLY when `PARTICRAFT_DEV_SOLVER_SOURCE=1`:
         `../unified-mpm-solver/main.py` (or `<runtime_root>/unified-solver/main.py`).
    """
    active_env = os.environ if env is None else env

    # 1. Explicit environment override (must exist on disk)
    explicit = (active_env.get('PARTICRAFT_UNIFIED_SOLVER_ENTRY') or '').strip()
    if explicit:
        explicit_path = Path(explicit)
        if explicit_path.is_file():
            return explicit_path.resolve()

    resolved_rt: Path | None = None
    rt_raw = runtime_root if runtime_root is not None else active_env.get('PARTICRAFT_RUNTIME_ROOT')
    if rt_raw:
        rt_cand = Path(rt_raw)
        if rt_cand.is_dir():
            resolved_rt = rt_cand.resolve()

    # If the caller explicitly provided studio_root, stay strictly scoped to it;
    # otherwise auto-discover studio_root unless only an external packaged runtime_root was provided.
    resolved_studio: Path | None
    if studio_root is not None:
        resolved_studio = Path(studio_root).resolve()
    elif runtime_root is not None and not (
        Path(runtime_root).resolve().name == 'runtime'
        and Path(runtime_root).resolve().parent.name == '.local'
    ):
        resolved_studio = None
    else:
        resolved_studio = find_studio_root(env=active_env, runtime_root=resolved_rt)

    # 2. Precompiled closed-source binary capsule (`mpm-solver.exe`)
    capsule_candidates: list[Path] = []
    if resolved_studio is not None:
        capsule_candidates.append(resolved_studio / 'third_party' / 'mpm-solver-win64' / SOLVER_CAPSULE_EXE_NAME)
        capsule_candidates.append(resolved_studio / '.local' / 'runtime' / 'unified-solver' / SOLVER_CAPSULE_EXE_NAME)
    if resolved_rt is not None:
        capsule_candidates.append(resolved_rt / 'unified-solver' / SOLVER_CAPSULE_EXE_NAME)
        for legacy_name in LEGACY_CAPSULE_EXE_NAMES:
            capsule_candidates.append(resolved_rt / 'unified-solver' / legacy_name)
    if resolved_studio is not None:
        for legacy_name in LEGACY_CAPSULE_EXE_NAMES:
            capsule_candidates.append(resolved_studio / '.local' / 'runtime' / 'unified-solver' / legacy_name)

    release_dir_raw = (active_env.get(SOLVER_RELEASE_DIR_ENV) or '').strip()
    if release_dir_raw:
        release_dir = Path(release_dir_raw)
        capsule_candidates.append(release_dir / SOLVER_CAPSULE_EXE_NAME)
        capsule_candidates.append(release_dir / 'mpm-solver-win64' / SOLVER_CAPSULE_EXE_NAME)

    for cand in capsule_candidates:
        try:
            if cand.is_file():
                return cand.resolve()
        except OSError:
            continue

    # 3. Opt-in internal development fallback (`../unified-mpm-solver/main.py`)
    # Strictly gated behind PARTICRAFT_DEV_SOLVER_SOURCE=1 so public checkouts never
    # auto-discover or execute arbitrary sibling directories.
    if not _is_dev_solver_source_enabled(active_env):
        return None

    dev_candidates: list[Path] = []
    if resolved_studio is not None:
        dev_candidates.append(resolved_studio.parent / 'unified-mpm-solver' / 'main.py')
    if resolved_rt is not None:
        dev_candidates.append(resolved_rt / 'unified-solver' / 'main.py')

    for cand in dev_candidates:
        try:
            if cand.is_file():
                return cand.resolve()
        except OSError:
            continue
    return None


def is_native_solver_executable(entry: str | Path) -> bool:
    return Path(entry).suffix.lower() == '.exe'


def build_unified_solver_command(
    entry: str | Path,
    subargs: Sequence[str] = (),
    *,
    python_executable: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """Construct the subprocess argv for either a native `.exe` capsule or a `.py` dev script.

    When `entry` is a native `.exe` (such as `mpm-solver.exe`), it is executed directly
    and NEVER prefixed with `python.exe`.
    """
    entry_path = Path(entry)
    tail = [str(arg) for arg in subargs]
    if is_native_solver_executable(entry_path):
        return [str(entry_path), *tail]
    active_env = os.environ if env is None else env
    py_exe = str(python_executable or active_env.get('PARTICRAFT_UNIFIED_PYTHON') or sys.executable)
    return [py_exe, '-I', '-u', '-X', 'utf8', str(entry_path), *tail]


def default_shared_cuda_root(env: Mapping[str, str] | None = None) -> Path:
    """Return the cross-version shared CUDA runtime directory (PARTICRAFT_SHARED_CUDA_DIR or %APPDATA%\\Tianix\\shared-cuda)."""
    active_env = os.environ if env is None else env
    override = (active_env.get('PARTICRAFT_SHARED_CUDA_DIR') or '').strip()
    if override:
        return Path(override)
    appdata = (active_env.get('APPDATA') or '').strip()
    base = Path(appdata) if appdata else (Path.home() / 'AppData' / 'Roaming')
    return base / 'Tianix' / 'shared-cuda'


def find_active_shared_cuda_runtime(
    shared_root: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """Dynamically probe disk for an active `cuda12-<32hex>` shared runtime without caching."""
    root = Path(shared_root) if shared_root is not None else default_shared_cuda_root(env)
    active_file = root / 'active'
    try:
        name = active_file.read_text(encoding='ascii').strip()
    except (OSError, UnicodeError):
        return None
    if not _ACTIVE_CUDA_NAME_RE.fullmatch(name):
        return None
    candidate = root / name
    try:
        if candidate.is_dir():
            return candidate.resolve()
    except OSError:
        return None
    return None


def _win_checked(ok: object) -> None:
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


def _win_sid_string(api, sid) -> str:
    value = ctypes.c_wchar_p()
    _win_checked(api.ConvertSidToStringSidW(sid, ctypes.byref(value)))
    try:
        return str(value.value)
    finally:
        ctypes.windll.kernel32.LocalFree(value)


def _win_token_sid(api, kernel) -> str:
    token = ctypes.c_void_p()
    _win_checked(api.OpenProcessToken(ctypes.c_void_p(-1), 8, ctypes.byref(token)))
    try:
        data = ctypes.create_string_buffer(128)
        size = ctypes.c_ulong()
        _win_checked(api.GetTokenInformation(token, 1, data, len(data), ctypes.byref(size)))
        return _win_sid_string(api, ctypes.c_void_p.from_buffer(data))
    finally:
        kernel.CloseHandle(token)


def _win_ascii_base(path: Path) -> Path | None:
    if str(path).isascii():
        return path
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
    if 0 < n < len(buf) and buf.value.isascii():
        short = Path(buf.value)
        try:
            if short.samefile(path):
                return short
        except OSError:
            return None
    return None


def _win_check_cache_acl(api, kernel, root: Path, sid: str, protected: bool) -> None:
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.CreateFileW(str(root), 0x20004, 3, None, 3, 0x02200000, None))
    _win_checked(handle.value != ctypes.c_void_p(-1).value)
    owner, acl, sd = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        info = ctypes.create_string_buffer(64)
        _win_checked(kernel.GetFileInformationByHandle(handle, info))
        if ctypes.c_ulong.from_buffer(info).value & 0x410 != 0x10:
            raise OSError('not a plain cache directory')
        error = api.GetSecurityInfo(handle, 1, 5, ctypes.byref(owner), None,
                                    ctypes.byref(acl), None, ctypes.byref(sd))
        if error:
            raise ctypes.WinError(error)
        trusted = {sid, 'S-1-5-18', 'S-1-5-32-544'}
        if not owner or _win_sid_string(api, owner) not in trusted or not acl or not api.IsValidAcl(acl):
            raise OSError('untrusted cache owner or missing DACL')
        count = ctypes.c_ushort.from_address(acl.value + 4).value
        if protected:
            control, revision = ctypes.c_ushort(), ctypes.c_ulong()
            _win_checked(api.GetSecurityDescriptorControl(sd, ctypes.byref(control), ctypes.byref(revision)))
            if not control.value & 0x1000 or count != 1:
                raise OSError('expected protected single-user DACL')
        for index in range(count):
            ace = ctypes.c_void_p()
            _win_checked(api.GetAce(acl, index, ctypes.byref(ace)))
            kind, flags = ctypes.string_at(ace, 2)
            if kind == 1 and not protected:
                continue
            if kind != 0:
                raise OSError('unsupported cache ACE')
            mask = ctypes.c_ulong.from_address(ace.value + 4).value
            principal = _win_sid_string(api, ctypes.c_void_p(ace.value + 8))
            if protected and (principal != sid or flags != 3 or mask != 0x1F01FF):
                raise OSError('unexpected Windows Temp cache permissions')
            if mask & 0x500D0156 and principal not in trusted:
                raise OSError('shared writable cache')
    finally:
        if sd:
            kernel.LocalFree(sd)
        kernel.CloseHandle(handle)


def _win_prepare_cache(api, kernel, root: Path, sid: str, protected: bool = False) -> Path:
    if (not root.is_absolute() or len(root.drive) != 2 or len(root.parts) < 2
            or not str(root).isascii() or kernel.GetDriveTypeW(root.anchor) != 3
            or any(part.endswith(('.', ' ')) or re.search(r'[:;<>|?*"\x00-\x1f]', part)
                   for part in root.parts[1:])):
        raise OSError('expected an absolute ASCII path on a fixed drive')
    for directory in [*reversed(root.parents[:-1]), root]:
        if protected and directory == root:
            class _SecurityAttributes(ctypes.Structure):
                _fields_ = [('size', ctypes.c_ulong), ('descriptor', ctypes.c_void_p),
                            ('inherit', ctypes.c_int)]

            sd = ctypes.c_void_p()
            sddl = f'D:P(A;OICI;FA;;;{sid})'
            _win_checked(api.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl, 1, ctypes.byref(sd), None))
            try:
                attrs = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), sd, 0)
                if not kernel.CreateDirectoryW(str(root), ctypes.byref(attrs)):
                    if ctypes.get_last_error() != 183:
                        raise ctypes.WinError(ctypes.get_last_error())
            finally:
                kernel.LocalFree(sd)
        elif not protected:
            directory.mkdir(exist_ok=True)
        if directory.lstat().st_file_attributes & 0x410 != 0x10:
            raise OSError(f'non-directory or reparse point: {directory}')
    _win_check_cache_acl(api, kernel, root, sid, protected)
    return root


def _win_private_runtime_cache(env: Mapping[str, str]) -> Path:
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    api = ctypes.WinDLL('advapi32', use_last_error=True)
    sid = _win_token_sid(api, kernel)
    override = env.get('PARTICRAFT_RUNTIME_CACHE_DIR')
    if override is not None:
        return _win_prepare_cache(api, kernel, Path(override), sid)
    for key in ('LOCALAPPDATA', 'TEMP', 'TMP'):
        val = (env.get(key) or '').strip()
        if not val:
            continue
        try:
            base = _win_ascii_base(Path(val))
            if base is None:
                continue
            return _win_prepare_cache(api, kernel, base / 'PartiCraft' / 'Runtime', sid)
        except OSError:
            continue
    buf = ctypes.create_unicode_buffer(32768)
    _win_checked(0 < kernel.GetWindowsDirectoryW(buf, len(buf)) < len(buf))
    root = Path(buf.value) / 'Temp' / f'PartiCraft-Runtime-{sid}'
    return _win_prepare_cache(api, kernel, root, sid, protected=True)


def resolve_ascii_runtime_alias(runtime: str | Path, *, env: Mapping[str, str] | None = None) -> Path:
    """Return an ASCII-safe path for a shared CUDA runtime (SID-private-ACL junction on Windows)."""
    resolved = Path(runtime).resolve(strict=True)
    if os.name != 'nt' or str(resolved).isascii():
        return resolved
    active_env = os.environ if env is None else env
    import _winapi

    cache = _win_private_runtime_cache(active_env)
    alias = cache / hashlib.sha256(str(resolved).encode('utf-8')).hexdigest()[:20]
    if not os.path.lexists(alias):
        staging = cache / uuid4().hex
        _winapi.CreateJunction(str(resolved), str(staging))
        try:
            staging.rename(alias)
        except FileExistsError:
            staging.rmdir()
        except OSError:
            staging.rmdir()
            raise
    valid = alias.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT and alias.samefile(resolved)
    if not valid:
        raise RuntimeError(f'Invalid CUDA runtime junction: {alias}')
    return alias


def _is_windows_dll(path: Path) -> bool:
    """Check the on-disk PE layout only. Never map or execute a candidate."""
    try:
        if not path.is_file():
            return False
        with path.open('rb') as stream:
            size = os.fstat(stream.fileno()).st_size
            dos = stream.read(64)
            if len(dos) != 64 or dos[:2] != b'MZ':
                return False
            offset = int.from_bytes(dos[60:64], 'little')
            if offset < 64 or offset + 26 > size:
                return False
            stream.seek(offset)
            header = stream.read(26)
            sections = int.from_bytes(header[6:8], 'little')
            optional = int.from_bytes(header[20:22], 'little')
            flags = int.from_bytes(header[22:24], 'little')
            return (header[:6] == b'PE\0\0\x64\x86' and flags & 0x2002 == 0x2002
                    and header[24:26] == b'\x0b\x02' and optional >= 112 and sections > 0
                    and offset + 24 + optional + 40 * sections <= size)
    except OSError:
        return False


_CUDA12_DLLS = ('cudart64_12.dll', 'nvrtc64_120_0.dll')


def _has_cuda_component(directory: Path, name: str) -> bool:
    prefix = name.partition('12')[0] + '12'
    try:
        return any(re.fullmatch(prefix + r'[0-9_]*\.dll', path.name, re.I)
                   and _is_windows_dll(path) for path in directory.glob(prefix + '*.dll'))
    except OSError:
        return False


def _missing_cuda12_dlls(bin_dirs: Sequence[Path]) -> list[str]:
    """Report the best single directory, never the union of independent installs."""
    best = list(_CUDA12_DLLS)
    for directory in bin_dirs:
        missing = [name for name in _CUDA12_DLLS if not _has_cuda_component(directory, name)]
        if len(missing) < len(best):
            best = missing
        if not best:
            break
    return best


def _missing_shared_cuda12_dlls(alias: Path, bin_dirs: Sequence[Path]) -> list[str]:
    # Only a single active NVIDIA wheel tree may supply components separately.
    missing = _missing_cuda12_dlls(bin_dirs)
    components = tuple(alias / 'nvidia' / part / 'bin' for part in ('cuda_runtime', 'cuda_nvrtc'))
    if missing and tuple(bin_dirs) == components:
        split = [name for directory, name in zip(components, _CUDA12_DLLS)
                 if not _has_cuda_component(directory, name)]
        if len(split) < len(missing):
            return split
    return missing


def _has_cuda12_runtime_dlls(bin_dirs: Sequence[Path]) -> bool:
    return not _missing_cuda12_dlls(bin_dirs)


def has_bundled_solver_cuda(solver_entry: Path | None) -> bool:
    """Only inspect the selected engine's own CUDA directory."""
    return solver_entry is not None and _has_cuda12_runtime_dlls([solver_entry.resolve().parent / 'cuda' / 'bin'])


def resolve_shared_cuda_layout(runtime: str | Path, *, env: Mapping[str, str] | None = None) -> dict:
    """Resolve flat or legacy shared-CUDA directory layout with ASCII-safe alias."""
    resolved = Path(runtime).resolve(strict=True)
    try:
        alias = resolve_ascii_runtime_alias(resolved, env=env)
    except (OSError, RuntimeError):
        alias = resolved
    flat_cuda = alias / 'cuda'
    flat_bin = flat_cuda / 'bin'
    flat_site = alias / 'site-packages'
    if flat_bin.is_dir():
        bin_dirs = (flat_bin,)
        cuda_path = flat_cuda
        site_packages = flat_site if flat_site.is_dir() else alias
    else:
        toolkit = alias / 'nvidia' / 'cuda_runtime'
        nvrtc = alias / 'nvidia' / 'cuda_nvrtc'
        found_bins = tuple(d for d in (toolkit / 'bin', nvrtc / 'bin') if d.is_dir())
        bin_dirs = found_bins or (toolkit / 'bin', nvrtc / 'bin')
        cuda_path = toolkit
        site_packages = alias
    missing = _missing_shared_cuda12_dlls(alias, bin_dirs)
    return {
        'runtime_dir': str(resolved),
        'alias_dir': str(alias),
        'cuda_path': str(cuda_path),
        'bin_dirs': [str(d) for d in bin_dirs],
        'cuda_bin': str(bin_dirs[0]),
        'site_packages': str(site_packages),
        'has_dlls': not missing,
        'missing_dlls': missing,
        'signature': f'{resolved.name}|{alias}',
    }


def _prepend_path_entries(existing: str, entries: Sequence[str]) -> str:
    parts = [p for p in existing.split(os.pathsep) if p]
    seen = {p.lower() if os.name == 'nt' else p for p in parts}
    prefix: list[str] = []
    for entry in entries:
        if not entry:
            continue
        key = entry.lower() if os.name == 'nt' else entry
        if key not in seen:
            prefix.append(entry)
            seen.add(key)
    return os.pathsep.join([*prefix, *parts])


def inject_shared_cuda_env(
    env: dict[str, str],
    *,
    shared_root: str | Path | None = None,
    update_os_environ: bool = False,
) -> dict | None:
    """Dynamically probe shared-cuda and inject ASCII-safe CUDA_PATH / PATH into env (and optionally os.environ)."""
    root = Path(shared_root) if shared_root is not None else default_shared_cuda_root(env)
    runtime = find_active_shared_cuda_runtime(root, env=env)
    if runtime is None:
        return None
    layout = resolve_shared_cuda_layout(runtime, env=env)
    if not layout['has_dlls']:
        return None
    patch = {
        'PARTICRAFT_SHARED_CUDA_DIR': str(root),
        'PARTICRAFT_CUDA_ROOT': str(root),
        'CUDA_PATH': layout['cuda_path'],
        'UNIFIED_CUDA_BIN': layout['cuda_bin'],
        'CUPY_CACHE_IN_MEMORY': '1',
    }
    env.update(patch)
    env['PATH'] = _prepend_path_entries(env.get('PATH', ''), layout['bin_dirs'])
    if update_os_environ:
        os.environ.update(patch)
        os.environ['PATH'] = _prepend_path_entries(os.environ.get('PATH', ''), layout['bin_dirs'])
        if hasattr(os, 'add_dll_directory'):
            for bin_dir in layout['bin_dirs']:
                if Path(bin_dir).is_dir() and bin_dir not in _ACTIVE_DLL_DIR_HANDLES:
                    try:
                        _ACTIVE_DLL_DIR_HANDLES[bin_dir] = os.add_dll_directory(bin_dir)
                    except OSError:
                        pass
    return layout


def detect_nvidia_driver_status() -> str:
    """Fast stdlib-only NVIDIA CUDA driver probe via System32/nvcuda.dll (zero subprocesses)."""
    if os.name != 'nt':
        return 'unsupported'
    sys_root = Path(os.environ.get('SystemRoot') or os.environ.get('WINDIR') or r'C:\Windows')
    try:
        driver = ctypes.WinDLL(str(sys_root / 'System32' / 'nvcuda.dll'))
        count = ctypes.c_int()
        if driver.cuInit(0) == 0 and driver.cuDeviceGetCount(ctypes.byref(count)) == 0 and count.value > 0:
            try:
                version = ctypes.c_int()
                if driver.cuDriverGetVersion(ctypes.byref(version)) == 0 and 0 < version.value < MIN_CUDA_DRIVER_VERSION:
                    return 'driver-outdated'
            except (OSError, AttributeError):
                pass
            return 'supported'
    except (OSError, AttributeError):
        return 'unsupported'
    return 'unsupported'


def looks_like_cuda_runtime_missing_text(text: str | None) -> bool:
    if not isinstance(text, str) or not text.strip():
        return False
    return bool(_CUDA_MISSING_ERROR_RE.search(text))


def diagnose_local_cuda_runtime(
    *,
    env: Mapping[str, str] | None = None,
    shared_root: str | Path | None = None,
    runtime_root: str | Path | None = None,
    solver_entry: str | Path | None = None,
) -> dict:
    """Fast, zero-subprocess local CUDA 12 runtime diagnosis."""
    active_env = os.environ if env is None else env
    resolved_shared = Path(shared_root) if shared_root is not None else default_shared_cuda_root(active_env)
    incomplete_shared: dict[str, object] | None = None
    warnings: list[str] = []

    def _attach_warnings(payload: dict) -> dict:
        if warnings:
            payload['warnings'] = list(warnings)
        if incomplete_shared is not None:
            payload['incomplete_shared_cuda'] = dict(incomplete_shared)
        return payload

    # 1. Cross-version shared CUDA (%APPDATA%\Tianix\shared-cuda\active)
    active_shared = find_active_shared_cuda_runtime(resolved_shared, env=active_env)
    if active_shared is not None:
        layout = resolve_shared_cuda_layout(active_shared, env=active_env)
        if layout['has_dlls']:
            return {
                'ready': True,
                'status': 'ready',
                'cuda_status': 'ready',
                'source': 'shared_cuda',
                'runtime_dir': layout['runtime_dir'],
                'cuda_path': layout['cuda_path'],
                'cuda_bin': layout['cuda_bin'],
                'shared_cuda_dir': str(resolved_shared),
                'missing_components': [],
                'restart_required': False,
            }
        missing_shared_dlls = layout['missing_dlls'] or ['cudart64_12.dll', 'nvrtc64_120_0.dll']
        incomplete_shared = {
            'runtime_dir': layout['runtime_dir'],
            'missing_components': missing_shared_dlls,
        }
        warnings.append(
            f"共享 CUDA 目录残缺（{layout['runtime_dir']} 缺失 {'、'.join(missing_shared_dlls)}），已继续探测其他可用 CUDA 12 运行时。"
        )

    # 2. Explicit CUDA_PATH / UNIFIED_CUDA_BIN
    env_bin = (active_env.get('UNIFIED_CUDA_BIN') or '').strip()
    env_cp = (active_env.get('CUDA_PATH') or '').strip()
    chosen_explicit_bin: Path | None = None
    chosen_explicit_cp: str | None = None
    if env_bin and _has_cuda12_runtime_dlls([Path(env_bin)]):
        chosen_explicit_bin = Path(env_bin)
        chosen_explicit_cp = env_cp or str(chosen_explicit_bin.parent)
    elif env_cp and _has_cuda12_runtime_dlls([Path(env_cp) / 'bin']):
        chosen_explicit_bin = Path(env_cp) / 'bin'
        chosen_explicit_cp = env_cp
    if chosen_explicit_bin is not None:
        return _attach_warnings({
            'ready': True,
            'status': 'ready',
            'cuda_status': 'ready',
            'source': 'system_cuda',
            'cuda_path': chosen_explicit_cp or str(chosen_explicit_bin.parent),
            'cuda_bin': str(chosen_explicit_bin),
            'shared_cuda_dir': str(resolved_shared),
            'missing_components': [],
            'restart_required': False,
        })

    # 3. Bundled solver cuda/bin
    if solver_entry is None:
        solver_entry = discover_unified_solver_entry(env=active_env, runtime_root=runtime_root)
    entry = Path(solver_entry) if solver_entry else None
    if entry is not None and has_bundled_solver_cuda(entry):
        chosen_bundled = entry.resolve().parent / 'cuda' / 'bin'
        return _attach_warnings({
            'ready': True,
            'status': 'ready',
            'cuda_status': 'ready',
            'source': 'bundled_cuda',
            'cuda_bin': str(chosen_bundled),
            'shared_cuda_dir': str(resolved_shared),
            'missing_components': [],
            'restart_required': False,
        })

    # 4. PATH entries containing CUDA 12 runtime DLLs
    path_dirs = [Path(p) for p in (active_env.get('PATH') or '').split(os.pathsep) if p.strip()]
    path_bin = next((d for d in path_dirs if _has_cuda12_runtime_dlls([d])), None)
    if path_bin is not None:
        return _attach_warnings({
            'ready': True,
            'status': 'ready',
            'cuda_status': 'ready',
            'source': 'path_cuda',
            'cuda_bin': str(path_bin),
            'shared_cuda_dir': str(resolved_shared),
            'missing_components': [],
            'restart_required': False,
        })

    # 5. No local/shared CUDA 12 runtime DLLs found: inspect NVIDIA driver availability
    missing_components = (
        list(incomplete_shared['missing_components'])  # type: ignore[arg-type]
        if incomplete_shared is not None
        else ['cudart64_12.dll', 'nvrtc64_120_0.dll']
    )
    driver_state = detect_nvidia_driver_status()
    if driver_state == 'supported':
        cuda_state = 'runtime-error' if incomplete_shared is not None else 'missing'
        missing_diag: dict[str, object] = {
            'ready': False,
            'status': cuda_state,
            'cuda_status': cuda_state,
            'error_code': 'cuda_runtime_missing',
            'code': 'CUDA_RUNTIME_MISSING',
            'nvidia_gpu_detected': True,
            'shared_cuda_dir': str(resolved_shared),
            'download_size_mb': SHARED_CUDA_DOWNLOAD_SIZE_MB,
            'missing_components': missing_components,
            'requires_user_confirmation': True,
            'restart_required': False,
            'action_tool': 'configure_compute_environment',
            'action_args': {'action': 'setup_cuda'},
        }
        if incomplete_shared is not None:
            missing_diag['source'] = 'shared_cuda_incomplete'
        return _attach_warnings(missing_diag)
    return _attach_warnings({
        'ready': False,
        'status': driver_state,
        'cuda_status': driver_state,
        'error_code': (
            'cuda_driver_outdated'
            if driver_state == 'driver-outdated'
            else 'cuda_driver_unavailable'
            if driver_state == 'driver-unavailable'
            else 'cuda_gpu_unsupported'
        ),
        'nvidia_gpu_detected': False,
        'shared_cuda_dir': str(resolved_shared),
        'missing_components': missing_components,
        'requires_user_confirmation': False,
        'restart_required': False,
    })


def build_cuda_unavailable_hardware_payload(
    diagnosis: Mapping[str, object] | None = None,
    *,
    validation_id: str | None = None,
    upstream_reason: str | None = None,
) -> dict:
    """Build an honest non-download diagnostic payload when local GPU/driver cannot run CUDA 12."""
    diag = dict(diagnosis) if isinstance(diagnosis, Mapping) else {}
    raw_status = str(diag.get('cuda_status') or diag.get('status') or 'unsupported')
    if raw_status == 'driver-outdated' or diag.get('error_code') == 'cuda_driver_outdated':
        cuda_status = 'driver-outdated'
        code = 'CUDA_DRIVER_OUTDATED'
        error_code = 'cuda_driver_outdated'
        message = (
            '当前设备 NVIDIA 显卡驱动版本过旧（本地 CUDA 12 求解器需要 R525+ 驱动），'
            '请先升级 NVIDIA 显卡驱动；下载共享 CUDA 运行时无法解决驱动版本过低问题。'
        )
    elif raw_status == 'driver-unavailable' or diag.get('error_code') == 'cuda_driver_unavailable':
        cuda_status = 'driver-unavailable'
        code = 'CUDA_DRIVER_UNAVAILABLE'
        error_code = 'cuda_driver_unavailable'
        message = (
            '当前设备 NVIDIA CUDA 驱动（nvcuda.dll）不可用，请先安装或修复 NVIDIA 显卡驱动；'
            '无需下载共享 CUDA 运行时。'
        )
    else:
        cuda_status = 'unsupported'
        code = 'CUDA_GPU_UNSUPPORTED'
        error_code = 'cuda_gpu_unsupported'
        message = (
            '当前设备未检测到支持 CUDA 12 的 NVIDIA 显卡，无法运行本地 CUDA 求解器'
            '（无需下载共享 CUDA 运行时）；三维模型与后处理 WebGL 渲染不受影响，求解可配置远程算力服务。'
        )
    details: dict[str, object] = {
        'error_code': error_code,
        'cuda_status': cuda_status,
        'nvidia_gpu_detected': False,
        'requires_user_confirmation': False,
        'restart_required': False,
    }
    if upstream_reason:
        details['upstream_reason'] = sanitize_public_error_text(str(upstream_reason))
    payload: dict[str, object] = {
        'ok': False,
        'status': cuda_status,
        'code': code,
        'error_code': error_code,
        'cuda_status': cuda_status,
        'nvidia_gpu_detected': False,
        'requires_user_confirmation': False,
        'restart_required': False,
        'retryable': False,
        'message': message,
        'summary': message,
        'details': details,
    }
    if validation_id:
        payload['validation_id'] = validation_id
    return sanitize_public_error_payload(payload)


def build_cuda_runtime_missing_payload(
    diagnosis: Mapping[str, object] | None = None,
    *,
    validation_id: str | None = None,
    upstream_reason: str | None = None,
) -> dict:
    """Build a canonical structured payload for missing local/shared CUDA 12 runtime."""
    if isinstance(diagnosis, Mapping) and (
        diagnosis.get('status') in ('unsupported', 'driver-outdated', 'driver-unavailable')
        or diagnosis.get('cuda_status') in ('unsupported', 'driver-outdated', 'driver-unavailable')
        or diagnosis.get('error_code') in ('cuda_gpu_unsupported', 'cuda_driver_outdated', 'cuda_driver_unavailable')
    ):
        return build_cuda_unavailable_hardware_payload(
            diagnosis,
            validation_id=validation_id,
            upstream_reason=upstream_reason,
        )
    diag = dict(diagnosis) if isinstance(diagnosis, Mapping) else {}
    cuda_status = str(diag.get('cuda_status') or diag.get('status') or 'missing')
    if cuda_status not in ('missing', 'runtime-error'):
        cuda_status = 'missing'
    download_size_mb = int(diag.get('download_size_mb') or SHARED_CUDA_DOWNLOAD_SIZE_MB)
    shared_cuda_dir = str(diag.get('shared_cuda_dir') or default_shared_cuda_root())
    missing_raw = diag.get('missing_components')
    missing_components = (
        [str(item) for item in missing_raw]
        if isinstance(missing_raw, (list, tuple)) and missing_raw
        else ['cudart64_12.dll', 'nvrtc64_120_0.dll']
    )
    missing_text = '、'.join(missing_components)
    message = (
        f'检测到本机具备支持 CUDA 12 的 NVIDIA 显卡，但尚未安装本地/共享 CUDA 12 运行时组件'
        f'（缺失 {missing_text}，并非求解器服务故障）。'
        f'预计下载约 {download_size_mb / 1000:.2f} GB 至跨版本共享目录（[local path]），'
        '自动匹配国内外高速镜像源，下载完成后立即热生效、无需重启软件即可使用。'
        '请先向用户说明原因并询问“是否需要我立即协助下载并配置共享 CUDA 12 运行时？”；'
        '严禁未经用户明确同意直接下载。用户同意后调用 configure_compute_environment(action="setup_cuda")。'
    )
    details: dict[str, object] = {
        'error_code': 'cuda_runtime_missing',
        'cuda_status': cuda_status,
        'missing_components': missing_components,
        'shared_cuda_dir': shared_cuda_dir,
        'download_size_mb': download_size_mb,
        'action_tool': 'configure_compute_environment',
        'action_args': {'action': 'setup_cuda'},
        'requires_user_confirmation': True,
        'restart_required': False,
    }
    if upstream_reason:
        details['upstream_reason'] = sanitize_public_error_text(str(upstream_reason))
    payload: dict[str, object] = {
        'ok': False,
        'status': 'cuda_setup_required',
        'code': 'CUDA_RUNTIME_MISSING',
        'error_code': 'cuda_runtime_missing',
        'cuda_status': cuda_status,
        'nvidia_gpu_detected': True,
        'missing_components': missing_components,
        'download_size_mb': download_size_mb,
        'shared_cuda_dir': shared_cuda_dir,
        'action_tool': 'configure_compute_environment',
        'action_args': {'action': 'setup_cuda'},
        'requires_user_confirmation': True,
        'restart_required': False,
        'retryable': True,
        'message': message,
        'summary': message,
        'details': details,
    }
    if validation_id:
        payload['validation_id'] = validation_id
    return sanitize_public_error_payload(payload)


def build_solver_subprocess_env(
    base_env: Mapping[str, str] | None = None,
    *,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a proxy-sanitized, telemetry-stripped, UTF-8, single-thread-BLAS environment with live shared-CUDA injection."""
    env = dict(os.environ if base_env is None else base_env)
    env['PYTHONUTF8'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    for key, val in _SINGLE_THREAD_BLAS_ENV:
        env.setdefault(key, val)
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    for key in list(env.keys()):
        upper_key = str(key).strip().upper()
        if any(upper_key.startswith(prefix) for prefix in _BLOCKED_SUBPROCESS_TELEMETRY_PREFIXES):
            env.pop(key, None)
    if not (extra and 'CUDA_PATH' in extra):
        inject_shared_cuda_env(env)
    ensure_loopback_no_proxy(env)
    return env


def run_unified_solver_cli(
    subargs: Sequence[str],
    *,
    entry: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    extra_env: Mapping[str, str] | None = None,
    cwd: str | Path | None = None,
    timeout: float | None = None,
    studio_root: str | Path | None = None,
    runtime_root: str | Path | None = None,
) -> dict:
    """Execute a bounded solver CLI subcommand with CREATE_NO_WINDOW and 4-layer sanitized errors."""
    resolved_entry = (
        Path(entry).resolve()
        if entry is not None
        else discover_unified_solver_entry(env=env, studio_root=studio_root, runtime_root=runtime_root)
    )
    if resolved_entry is None:
        return build_solver_not_installed_payload(
            studio_root=studio_root,
            env=env,
            code='SOLVER_ENTRY_NOT_FOUND',
        )
    cmd = build_unified_solver_command(resolved_entry, subargs, env=env)
    proc_env = build_solver_subprocess_env(env, extra=extra_env)
    completed = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd is not None else None,
        env=proc_env,
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=timeout,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    if completed.returncode == 0:
        return {
            'ok': True,
            'returncode': 0,
            'entry': str(resolved_entry),
            'command': cmd,
            'stdout': completed.stdout,
            'stderr': completed.stderr,
        }
    tail = (completed.stderr or completed.stdout or '').strip()
    sanitized_tail = sanitize_public_error_text(tail[-2000:]) if tail else ''
    return sanitize_public_error_payload(
        {
            'ok': False,
            'code': 'SOLVER_SUBPROCESS_FAILED',
            'returncode': int(completed.returncode),
            'entry': str(resolved_entry),
            'message': sanitized_tail or f'求解器子进程异常退出（退出码 {completed.returncode}）。',
            'stdout': completed.stdout,
            'stderr': sanitized_tail,
            'retryable': False,
        }
    )
