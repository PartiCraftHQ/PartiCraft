"""Read and write the portable PartiCraft engineering archive."""
from argparse import ArgumentParser
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory, gettempdir
import unicodedata
from urllib.parse import quote, unquote
from uuid import UUID
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

from .errors import CadError

if os.name == "nt":
    import msvcrt
else:
    import fcntl

ARCHIVE_FORMAT = "particraft.project.archive/1"
PROJECT_FORMAT = "particraft.project/1"
MANIFEST = "manifest.json"
PROJECT_METADATA = "particraft-project.json"
SESSION_METADATA = ".particraft/portable-sessions.json"
SESSION_PROJECT_URI = "particraft-project:///"
ASSET_DIRS = frozenset({
    "assets", "inputs", "models", "scripts", "runs", "results", "reports", "cad-imports", "attachments",
})
ROOT_ASSET_SUFFIXES = frozenset({
    ".step", ".stp", ".iges", ".igs", ".brep", ".stl", ".obj", ".glb", ".gltf", ".dxf",
    ".inp", ".yaml", ".yml", ".py", ".csv", ".svg", ".png", ".jpg", ".jpeg", ".pdf",
})
CONVERSATION_METADATA = frozenset({
    "conversation.json", ".particraft/cad/workspace-v1.json", ".mpm-studio/workflow.json",
    ".mpm-studio/session-state.json", ".solver-api/workspace.json", ".tianix-compute/workspace.json",
})
EXCLUDED_NAMES = frozenset({
    ".git", ".hg", ".svn", ".env", ".venv", ".local", ".cache", "__pycache__", "node_modules",
    ".pytest_cache", "credentials", "credentials.json", "auth.json", ".coverage", ".ds_store",
    "thumbs.db", "workspace.lock", "desktop.ini",
})
EXCLUDED_SUFFIXES = (".pyc", ".pyo", ".lock", ".tmp", ".sqlite", ".sqlite3", ".sqlite-wal", ".sqlite-shm")
PATH_KEYS = frozenset({
    "path", "rootpath", "rootdir", "workspacepath", "directory", "workspace", "workingdir", "cwd",
    "filename", "filepath", "sourcepath", "file", "relativepath", "relativefile", "sourcefile",
    "absolutepath", "outputpath", "inputpath", "modelfile", "manifestpath", "meshpath", "files", "paths",
})
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_METADATA_BYTES = 256 * 1024 * 1024
MAX_MEMBERS = 100_000
CHUNK_BYTES = 1024 * 1024
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_LEGACY = re.compile(r"\.fcstd\d*(?=$|[.\s~_-])", re.IGNORECASE)
_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])\Z", re.IGNORECASE)
_BAD_CHAR = re.compile(r'[<>:"\\|?*\x00-\x1f\x7f]')
_URI_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)


@dataclass(frozen=True)
class Member:
    path: str
    size: int
    digest: str
    mtime_ns: int | None = None

    def record(self) -> dict:
        result = {"path": self.path, "size": self.size, "sha256": self.digest}
        if self.mtime_ns is not None:
            result["mtime_ns"] = self.mtime_ns
        return result


