from contextlib import contextmanager
import json
import os
import errno
from pathlib import Path
import stat
import tempfile
import time

from .errors import CadError

if os.name == "nt":
    import msvcrt
else:
    import fcntl

SCHEMA_VERSION = 1
_CAD_RETRY_DELAYS_S = (0.005, 0.01, 0.015, 0.025, 0.04, 0.06, 0.08, 0.11, 0.15, 0.20, 0.25, 0.25)


def _is_transient_cad_io(exc: BaseException) -> bool:
    if not isinstance(exc, OSError):
        return False
    winerr = getattr(exc, "winerror", None)
    if winerr is not None:
        return winerr in (32, 33, 36)
    return exc.errno in (errno.EBUSY, errno.EAGAIN)


def _plain_path(path: Path, *, directory: bool, may_be_missing: bool = False) -> None:
    try:
        attributes = path.lstat()
    except FileNotFoundError:
        if may_be_missing:
            return
        raise CadError("workspace_unavailable", "The CAD workspace must be an existing directory.") from None

    reparse = getattr(attributes, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if reparse or not expected(attributes.st_mode):
        raise CadError("unsafe_workspace_path", "CAD workspace paths must be ordinary directories and files.")


def _storage_directory(workspace: Path) -> Path:
    _plain_path(workspace, directory=True)
    directory = workspace
    for name in (".particraft", "cad"):
        directory = directory / name
        directory.mkdir(exist_ok=True)
        _plain_path(directory, directory=True)
    return directory


@contextmanager
def locked_state(workspace: Path):
    directory = _storage_directory(workspace)
    lock_path = directory / "workspace.lock"
    _plain_path(lock_path, directory=False, may_be_missing=True)
    with lock_path.open("a+b") as lock:
        locked = False
        try:
            lock.seek(0)
            if os.name == "nt":
                # LK_LOCK blocks (msvcrt retries ~10 s) so long OCCT recomputes serialize safely.
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            locked = True
        except OSError:
            raise CadError("workspace_busy", "The CAD workspace is busy. Retry the same request.") from None
        try:
            path = directory / "workspace-v1.json"
            _plain_path(path, directory=False, may_be_missing=True)
            yield path, _read_state(path)
        finally:
            if locked:
                try:
                    lock.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass


def _read_state(path: Path) -> dict:
    raw = None
    for attempt in range(len(_CAD_RETRY_DELAYS_S) + 1):
        try:
            raw = path.read_text(encoding="utf-8")
            break
        except FileNotFoundError:
            return {"schema_version": SCHEMA_VERSION, "documents": {}, "operations": {}, "selection": None}
        except OSError as exc:
            if _is_transient_cad_io(exc) and attempt < len(_CAD_RETRY_DELAYS_S):
                time.sleep(_CAD_RETRY_DELAYS_S[attempt])
                continue
            raise
        except UnicodeError:
            raise CadError("invalid_workspace_state", "The CAD workspace does not contain valid document data.") from None
    try:
        state = json.loads(raw or "")
    except ValueError:
        raise CadError("invalid_workspace_state", "The CAD workspace does not contain valid document data.") from None

    if (
        not isinstance(state, dict)
        or type(state.get("schema_version")) is not int
        or state["schema_version"] != SCHEMA_VERSION
        or not isinstance(state.get("documents"), dict)
        or not isinstance(state.get("operations"), dict)
        or (state.get("selection") is not None and not isinstance(state["selection"], dict))
    ):
        raise CadError("invalid_workspace_state", "The CAD workspace format is unsupported.")
    return state


def save_state(path: Path, state: dict) -> None:
    pending = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".workspace-", suffix=".tmp", delete=False,
        ) as stream:
            pending = Path(stream.name)
            json.dump(state, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        max_retries = len(_CAD_RETRY_DELAYS_S)
        for attempt in range(max_retries + 1):
            try:
                os.replace(pending, path)
                break
            except OSError as exc:
                if not _is_transient_cad_io(exc) or attempt >= max_retries:
                    raise
                time.sleep(_CAD_RETRY_DELAYS_S[attempt])
    finally:
        if pending is not None:
            try:
                pending.unlink(missing_ok=True)
            except OSError:
                pass
