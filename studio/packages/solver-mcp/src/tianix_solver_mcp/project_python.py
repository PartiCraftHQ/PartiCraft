"""Full project Python in a detached, cancellable background task.

This is process orchestration, not an expression evaluator: imports, functions,
loops, files and subprocesses remain normal Python. Only a small OS/runtime
environment is inherited, so model/solver credentials are not copied into the
task. This does NOT implement an OS filesystem or network sandbox.

On Windows an independent supervisor owns a Job Object containing the script
and its descendants. The MCP process owns no Job handle. Cancelling writes a
token-bound request; the supervisor terminates only its own Job handle, never
an unverified PID tree. Job limits contain no time, memory or CPU restriction.
Task completion also reclaims children still belonging to that task.
"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
import hashlib
import json
import math
import ntpath
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import time
import traceback
from uuid import uuid4


from tianix_solver_sdk.integration import ensure_loopback_no_proxy
from tianix_solver_sdk.workspace import atomic_json as _sdk_atomic_json, read_json_resilient as _sdk_read_json


TASK_ID = re.compile(r'^python-[0-9a-f]{32}$')
TERMINAL = {'completed', 'failed', 'cancelled'}
TAIL_BYTES = 4 * 1024
REDACT_OVERLAP_BYTES = 1024
_REPARSE_FLAG = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)
_HOST_SRC_REL_PATHS = (
    'packages/solver-mcp/src',
    'packages/solver-sdk/src',
    'packages/preprocessing/src',
    'packages/cad-runtime/src',
    'packages/usage-ledger/src',
    'packages/plotting/src',
    'services/particraft-agent/src',
    'products/solver/api/src',
    'contracts/solver_public',
)
_LOG_SECRET_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)
_LOG_SECRET_URL_CREDS_RE = re.compile(r"(?i)(https?://)([^/\s:@]+:[^/\s@]+@)")
_LOG_SECRET_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]*")
_LOG_DIGEST_QUOTED_VALUE_PATTERN = (
    r""""(?:\\[^\r\n]|[^"\\\r\n])*\""""
    r"""|'(?:\\[^\r\n]|[^'\\\r\n])*'"""
    r"""|\\"(?:\\\\\\"|\\\\\\\\|\\[^"\\\r\n]|[^"\\\r\n])*\\\""""
    r"""|\\'(?:\\\\\\'|\\\\\\\\|\\[^'\\\r\n]|[^'\\\r\n])*\\'"""
)
_LOG_SECRET_AUTH_HEADER_RE = re.compile(
    r"""(?i)(\bAuthorization\\*['"]?\s*[:=]\s*\\*['"]?)"""
    r"""((?:Bearer|Basic|Token)\s+[^\s"',;\\]+"""
    r"""|Digest\s+(?=\S)(?:=\s*(?:""" + _LOG_DIGEST_QUOTED_VALUE_PATTERN + r""")|=(?!\s*\\?["'])|[^"'\r\n;\\=])+)"""
)
_LOG_SECRET_BEARER_RE = re.compile(r"(?i)(\bBearer\s+)([A-Za-z0-9._~+/=-]+)")
_LOG_SECRET_KEY_PREFIX_RE = re.compile(
    r"\b(?:sk|rk|rt|at|oa|xai|gsk)-[A-Za-z0-9_-]{4,}"
    r"|\bAIza[0-9A-Za-z_-]{12,}"
    r"|\b(?:rt|at)_[A-Za-z0-9_-]{6,}"
    r"|\bgh[pousr]_[A-Za-z0-9_]{20,}"
    r"|\bgithub_pat_[A-Za-z0-9_]{20,}"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\bxox[baprs]-[A-Za-z0-9-]{16,}"
    r"|\bhf_[A-Za-z0-9]{20,}"
    r"|\bphc_[A-Za-z0-9]{20,}"
)
_LOG_NON_SECRET_TOKEN_LOOKAHEAD = (
    r"(?!(?:be|input[_-]?|output[_-]?|total[_-]?|prompt[_-]?|completion[_-]?"
    r"|cached[_-]?|reasoning[_-]?|max[_-]?)token(?![A-Za-z0-9_.-]))"
)
_LOG_SECRET_KEY_STEM = (
    _LOG_NON_SECRET_TOKEN_LOOKAHEAD +
    r"(?:[A-Za-z0-9_.-]*?(?:api[_-]?key|apikey|access[_-]?key|secret[_-]?key|private[_-]?key"
    r"|client[_-]?secret|token|secret|password|passwd|authorization|code_verifier))"
)
_LOG_SECRET_CLI_FLAG_RE = re.compile(
    r"(?i)(--" + _LOG_SECRET_KEY_STEM + r"(\s+|=))"
    r"""((?:(\\+["']).*?(?:\4|$)|"(?:\\.|[^"\\])*(?:"|$)|'(?:\\.|[^'\\])*(?:'|$)|(?!--)[^\s&"',;]+))"""
)
_LOG_SECRET_PARAM_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_.-])(" + _LOG_SECRET_KEY_STEM +
    r"\\*['\"]?\s*[:=](?!=)\s*)"
    r"""((?:(\\+["']).*?(?:\3|$)|"(?:\\.|[^"\\])*(?:"|$)|'(?:\\.|[^'\\])*(?:'|$)|[^\s&"',;]+))""",
    re.MULTILINE,
)
_LOG_SECRET_URL_QUERY_RE = re.compile(
    r"(?i)([?&](?:key|[A-Za-z0-9_.-]*(?:api[_-]?key|apikey|access[_-]?key|token|secret|password|passwd)|code)=)([^&\s\"']+)"
)
OS_ENVIRONMENT = (
    'PATH', 'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'COMSPEC', 'PATHEXT',
    'TEMP', 'TMP', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'HOMEDRIVE',
    'HOMEPATH', 'PROGRAMDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)',
    'COMMONPROGRAMFILES', 'DISPLAY', 'XAUTHORITY', 'LANG', 'LC_ALL',
    'PARTICRAFT_CUDA_ROOT', 'CUDA_VISIBLE_DEVICES', 'NO_PROXY', 'PYTHONDONTWRITEBYTECODE',
)


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        st = path.lstat()
        return bool(stat.S_ISLNK(st.st_mode) or (getattr(st, 'st_file_attributes', 0) & _REPARSE_FLAG))
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _safe_task_file(directory: Path, path: Path) -> Path:
    """Verify a task-internal file is not a symlink/reparse point and stays strictly inside directory."""
    if _is_reparse_or_symlink(directory):
        raise ValueError('后台任务目录包含不受支持的符号链接或重解析点。')
    task_dir = directory.resolve(strict=True)
    candidate = path if path.is_absolute() else (task_dir / path)
    # Walk from candidate up to task_dir checking each existing segment for links/reparse points.
    checked = candidate
    for _ in range(16):
        if _is_reparse_or_symlink(checked):
            raise ValueError('后台任务文件包含不受支持的符号链接或重解析点。')
        if checked == task_dir or checked == checked.parent:
            break
        checked = checked.parent
    resolved = candidate.resolve(strict=False)
    if not resolved.is_relative_to(task_dir) or resolved == task_dir:
        raise ValueError('后台任务文件路径越界，已拒绝访问。')
    return resolved


def _decode_overlap_left(data: bytes) -> str:
    idx = 0
    while idx < len(data) and (data[idx] & 0xC0) == 0x80:
        idx += 1
    return data[idx:].decode('utf-8', errors='replace')