def _fold(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


def _path_parts(value: object) -> tuple[str, ...]:
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise CadError("unsafe_archive_path", "Archive member names must be bounded relative paths.")
    parts = tuple(value.split("/"))
    for part in parts:
        if (
            not part or part in (".", "..") or part.endswith((".", " "))
            or _BAD_CHAR.search(part) or _DEVICE.fullmatch(part.split(".", 1)[0].rstrip(" "))
        ):
            raise CadError("unsafe_archive_path", f"Unsafe archive path: {value}")
        try:
            part.encode("utf-8")
            if len(part.encode("utf-16-le")) // 2 > 255:
                raise CadError("unsafe_archive_path", "An archive path component is too long on Windows.")
        except UnicodeError:
            raise CadError("unsafe_archive_path", "Archive names must contain valid Unicode.") from None
    return parts


def _uuid(value: object) -> bool:
    if not isinstance(value, str) or len(value) != 36:
        return False
    try:
        return str(UUID(value)) == value.lower()
    except ValueError:
        return False


def _payload_path(value: object) -> tuple[str, ...]:
    parts = _path_parts(value)
    for part in parts:
        folded = _fold(part)
        if (
            folded in EXCLUDED_NAMES or folded.startswith((".env.", ".precision-cad-"))
            or folded.endswith(EXCLUDED_SUFFIXES) or _LEGACY.search(folded)
        ):
            raise CadError("unsupported_project_asset", f"Unsupported project archive member: {value}")
    if value in (PROJECT_METADATA, SESSION_METADATA):
        return parts
    if parts[0] == "conversations":
        if len(parts) < 3 or not parts[1].startswith("对话-") or not _uuid(parts[1][3:]):
            raise CadError("unsupported_project_asset", f"Invalid conversation archive member: {value}")
        file_parts = parts[2:]
        internal = "/".join(file_parts)
        if internal in CONVERSATION_METADATA:
            return parts
    else:
        file_parts = parts
    if len(file_parts) >= 3 and file_parts[:2] == (".particraft", "cad"):
        return parts
    if len(file_parts) == 1 and Path(file_parts[0]).suffix.lower() in ROOT_ASSET_SUFFIXES:
        return parts
    if len(file_parts) >= 2 and file_parts[0] in ASSET_DIRS:
        return parts
    raise CadError("unsupported_project_asset", f"Unsupported project archive member: {value}")


def _validate_paths(paths) -> None:
    files = set()
    prefixes = {}
    directories = set()
    for name in paths:
        parts = _path_parts(name)
        for end in range(1, len(parts) + 1):
            actual = "/".join(parts[:end])
            key = _fold(actual)
            previous = prefixes.setdefault(key, actual)
            if previous != actual or key in files:
                raise CadError("duplicate_archive_path", f"Conflicting archive path: {name}")
            if end < len(parts):
                directories.add(key)
        if key in directories:
            raise CadError("duplicate_archive_path", f"A file also acts as a directory: {name}")
        files.add(key)


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _nonfinite(value):
    raise ValueError(f"Unsupported JSON value: {value}")


def _finite_float(value: str) -> float:
    number = float(value)
    if not isfinite(number):
        _nonfinite(value)
    return number


def _parse_json(raw: bytes, name: str):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_nonfinite,
                          parse_float=_finite_float)
    except (UnicodeError, ValueError, RecursionError):
        raise CadError("invalid_project_metadata", f"Invalid UTF-8 JSON in {name}.") from None


def _project(value) -> dict:
    if not isinstance(value, dict) or set(value) != {"format", "project_id", "name", "revision"}:
        raise CadError("invalid_project_metadata", "The project descriptor has invalid fields.")
    identifier = value["project_id"]
    if isinstance(identifier, str) and identifier.startswith("project-"):
        identifier = identifier[8:]
    name = value["name"]
    revision = value["revision"]
    if (
        value["format"] != PROJECT_FORMAT or not _uuid(identifier)
        or not isinstance(name, str) or not name.strip() or len(name) > 120
        or any(ord(char) < 32 for char in name)
        or type(revision) is not int or not 0 <= revision < 2**53
    ):
        raise CadError("invalid_project_metadata", "The project format, identity, name, or revision is invalid.")
    return value


def _preprocess_metadata(path: str) -> bool:
    parts = path.split("/")
    if parts[0] == "conversations":
        parts = parts[2:]
    return (
        len(parts) == 3 and parts[0] == "models"
        and parts[1].startswith("discretization-") and _uuid(parts[1].removeprefix("discretization-"))
        and parts[2] in ("manifest.json", "receipt.json")
    )


def _metadata(path: str) -> bool:
    return (
        _preprocess_metadata(path) or path in (PROJECT_METADATA, SESSION_METADATA)
        or path.startswith("conversations/") and "/".join(path.split("/")[2:]) in CONVERSATION_METADATA
        or "/.particraft/cad/" in "/" + path and path.endswith(("/manifest.json", "/workspace-v1.json"))
    )


def _canonical_session_path(value: str) -> bool:
    relative = value.removeprefix(SESSION_PROJECT_URI)
    if not relative:
        return True
    encoded = relative.split("/")
    try:
        decoded = [unquote(part, errors="strict") for part in encoded]
        path = _path_parts("/".join(decoded))
        return list(path) == decoded and all(
            not _LEGACY.search(part) and quote(part, safe="") == original
            for part, original in zip(decoded, encoded)
        )
    except (CadError, UnicodeError):
        return False


