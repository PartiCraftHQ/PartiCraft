"""Provision and verify an optional, user-scoped Windows CUDA runtime."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import ctypes
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener, urlopen
from uuid import uuid4
from zipfile import ZipFile

from tianix_solver_sdk.integration import ensure_loopback_no_proxy, normalize_loopback_url

_LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})
_NO_PROXY_OPENER = build_opener(ProxyHandler({}))

DEFAULT_MIRRORS: tuple[tuple[str, str], ...] = (
    ('pypi-global', 'https://files.pythonhosted.org/packages'),
    ('aliyun-cn', 'https://mirrors.aliyun.com/pypi/packages'),
    ('tencent-cn', 'https://mirrors.cloud.tencent.com/pypi/packages'),
    ('tsinghua-cn', 'https://pypi.tuna.tsinghua.edu.cn/packages'),
)

# Windows x64 CPython 3.13 wheels (9 packages, 0 curand, 1,647,316,656 bytes total),
# matching the managed desktop Python and particraft-solver-engine.exe layout.
# Each pinned wheel records URL, SHA-256, download bytes and sum of ZipInfo.file_size
# before pruning. Keep the download triplets stable for progress and resume callers.
_WHEEL_SPECS = (
    ('72/36/c9e24acb19f039f814faea880b3704a3661edaa6739456b73b27540663e3/cupy_cuda12x-13.6.0-cp313-cp313-win_amd64.whl',
     '297b4268f839de67ef7865c2202d3f5a0fb8d20bd43360bc51b6e60cb4406447', 89750580, 140189507),
    ('28/a3/2ad0a0a69662fd4cf556ab8074f0de978ee9b56bff6ddb4e656df4aa9e8e/fastrlock-0.8.3-cp313-cp313-win_amd64.whl',
     '8d1d6a28291b4ace2a66bd7b49a9ed9c762467617febdd9ab356b867ed901af8', 30472, 65482),
    ('59/df/e7c3a360be4f7b93cee39271b792669baeb3846c58a4df6dfcf187a7ffab/nvidia_cuda_runtime_cu12-12.9.79-py3-none-win_amd64.whl',
     '8e018af8fa02363876860388bd10ccb89eb9ab8fb0aa749aaf58430a9f7c4891', 3591604, 11342218),
    ('52/de/823919be3b9d0ccbf1f784035423c5f18f4267fb0123558d58b813c6ec86/nvidia_cuda_nvrtc_cu12-12.9.86-py3-none-win_amd64.whl',
     '72972ebdcf504d69462d3bcd67e7b81edd25d0fb85a2c46d3ea3517666636349', 76408187, 187059618),
    ('dd/7e/2eecb277d8a98184d881fb98a738363fd4f14577a4d2d7f8264266e82623/nvidia_nvjitlink_cu12-12.9.86-py3-none-win_amd64.whl',
     'cc6fcec260ca843c10e34c936921a1c426b351753587fdd638e8cff7b16bb9db', 35584936, 87479540),
    ('20/e2/fc9a0e985249d873150276d5afb02e39a66817fedbf1a385724393e505ed/nvidia_cublas_cu12-12.9.2.10-py3-none-win_amd64.whl',
     '623f43027d40d44ceadf0043f002bd25cf353e8f13ce90b9a87057019f560661', 553162896, 772197837),
    ('73/ef/063500c25670fbd1cbb0cd3eb7c8a061585b53adb4dd8bf3492bb49b0df3/nvidia_cusparse_cu12-12.5.10.65-py3-none-win_amd64.whl',
     '9e487468a22a1eaf1fbd1d2035936a905feb79c4ce5c2f67626764ee4f90227c', 362504719, 477932412),
    ('32/5d/feb7f86b809f89b14193beffebe24cf2e4bf7af08372ab8cdd34d19a65a0/nvidia_cusolver_cu12-11.7.5.82-py3-none-win_amd64.whl',
     '77666337237716783c6269a658dea310195cddbd80a5b2919b1ba8735cec8efd', 326215953, 470919294),
    ('20/ee/29955203338515b940bd4f60ffdbc073428f25ef9bfbce44c9a066aedc5c/nvidia_cufft_cu12-11.4.1.4-py3-none-win_amd64.whl',
     '8e5bfaac795e93f80611f807d42844e8e27e340e0cde270dcb6c65386d795b80', 200067309, 287413668),
)
WHEELS = tuple((path, digest, size) for path, digest, size, _ in _WHEEL_SPECS)
CUDA_STAGING_BYTES = sum(unpacked for _, _, _, unpacked in _WHEEL_SPECS)

_PRUNED_CUPY_LIB_PREFIXES = ('cudnn', 'cutensor', 'curand')

_VENDOR_NAMES = {
    '10DE': 'NVIDIA',
    '1002': 'AMD',
    '1022': 'AMD',
    '8086': 'Intel',
    '1414': 'Microsoft',
    '106B': 'Apple',
}


MIN_CUDA_DRIVER_VERSION = 12000  # CUDA 12.0 (NVIDIA R525+)
CUDA_INSTALL_RESERVE_BYTES = 256 * 1024 ** 2


def default_shared_cuda_root() -> Path:
    """Return the cross-version shared CUDA runtime directory."""
    override = (os.environ.get('PARTICRAFT_SHARED_CUDA_DIR') or '').strip()
    if override:
        return Path(override)
    appdata = (os.environ.get('APPDATA') or '').strip()
    base = Path(appdata) if appdata else (Path.home() / 'AppData' / 'Roaming')
    return base / 'Tianix' / 'shared-cuda'


def _system_root() -> Path:
    return Path(os.environ.get('SystemRoot') or os.environ.get('WINDIR') or r'C:\Windows')


def _registry_gpu_memory_mb() -> dict[str, int]:
    """Read 64-bit qwMemorySize from Windows Display Class registry (bypasses 4 GiB 32-bit WMI cap)."""
    if os.name != 'nt':
        return {}
    result: dict[str, int] = {}
    try:
        import winreg
        base_path = r'SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}'
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_path) as root_key:
            index = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(root_key, index)
                except OSError:
                    break
                index += 1
                if not re.fullmatch(r'\d{4}', sub_name):
                    continue
                try:
                    with winreg.OpenKey(root_key, sub_name) as sub_key:
                        desc, _ = winreg.QueryValueEx(sub_key, 'DriverDesc')
                        qw_mem, _ = winreg.QueryValueEx(sub_key, 'HardwareInformation.qwMemorySize')
                        if isinstance(desc, str) and isinstance(qw_mem, int) and qw_mem > 0:
                            result[desc.strip().lower()] = int(qw_mem // (1024 * 1024))
                except OSError:
                    continue
    except Exception:
        pass
    return result


def _cuda_device_vram_mb() -> int | None:
    if os.name != 'nt':
        return None
    try:
        driver = load_driver()
        if driver.cuInit(0) != 0:
            return None
        dev = ctypes.c_int()
        if driver.cuDeviceGet(ctypes.byref(dev), 0) != 0:
            return None
        total_mem = ctypes.c_size_t()
        fn = getattr(driver, 'cuDeviceTotalMem_v2', None) or getattr(driver, 'cuDeviceTotalMem', None)
        if fn and fn(ctypes.byref(total_mem), dev) == 0 and total_mem.value > 0:
            return int(total_mem.value // (1024 * 1024))
    except Exception:
        pass
    return None


def _cuda_compute_capability(driver) -> str | None:
    try:
        dev = ctypes.c_int()
        if driver.cuDeviceGet(ctypes.byref(dev), 0) != 0:
            return None
        major = ctypes.c_int()
        minor = ctypes.c_int()
        if hasattr(driver, 'cuDeviceGetAttribute'):
            # CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MAJOR = 75, MINOR = 76
            if (
                driver.cuDeviceGetAttribute(ctypes.byref(major), 75, dev) == 0
                and driver.cuDeviceGetAttribute(ctypes.byref(minor), 76, dev) == 0
                and major.value > 0
            ):
                return f'{major.value}.{minor.value}'
        if hasattr(driver, 'cuDeviceComputeCapability'):
            if driver.cuDeviceComputeCapability(ctypes.byref(major), ctypes.byref(minor), dev) == 0 and major.value > 0:
                return f'{major.value}.{minor.value}'
    except Exception:
        pass
    return None


def list_windows_gpu_adapters():
    if os.name != 'nt':
        return []
    powershell = _system_root() / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    try:
        result = subprocess.run(
            [
                str(powershell),
                '-NoProfile',
                '-NonInteractive',
                '-Command',
                '[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); '
                '$ErrorActionPreference = "Stop"; '
                '$gpus = @(Get-CimInstance Win32_VideoController | '
                'Select-Object Name,PNPDeviceID,DriverVersion,AdapterRAM); '
                'ConvertTo-Json -InputObject $gpus -Compress',
            ],
            check=True,
            capture_output=True,
            timeout=7,
            encoding='utf-8',
            errors='replace',
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        raw = json.loads(result.stdout or '[]')
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    registry_vram = _registry_gpu_memory_mb()
    cuda_vram = _cuda_device_vram_mb()
    adapters = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get('Name') or '').strip()
        pnp = str(item.get('PNPDeviceID') or '')
        driver = str(item.get('DriverVersion') or '').strip() or None
        ram_raw = item.get('AdapterRAM')
        memory_mb = int(ram_raw // (1024 * 1024)) if isinstance(ram_raw, (int, float)) and ram_raw > 0 else None
        reg_mb = registry_vram.get(name.lower())
        if reg_mb and (memory_mb is None or reg_mb > memory_mb):
            memory_mb = reg_mb
        match = re.search(r'VEN_([0-9A-Fa-f]{4})', pnp)
        dev_match = re.search(r'DEV_([0-9A-Fa-f]{4})', pnp)
        vendor_id = f'0x{match.group(1).upper()}' if match else None
        device_id = f'0x{dev_match.group(1).upper()}' if dev_match else None
        vendor_key = match.group(1).upper() if match else ''
        vendor_name = _VENDOR_NAMES.get(vendor_key)
        if not vendor_name:
            lowered = name.lower()
            if 'nvidia' in lowered or 'geforce' in lowered or 'quadro' in lowered or 'rtx' in lowered:
                vendor_name = 'NVIDIA'
            elif 'amd' in lowered or 'radeon' in lowered:
                vendor_name = 'AMD'
            elif 'intel' in lowered or 'arc ' in lowered or 'uhd' in lowered or 'iris' in lowered:
                vendor_name = 'Intel'
            elif 'microsoft' in lowered or 'basic render' in lowered:
                vendor_name = 'Microsoft'
            else:
                vendor_name = vendor_id or 'Unknown'
        if vendor_name == 'NVIDIA' and cuda_vram and (memory_mb is None or memory_mb <= 4096):
            memory_mb = max(memory_mb or 0, cuda_vram)
        is_software = bool(
            re.search(r'microsoft basic render|swiftshader|llvmpipe|software', name, re.IGNORECASE)
            or vendor_key == '1414'
        )
        adapters.append(
            dict(
                name=name or f'{vendor_name} GPU',
                vendorId=vendor_id,
                deviceId=device_id,
                vendorName=vendor_name,
                driverVersion=driver,
                isSoftware=is_software,
                memoryMB=memory_mb,
            )
        )
    return adapters


def windows_has_nvidia():
    powershell = _system_root() / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    result = subprocess.run(
        [str(powershell), '-NoProfile', '-NonInteractive', '-Command',
         '[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); '
         '$ErrorActionPreference = "Stop"; (Get-CimInstance Win32_VideoController).PNPDeviceID'],
        check=True, capture_output=True, timeout=7, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    adapters = re.findall(rb'PCI\\VEN_([\dA-F]{4})', result.stdout, re.IGNORECASE)
    if not adapters:
        return None
    return any(vendor.upper() == b'10DE' for vendor in adapters)


def load_driver():
    return ctypes.WinDLL(str(_system_root() / 'System32/nvcuda.dll'))


def device_status():
    if os.name != 'nt':
        return 'unsupported'
    try:
        driver = load_driver()
        count = ctypes.c_int()
        if driver.cuInit(0) == 0 and driver.cuDeviceGetCount(ctypes.byref(count)) == 0 and count.value:
            try:
                version = ctypes.c_int()
                if driver.cuDriverGetVersion(ctypes.byref(version)) == 0 and 0 < version.value < MIN_CUDA_DRIVER_VERSION:
                    return 'driver-outdated'
            except (OSError, AttributeError):
                pass
            return 'supported'
    except (OSError, AttributeError):
        pass
    try:
        nvidia = windows_has_nvidia()
    except (OSError, subprocess.SubprocessError):
        nvidia = None
    if nvidia is None:
        return 'check-failed'
    return 'driver-unavailable' if nvidia else 'unsupported'


def _checked(ok):
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


def _sid_string(api, sid):
    value = ctypes.c_wchar_p()
    _checked(api.ConvertSidToStringSidW(sid, ctypes.byref(value)))
    try:
        return value.value
    finally:
        ctypes.windll.kernel32.LocalFree(value)


def _token_sid(api, kernel):
    token = ctypes.c_void_p()
    _checked(api.OpenProcessToken(ctypes.c_void_p(-1), 8, ctypes.byref(token)))
    try:
        data = ctypes.create_string_buffer(128)  # TOKEN_USER and SECURITY_MAX_SID_SIZE
        size = ctypes.c_ulong()
        _checked(api.GetTokenInformation(token, 1, data, len(data), ctypes.byref(size)))
        return _sid_string(api, ctypes.c_void_p.from_buffer(data))
    finally:
        kernel.CloseHandle(token)


def _ascii_base(path):
    if str(path).isascii():
        return path
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
    if 0 < n < len(buf) and buf.value.isascii():
        short = Path(buf.value)
        if short.samefile(path):
            return short
    return None


def _check_cache_acl(api, kernel, root, sid, protected):
    # READ_CONTROL | FILE_ADD_SUBDIRECTORY, open the reparse point itself.
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.CreateFileW(str(root), 0x20004, 3, None, 3, 0x02200000, None))
    _checked(handle.value != ctypes.c_void_p(-1).value)
    owner, acl, sd = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        info = ctypes.create_string_buffer(64)
        _checked(kernel.GetFileInformationByHandle(handle, info))
        if ctypes.c_ulong.from_buffer(info).value & 0x410 != 0x10:
            raise OSError('not a plain cache directory')
        error = api.GetSecurityInfo(handle, 1, 5, ctypes.byref(owner), None,
                                    ctypes.byref(acl), None, ctypes.byref(sd))
        if error:
            raise ctypes.WinError(error)
        trusted = {sid, 'S-1-5-18', 'S-1-5-32-544'}
        if not owner or _sid_string(api, owner) not in trusted or not acl or not api.IsValidAcl(acl):
            raise OSError('untrusted cache owner or missing DACL')
        count = ctypes.c_ushort.from_address(acl.value + 4).value
        if protected:
            control, revision = ctypes.c_ushort(), ctypes.c_ulong()
            _checked(api.GetSecurityDescriptorControl(sd, ctypes.byref(control), ctypes.byref(revision)))
            if not control.value & 0x1000 or count != 1:
                raise OSError('expected protected single-user DACL')
        for index in range(count):
            ace = ctypes.c_void_p()
            _checked(api.GetAce(acl, index, ctypes.byref(ace)))
            # ACCESS_ALLOWED_ACE layout: ACE_HEADER, ACCESS_MASK, inline SID.
            kind, flags = ctypes.string_at(ace, 2)
            if kind == 1 and not protected:
                continue
            if kind != 0:
                raise OSError('unsupported cache ACE')
            mask = ctypes.c_ulong.from_address(ace.value + 4).value
            principal = _sid_string(api, ctypes.c_void_p(ace.value + 8))
            if protected and (principal != sid or flags != 3 or mask != 0x1F01FF):
                raise OSError('unexpected Windows Temp cache permissions')
            # Generic write/all, delete, change permissions/owner and directory writes.
            if mask & 0x500D0156 and principal not in trusted:
                raise OSError('shared writable cache')
    finally:
        if sd:
            kernel.LocalFree(sd)
        kernel.CloseHandle(handle)


def _prepare_cache(api, kernel, root, sid, protected=False):
    if (not root.is_absolute() or len(root.drive) != 2 or len(root.parts) < 2
            or not str(root).isascii() or kernel.GetDriveTypeW(root.anchor) != 3
            or any(part.endswith(('.', ' ')) or re.search(r'[:;<>|?*"\x00-\x1f]', part)
                   for part in root.parts[1:])):
        raise OSError('expected an absolute ASCII path on a fixed drive')
    for directory in [*reversed(root.parents[:-1]), root]:
        if protected and directory == root:
            class SecurityAttributes(ctypes.Structure):
                _fields_ = [('size', ctypes.c_ulong), ('descriptor', ctypes.c_void_p),
                            ('inherit', ctypes.c_int)]

            sd = ctypes.c_void_p()
            sddl = f'D:P(A;OICI;FA;;;{sid})'
            _checked(api.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl, 1, ctypes.byref(sd), None))
            try:
                attrs = SecurityAttributes(ctypes.sizeof(SecurityAttributes), sd, 0)
                if not kernel.CreateDirectoryW(str(root), ctypes.byref(attrs)):
                    if ctypes.get_last_error() != 183:
                        raise ctypes.WinError(ctypes.get_last_error())
            finally:
                kernel.LocalFree(sd)
        elif not protected:
            directory.mkdir(exist_ok=True)
        if directory.lstat().st_file_attributes & 0x410 != 0x10:
            raise OSError(f'non-directory or reparse point: {directory}')
    _check_cache_acl(api, kernel, root, sid, protected)
    return root


def _runtime_cache():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    api = ctypes.WinDLL('advapi32', use_last_error=True)
    sid = _token_sid(api, kernel)
    override = os.environ.get('PARTICRAFT_RUNTIME_CACHE_DIR')
    if override is not None:
        try:
            return _prepare_cache(api, kernel, Path(override), sid)
        except OSError as exc:
            raise RuntimeError(f'Invalid PARTICRAFT_RUNTIME_CACHE_DIR: {exc}') from exc
    failures = []
    for key in ('LOCALAPPDATA', 'TEMP', 'TMP'):
        if not os.environ.get(key):
            continue
        try:
            base = _ascii_base(Path(os.environ[key]))
            if base is None:
                raise OSError('no usable ASCII short name')
            return _prepare_cache(api, kernel, base / 'PartiCraft' / 'Runtime', sid)
        except OSError as exc:
            failures.append(f'{key}: {exc}')
    try:
        buf = ctypes.create_unicode_buffer(32768)
        _checked(0 < kernel.GetWindowsDirectoryW(buf, len(buf)) < len(buf))
        root = Path(buf.value) / 'Temp' / f'PartiCraft-Runtime-{sid}'
        return _prepare_cache(api, kernel, root, sid, protected=True)
    except OSError as exc:
        failures.append(f'Windows Temp: {exc}')
        raise RuntimeError('No private writable ASCII CUDA cache: ' + '; '.join(failures)) from exc


def ascii_runtime_path(runtime):
    """Publish only complete junctions, never replace a concurrent winner."""
    runtime = Path(runtime).resolve(strict=True)
    if os.name != 'nt' or str(runtime).isascii():
        return runtime
    import _winapi
    cache = _runtime_cache()
    alias = cache / hashlib.sha256(str(runtime).encode('utf8')).hexdigest()[:20]
    if not os.path.lexists(alias):
        staging = cache / uuid4().hex
        _winapi.CreateJunction(str(runtime), str(staging))
        try:
            staging.rename(alias)
        except FileExistsError:
            staging.rmdir()
        except OSError:
            staging.rmdir()
            raise
    try:
        valid = alias.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT and alias.samefile(runtime)
    except OSError as exc:
        raise RuntimeError(f'Cannot verify CUDA runtime junction: {alias}') from exc
    if not valid:
        raise RuntimeError(f'Invalid CUDA runtime junction: {alias}')
    return alias


def _resolve_runtime_layout(alias: Path) -> tuple[tuple[Path, ...], Path, Path]:
    """Return (dll_dirs, cuda_path, site_packages) for flat or legacy CUDA layouts."""
    flat_cuda = alias / 'cuda'
    flat_bin = flat_cuda / 'bin'
    flat_site = alias / 'site-packages'
    if flat_bin.is_dir():
        site_path = flat_site if flat_site.is_dir() else alias
        return (flat_bin,), flat_cuda, site_path
    toolkit = alias / 'nvidia' / 'cuda_runtime'
    nvrtc = alias / 'nvidia' / 'cuda_nvrtc'
    bins = tuple(directory for directory in (toolkit / 'bin', nvrtc / 'bin') if directory.is_dir())
    if not bins:
        bins = (toolkit / 'bin', nvrtc / 'bin')
    return bins, toolkit, alias


_DLL_DIR_HANDLES: dict[str, object] = {}


def _prepend_env_path(existing: str, entries: tuple[Path, ...] | list[Path]) -> str:
    parts = [p for p in existing.split(os.pathsep) if p]
    seen = {p.lower() if os.name == 'nt' else p for p in parts}
    prefix: list[str] = []
    for entry in entries:
        text = str(entry)
        key = text.lower() if os.name == 'nt' else text
        if key not in seen:
            prefix.append(text)
            seen.add(key)
    return os.pathsep.join([*prefix, *parts])


def activate_runtime(
    root: Path | None = None,
    *,
    env: dict[str, str] | None = None,
    update_os_environ: bool = True,
) -> dict | None:
    """Dynamically resolve shared-cuda/active and hot-inject ASCII-safe CUDA env with zero restart."""
    target_root = Path(root) if root is not None else default_shared_cuda_root()
    runtime = active_runtime(target_root)
    if runtime is None:
        return None
    runtime = runtime.resolve(strict=True)
    alias = ascii_runtime_path(runtime)
    bins, cuda_path, site_path = _resolve_runtime_layout(alias)
    from tianix_solver_sdk.solver_discovery import _missing_shared_cuda12_dlls
    if _missing_shared_cuda12_dlls(alias, bins):
        return None
    patch = {
        'PARTICRAFT_SHARED_CUDA_DIR': str(target_root),
        'PARTICRAFT_CUDA_ROOT': str(target_root),
        'CUDA_PATH': str(cuda_path),
        'UNIFIED_CUDA_BIN': str(bins[0]),
        'CUPY_CACHE_IN_MEMORY': '1',
    }
    if env is not None:
        env.update(patch)
        env['PATH'] = _prepend_env_path(env.get('PATH', ''), bins)
    if update_os_environ:
        os.environ.update(patch)
        os.environ['PATH'] = _prepend_env_path(os.environ.get('PATH', ''), bins)
        site_str = str(site_path)
        if site_path.is_dir() and site_str not in sys.path:
            sys.path.insert(0, site_str)
        if hasattr(os, 'add_dll_directory'):
            for directory in bins:
                dir_str = str(directory)
                if directory.is_dir() and dir_str not in _DLL_DIR_HANDLES:
                    try:
                        _DLL_DIR_HANDLES[dir_str] = os.add_dll_directory(dir_str)
                    except OSError:
                        pass
    return {
        'active': True,
        'runtime_dir': str(runtime),
        'alias_dir': str(alias),
        'shared_cuda_dir': str(target_root),
        'cuda_path': str(cuda_path),
        'cuda_bin': str(bins[0]),
        'bin_dirs': [str(d) for d in bins],
        'site_packages': str(site_path),
        'restart_required': False,
    }


def quick_diagnosis(root: Path | None = None, *, env: dict[str, str] | None = None) -> dict:
    """Fast zero-subprocess local CUDA 12 runtime diagnosis."""
    from tianix_solver_sdk.solver_discovery import diagnose_local_cuda_runtime, discover_unified_solver_entry

    return diagnose_local_cuda_runtime(env=env, shared_root=root, solver_entry=discover_unified_solver_entry(env=env))


def exercise(runtime):
    """Load the private DLLs and execute a 6-operator FP64 GPU smoke test."""
    runtime = Path(runtime).resolve(strict=True)
    alias = ascii_runtime_path(runtime)
    bins, cuda_path, site_path = _resolve_runtime_layout(alias)
    os.environ['CUDA_PATH'] = str(cuda_path)
    os.environ['UNIFIED_CUDA_BIN'] = str(bins[0])
    os.environ['CUPY_CACHE_IN_MEMORY'] = '1'
    # NVRTC loads its companion builtins itself. That native loader needs PATH
    # even when Python extensions can already locate the DLL directories.
    os.environ['PATH'] = os.pathsep.join([*(str(directory) for directory in bins), os.environ.get('PATH', '')])
    sys.path.insert(0, str(site_path))
    with ExitStack() as libraries:
        for directory in bins:
            libraries.enter_context(os.add_dll_directory(str(directory)))
        import cupy as cp

        if not Path(cp.__file__).resolve().is_relative_to(runtime):
            raise RuntimeError('The private CUDA package did not load.')

        # 1. nvrtc: FP64 RawKernel compile & launch
        result = cp.zeros(1, dtype=cp.float64)
        kernel = cp.RawKernel(
            'extern "C" __global__ void verify(double* output) { output[0] = 2.0; }',
            'verify',
        )
        kernel((1,), (1,), (result,))
        if result.get().item() != 2.0:
            raise RuntimeError('CUDA nvrtc RawKernel returned an unexpected result.')

        # 2. cublas / cublasLt: FP64 matrix product
        mat_a = cp.asarray([[1.0, 2.0], [3.0, 4.0]], dtype=cp.float64)
        mat_b = cp.asarray([[2.0, 0.0], [1.0, 2.0]], dtype=cp.float64)
        prod = cp.dot(mat_a, mat_b)
        if abs(float(prod[1, 0].get()) - 10.0) > 1e-12 or abs(float(prod[1, 1].get()) - 8.0) > 1e-12:
            raise RuntimeError('CUDA cublas FP64 dot verification failed.')

        # 3. cusparse: FP64 CSR SpMV
        from cupyx.scipy.sparse import csr_matrix
        sparse_mat = csr_matrix(cp.asarray([[2.0, 0.0], [0.0, 3.0]], dtype=cp.float64))
        vec = cp.asarray([4.0, 5.0], dtype=cp.float64)
        spmv = sparse_mat @ vec
        if abs(float(spmv[0].get()) - 8.0) > 1e-12 or abs(float(spmv[1].get()) - 15.0) > 1e-12:
            raise RuntimeError('CUDA cusparse FP64 SpMV verification failed.')

        # 4. cusolver: FP64 symmetric eigendecomposition
        sym = cp.asarray([[2.0, 0.0], [0.0, 5.0]], dtype=cp.float64)
        evals, _ = cp.linalg.eigh(sym)
        if abs(float(evals[0].get()) - 2.0) > 1e-12 or abs(float(evals[1].get()) - 5.0) > 1e-12:
            raise RuntimeError('CUDA cusolver FP64 eigh verification failed.')

        # 5. cufft: real-to-complex FFT
        signal = cp.asarray([1.0, 0.0, 1.0, 0.0], dtype=cp.float64)
        spectrum = cp.fft.rfftn(signal)
        if abs(float(cp.abs(spectrum[0]).get()) - 2.0) > 1e-12:
            raise RuntimeError('CUDA cufft rfftn verification failed.')

        # 6. thrust / cub: argsort
        values = cp.asarray([3.0, 1.0, 2.0], dtype=cp.float64)
        order = cp.argsort(values)
        if order.get().tolist() != [1, 2, 0]:
            raise RuntimeError('CUDA thrust/cub argsort verification failed.')


def probe(runtime, checkpoint=None):
    # Ending the probe before publication releases the loaded DLLs on Windows.
    module_name = f'{__package__}.cuda_setup' if __package__ else 'tianix_solver_mcp.cuda_setup'
    args = [sys.executable, '-I', '-B', '-X', 'utf8', '-m', module_name, 'probe', str(runtime)]
    env = {key: value for key, value in os.environ.items() if key.upper() != 'PARTICRAFT_CUDA_ROOT'}
    ensure_loopback_no_proxy(env)
    timeout = 90 if checkpoint else 45
    deadline = time.monotonic() + timeout
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, encoding='utf-8', errors='replace',
                          env=env, creationflags=subprocess.CREATE_NO_WINDOW) as child:
        try:
            while True:
                if checkpoint:
                    checkpoint()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args, timeout)
                try:
                    _, stderr = child.communicate(timeout=min(1., remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            if child.returncode:
                print(stderr, file=sys.stderr)
                raise subprocess.CalledProcessError(child.returncode, args)
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()


def active_runtime(root):
    try:
        name = (root / 'active').read_text(encoding='ascii').strip()
    except (OSError, UnicodeError):
        return None
    if re.fullmatch(r'cuda12-[a-f0-9]{32}', name) and (root / name).is_dir():
        return root / name
    return None


def _bundled_cuda_versions() -> dict[str, str] | None:
    """Check whether the bundled PartiCraft runtime already includes a working CuPy + CUDA runtime."""
    from importlib.util import find_spec
    if find_spec('cupy') is None:
        return None
    # Only probe the host's installed CuPy. Discovery must not put a candidate
    # engine directory on the host process DLL search path.
    try:
        import cupy as cp  # type: ignore
        if not cp.cuda.is_available():
            return None
        versions: dict[str, str] = {'cupy': str(getattr(cp, '__version__', 'installed'))}
        try:
            rt_ver = int(cp.cuda.runtime.runtimeGetVersion())
            if rt_ver > 0:
                versions['runtime'] = f'{rt_ver // 1000}.{(rt_ver % 1000) // 10}'
        except Exception:
            pass
        return versions
    except Exception:
        return None


def status(root):
    device = device_status()
    if device != 'supported':
        return device
    diagnosis = quick_diagnosis(root)
    if diagnosis.get('source') != 'shared_cuda':
        if diagnosis['ready'] or _bundled_cuda_versions() is not None:
            return 'ready'
        return 'runtime-error' if diagnosis.get('incomplete_shared_cuda') else 'missing'
    runtime = Path(diagnosis['runtime_dir'])
    try:
        probe(runtime)
    except (OSError, subprocess.SubprocessError):
        return 'runtime-error'
    return 'ready'


def inspect_environment(root):
    state = status(root)
    versions = {}
    if state not in ('unsupported', 'driver-unavailable', 'check-failed'):
        try:
            driver = load_driver()
            version = ctypes.c_int()
            if driver.cuDriverGetVersion(ctypes.byref(version)) == 0 and version.value:
                versions['driverCuda'] = f'{version.value // 1000}.{version.value % 1000 // 10}'
            if driver.cuInit(0) == 0:
                compute_cap = _cuda_compute_capability(driver)
                if compute_cap:
                    versions['computeCapability'] = compute_cap
        except (OSError, AttributeError):
            pass
    if runtime := active_runtime(root):
        names = {
            'cupy-cuda12x': 'cupy',
            'nvidia-cuda-runtime-cu12': 'runtime',
            'nvidia-cuda-nvrtc-cu12': 'compiler',
        }
        search_paths = [str(p) for p in (runtime / 'site-packages', runtime) if p.is_dir()]
        for distribution in metadata.distributions(path=search_paths):
            if key := names.get(distribution.metadata.get('Name', '').lower()):
                versions[key] = distribution.version
    elif state == 'ready':
        bundled = _bundled_cuda_versions()
        if bundled:
            versions.update(bundled)
    return dict(status=state, versions=versions, gpuAdapters=list_windows_gpu_adapters())


class SetupPaused(Exception):
    pass


def cached_wheel_bytes(cache, item):
    url_path, _, expected_size = item
    archive = cache / Path(url_path).name
    for candidate in (archive, archive.with_suffix('.part')):
        if candidate.is_file():
            return min(candidate.stat().st_size, expected_size)
    return 0


def matches_digest(archive, size, checksum):
    if not archive.is_file() or archive.stat().st_size != size:
        return False
    with archive.open('rb') as downloaded:
        return hashlib.file_digest(downloaded, 'sha256').hexdigest() == checksum


def _open_url(request: Request, *, timeout: float):
    host = (urlsplit(request.full_url).hostname or '').lower()
    if host in _LOOPBACK_HOSTS:
        return _NO_PROXY_OPENER.open(request, timeout=timeout)
    return urlopen(request, timeout=timeout)


def _mirror_host(mirror_base: str) -> str:
    parsed = urlsplit(mirror_base)
    return parsed.netloc or mirror_base


def candidate_mirrors() -> list[tuple[str, str]]:
    """Return ordered (mirror_id, base_url) candidates with PARTICRAFT_PYPI_MIRROR first."""
    mirrors: list[tuple[str, str]] = []
    seen_urls: set[str] = set()
    custom = (os.environ.get('PARTICRAFT_PYPI_MIRROR') or '').strip().rstrip('/')
    if custom:
        mirrors.append(('custom', custom))
        seen_urls.add(custom.lower())
    for mirror_id, base_url in DEFAULT_MIRRORS:
        normalized = base_url.rstrip('/')
        if normalized.lower() not in seen_urls:
            mirrors.append((mirror_id, normalized))
            seen_urls.add(normalized.lower())
    return mirrors


def _wheel_download_url(url_path: str, mirror_base: str | None = None) -> str:
    if mirror_base:
        return f'{mirror_base.rstrip("/")}/{url_path.lstrip("/")}'
    mirror = (os.environ.get('PARTICRAFT_PYPI_MIRROR') or '').strip().rstrip('/')
    if mirror:
        return f'{mirror}/{url_path.lstrip("/")}'
    return f'{DEFAULT_MIRRORS[0][1].rstrip("/")}/{url_path.lstrip("/")}'


def _probe_single_mirror(
    mirror_id: str,
    base_url: str,
    sample_path: str,
    timeout: float,
) -> tuple[bool, float, str, str]:
    target_url = normalize_loopback_url(_wheel_download_url(sample_path, base_url))
    started = time.monotonic()
    for method, headers in (('HEAD', {}), ('GET', {'Range': 'bytes=0-0'})):
        request = Request(target_url, headers=headers, method=method)
        try:
            with _open_url(request, timeout=timeout) as response:
                code = getattr(response, 'status', 200)
                if code in (200, 206):
                    return True, time.monotonic() - started, mirror_id, base_url
        except HTTPError as error:
            code = error.code
            error.close()
            if method == 'HEAD' and code in (405, 501):
                continue
            return False, float('inf'), mirror_id, base_url
        except OSError:
            return False, float('inf'), mirror_id, base_url
    return False, float('inf'), mirror_id, base_url


def probe_mirrors(
    sample_path: str | None = None,
    *,
    mirrors: list[tuple[str, str]] | None = None,
    timeout: float = 2.5,
) -> list[tuple[str, str]]:
    """Concurrently probe mirrors and return them sorted fastest-first."""
    sources = list(mirrors) if mirrors is not None else candidate_mirrors()
    if len(sources) <= 1:
        return sources
    probe_target = sample_path or WHEELS[1][0]
    custom_override = [item for item in sources if item[0] == 'custom']
    to_probe = [item for item in sources if item[0] != 'custom']
    if not to_probe:
        return sources

    results: list[tuple[int, bool, float, str, str]] = []
    with ThreadPoolExecutor(max_workers=len(to_probe)) as pool:
        futures = [
            (index, pool.submit(_probe_single_mirror, mid, url, probe_target, timeout))
            for index, (mid, url) in enumerate(to_probe)
        ]
        for index, future in futures:
            try:
                ok, elapsed, mid, url = future.result(timeout=timeout + 1.0)
            except Exception:
                mid, url = to_probe[index]
                ok, elapsed = False, float('inf')
            results.append((index, ok, elapsed, mid, url))

    reachable = sorted((r for r in results if r[1]), key=lambda r: (r[2], r[0]))
    unreachable = sorted((r for r in results if not r[1]), key=lambda r: r[0])
    ordered = [(r[3], r[4]) for r in reachable] + [(r[3], r[4]) for r in unreachable]
    return custom_override + ordered


def download_wheel(item, cache, checkpoint, *, mirrors=None, on_mirror=None):
    url_path, checksum, size = item
    wheel_name = Path(url_path).name
    wheel = cache / wheel_name
    if matches_digest(wheel, size, checksum):
        checkpoint(size)
        return wheel
    offline_dir = (os.environ.get('PARTICRAFT_CUDA_WHEEL_DIR') or '').strip()
    if offline_dir:
        offline_candidate = Path(offline_dir) / wheel_name
        if matches_digest(offline_candidate, size, checksum):
            if on_mirror:
                on_mirror('offline-cache', offline_dir)
            shutil.copy2(offline_candidate, wheel)
            checkpoint(size)
            return wheel
    wheel.unlink(missing_ok=True)
    partial = wheel.with_suffix('.part')
    mirror_list = list(mirrors) if mirrors is not None else candidate_mirrors()
    if not mirror_list:
        mirror_list = list(DEFAULT_MIRRORS)
    last_error = None
    max_rounds = 2 if len(mirror_list) > 1 else 3
    for round_index in range(max_rounds):
        for mirror_idx, (mirror_id, mirror_base) in enumerate(mirror_list):
            if on_mirror:
                on_mirror(mirror_id, _mirror_host(mirror_base))
            offset = partial.stat().st_size if partial.is_file() else 0
            checkpoint(min(offset, size))
            if offset >= size:
                if matches_digest(partial, size, checksum):
                    partial.replace(wheel)
                    return wheel
                partial.unlink(missing_ok=True)
                offset = 0
            headers = {'Range': f'bytes={offset}-'} if offset else {}
            download_url = normalize_loopback_url(_wheel_download_url(url_path, mirror_base))
            request = Request(download_url, headers=headers)
            try:
                response = _open_url(request, timeout=30)
            except HTTPError as error:
                code = error.code
                error.close()
                if offset and code == 416:
                    partial.unlink(missing_ok=True)
                    last_error = error
                    continue
                last_error = error
                has_more = (mirror_idx + 1 < len(mirror_list)) or (round_index + 1 < max_rounds)
                if has_more and code in (403, 404, 408, 429, 500, 502, 503, 504):
                    if mirror_idx + 1 == len(mirror_list):
                        time.sleep(min(2.0, 0.5 * (2 ** round_index)))
                    continue
                raise
            except OSError as error:
                last_error = error
                has_more = (mirror_idx + 1 < len(mirror_list)) or (round_index + 1 < max_rounds)
                if has_more:
                    if mirror_idx + 1 == len(mirror_list):
                        time.sleep(min(2.0, 0.5 * (2 ** round_index)))
                    continue
                raise

            stream_failed = False
            try:
                with response:
                    status_code = getattr(response, 'status', 200)
                    if status_code == 206:
                        content_range = re.fullmatch(
                            r'bytes (\d+)-(\d+)/(\d+)',
                            response.headers.get('Content-Range', ''),
                        )
                        if not content_range or tuple(map(int, content_range.groups())) != (offset, size - 1, size):
                            raise ValueError('Invalid range in CUDA package response')
                    elif status_code == 200:
                        offset = 0
                    else:
                        raise ValueError('Unexpected CUDA package response')
                    with partial.open('ab' if offset else 'wb', buffering=0) as output:
                        while True:
                            checkpoint(offset)
                            chunk = response.read1(64 * 1024)
                            if not chunk:
                                break
                            if offset + len(chunk) > size:
                                raise ValueError('CUDA package exceeded the published size')
                            output.write(chunk)
                            offset += len(chunk)
            except (OSError, ValueError) as error:
                last_error = error
                stream_failed = True
                # Keep partial bytes on transient stream interruption so the next mirror resumes via Range.
                if isinstance(error, ValueError):
                    partial.unlink(missing_ok=True)

            checkpoint(min(offset, size))
            if not stream_failed and matches_digest(partial, size, checksum):
                partial.replace(wheel)
                return wheel
            if offset >= size:
                # Full size reached but SHA-256 mismatch: discard corrupt file before trying next mirror.
                partial.unlink(missing_ok=True)
                last_error = None
    if last_error is not None:
        raise last_error
    raise ValueError(f'CUDA package checksum or length mismatch: {wheel.name}')


def _safe_extract_member(bundle: ZipFile, member, destination: Path, root_guard: Path) -> None:
    resolved = destination.resolve()
    guard = root_guard.resolve()
    if not resolved.is_relative_to(guard):
        raise ValueError(f'Unsafe archive member path: {member.filename}')
    resolved.parent.mkdir(parents=True, exist_ok=True)
    with bundle.open(member) as src, resolved.open('wb') as dst:
        shutil.copyfileobj(src, dst)


def _stage_runtime_from_wheels(wheels: list[Path], runtime: Path, checkpoint=lambda *args: None) -> None:
    """Extract wheels into the standardized flat layout matching particraft-solver-engine.exe.

    Layout:
      <runtime>/site-packages/  -> cupy*, fastrlock*, *.dist-info (minus cudnn/cutensor/curand .pyd)
      <runtime>/cuda/bin/       -> flattened nvidia/*/bin/*.dll (minus curand*.dll)
      <runtime>/cuda/include/   -> merged nvidia/*/include/** (minus npp*.h)
    """
    site_packages = runtime / 'site-packages'
    cuda_bin = runtime / 'cuda' / 'bin'
    cuda_include = runtime / 'cuda' / 'include'
    site_packages.mkdir(parents=True, exist_ok=True)
    cuda_bin.mkdir(parents=True, exist_ok=True)
    cuda_include.mkdir(parents=True, exist_ok=True)

    # Cached wheels still need space for the entire new runtime alongside the old one.
    with ExitStack() as stack:
        bundles = [stack.enter_context(ZipFile(wheel)) for wheel in wheels]

        def members(bundle):
            return _runtime_members(bundle, site_packages, cuda_bin, cuda_include)

        staged_bytes = sum(member.file_size for bundle in bundles for member, _, _ in members(bundle))
        _check_install_space(runtime, staged_bytes + CUDA_INSTALL_RESERVE_BYTES)
        for bundle in bundles:
            for member, destination, guard in members(bundle):
                checkpoint('installing')
                _safe_extract_member(bundle, member, destination, guard)


def _runtime_members(bundle, site_packages, cuda_bin, cuda_include):
    for member in bundle.infolist():
        if member.is_dir():
            continue
        rel = PurePosixPath(member.filename)
        parts = rel.parts
        if not parts or any(part in ('', '.', '..') for part in parts):
            continue
        top = parts[0]
        lower_name = parts[-1].lower()

        # 1. Flatten nvidia/*/bin/*.dll -> <runtime>/cuda/bin/<dll>
        if top == 'nvidia' and len(parts) >= 4 and parts[2].lower() == 'bin':
            if lower_name.endswith('.dll') and not lower_name.startswith('curand'):
                yield member, cuda_bin / parts[-1], cuda_bin
            continue

        # 2. Merge nvidia/*/include/** -> <runtime>/cuda/include/** (skip npp*.h)
        if top == 'nvidia' and len(parts) >= 4 and parts[2].lower() == 'include':
            if lower_name.startswith('npp') and lower_name.endswith('.h'):
                continue
            sub_rel = Path(*parts[3:])
            yield member, cuda_include / sub_rel, cuda_include
            continue

        # Skip other non-essential files inside nvidia/* (e.g. .lib static stubs, __init__.py)
        if top == 'nvidia':
            continue

        # 3. Stage cupy*, fastrlock*, and *.dist-info into site-packages/
        if (
            top.startswith(('cupy', 'fastrlock'))
            or top.endswith('.dist-info')
        ):
            # Drop cupy_backends/cuda/libs/{cudnn,cutensor,curand}*.pyd
            if (
                len(parts) >= 4
                and parts[0] == 'cupy_backends'
                and parts[1] == 'cuda'
                and parts[2] == 'libs'
                and lower_name.endswith('.pyd')
                and lower_name.startswith(_PRUNED_CUPY_LIB_PREFIXES)
            ):
                continue
            yield member, site_packages / Path(*parts), site_packages


def _check_install_space(root: Path, required: int) -> None:
    free = shutil.disk_usage(root).free
    if free < required:
        raise RuntimeError(
            f'磁盘可用空间不足，配置 CUDA 运行时需要 {required / 1024**3:.2f} GiB'
            f'（{required:,} 字节），当前剩余 {free / 1024**3:.2f} GiB（{free:,} 字节）。'
        )


def _download_plan(cache: Path) -> tuple[int, bool]:
    """Count only remaining cache writes, including offline copies and resumable downloads."""
    offline = os.environ.get('PARTICRAFT_CUDA_WHEEL_DIR', '').strip()
    download_bytes = 0
    needs_network = False
    for path, checksum, size in WHEELS:
        wheel = cache / Path(path).name
        if matches_digest(wheel, size, checksum):
            continue
        partial = wheel.with_suffix('.part')
        # An offline wheel is copied in full, even when a partial download exists.
        if offline and matches_digest(Path(offline) / wheel.name, size, checksum):
            remaining = size
        else:
            offset = partial.stat().st_size if partial.is_file() else 0
            if offset >= size:
                if matches_digest(partial, size, checksum):
                    continue
                offset = 0
            remaining = size - offset
            needs_network = True
        download_bytes += remaining
    return download_bytes, needs_network


def _check_install_plan(root: Path, cache: Path, download_bytes: int) -> None:
    # The new runtime coexists with every wheel, even on a fully cached reinstall.
    # stat follows junctions, so a relocated downloads directory may use another volume.
    staging = CUDA_STAGING_BYTES + CUDA_INSTALL_RESERVE_BYTES
    if download_bytes and cache.stat().st_dev != root.stat().st_dev:
        _check_install_space(cache, download_bytes + CUDA_INSTALL_RESERVE_BYTES)
        _check_install_space(root, staging)
    else:
        _check_install_space(root, staging + download_bytes)


def install(root, checkpoint=lambda *args: None, *, reconfigure=False, on_mirror=None):
    current = device_status() if reconfigure else status(root)
    if current not in ('supported', 'missing', 'runtime-error'):
        return current
    if os.name == 'nt' and sys.version_info[:2] != (3, 13):
        raise RuntimeError(
            f'Managed CUDA 12 wheels require Python 3.13 (win_amd64), got Python {sys.version_info.major}.{sys.version_info.minor}.'
        )
    root.mkdir(parents=True, exist_ok=True)
    cache = root / 'downloads'
    cache.mkdir(parents=True, exist_ok=True)
    download_bytes, needs_network = _download_plan(cache)
    _check_install_plan(root, cache, download_bytes)
    ordered_mirrors = probe_mirrors() if needs_network else candidate_mirrors()
    if on_mirror and ordered_mirrors:
        on_mirror(ordered_mirrors[0][0], _mirror_host(ordered_mirrors[0][1]))

    wheels = [
        download_wheel(
            item,
            cache,
            lambda offset, current_item=item: checkpoint('downloading', current_item, offset),
            mirrors=ordered_mirrors,
            on_mirror=on_mirror,
        )
        for item in WHEELS
    ]
    with tempfile.TemporaryDirectory(prefix='install-', dir=root) as staging:
        staging = Path(staging)
        runtime = staging / 'runtime'
        runtime.mkdir()
        _stage_runtime_from_wheels(wheels, runtime, checkpoint=checkpoint)
        checkpoint('verifying')
        probe(runtime, lambda: checkpoint('verifying'))
        checkpoint('verifying')
        previous = active_runtime(root)
        name = 'cuda12-' + uuid4().hex
        marker = staging / 'active'
        marker.write_text(name, encoding='ascii')
        runtime.rename(root / name)
        marker.replace(root / 'active')
        # Keep the previous runtime until the replacement passes the GPU probe.
        if previous and not previous.is_symlink():
            shutil.rmtree(previous, ignore_errors=True)
    activate_runtime(root, update_os_environ=True)
    return 'ready'


def _replace_json(target, data):
    temp = target.with_name(f'{target.name}.{uuid4().hex}.tmp')
    temp.write_text(json.dumps(data), encoding='utf-8')
    try:
        for attempt in range(7):
            try:
                os.replace(temp, target)
                return
            except OSError as error:
                if getattr(error, 'winerror', None) not in (5, 32, 33) or attempt == 6:
                    raise
                time.sleep(min(.01 * 2 ** attempt, .1))
    finally:
        temp.unlink(missing_ok=True)


def configure(root, task_id):
    import msvcrt

    root.mkdir(parents=True, exist_ok=True)
    with (root / 'configure.lock').open('ab') as lock:
        for attempt in range(6):
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if attempt == 5:
                    raise
                time.sleep(0.05)
        try:
            paused = Event()

            def wait_for_pause():
                # EOF also pauses the task if the desktop exits unexpectedly.
                try:
                    os.read(sys.stdin.fileno(), 1)
                except OSError:
                    pass
                paused.set()

            Thread(target=wait_for_pause, daemon=True).start()
            phase = 'checking'
            last_write = -1.
            active_item = active_bytes = None
            active_mirror: str | None = None
            mirror_url: str | None = None

            def publish(state, result=None):
                cache = root / 'downloads'
                downloaded = sum(
                    active_bytes if item == active_item else cached_wheel_bytes(cache, item)
                    for item in WHEELS
                )
                total = sum(item[2] for item in WHEELS)
                percent = round((downloaded / total) * 100.0, 1) if total > 0 else 0.0
                data = dict(
                    id=task_id,
                    state=state,
                    phase=phase,
                    result=result,
                    downloaded=downloaded,
                    total=total,
                    percent=percent,
                    activeMirror=active_mirror,
                    mirrorUrl=mirror_url,
                )
                _replace_json(root / 'task.json', data)

            def on_mirror(mirror_id: str, host: str):
                nonlocal active_mirror, mirror_url, last_write
                if active_mirror != mirror_id or mirror_url != host:
                    active_mirror = mirror_id
                    mirror_url = host
                    last_write = time.monotonic()
                    publish('running')

            def checkpoint(stage, item=None, downloaded=None):
                nonlocal phase, last_write, active_item, active_bytes
                active_item, active_bytes = item, downloaded
                if paused.is_set():
                    raise SetupPaused()
                now = time.monotonic()
                if phase != stage or now - last_write >= .25:
                    phase, last_write = stage, now
                    publish('running')

            publish('running')
            try:
                result = install(root, checkpoint, reconfigure=True, on_mirror=on_mirror)
            except SetupPaused:
                publish('paused')
            except Exception:
                publish('paused' if paused.is_set() else 'failed')
                if not paused.is_set():
                    raise
            else:
                publish('completed' if result == 'ready' else 'failed', result)
        finally:
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass


def main():
    if len(sys.argv) < 2:
        raise SystemExit('Usage: python -m tianix_solver_mcp.cuda_setup <status|inspect|probe|install|configure> [runtime_root] [args...]')
    action = sys.argv[1]
    if len(sys.argv) == 2 and action in ('status', 'inspect', 'install'):
        root = default_shared_cuda_root()
        args = []
    elif len(sys.argv) >= 3:
        location, *args = sys.argv[2:]
        root = default_shared_cuda_root() if (not location or location == 'default') else Path(location)
    else:
        raise SystemExit('Usage: python -m tianix_solver_mcp.cuda_setup <status|inspect|probe|install|configure> <runtime_root> [args...]')
    if action == 'probe':
        exercise(root)
        return
    if action == 'inspect':
        print(json.dumps(inspect_environment(root)))
        return
    if action == 'configure':
        configure(root, *args)
        return
    if action not in ('status', 'install'):
        raise ValueError('Unknown CUDA setup action')
    print((install if action == 'install' else status)(root))


if __name__ == '__main__':
    main()