def _decode_overlap_right(data: bytes) -> str:
    if not data:
        return ''
    # Drop a trailing truncated multi-byte UTF-8 sequence if present.
    end = len(data)
    check = max(0, end - 3)
    for pos in range(end - 1, check - 1, -1):
        b = data[pos]
        if b < 0x80:
            break
        if (b & 0xC0) != 0x80:
            expected = 2 if (b & 0xE0) == 0xC0 else 3 if (b & 0xF0) == 0xE0 else 4 if (b & 0xF8) == 0xF0 else 1
            if end - pos < expected:
                end = pos
            break
    return data[:end].decode('utf-8', errors='replace')


def _apply_redaction_window(text: str, t_start: int, t_end: int, pattern: re.Pattern,
                            value_group: int | None, replacement: str) -> tuple[str, int, int]:
    """Apply a redaction regex while preserving exact target-window boundaries across overlaps."""
    out: list[str] = []
    last = 0
    new_start = t_start
    new_end = t_end
    delta = 0
    for match in pattern.finditer(text):
        sec_start = match.start(value_group) if value_group is not None else match.start()
        sec_end = match.end(value_group) if value_group is not None else match.end()
        if sec_start < last:
            continue
        out.append(text[last:sec_start])
        out.append(replacement)
        last = sec_end
        diff = len(replacement) - (sec_end - sec_start)
        if sec_end <= t_start:
            new_start += diff
            new_end += diff
        elif sec_start >= t_end:
            pass
        elif sec_start < t_start < sec_end:
            # Secret spans left boundary into target: clamp window start to replacement start.
            new_start = sec_start + delta
            if sec_end <= t_end:
                new_end += diff
            else:
                new_end = sec_start + delta + len(replacement)
        elif t_start <= sec_start < t_end < sec_end:
            # Secret spans target into right overlap: clamp window end to replacement end.
            new_end = sec_start + delta + len(replacement)
        else:
            # Secret completely inside [t_start, t_end).
            new_end += diff
        delta += diff
    if last == 0:
        return text, t_start, t_end
    out.append(text[last:])
    return ''.join(out), new_start, new_end


def _redact_windowed_text(left_text: str, target_text: str, right_text: str) -> str:
    combined = left_text + target_text + right_text
    t_start = len(left_text)
    t_end = t_start + len(target_text)
    rules = (
        (_LOG_SECRET_PEM_RE, None, '[REDACTED_PRIVATE_KEY]'),
        (_LOG_SECRET_URL_CREDS_RE, 2, '[REDACTED]@'),
        (_LOG_SECRET_JWT_RE, None, '[REDACTED_JWT]'),
        (_LOG_SECRET_AUTH_HEADER_RE, 2, '[REDACTED]'),
        (_LOG_SECRET_BEARER_RE, 2, '[REDACTED]'),
        (_LOG_SECRET_KEY_PREFIX_RE, None, '[REDACTED_KEY]'),
        (_LOG_SECRET_CLI_FLAG_RE, 3, '[REDACTED]'),
        (_LOG_SECRET_PARAM_RE, 2, '[REDACTED]'),
        (_LOG_SECRET_URL_QUERY_RE, 2, '[REDACTED]'),
    )
    for pattern, group_idx, repl in rules:
        combined, t_start, t_end = _apply_redaction_window(combined, t_start, t_end, pattern, group_idx, repl)
    return combined[t_start:t_end]


def _read_overlap_slices(stream, start: int, end: int, snapshot_size: int) -> tuple[bytes, bytes]:
    ext_start = max(0, start - REDACT_OVERLAP_BYTES)
    ext_end = min(snapshot_size, end + REDACT_OVERLAP_BYTES)
    left_raw = b''
    right_raw = b''
    if ext_start < start:
        stream.seek(ext_start)
        left_raw = stream.read(start - ext_start)
    if end < ext_end:
        stream.seek(end)
        right_raw = stream.read(ext_end - end)
    return left_raw, right_raw


def _read(path: Path, default=None):
    fallback = {} if default is None else default
    return _sdk_read_json(path, fallback)


def _write(path: Path, value):
    _sdk_atomic_json(path, value, indent=None)


def _task_record(directory: Path):
    # Windows may briefly deny reading a file being atomically replaced.
    # An unreadable receipt is unknown, never an empty/new task to overwrite.
    for delay in (0.01, 0.02, 0.04, 0.08, None):
        task = _read(directory / 'task.json')
        if isinstance(task, dict) and all(key in task for key in ('task_id', 'status', 'log_path')):
            return task
        if delay is not None:
            time.sleep(delay)
    raise ValueError('后台任务回执暂不可读取，请稍后查询；未将任务判为完成或停止。')


@contextmanager
def _lock(directory: Path):
    with (directory / 'task.lock').open('a+b') as stream:
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _update(directory: Path, **changes):
    with _lock(directory):
        task = _task_record(directory)
        if task.get('status') not in TERMINAL:
            changed = changes.get('status', task['status']) != task['status']
            task.update(changes)
            if changed:
                task['seq'] = task.get('seq', 0) + 1
            _write(directory / 'task.json', task)
            if changed:
                _event(directory, task)
        return task


def _event(directory, task):
    try:
        target = _safe_task_file(directory, directory / 'events.jsonl')
        with target.open('a', encoding='utf8') as stream:
            stream.write(json.dumps({k: task.get(k) for k in ('seq', 'status', 'exit_code')}) + '\n')
    except (OSError, ValueError):
        pass  # task.json remains authoritative even if the progress journal is unavailable.


def _worktree_host_src_paths() -> list[str]:
    here = Path(__file__).resolve()
    if len(here.parents) < 5:
        return []
    studio_root = here.parents[4]
    if not (studio_root / 'packages/solver-mcp/src/tianix_solver_mcp').is_dir():
        return []
    paths: list[str] = []
    for rel in _HOST_SRC_REL_PATHS:
        candidate = studio_root / rel
        if candidate.is_dir():
            paths.append(str(candidate))
    return paths


def _worker_module_cmd(python: Path | str, mode: str, directory: Path, token: str) -> list[str]:
    src_paths = _worktree_host_src_paths()
    if src_paths:
        # Use explicit sys.path bootstrap so Windows embeddable Python (._pth) and
        # isolated invocations still run the current worktree host modules without
        # leaking PYTHONPATH into user script environments.
        return [
            str(python), '-u', '-c',
            "import sys,runpy;n=int(sys.argv[1]);sys.path[:0]=sys.argv[2:2+n];"
            "sys.argv=['tianix_solver_mcp.project_python',*sys.argv[2+n:]];"
            "runpy.run_module('tianix_solver_mcp.project_python',run_name='__main__',alter_sys=True)",
            str(len(src_paths)), *src_paths, mode, str(directory), token,
        ]
    return [str(python), '-u', '-m', 'tianix_solver_mcp.project_python', mode, str(directory), token]


def _worker_environment(root: Path, python: Path) -> dict[str, str]:
    return _environment(root, python)


def _runtime_python() -> Path:
    configured = os.environ.get('PARTICRAFT_RUNTIME_ROOT')
    if configured:
        runtime = Path(configured).resolve()
    elif Path(sys.executable).resolve().parent.name == 'python':
        runtime = Path(sys.executable).resolve().parent.parent
    else:
        runtime = next((parent / '.local/runtime' for parent in Path(__file__).resolve().parents
                        if (parent / '.local/runtime').is_dir()), None)
    if runtime is not None:
        candidates = [runtime / 'python/python.exe', runtime / 'python/bin/python3',
                      runtime / 'python/bin/python']
        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve()
    raise RuntimeError('产品 Python 运行环境尚未准备好。')