def _portable_references(value, filename: str, is_path: bool = False, extra_keys=frozenset()) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = "".join(char for char in key.casefold() if char.isalnum())
            _portable_references(item, filename,
                                 normalized in PATH_KEYS or normalized in extra_keys or normalized.endswith("path"),
                                 extra_keys)
    elif isinstance(value, list):
        for item in value:
            _portable_references(item, filename, is_path, extra_keys)
    elif is_path and isinstance(value, str) and value:
        if filename == SESSION_METADATA and value.startswith(SESSION_PROJECT_URI) and _canonical_session_path(value):
            return
        target = value.strip().replace("\\", "/")
        if (
            target.startswith(("/", "~")) or _URI_SCHEME.match(target)
            or ".." in target.split("/") or _LEGACY.search(target)
        ):
            raise CadError("nonportable_reference", f"Metadata contains a nonportable file reference: {filename}")


def _checked_metadata(raw: bytes, name: str):
    parsed = _parse_json(raw, name)
    if name == PROJECT_METADATA:
        return _project(parsed)
    if name.startswith("conversations/") and name.endswith("/conversation.json"):
        if (
            not isinstance(parsed, dict) or not set(parsed) <= {"seed", "sessionId"}
            or not _uuid(parsed.get("seed")) or "对话-" + parsed["seed"] != name.split("/")[1]
            or ("sessionId" in parsed and (
                not isinstance(parsed["sessionId"], str) or not 1 <= len(parsed["sessionId"]) <= 128
                or any(ord(character) < 32 for character in parsed["sessionId"])
            ))
        ):
            raise CadError("invalid_project_metadata", f"Invalid portable conversation descriptor: {name}")
    try:
        extra_keys = {"manifest", "x", "y", "z", "positions", "volumes", "masses"} if _preprocess_metadata(name) else ()
        _portable_references(parsed, name, extra_keys=extra_keys)
    except RecursionError:
        raise CadError("invalid_project_metadata", f"Metadata is too deeply nested: {name}") from None
    return parsed


