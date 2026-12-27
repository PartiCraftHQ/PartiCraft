"""Generic local workspaces shared by HTTP, Python and desktop clients."""
from __future__ import annotations

import copy
import errno
import json
import os
from pathlib import Path
import threading
import time
from uuid import uuid4

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}
_RETRY_DELAYS_S: tuple[float, ...] = (
    0.005,
    0.01,
    0.015,
    0.025,
    0.04,
    0.06,
    0.08,
    0.11,
    0.15,
    0.20,
    0.25,
    0.25,
)


def _strip_nt_prefix(raw: str) -> str:
    if raw.startswith("\\\\?\\UNC\\"):
        return "\\\\" + raw[8:]
    if raw.startswith("\\\\?\\"):
        return raw[4:]
    return raw


def _fs_path(path: Path | str) -> Path:
    raw = os.path.abspath(_strip_nt_prefix(os.fspath(path)))
    if os.name == "nt" and len(raw) >= 235:
        if raw.startswith("\\\\"):
            raw = "\\\\?\\UNC\\" + raw[2:]
        else:
            raw = "\\\\?\\" + raw
    return Path(raw)


def _lock_key(path: Path | str) -> str:
    raw = _strip_nt_prefix(os.fspath(path))
    return os.path.normcase(os.path.abspath(raw))


def path_lock(path: Path | str) -> threading.RLock:
    """Return a re-entrant in-process lock keyed by normalized path."""
    key = _lock_key(path)
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


def is_transient_fs_error(exc: BaseException) -> bool:
    """Detect Windows/POSIX sharing or lock contention errors worth bounded retry."""
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        winerr = getattr(exc, "winerror", None)
        if winerr in (5, 32, 33):
            return True
        err = getattr(exc, "errno", None)
        if err in (errno.EACCES, errno.EBUSY, errno.EPERM):
            return True
    return False


def contained(root: Path, relative: str) -> Path:
    target = (root / relative).resolve()
    root_resolved = root.resolve()
    if not target.is_relative_to(root_resolved) or target == root_resolved:
        raise ValueError("文件路径超出工作区")
    return target


def atomic_bytes(path: Path | str, data: bytes) -> None:
    """Atomically write raw bytes with per-path RLock and bounded Windows sharing retry."""
    target = _fs_path(path)
    lock = path_lock(path)
    with lock:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = _fs_path(
            Path(path).with_name(f"{Path(path).name}.{os.getpid()}.{uuid4().hex[:12]}.tmp")
        )
        try:
            temporary.write_bytes(data)
            max_retries = len(_RETRY_DELAYS_S)
            for attempt in range(max_retries + 1):
                try:
                    os.replace(temporary, target)
                    return
                except OSError as exc:
                    if not is_transient_fs_error(exc) or attempt >= max_retries:
                        raise
                    time.sleep(_RETRY_DELAYS_S[attempt])
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def atomic_json(
    path: Path | str,
    value: object,
    *,
    indent: int | None = 2,
    allow_nan: bool = True,
) -> None:
    """Atomically write JSON with per-path RLock, ~1.2s bounded retry, and .tmp cleanup."""
    serialized = json.dumps(value, ensure_ascii=False, indent=indent, allow_nan=allow_nan).encode("utf-8")
    atomic_bytes(path, serialized)


def read_json_resilient(
    path: Path | str,
    default: object = None,
    *,
    strict: bool = False,
    encoding: str = "utf-8",
):
    """Read JSON safely across concurrent atomic replacements and Windows sharing locks."""
    target = _fs_path(path)
    lock = path_lock(path)
    max_retries = len(_RETRY_DELAYS_S)
    with lock:
        for attempt in range(max_retries + 1):
            try:
                raw = target.read_text(encoding=encoding)
                return json.loads(raw)
            except FileNotFoundError:
                if strict:
                    raise
                return copy.deepcopy(default)
            except OSError as exc:
                if is_transient_fs_error(exc) and attempt < max_retries:
                    time.sleep(_RETRY_DELAYS_S[attempt])
                    continue
                if strict:
                    raise
                return copy.deepcopy(default)
            except (UnicodeDecodeError, json.JSONDecodeError):
                if attempt < 3:
                    time.sleep(_RETRY_DELAYS_S[attempt])
                    continue
                if strict:
                    raise
                return copy.deepcopy(default)
    return copy.deepcopy(default)