def _environment(root: Path, python: Path) -> dict[str, str]:
    # Case-insensitive Windows environment, without copying arbitrary *_KEY,
    # tokens, proxy passwords, provider config or inherited PYTHONPATH.
    permitted = {key.upper() for key in OS_ENVIRONMENT}
    env = {key: value for key, value in os.environ.items() if key.upper() in permitted}
    path_key = next((key for key in env if key.upper() == 'PATH'), 'PATH')
    env[path_key] = os.pathsep.join((str(python.parent), str(python.parent / 'Scripts'),
                                    env.get(path_key, '')))
    env.update(PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1',
               QT_QPA_PLATFORM='offscreen',
               PARTICRAFT_PROJECT_ROOT=str(root),
               PARTICRAFT_RUNTIME_ROOT=str(python.parent.parent))
    for blas_key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
        env.setdefault(blas_key, '1')
    ensure_loopback_no_proxy(env)
    return env


def _kernel():
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetExitCodeProcess.restype = wintypes.BOOL
    return kernel


def _identity(pid: int | None, live_only=True):
    if not pid:
        return None
    if os.name == 'nt':
        from ctypes import wintypes
        kernel = _kernel()
        handle = kernel.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return None
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or (live_only and code.value != 259):
                return None
            created, exited, kern, user = (wintypes.FILETIME() for _ in range(4))
            size = wintypes.DWORD(32768)
            image = ctypes.create_unicode_buffer(size.value)
            if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                          ctypes.byref(kern), ctypes.byref(user)):
                return None
            if not kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
                return None
            return dict(pid=int(pid), executable=os.path.normcase(str(Path(image.value).resolve())),
                        created=(created.dwHighDateTime << 32) | created.dwLowDateTime)
        finally:
            kernel.CloseHandle(handle)
    try:
        proc = Path('/proc') / str(int(pid))
        fields = (proc / 'stat').read_text().rsplit(')', 1)[1].split()
        if live_only and fields[0] == 'Z':
            return None
        return dict(pid=int(pid), executable=str((proc / 'exe').resolve()), created=int(fields[19]))
    except (OSError, ValueError, IndexError):
        return None


class _WindowsJob:
    """Owned kernel handle, not taskkill /T or an inferred PID ancestry list."""
    def __init__(self, token):
        from ctypes import wintypes

        class Limits(ctypes.Structure):
            _fields_ = [('process_time', ctypes.c_longlong), ('job_time', ctypes.c_longlong),
                        ('flags', wintypes.DWORD), ('min_working', ctypes.c_size_t),
                        ('max_working', ctypes.c_size_t), ('active', wintypes.DWORD),
                        ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD),
                        ('scheduling', wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in
                        ('reads', 'writes', 'other', 'read_bytes', 'write_bytes', 'other_bytes')]

        class Extended(ctypes.Structure):
            _fields_ = [('basic', Limits), ('io', IO), ('process_memory', ctypes.c_size_t),
                        ('job_memory', ctypes.c_size_t), ('peak_process', ctypes.c_size_t),
                        ('peak_job', ctypes.c_size_t)]

        self.kernel = _kernel()
        self.kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                       ctypes.c_void_p, wintypes.DWORD]
        self.kernel.SetInformationJobObject.restype = wintypes.BOOL
        self.kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        self.kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE,
                                              ctypes.POINTER(wintypes.BOOL)]
        self.kernel.IsProcessInJob.restype = wintypes.BOOL
        self.kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.kernel.TerminateJobObject.restype = wintypes.BOOL
        self.name = 'Local\\PartiCraft.ProjectPython.' + token
        ctypes.set_last_error(0)
        self.handle = self.kernel.CreateJobObjectW(None, self.name)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == 183:
            self.close()
            raise RuntimeError('后台任务的进程归属标识已存在，未复用其他任务。')
        limits = Extended()
        limits.basic.flags = 0x2000  # KILL_ON_JOB_CLOSE, no resource/time quotas.
        if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def assign(self, process):
        handle = int(process._handle)
        if not self.kernel.AssignProcessToJobObject(self.handle, handle):
            raise ctypes.WinError(ctypes.get_last_error())
        from ctypes import wintypes
        belongs = wintypes.BOOL()
        if not self.kernel.IsProcessInJob(handle, self.handle, ctypes.byref(belongs)) or not belongs.value:
            raise RuntimeError('无法验证后台脚本的进程归属。')

    def terminate(self):
        if not self.kernel.TerminateJobObject(self.handle, 130):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def _base(root: Path) -> Path:
    return root.resolve() / '.particraft/python'


def _directory(root: Path, task_id: str | None) -> Path:
    task_id = task_id or _read(_base(root) / 'current.json').get('task_id')
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        raise ValueError('请提供有效的后台 Python 任务引用。')
    directory = _base(root) / 'tasks' / task_id
    if _is_reparse_or_symlink(directory):
        raise ValueError('当前对话中找不到该后台 Python 任务。')
    receipt = directory / 'task.json'
    if _is_reparse_or_symlink(receipt) or receipt.resolve() != receipt or not receipt.is_file():
        raise ValueError('当前对话中找不到该后台 Python 任务。')
    return directory


def _cancelled(directory: Path, token: str) -> bool:
    try:
        cancel_path = _safe_task_file(directory, directory / 'cancel.json')
    except ValueError:
        return False
    return _read(cancel_path).get('token') == token


def _check_desktop_owner(directory: Path, task: dict) -> None:
    owner = task.get('_desktop_owner')
    if owner and _identity(owner['pid']) != owner:
        _write(directory / 'cancel.json', dict(token=task['_token'], requested_at=time.time(),
                                               reason='desktop_owner_exited'))


_GEOMETRY_EXTS = frozenset({
    '.step', '.stp', '.iges', '.igs', '.brep', '.brp',
    '.stl', '.obj', '.msh', '.vtk', '.vtu', '.glb', '.gltf',
})
_SPREADSHEET_EXTS = frozenset({'.csv', '.tsv', '.xlsx', '.xls', '.ods', '.parquet'})
_PDF_EXTS = frozenset({'.pdf'})
_DOCUMENT_EXTS = frozenset({'.docx', '.doc', '.md', '.markdown', '.txt', '.rtf', '.tex', '.html', '.htm', '.pptx', '.ppt'})
_IMAGE_EXTS = frozenset({'.png', '.jpg', '.jpeg', '.webp', '.svg', '.bmp', '.tif', '.tiff'})
_GIF_EXTS = frozenset({'.gif'})
_VIDEO_EXTS = frozenset({'.mp4', '.webm', '.mov', '.avi', '.mkv', '.m4v'})
_ARCHIVE_EXTS = frozenset({'.zip', '.7z', '.tar', '.gz', '.tgz', '.rar'})
_DATA_EXTS = frozenset({'.json', '.yaml', '.yml', '.xml', '.toml'})
_STEP_REVISION_SUFFIX = re.compile(r'^(?P<stem>.+)-r[1-9][0-9]*\.step\Z')
_WINDOWS_RESERVED_DEVICE_NAMES = frozenset({
    'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$',
    *(f'COM{i}' for i in range(1, 10)),
    *(f'LPT{i}' for i in range(1, 10)),
    'COM\u00b9', 'COM\u00b2', 'COM\u00b3',
    'LPT\u00b9', 'LPT\u00b2', 'LPT\u00b3',
})
_FORBIDDEN_STEP_NAME_CHARS = frozenset('<>:"/\\|?*')
_nt_isreserved = getattr(ntpath, 'isreserved', None)


def _is_windows_reserved_device_name(candidate: str) -> bool:
    head = candidate.split('.', 1)[0].rstrip(' ').upper()
    if head in _WINDOWS_RESERVED_DEVICE_NAMES:
        return True
    return bool(_nt_isreserved is not None and _nt_isreserved(candidate))


def _is_step_revision_name(name: str) -> bool:
    if not isinstance(name, str) or not name or len(name) > 128:
        return False
    if name.startswith('.') or '..' in name:
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 or ch in _FORBIDDEN_STEP_NAME_CHARS for ch in name):
        return False
    match = _STEP_REVISION_SUFFIX.fullmatch(name)
    if match is None:
        return False
    stem = match.group('stem')
    if not stem or stem != stem.strip(' .') or stem.endswith('-'):
        return False
    if _is_windows_reserved_device_name(stem) or _is_windows_reserved_device_name(name):
        return False
    return True