def _ordinary(path: Path, file: bool, missing: bool = False):
    try:
        status = path.lstat()
    except FileNotFoundError:
        if missing:
            return None
        raise CadError("archive_path_unavailable", f"Archive path is missing: {path.name}") from None
    is_reparse = getattr(status, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if is_reparse or not (stat.S_ISREG if file else stat.S_ISDIR)(status.st_mode):
        raise CadError("unsafe_archive_path", f"Links and special files are not portable project assets: {path.name}")
    return status


def _absolute(value: str | Path) -> Path:
    path = Path(os.path.abspath(value))
    for ancestor in reversed(path.parents):
        _ordinary(ancestor, file=False)
    return path


def _stamp(status) -> tuple:
    return status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns


def _hash_stream(stream) -> str:
    return sha256_stream(stream).hexdigest()


def sha256_stream(stream):
    digest = sha256()
    while chunk := stream.read(CHUNK_BYTES):
        digest.update(chunk)
    return digest


def _check_member_stream(source, target, name: str, max_size: int) -> tuple[int, str, object]:
    digest = sha256()
    total = 0
    data = bytearray() if _metadata(name) else None
    if data is not None and max_size > MAX_METADATA_BYTES:
        raise CadError("project_metadata_too_large", f"Managed metadata exceeds the supported size: {name}")
    while chunk := source.read(CHUNK_BYTES):
        total += len(chunk)
        if total > max_size:
            raise CadError("archive_member_changed", f"Project member size changed while reading: {name}")
        if total == len(chunk) and (
            chunk.startswith(b"SQLite format 3\0")
            or (chunk.startswith(b"PK\x03\x04") and b"Document.xml" in chunk[:100])
        ):
            raise CadError("unsupported_project_asset", f"Unsupported database or engine container: {name}")
        if data is not None:
            data.extend(chunk)
        if target is not None:
            target.write(chunk)
        digest.update(chunk)
    return total, digest.hexdigest(), _checked_metadata(data, name) if data is not None else None


def _members(manifest: dict) -> list[Member]:
    if not isinstance(manifest, dict) or manifest.get("format") != ARCHIVE_FORMAT:
        raise CadError("unsupported_archive", "This engineering archive format is unsupported.")
    if set(manifest) != {"format", "project", "members"}:
        raise CadError("invalid_archive", "The archive manifest contains invalid fields.")
    raw = manifest["members"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_MEMBERS:
        raise CadError("invalid_archive", "The archive member manifest has an invalid size.")
    result = []
    for record in raw:
        if (
            not isinstance(record, dict) or set(record) - {"mtime_ns"} != {"path", "size", "sha256"}
            or type(record["size"]) is not int or record["size"] < 0
            or not isinstance(record["sha256"], str) or not _HASH.fullmatch(record["sha256"])
            or "mtime_ns" in record and (type(record["mtime_ns"]) is not int
                                         or not -(2**63) <= record["mtime_ns"] < 2**63)
        ):
            raise CadError("invalid_archive", "An archive member record is invalid.")
        _payload_path(record["path"])
        result.append(Member(record["path"], record["size"], record["sha256"], record.get("mtime_ns")))
    _validate_paths([member.path for member in result])
    return result


MAX_TOTAL_EXTRACTED_BYTES = 16 * 1024 * 1024 * 1024
INCOMPRESSIBLE_SUFFIXES = frozenset({
    ".npz", ".png", ".jpg", ".jpeg", ".webp", ".gif",
    ".mp4", ".m4v", ".webm", ".mov", ".ogv", ".ogg",
    ".gz", ".zip", ".7z", ".zst", ".xz", ".bz2",
})


def _scan_package(path: Path, extraction: Path | None = None) -> dict:
    before = _ordinary(path, file=True)
    with path.open("rb") as read, ZipFile(read) as archive:
        if _stamp(os.fstat(read.fileno())) != _stamp(before):
            raise CadError("archive_member_changed", "The archive changed before it could be read.")
        infos = archive.infolist()
        if not 2 <= len(infos) <= MAX_MEMBERS + 1:
            raise CadError("invalid_archive", "The engineering archive has an invalid number of entries.")
        read.seek(-22, os.SEEK_END)
        end_record = read.read(22)
        if (
            min(info.header_offset for info in infos) != 0 or archive.comment
            or not end_record.startswith(b"PK\x05\x06") or not end_record.endswith(b"\0\0")
        ):
            raise CadError("invalid_archive", "An engineering archive must only contain the project ZIP data.")
        _validate_paths([info.orig_filename for info in infos])
        for info in infos:
            member_type = stat.S_IFMT(info.external_attr >> 16)
            if (
                info.filename != info.orig_filename or info.is_dir() or info.flag_bits & 1
                or member_type not in (0, stat.S_IFREG) or info.external_attr & 0x400
                or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
            ):
                raise CadError("invalid_archive", f"Invalid file entry in archive: {info.filename}")
            if info.filename != MANIFEST:
                _payload_path(info.filename)
        index = {info.filename: info for info in infos}
        manifest_entry = index.pop(MANIFEST, None)
        if manifest_entry is None or manifest_entry.file_size > MAX_MANIFEST_BYTES:
            raise CadError("invalid_archive", "The required archive manifest is missing or too large.")
        with archive.open(manifest_entry) as stream:
            manifest = _parse_json(stream.read(MAX_MANIFEST_BYTES + 1), MANIFEST)
        members = _members(manifest)
        project = _project(manifest["project"])
        if set(index) != {member.path for member in members} or PROJECT_METADATA not in index:
            raise CadError("invalid_archive", "The archive files do not match the manifest.")
        total_declared = sum(member.size for member in members)
        if total_declared > MAX_TOTAL_EXTRACTED_BYTES:
            raise CadError("archive_too_large", "The engineering archive exceeds the maximum supported unpacked size.")
        extracted_total = 0
        for member in members:
            entry = index[member.path]
            if entry.file_size != member.size:
                raise CadError("archive_integrity_failed", f"Archive member size mismatch: {member.path}")
            extracted_total += member.size
            if extracted_total > MAX_TOTAL_EXTRACTED_BYTES:
                raise CadError("archive_too_large", "The engineering archive exceeds the maximum supported unpacked size.")
            with archive.open(entry) as source:
                if extraction is None:
                    size, actual, metadata = _check_member_stream(source, None, member.path, member.size)
                else:
                    path_inside = extraction.joinpath(*member.path.split("/"))
                    path_inside.parent.mkdir(parents=True, exist_ok=True)
                    if os.fspath(path_inside.parent.resolve()) != os.fspath(path_inside.parent):
                        raise CadError("unsafe_archive_path", f"Archive entry resolves through an alias: {member.path}")
                    with path_inside.open("xb") as target:
                        size, actual, metadata = _check_member_stream(source, target, member.path, member.size)
            if size != member.size or actual != member.digest:
                raise CadError("archive_integrity_failed", f"Archive member SHA-256 mismatch: {member.path}")
            if extraction is not None and member.mtime_ns is not None:
                os.utime(path_inside, ns=(member.mtime_ns, member.mtime_ns))
            if member.path == PROJECT_METADATA and metadata != project:
                raise CadError("invalid_project_metadata", "The archive and project descriptor disagree.")
        read.seek(0)
        digest = _hash_stream(read)
        if _stamp(os.fstat(read.fileno())) != _stamp(before) or _stamp(_ordinary(path, file=True)) != _stamp(before):
            raise CadError("archive_member_changed", "The archive changed during validation.")
    return {"project": project, "archive_sha256": digest, "archive_bytes": before.st_size,
            "member_count": len(members), "total_member_bytes": sum(member.size for member in members)}


def _staged_files(root: Path, include_results: bool = True) -> list[tuple[str, Path]]:
    def walk(folder):
        for item in folder.iterdir():
            status = item.lstat()
            if stat.S_ISDIR(status.st_mode):
                _ordinary(item, file=False)
                relative = item.relative_to(root).parts
                if not include_results and item.name.lower() in {"runs", "results"} and (
                    len(relative) == 1 or len(relative) == 3 and relative[0] == "conversations"
                ):
                    continue
                yield from walk(item)
            else:
                _ordinary(item, file=True)
                name = item.relative_to(root).as_posix()
                _payload_path(name)
                yield name, item

    files = sorted(walk(root))
    if not 1 <= len(files) <= MAX_MEMBERS or not any(name == PROJECT_METADATA for name, _ in files):
        raise CadError("invalid_project_metadata", "A portable project needs its root descriptor and a bounded file list.")
    _validate_paths([name for name, _ in files])
    return files


def _make_package(root: Path, temporary: Path, include_results: bool = True) -> None:
    from zipfile import ZipInfo

    files = _staged_files(root, include_results)
    project = None
    members = []
    with temporary.open("wb") as writer:
        with ZipFile(writer, "w", compression=ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
            for name, path in files:
                before = _ordinary(path, file=True)
                zinfo = ZipInfo(name)
                zinfo.compress_type = (
                    ZIP_STORED if path.suffix.lower() in INCOMPRESSIBLE_SUFFIXES else ZIP_DEFLATED
                )
                with path.open("rb") as source, archive.open(zinfo, "w", force_zip64=True) as target:
                    if _stamp(os.fstat(source.fileno())) != _stamp(before):
                        raise CadError("archive_member_changed", f"Staged member changed before reading: {name}")
                    size, digest, metadata = _check_member_stream(source, target, name, before.st_size)
                    if (
                        size != before.st_size or _stamp(os.fstat(source.fileno())) != _stamp(before)
                        or _stamp(_ordinary(path, file=True)) != _stamp(before)
                    ):
                        raise CadError("archive_member_changed", f"Staged member changed while saving: {name}")
                    members.append(Member(name, size, digest, before.st_mtime_ns))
                    if name == PROJECT_METADATA:
                        project = metadata
            manifest = {"format": ARCHIVE_FORMAT, "project": project, "members": [m.record() for m in members]}
            encoded = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(encoded) > MAX_MANIFEST_BYTES:
                raise CadError("invalid_archive", "The archive manifest exceeds the supported size.")
            archive.writestr(MANIFEST, encoded)
        writer.flush()
        os.fsync(writer.fileno())


@contextmanager
def _target_lock(path: Path):
    lock_dir = Path(gettempdir()) / "particraft-project-save-locks"
    lock_dir.mkdir(exist_ok=True)
    _ordinary(lock_dir, file=False)
    key = sha256(os.path.normcase(str(path)).encode("utf-8")).hexdigest()
    lock_path = lock_dir / key
    _ordinary(lock_path, file=True, missing=True)
    with lock_path.open("a+b") as file:
        try:
            file.seek(0)
            if os.name == "nt":
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise CadError("archive_busy", "Another save owns this engineering archive.") from None
        yield


def _destination_matches(path: Path, expected: str | None, *, allow_overwrite: bool = False) -> None:
    current = _ordinary(path, file=True, missing=True)
    if expected is None:
        if current is not None and not allow_overwrite:
            raise CadError("archive_exists", "The destination exists. A current archive SHA-256 is required.")
        return
    if current is None:
        raise CadError("archive_conflict", "The previous engineering archive was removed.")
    with path.open("rb") as source:
        digest = _hash_stream(source)
        if (
            digest != expected or _stamp(os.fstat(source.fileno())) != _stamp(current)
            or _stamp(_ordinary(path, file=True)) != _stamp(current)
        ):
            raise CadError("archive_conflict", "The engineering archive changed after it was opened.")


def write_project(
    staged_directory: str | Path,
    destination: str | Path,
    expected: str | None = None,
    *,
    allow_overwrite: bool = False,
    include_results: bool = True,
) -> dict:
    source = _absolute(staged_directory)
    _ordinary(source, file=False)
    target = _absolute(destination)
    if target.suffix.lower() != ".pac" or target.is_relative_to(source):
        raise CadError("invalid_archive_destination", "Save the .pac file outside the staged project directory.")
    if expected is not None and (not isinstance(expected, str) or not _HASH.fullmatch(expected)):
        raise CadError("invalid_archive_destination", "The expected archive SHA-256 must be 64 lowercase hex characters.")
    with _target_lock(target):
        _destination_matches(target, expected, allow_overwrite=allow_overwrite)
        with NamedTemporaryFile(dir=target.parent, prefix=".particraft-save-", suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
        try:
            _make_package(source, temporary, include_results)
            summary = _scan_package(temporary)
            _destination_matches(target, expected, allow_overwrite=allow_overwrite)
            if expected is not None or allow_overwrite:
                os.replace(temporary, target)
            elif os.name == "nt":
                os.rename(temporary, target)
            else:
                os.link(temporary, target)
        except FileExistsError:
            raise CadError("archive_conflict", "The engineering archive appeared during the save.") from None
        finally:
            temporary.unlink(missing_ok=True)
    return summary


def inspect_project(source: str | Path) -> dict:
    path = _absolute(source)
    if path.suffix.lower() not in {".pac", ".particraft"}:
        raise CadError("unsupported_archive", "Choose a .pac archive.")
    return _scan_package(path)


def extract_project(source: str | Path, destination: str | Path) -> dict:
    path = _absolute(source)
    if path.suffix.lower() not in {".pac", ".particraft"}:
        raise CadError("unsupported_archive", "Choose a .pac archive.")
    target = _absolute(destination)
    original = _ordinary(target, file=False)
    if any(target.iterdir()):
        raise CadError("invalid_archive_destination", "Extraction needs an empty staging directory.")
    with TemporaryDirectory(dir=target.parent, prefix=".particraft-extract-") as staging:
        folder = Path(staging).resolve()
        if folder.parent != target.parent.resolve():
            raise CadError("invalid_archive_destination", "The extraction staging directory escaped its parent.")
        summary = _scan_package(path, folder)
        if _stamp(_ordinary(target, file=False)) != _stamp(original) or any(target.iterdir()):
            raise CadError("archive_conflict", "The staging destination changed during extraction.")
        target.rmdir()
        try:
            os.rename(folder, target)
        except OSError:
            target.mkdir(exist_ok=True)
            raise
    return summary


def main() -> None:
    parser = ArgumentParser(description="PartiCraft engineering archive")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("inspect").add_argument("source")
    write = sub.add_parser("write")
    write.add_argument("source")
    write.add_argument("destination")
    write.add_argument("--expected-sha256")
    write.add_argument("--allow-overwrite", action="store_true")
    write.add_argument("--without-results", action="store_true")
    extract = sub.add_parser("extract")
    extract.add_argument("source")
    extract.add_argument("destination")
    options = parser.parse_args()
    try:
        if options.action == "inspect":
            result = inspect_project(options.source)
        elif options.action == "write":
            result = write_project(
                options.source,
                options.destination,
                options.expected_sha256,
                allow_overwrite=bool(options.allow_overwrite),
                include_results=not options.without_results,
            )
        else:
            result = extract_project(options.source, options.destination)
        response = {"ok": True, "result": result}
    except CadError as error:
        response = {"ok": False, "error": {"code": error.code, "message": str(error)}}
    except (BadZipFile, NotImplementedError, EOFError, UnicodeError, zlib.error):
        response = {"ok": False, "error": {"code": "invalid_archive", "message": "The engineering archive is damaged."}}
    except OSError:
        response = {"ok": False, "error": {"code": "archive_io_failed", "message": "The archive could not be read or saved."}}
    sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")


if __name__ == "__main__":
    main()