def _deliverable_kind_for_ext(ext: str) -> str | None:
    if ext in _GEOMETRY_EXTS:
        return 'geometry'
    if ext in _SPREADSHEET_EXTS:
        return 'spreadsheet'
    if ext in _PDF_EXTS:
        return 'pdf'
    if ext in _DOCUMENT_EXTS:
        return 'document'
    if ext in _GIF_EXTS:
        return 'gif'
    if ext in _IMAGE_EXTS:
        return 'image'
    if ext in _VIDEO_EXTS:
        return 'video'
    if ext in _ARCHIVE_EXTS:
        return 'archive'
    if ext in _DATA_EXTS:
        return 'data'
    return None


def _deliverable_stat(path: Path):
    try:
        if path.resolve(strict=True) == path:
            info = path.stat()
            if stat.S_ISREG(info.st_mode):
                return info
    except (OSError, RuntimeError):
        pass
    return None


def _file_delivery(root: Path, path: Path, kind: str, size: int) -> dict:
    return {
        'path': path.relative_to(root).as_posix(),
        'name': path.name,
        'kind': kind,
        'format': path.suffix.lstrip('.').upper(),
        'size_bytes': size,
    }


def _task_step_deliveries(root: Path, directory: Path) -> list[dict]:
    receipts = directory / 'step-deliverables'
    versions = root / 'models/.revisions'
    deliveries = []
    try:
        if receipts.resolve(strict=True) != receipts:
            return deliveries
        for marker in sorted(receipts.iterdir()):
            if not _is_step_revision_name(marker.name) or _deliverable_stat(marker) is None:
                continue
            artifact = versions / marker.name
            info = _deliverable_stat(artifact)
            if info is not None and info.st_size > 0:
                deliveries.append(_file_delivery(root, artifact, 'geometry', info.st_size))
    except (OSError, RuntimeError):
        pass
    return deliveries


def _visible_output_files(root: Path):
    try:
        yield from (entry for entry in root.iterdir() if entry.name.lower() != 'conversation.json')
    except OSError:
        pass
    for name in ('models', 'reports', 'results', 'exports', 'outputs', 'data', 'videos'):
        folder = root / name
        try:
            if folder.resolve(strict=True) != folder:
                continue
            for parent, directories, files in os.walk(folder):
                location = Path(parent)
                directories[:] = [
                    child for child in directories
                    if not child.startswith('.') and (location / child).resolve() == location / child
                ]
                yield from (location / file for file in files)
        except (OSError, RuntimeError):
            continue


def _cad_step_aliases(root: Path) -> dict | None:
    # Named aliases are reserved before publication. A failed read of existing
    # CAD state cannot prove that a visible STEP belongs to this task.
    index = root / '.particraft/cad/workspace-v1.json'
    try:
        if index.resolve() != index:
            return None
        state = _sdk_read_json(index, strict=True)
    except FileNotFoundError:
        return {}
    except (OSError, RuntimeError, ValueError):
        return None
    aliases = state.get('step_aliases', {}) if isinstance(state, dict) else None
    return aliases if isinstance(aliases, dict) else None


def _scan_deliverable_files(root: Path, since_epoch: float, until_epoch: float) -> list[dict]:
    candidates = []
    threshold = since_epoch - 0.5
    for path in _visible_output_files(root):
        kind = _deliverable_kind_for_ext(path.suffix.lower())
        if kind is None or path.name.startswith('.'):
            continue
        info = _deliverable_stat(path)
        if info is not None and info.st_size > 0 and threshold <= info.st_mtime <= until_epoch:
            candidates.append((info.st_mtime, path, kind, info.st_size))
    candidates.sort(key=lambda item: (item[0], item[1].as_posix()))
    # Read reservations after gathering candidates so a newly promoted alias
    # also has its already-committed reservation included in the filter.
    model_folder = root / 'models'
    aliases = _cad_step_aliases(root) if any(
        path.parent == model_folder and path.suffix.lower() == '.step' for _, path, _, _ in candidates
    ) else {}
    items = []
    for _, path, kind, size in candidates:
        if path.parent == model_folder and path.suffix.lower() == '.step':
            name = os.path.normcase(path.name)
            if aliases is None or name in aliases or _is_step_revision_name(name):
                continue  # The revision-named convenience copy is also mutable.
        items.append(_file_delivery(root, path, kind, size))
    return items[-24:]


def _public(root: Path, directory: Path, task: dict):
    result = {key: value for key, value in task.items() if not key.startswith('_')}
    log = _safe_task_file(directory, Path(task['log_path']))
    try:
        with log.open('rb') as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            start = max(0, size - TAIL_BYTES)
            stream.seek(start)
            raw_tail = stream.read(size - start)
            left_raw, right_raw = _read_overlap_slices(stream, start, size, size)
        tail_decoded = raw_tail.decode('utf-8', errors='replace')
        tail = _redact_windowed_text(_decode_overlap_left(left_raw), tail_decoded, _decode_overlap_right(right_raw))
    except OSError:
        size, tail = 0, ''
    result.update(stdout_tail=tail, stdout_truncated=size > TAIL_BYTES, log_bytes=size,
                  cancel_requested=_cancelled(directory, task.get('_token', '')))
    status = task.get('status')
    deliverables: list[dict] = []
    if status == 'completed':
        root = root.resolve()
        if isinstance(task.get('created_at'), (int, float)):
            completed = task.get('completed_at')
            until = float(completed) if isinstance(completed, (int, float)) else time.time()
            deliverables = _scan_deliverable_files(root, float(task['created_at']), until)
        deliverables.extend(_task_step_deliveries(root, directory))
    payload = dict(ok=status not in ('failed', 'cancelled'), summary={
        'completed': '后台 Python 任务已完成。', 'failed': '后台 Python 任务失败，请查看日志诊断。',
        'cancelled': '后台 Python 任务已取消，脚本和日志已保留。',
        'running': '后台 Python 任务正在运行。', 'queued': '后台 Python 任务正在启动。',
    }.get(status, '已读取后台 Python 任务状态。'), task=result)
    if deliverables:
        payload['deliverable_files'] = deliverables
    return payload


def run_task(root: Path, args: dict, *, session_id=None) -> dict:
    accepted_at = time.time()
    root = root.resolve()
    if not root.is_dir():
        raise ValueError('当前对话的工作目录不存在。')
    inline = args.get('source') is not None
    from_file = bool(args.get('source_path'))
    if inline == from_file:
        raise ValueError('请提供 source 或 source_path 中的一项。')
    python = _runtime_python()
    title = str(args.get('title') or '项目 Python 计算')
    if from_file:
        original = Path(args['source_path'])
        source_path = (original if original.is_absolute() else root / original).resolve()
        source = source_path.read_text(encoding='utf-8-sig')
    else:
        source = args['source']
        if not isinstance(source, str):
            raise ValueError('Python 脚本必须是文本。')
        label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', title).strip(' .')[:100] or '项目计算'
        source_path = root / 'scripts' / (label + '-' + uuid4().hex[:8] + '.py')
    # Syntax validation only. No AST operation, module, file or API allowlist.
    compile(source, str(source_path), 'exec')
    wait = float(args.get('wait_seconds', 15))
    if not math.isfinite(wait):
        raise ValueError('同步等待时间必须是有限数值。')
    wait = min(30.0, max(0.0, wait))
    task_id, token = 'python-' + uuid4().hex, uuid4().hex
    directory = _base(root) / 'tasks' / task_id
    key = args.get('idempotency_key')
    if key is not None:
        if not isinstance(key, str) or not key.strip():
            raise ValueError('idempotency_key must be a non-empty string')
        task_id = 'python-' + hashlib.sha256(key.encode()).hexdigest()[:32]
        directory = _base(root) / 'tasks' / task_id
    owner = _session(root, session_id)
    if (session_id is not None or args.get('follow_up')) and not owner:
        raise ValueError('Missing verified conversation')
    directory.parent.mkdir(parents=True, exist_ok=True)
    # Serialize reservation through receipt publication. Never replay a published task.
    with _lock(directory.parent):
        directory.mkdir(exist_ok=key is not None)
        if directory.resolve() != directory:
            raise ValueError('Invalid task directory')
        if any(directory.iterdir()):
            previous = _task_record(_directory(root, task_id))
            if previous.get('task_id') != task_id or previous.get('_session_id') != owner:
                raise ValueError('Task owner mismatch')
            if previous.get('source_sha256') != hashlib.sha256(source.encode()).hexdigest():
                raise ValueError('idempotency_key already used for different source')
            return task_result(root, task_id, session_id=owner or _INTERNAL)
        if not from_file:
            source_path.parent.mkdir(parents=True, exist_ok=True)
            source_path.write_text(source, encoding='utf-8', newline='\n')
        snapshot = directory / 'source.py'
        snapshot.write_text(source, encoding='utf-8', newline='\n')
        task = dict(task_id=task_id, title=title, status='queued', created_at=accepted_at,
                    source_path=str(source_path), snapshot_path=str(snapshot),
                    # Hash the frozen UTF-8 file, independent of host newline
                    # translation. Authorized external source files stay intact.
                    source_sha256=hashlib.sha256(snapshot.read_bytes()).hexdigest(),
                    log_path=str(directory / 'stdout.log'), python=str(python),
                    working_directory=str(root), _token=token, _session_id=owner)
        owner_pid = os.environ.get('PARTICRAFT_DESKTOP_PID') if args.get('desktop_bound') is True else None
        if owner_pid:
            try:
                desktop_owner = _identity(int(owner_pid))
            except (TypeError, ValueError):
                desktop_owner = None
            if desktop_owner is None:
                raise ValueError('无法确认离散任务的桌面进程身份，未启动后台任务。')
            task['_desktop_owner'] = desktop_owner
        task['seq'] = 1
        _write(directory / 'task.json', task)
    _event(directory, task)
    revision = _intent(directory, args['follow_up'], session_id) if args.get('follow_up') else None
    _write(_base(root) / 'current.json', dict(task_id=task_id))
    from particraft_preprocessing.task_cancellation import matches
    if matches(root, accepted_at):
        _write(directory / 'cancel.json', dict(token=token, requested_at=time.time()))
        _update(directory, status='cancelled', completed_at=time.time())
        return task_result(root, task_id, session_id=owner or _INTERNAL, registered_revision=revision)
    flags = dict(creationflags=subprocess.CREATE_NO_WINDOW) if os.name == 'nt' else dict(start_new_session=True)
    try:
        safe_log = _safe_task_file(directory, Path(task['log_path']))
        with safe_log.open('ab') as output:
            child = subprocess.Popen(_worker_module_cmd(python, '--worker', directory, token),
                                     cwd=root, env=_worker_environment(root, python), stdin=subprocess.DEVNULL,
                                     stdout=output, stderr=subprocess.STDOUT, **flags)
        # Popen still owns the process handle here. Retain creation identity
        # even if a startup failure has already exited, so query can diagnose
        # it instead of leaving an identity-less queued task indefinitely.
        identity = _identity(child.pid, live_only=False)
        _update(directory, pid=child.pid, _worker=identity)
    except Exception as error:
        _update(directory, status='failed', completed_at=time.time(), error=str(error))
        raise
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        current = _verified_task(directory, owner) if owner else _task_record(directory)
        if current.get('status') in TERMINAL:
            break
        time.sleep(min(.05, max(0, deadline - time.monotonic())))
    return task_result(root, task_id, session_id=owner or _INTERNAL, registered_revision=revision)


def _session(root, session_id):
    manifest = _read(root / 'conversation.json')
    if isinstance(session_id, str) and session_id.strip() and isinstance(manifest, dict):
        if manifest.get('sessionId') == session_id:
            return session_id
    return None


# Only in-process callers may omit identity. Explicit None is untrusted.
_INTERNAL = object()


def studio_session(root, metadata):
    owner = os.environ.get('PARTICRAFT_STUDIO_SESSION_ID')
    cwd = os.environ.get('MPM_CONVERSATION_DIR')
    if (not cwd or Path(cwd).resolve() != root.resolve() or not owner
            or metadata.get('agent-session-id') != owner or not _session(root, owner)):
        raise ValueError('Missing verified conversation')
    return owner


def _verified_task(directory, session_id):
    task = _task_record(directory)
    owner = _session(directory.parents[3], session_id)
    if (not owner or task.get('_session_id') != owner or task['task_id'] != directory.name
            or type(task.get('seq')) is not int or task['seq'] < 1
            or task['status'] not in (*TERMINAL, 'queued', 'running')
            or task['log_path'] != str(directory / 'stdout.log')):
        raise ValueError('Invalid task receipt or conversation')
    _safe_task_file(directory, Path(task['log_path']))
    return task


def _owned(directory, session_id):
    task = _verified_task(directory, session_id)
    owner = task['_session_id']
    path = _safe_task_file(directory, directory / 'follow_up.json')
    if not path.exists():
        return task, {}
    intent = _read(path)
    if (not isinstance(intent, dict) or intent.get('session_id') != owner
            or intent.get('op_id') != directory.name or intent.get('kind') != 'project_python'
            or intent.get('state') not in ('waiting', 'running', 'cancelled')
            or type(intent.get('intent_revision')) is not int or intent['intent_revision'] < 1):
        raise ValueError('Invalid follow-up receipt')
    return task, intent


def _intent(directory, instruction, session_id=None):
    with _lock(directory):
        path = _safe_task_file(directory, directory / 'follow_up.json')
        _, old = _owned(directory, session_id)
        if old and old.get('instruction') == instruction and old.get('session_id') == session_id:
            return old['intent_revision']
        _write(path, dict(kind='project_python', op_id=directory.name, session_id=session_id,
                          intent_revision=old.get('intent_revision', 0) + 1,
                          instruction=instruction, state='waiting' if instruction else 'cancelled'))
        return old.get('intent_revision', 0) + 1


def _transition(directory, action, revision, seq, claimant, session_id, result=None, *, strict=False):
    """Serialize observation, reservation, revocation and one-shot dispatch."""
    with _lock(directory):
        try:
            task, intent = _owned(directory, session_id)
        except ValueError:
            if strict:
                raise
            return None
        if not intent:
            return None
        current = intent['intent_revision']
        if revision is _INTERNAL:
            revision = current
        if result is not None:
            result['intent_revision'] = current if revision is None else revision
            if revision is None:
                revision = current
        if type(revision) is not int or revision != current or intent.get('dispatch_committed'):
            return None
        path = _safe_task_file(directory, directory / 'follow_up.json')
        marker = _safe_task_file(directory, directory / f'desktop-{current}.json')
        if action == 'revoke_python' or _read(marker) == {'state': 'cancelled'}:
            if intent['state'] != 'cancelled':
                intent.update(state='cancelled')
                _write(path, intent)
            return intent if action == 'revoke_python' else None
        if (not isinstance(claimant, str) or not claimant.strip() or type(seq) is not int
                or task['status'] not in TERMINAL or seq != task['seq']
                or (result is not None and result['task']['status'] != task['status'])):
            return None
        if action == 'claim_python' and intent['state'] == 'waiting':
            intent.update(state='running', claimed_by=claimant, terminal_seq=seq)
        elif (action == 'dispatch_python' and intent['state'] == 'running'
              and intent.get('claimed_by') == claimant and intent.get('terminal_seq') == seq):
            intent['dispatch_committed'] = True
        else:
            return None
        _write(path, intent)
        return intent


def observe_follow_up(root, result, metadata):
    owner = metadata.get('python-wait-owner')
    if not owner:
        return result
    task = result['task']
    dispatch = 'python-dispatch-seq' in metadata
    seq = metadata.get('python-dispatch-seq', task['seq'])
    revision = metadata.get('python-wait-revision', result.get('intent_revision'))
    if dispatch and (revision is None or seq != task['seq']):
        result['continuation_claimed'] = False
        return result
    intent = _transition(_directory(root, task['task_id']),
                         'dispatch_python' if dispatch else 'claim_python',
                         revision, seq, owner, metadata.get('agent-session-id'), result)
    if task['status'] in TERMINAL or dispatch:
        result['continuation_claimed'] = intent is not None
    return result


def claim_follow_up(root: Path, task_id: str, intent_revision: int, terminal_seq: int, claimant: str, *, session_id=None):
    return _transition(_directory(root, task_id), 'claim_python', intent_revision,
                       terminal_seq, claimant, session_id)


def task_result(root: Path, task_id: str | None = None, *, wait_seconds=0, since_seq=None,
                log_offset=None, include_static=None, follow_up=None, cancel_follow_up=False, session_id=_INTERNAL, registered_revision=None) -> dict:
    import codecs
    directory = _directory(root, task_id)
    if not math.isfinite(wait_seconds) or not 0 <= wait_seconds <= 30:
        raise ValueError('wait_seconds out of range')
    for cursor in (since_seq, log_offset):
        if cursor is not None and (type(cursor) is not int or cursor < 0):
            raise ValueError('invalid task cursor')
    if cancel_follow_up:
        _transition(directory, 'revoke_python', _INTERNAL, None, None, session_id, strict=True)
    elif follow_up:
        registered_revision = _intent(directory, follow_up, session_id)
    deadline = time.monotonic() + wait_seconds
    delay = .05
    baseline = None
    while True:
        task = _live_task(directory, session_id)
        log = _safe_task_file(directory, Path(task['log_path']))
        try:
            size = log.stat().st_size
        except FileNotFoundError:
            size = 0
        seq = task.get('seq', 0)
        if baseline is None:
            baseline = (seq if since_seq is None else since_seq, size if log_offset is None else log_offset)
        unchanged = baseline == (seq, size)
        remaining = deadline - time.monotonic()
        if not unchanged or task['status'] in TERMINAL or remaining <= 0:
            break
        time.sleep(min(delay, remaining))
        delay = min(.25, delay * 2)
    payload = _public(root, directory, task)
    if registered_revision is not None:
        payload["intent_revision"] = registered_revision
    result = payload['task']
    incremental = since_seq is not None or log_offset is not None
    if include_static is False or (include_static is None and incremental):
        for field in ('python', 'working_directory', 'source_path', 'snapshot_path', 'log_path'):
            result.pop(field, None)
    result.update(seq=seq, unchanged=incremental and unchanged and task['status'] not in TERMINAL, next_log_offset=size)
    if incremental:
        result.pop('stdout_tail', None)
        result.pop('stdout_truncated', None)
    if log_offset is not None:
        start = log_offset if log_offset <= size else 0
        data = b''
        left_raw = b''
        right_raw = b''
        if start < size:
            with log.open('rb') as stream:
                stream.seek(start)
                data = stream.read(min(TAIL_BYTES, size - start))
                consumed_end = start + len(data)
                left_raw, right_raw = _read_overlap_slices(stream, start, consumed_end, size)
        decoder = codecs.getincrementaldecoder('utf8')('replace')
        delta_decoded = decoder.decode(data, final=task['status'] in TERMINAL and start + len(data) == size)
        pending_tail = len(decoder.getstate()[0])
        if pending_tail and right_raw:
            # Re-align right overlap if trailing incomplete UTF-8 bytes were deferred to the next poll.
            right_raw = data[-pending_tail:] + right_raw
        delta = _redact_windowed_text(_decode_overlap_left(left_raw), delta_decoded, _decode_overlap_right(right_raw))
        result.update(log_delta=delta, next_log_offset=start + len(data) - pending_tail,
                      log_reset=start != log_offset)
    return payload


def _live_task(directory, session_id=_INTERNAL):
    task = _task_record(directory) if session_id is _INTERNAL else _verified_task(directory, session_id)
    expected = task.get('_worker')
    if task.get('status') not in TERMINAL and expected and _identity(expected['pid']) != expected:
        status = 'cancelled' if _cancelled(directory, task['_token']) else 'failed'
        task = _update(directory, status=status, completed_at=time.time(),
                       error='后台执行进程已停止；脚本和完整日志仍保留。')
    return task


def mark_resumed(root: Path, task_id: str, *, accepted_at=None, resume_wait_id=None) -> None:
    """Associate a new explicit acceptance with an existing supervised task."""
    directory = _directory(root, task_id)
    accepted_at = time.time() if accepted_at is None else accepted_at
    with _lock(directory):
        task = _task_record(directory)
        if task['status'] not in ('queued', 'running') or _cancelled(directory, task['_token']):
            raise ValueError('任务已经停止或结束，未恢复。')
        if resume_wait_id and task.get('resource_resume_wait_id') == resume_wait_id:
            raise ValueError('该等待位置已接受恢复请求，请读取任务状态。')
        task['resumed_at'] = accepted_at
        if resume_wait_id:
            task['resource_resume_wait_id'] = resume_wait_id
        _write(directory / 'task.json', task)
    from particraft_preprocessing.task_cancellation import matches
    if matches(root, accepted_at):
        _write(directory / 'cancel.json', dict(token=task['_token'], requested_at=time.time()))
        raise ValueError('恢复请求所在轮次已取消，未继续任务。')


def read_log(root: Path, args: dict, *, session_id=_INTERNAL) -> dict:
    """Bounded byte-range reads over a fixed saved prefix of an append log."""
    directory = _directory(root.resolve(), args.get('task_id'))
    task = _task_record(directory) if session_id is _INTERNAL else _verified_task(directory, session_id)
    path = _safe_task_file(directory, Path(task['log_path']))
    length = args.get('length', 16384)
    tail = args.get('tail_bytes')
    offset = args.get('offset', 0)
    if (type(length) is not int or not 1 <= length <= 65536 or type(offset) is not int or offset < 0
            or (tail is not None and (type(tail) is not int or not 1 <= tail <= 65536))):
        raise ValueError('日志范围需要非负offset及1至65536的length/tail_bytes。')
    if tail is not None and 'offset' in args:
        raise ValueError('offset和tail_bytes请选择一项。')
    with path.open('rb') as stream:
        size = os.fstat(stream.fileno()).st_size
        snapshot = args.get('snapshot_bytes', size)
        if type(snapshot) is not int or not 0 <= snapshot <= size:
            raise ValueError('日志快照长度无效或原日志已缩短，请重新读取状态。')
        if tail is not None:
            offset, length = max(0, snapshot - tail), tail
        if offset > snapshot:
            raise ValueError('日志offset超出快照范围。')
        stream.seek(offset)
        want = min(length, snapshot - offset)
        data = stream.read(want)
        if len(data) != want:
            raise ValueError('日志读取期间缩短，请重新读取稳定快照。')
        left_raw, right_raw = _read_overlap_slices(stream, offset, offset + len(data), snapshot)
    search = args.get('search')
    matches = []
    if search is not None:
        if not isinstance(search, str) or not search:
            raise ValueError('日志search需要非空文字。')
        needle = search.encode('utf-8')
        if len(needle) > length:
            raise ValueError('搜索文字的UTF-8字节数超过读取窗口，请增大length。')
        start = 0
        while len(matches) < 100:
            found = data.find(needle, start)
            if found < 0: break
            matches.append(offset + found)
            start = found + len(needle)
        # Overlap continuation for a search spanning two requested ranges.
        consumed = max(1, len(data) - len(needle) + 1) if len(data) < snapshot - offset else len(data)
        if len(matches) == 100: consumed = start
        text_out = None
    else:
        consumed = len(data)
        decoded = data.decode('utf-8', errors='replace')
        text_out = _redact_windowed_text(_decode_overlap_left(left_raw), decoded, _decode_overlap_right(right_raw))
    next_offset = offset + consumed if offset + consumed < snapshot else None
    return dict(ok=True, task_id=task['task_id'], log_path=str(path), snapshot_bytes=snapshot,
                offset=offset, bytes_read=len(data), next_offset=next_offset, search=search,
                match_offsets=matches, text=text_out,
                encoding='utf-8', usage='offset/length按字节计；跨UTF-8边界可出现替换字符。完整原文件可通过log_path读取；搜索用next_offset继续。')


def cancel_task(root: Path, task_id: str | None = None, *, session_id=_INTERNAL) -> dict:
    directory = _directory(root, task_id)
    with _lock(directory):
        task = _task_record(directory) if session_id is _INTERNAL else _verified_task(directory, session_id)
        if task.get('status') in TERMINAL:
            return _public(root, directory, task)
        expected = task.get('_worker')
        if expected and _identity(expected['pid']) != expected:
            raise ValueError('后台进程身份已变化，未向其他进程发送取消指令。')
        _write(directory / 'cancel.json', dict(token=task['_token'], requested_at=time.time()))
    result = _public(root, directory, task)
    result['summary'] = '已请求取消后台 Python 任务，正在回收该任务的进程。'
    return result


def _process_parents() -> dict[int, int]:
    """One read-only process snapshot; never read command lines or environments."""
    if os.name != 'nt':
        parents = {}
        for process in Path('/proc').iterdir():
            if process.name.isdigit():
                try:
                    fields = (process / 'stat').read_text().rsplit(')', 1)[1].split()
                    parents[int(process.name)] = int(fields[1])
                except (OSError, ValueError, IndexError):
                    pass  # A process may disappear while the snapshot is read.
        return parents
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD),
                    ('th32ProcessID', wintypes.DWORD), ('th32DefaultHeapID', ctypes.c_size_t),
                    ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD),
                    ('th32ParentProcessID', wintypes.DWORD), ('pcPriClassBase', wintypes.LONG),
                    ('dwFlags', wintypes.DWORD), ('szExeFile', wintypes.WCHAR * 260)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    for name in ('Process32FirstW', 'Process32NextW'):
        function = getattr(kernel, name)
        function.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        function.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateToolhelp32Snapshot(2, 0)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    parents = {}
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(entry)
        more = kernel.Process32FirstW(handle, ctypes.byref(entry))
        while more:
            parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            more = kernel.Process32NextW(handle, ctypes.byref(entry))
        error = ctypes.get_last_error()
        if error not in (0, 18):  # ERROR_NO_MORE_FILES is the normal end.
            raise ctypes.WinError(error)
    finally:
        kernel.CloseHandle(handle)
    return parents


def _host_roots(roots: list[str]):
    direct = {Path(value).resolve() for value in roots}
    candidates = set(direct)
    for root in direct:
        # A lease may name a conversation alongside its project. Do not turn
        # user-created nested folders inside that conversation into recursion.
        if root.parent.name == 'conversations' or (root / 'conversation.json').is_file():
            continue
        conversations = root / 'conversations'
        if conversations.is_dir() and conversations.resolve().is_relative_to(root):
            for child in conversations.iterdir():
                resolved = child.resolve()
                if child.is_dir() and resolved.is_relative_to(root):
                    candidates.add(resolved)
    return direct, sorted(candidates, key=str)


def list_owned_tasks(owners: list[int], roots: list[str]) -> dict:
    """Inspect only current tasks that application-owned live Agent leases can stop.

    The desktop supplies its held Agent process IDs and authorized working roots.
    Parent IDs alone are insufficient: creation times reject reused ancestors,
    and the recorded supervisor identity is verified by task_result and _identity.
    A not-yet-identified queued task is conservatively unknown only at an explicit
    lease working root, never merely because it exists in project history.
    """
    if (not isinstance(owners, list) or any(type(pid) is not int or pid <= 0 for pid in owners)
            or not isinstance(roots, list)
            or any(not isinstance(value, str) or not value.strip() for value in roots)):
        raise ValueError('请提供有效的后台服务进程和工作目录。')
    owner_ids = {pid: identity for pid in set(owners) if (identity := _identity(pid))}
    if not owner_ids:
        return {'tasks': []}
    parents = _process_parents()
    direct, candidates = _host_roots(roots)
    identities = dict(owner_ids)

    def belongs(worker):
        current, seen = worker, set()
        while current['pid'] not in seen:
            pid = current['pid']
            seen.add(pid)
            if pid in owner_ids:
                return _identity(pid) == owner_ids[pid]
            parent = parents.get(pid)
            if not parent or parent in seen:
                return False
            if parent not in identities:
                identities[parent] = _identity(parent)
            ancestor = identities[parent]
            if not ancestor or ancestor['created'] > current['created']:
                return False
            current = ancestor
        return False

    tasks = []
    for root in candidates:
        base = _base(root) / 'tasks'
        if not base.is_dir() or not base.resolve().is_relative_to(root):
            continue
        for directory in sorted(base.iterdir(), key=lambda value: value.name):
            if (not TASK_ID.fullmatch(directory.name) or not directory.is_dir()
                    or not directory.resolve().is_relative_to(base.resolve())):
                continue
            task = _read(directory / 'task.json')
            if task.get('status') not in ('queued', 'running'):
                continue
            expected = task.get('_worker')
            if expected:
                if not belongs(expected):
                    continue  # Do not read logs or reconcile another app's task.
            elif root not in direct or task.get('status') != 'queued':
                continue
            result = task_result(root, directory.name)['task']
            if result.get('status') not in ('queued', 'running'):
                continue
            status = result['status']
            if not expected:
                status = 'unknown'
            elif _identity(expected['pid']) != expected or not belongs(expected):
                continue
            tasks.append(dict(root=str(root), task_id=directory.name,
                              title=str(result.get('title') or '后台 Python 任务'), status=status))
    return {'tasks': tasks}


def _host_tasks(request: dict) -> dict:
    if isinstance(request, dict) and request.get('action') in ('claim_python', 'revoke_python', 'dispatch_python'):
        root = Path(request['root']).resolve()
        if str(root) not in {str(Path(r).resolve()) for r in request['roots']}:
            raise ValueError('Unleased task root')
        action = request['action']
        if not request.get('task_id'):
            raise ValueError('Explicit task required')
        intent = _transition(_directory(root, request['task_id']), action, request['intent_revision'],
                             request.get('terminal_seq'), request.get('claimant'),
                             os.environ.get('PARTICRAFT_CLAIM_SESSION_ID'))
        if action == 'revoke_python':
            return dict(ok=True, revoked=intent is not None)
        if action == 'dispatch_python':
            return dict(ok=True, authorized=intent is not None)
        return dict(ok=True, claimed=intent is not None, intent=intent)
    if not isinstance(request, dict) or request.get('action', 'list') not in ('list', 'cancel'):
        raise ValueError('后台任务操作必须为 list 或 cancel。')
    owners, roots = request.get('owners', []), request.get('roots', [])
    current = list_owned_tasks(owners, roots)
    if request.get('action', 'list') == 'list':
        return current
    selected = request.get('tasks', current['tasks'])
    if not isinstance(selected, list) or any(
        not isinstance(task, dict) or not isinstance(task.get('root'), str)
        or not isinstance(task.get('task_id'), str) for task in selected
    ):
        raise ValueError('请提供有效的后台任务引用。')
    accepted = {(task['root'], task['task_id']): task for task in current['tasks']}
    wanted = {(str(Path(task['root']).resolve()), task['task_id']) for task in selected}
    # No PID-directed termination, and no cancellation of unverified queued work.
    if any(accepted[key]['status'] == 'unknown' for key in wanted if key in accepted):
        raise ValueError('后台任务尚在启动，进程归属未确认，未发送取消；请稍后再查。')
    for key in sorted(wanted & accepted.keys()):
        # The fresh ownership snapshot authorizes this task identity, not a PID
        # kill. cancel_task independently revalidates its recorded supervisor
        # immediately before writing the task's own token-bound request.
        cancel_task(Path(key[0]), key[1])
    return list_owned_tasks(owners, roots)


def _host_tasks_main() -> int:
    def write(stream, text):
        # -I ignores PYTHONUTF8. The desktop wire is UTF-8 even when Windows
        # created GBK TextIOWrappers; bypass their locale encoding entirely.
        binary = getattr(stream, 'buffer', None)
        if binary is not None:
            binary.write((text + '\n').encode('utf-8'))
            binary.flush()
        else:  # In-memory text streams used by embedding/tests.
            stream.write(text + '\n')
            stream.flush()

    try:
        binary = getattr(sys.stdin, 'buffer', None)
        request = binary.read().decode('utf-8-sig') if binary is not None else sys.stdin.read()
        response = _host_tasks(json.loads(request))
        write(sys.stdout, json.dumps(response, ensure_ascii=False))
        return 0
    except Exception as error:
        write(sys.stderr, '无法核实本软件的后台 Python 任务：' + str(error))
        return 1


def _execute(directory: Path, token: str) -> int:
    task = _read(directory / 'task.json')
    if task.get('_token') != token:
        return 2
    from particraft_preprocessing.task_cancellation import matches
    if matches(task['working_directory'], task.get('created_at')):
        _write(directory / 'cancel.json', dict(token=token, requested_at=time.time()))
        return 130
    # The supervisor assigns the child to its Job/process group before it may
    # execute any user code. This avoids a spawn-before-assignment escape race.
    while _read(directory / 'ready.json').get('token') != token:
        expected = task.get('_worker')
        if expected and _identity(expected['pid']) != expected:
            return 2
        if _cancelled(directory, token):
            return 130
        time.sleep(.01)
    if _cancelled(directory, token):
        return 130
    _update(directory, status='running', started_at=time.time())
    source_path = Path(task['source_path'])
    os.chdir(task['working_directory'])
    os.environ.pop('PYTHONPATH', None)
    os.environ['PARTICRAFT_PYTHON_TASK_DIR'] = str(directory)
    sys.argv = [str(source_path)]
    sys.path.insert(0, str(source_path.parent))
    sys.path.insert(1, task['working_directory'])
    namespace = dict(__name__='__main__', __file__=str(source_path), __package__=None,
                     __cached__=None, __spec__=None)
    try:
        source = Path(task['snapshot_path']).read_text(encoding='utf-8')
        exec(compile(source, str(source_path), 'exec'), namespace, namespace)
        return 0
    except SystemExit as error:
        if error.code is None:
            return 0
        if isinstance(error.code, int):
            return error.code
        print(error.code, file=sys.stderr)
        return 1
    except BaseException:
        traceback.print_exc()
        return 1


def _worker(directory: Path, token: str) -> int:
    task = _read(directory / 'task.json')
    if task.get('_token') != token:
        return 2
    worker = _identity(os.getpid())
    if worker is None:
        _update(directory, status='failed', completed_at=time.time(), error='无法确认后台进程身份。')
        return 2
    _update(directory, pid=os.getpid(), _worker=worker)
    job, child = None, None
    try:
        _check_desktop_owner(directory, task)
        if _cancelled(directory, token):
            _update(directory, status='cancelled', completed_at=time.time(), exit_code=130)
            return 130
        if os.name == 'nt':
            job = _WindowsJob(token)
        flags = dict(creationflags=subprocess.CREATE_NO_WINDOW) if os.name == 'nt' else dict(start_new_session=True)
        child = subprocess.Popen(_worker_module_cmd(task['python'], '--execute', directory, token),
                                 cwd=task['working_directory'], stdin=subprocess.DEVNULL,
                                 stdout=sys.stdout, stderr=subprocess.STDOUT, **flags)
        if job:
            job.assign(child)
        child_identity = _identity(child.pid)
        if child_identity is None or child_identity['executable'] != worker['executable']:
            raise RuntimeError('后台脚本的解释器身份与任务运行环境不一致。')
        _update(directory, script_pid=child.pid, _script=child_identity)
        _write(directory / 'ready.json', dict(token=token))
        cancelled = False
        log_limit_exceeded = False
        log_path = directory / 'stdout.log'
        max_log_bytes = 16 * 1024 * 1024
        while child.poll() is None:
            _check_desktop_owner(directory, task)
            if _cancelled(directory, token):
                cancelled = True
                # The held Job handle / Popen handle belongs to this spawn,
                # independently of later PID reuse. No external PID tree scan.
                if job:
                    job.terminate()
                elif _identity(child.pid) == child_identity and os.getpgid(child.pid) == child.pid:
                    os.killpg(child.pid, signal.SIGKILL)
                break
            try:
                if log_path.is_file() and log_path.stat().st_size > max_log_bytes:
                    log_limit_exceeded = True
                    if job:
                        job.terminate()
                    elif _identity(child.pid) == child_identity and os.getpgid(child.pid) == child.pid:
                        os.killpg(child.pid, signal.SIGKILL)
                    else:
                        child.kill()
                    break
            except OSError:
                pass
            time.sleep(.05)
        exit_code = child.wait()
        cancelled = cancelled or _cancelled(directory, token)
        latest = _read(directory / 'task.json')
        completed = time.time()
        changes = dict(status='cancelled' if cancelled else 'failed' if log_limit_exceeded else 'completed' if exit_code == 0 else 'failed',
                       completed_at=completed, exit_code=exit_code)
        if latest.get('started_at'):
            changes['execution_seconds'] = completed - latest['started_at']
        if log_limit_exceeded and not cancelled:
            changes['error'] = '后台 Python 脚本输出日志超过 16 MiB 上限，已自动中止以防止磁盘占满。'
        elif exit_code != 0 and not cancelled:
            changes['error'] = 'Python 进程退出码为 ' + str(exit_code) + '；请查看完整日志。'
        _update(directory, **changes)
        return 0
    except BaseException as error:
        traceback.print_exc()
        _update(directory, status='cancelled' if _cancelled(directory, token) else 'failed',
                completed_at=time.time(), error=str(error))
        if child and child.poll() is None:
            # Popen retains the exact OS handle on Windows; this is not a
            # lookup of an untrusted/reused PID.
            child.kill()
            child.wait()
        return 1
    finally:
        if job:
            job.close()


if __name__ == '__main__':
    if sys.argv[1:] == ['--host-tasks']:
        raise SystemExit(_host_tasks_main())
    if len(sys.argv) != 4 or sys.argv[1] not in ('--worker', '--execute'):
        raise SystemExit('This module runs a product-owned Python task.')
    mode, task_directory, task_token = sys.argv[1:]
    raise SystemExit((_worker if mode == '--worker' else _execute)(Path(task_directory).resolve(), task_token))
