"""Transfer project-scoped conversation records without exporting the Agent database."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
from urllib.parse import quote, unquote

from .store import SessionStore


VERSION = 1
PORTABLE_NAME = "portable-sessions.json"
PROJECT_PATH = "particraft-project:///"
LITERAL_PATH = "particraft-literal:///"
CONVERSATION_PREFIX = "对话-"
PUBLIC_METADATA = {"projectId", "userSetName", "archivedAt"}
PUBLIC_EVENTS = {"user_message_chunk", "agent_message_chunk", "tool_call", "tool_call_update", "session_info_update"}


class ProjectSessionError(Exception):
    """A project archive or session binding cannot be safely applied."""


def exists_without_link(path: Path) -> bool:
    try:
        properties = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(properties.st_mode) or (
        getattr(properties, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ProjectSessionError("Project session metadata cannot use a link")
    return True


def read_object(path: Path) -> dict:
    try:
        parsed = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as error:
        raise ProjectSessionError("Project session metadata is missing or invalid") from error
    if not isinstance(parsed, dict):
        raise ProjectSessionError("Project session metadata must be an object")
    return parsed


def bindings(root: Path) -> dict[str, str]:
    directory = root / "conversations"
    if not exists_without_link(directory):
        return {}
    result = {}
    seen_ids = set()
    for conversation in sorted(directory.iterdir()):
        if not conversation.name.startswith(CONVERSATION_PREFIX):
            continue
        exists_without_link(conversation)
        manifest = conversation / "conversation.json"
        if not exists_without_link(manifest):
            continue
        meta = read_object(manifest)
        seed, session_id = meta.get("seed"), meta.get("sessionId")
        if not isinstance(seed, str) or not seed or conversation.name != CONVERSATION_PREFIX + seed:
            raise ProjectSessionError("A project conversation seed does not match its directory")
        if session_id is None:
            continue
        if not isinstance(session_id, str) or not session_id.strip() or session_id in seen_ids:
            raise ProjectSessionError("Project conversation session IDs must be distinct and nonempty")
        result[seed] = session_id
        seen_ids.add(session_id)
    return result


def project_id(root: Path) -> str | None:
    descriptor = root / "particraft-project.json"
    if not exists_without_link(descriptor):
        return None
    identity = read_object(descriptor).get("project_id")
    if not isinstance(identity, str) or not identity.strip():
        raise ProjectSessionError("The project descriptor is missing a project ID")
    return identity


def portable_snapshot(root: Path) -> Path:
    folder = root / ".particraft"
    exists_without_link(folder)
    snapshot = folder / PORTABLE_NAME
    exists_without_link(snapshot)
    return snapshot


def conversation_path(seed: str) -> str:
    return f"conversations/{CONVERSATION_PREFIX}{seed}"


def public_message(message: dict) -> dict:
    result = {key: message[key] for key in ("role", "content", "tool_call_id") if key in message}
    # Keep message anchors for edit/fork and public model labels for replay.
    if isinstance(message.get("_message_id"), str):
        result["_message_id"] = message["_message_id"]
    if type(message.get("_created")) is int:
        result["_created"] = message["_created"]
    inference = message.get("_inference")
    if isinstance(inference, dict):
        result["_inference"] = {
            key: inference[key] for key in ("provider", "requestedModel", "resolvedModel", "thinkingEffort")
            if isinstance(inference.get(key), str)
        }
    images = message.get("_images")
    if isinstance(images, list):
        result["_images"] = [
            {key: image[key] for key in ("mimeType", "data", "sourcePath") if isinstance(image.get(key), str)}
            for image in images if isinstance(image, dict) and isinstance(image.get("data"), str)
            and isinstance(image.get("mimeType"), str) and image["mimeType"].startswith("image/")
        ]
    if "tool_calls" not in message:
        return result
    calls = message["tool_calls"]
    if message["role"] != "assistant" or not isinstance(calls, list):
        raise ProjectSessionError("Invalid project session tool calls")
    result["tool_calls"] = []
    for call in calls:
        function = call.get("function") if isinstance(call, dict) else None
        if (not isinstance(function, dict) or not isinstance(call.get("id"), str) or
                call.get("type") != "function" or any(not isinstance(function.get(item), str)
                                                      for item in ("name", "arguments"))):
            raise ProjectSessionError("Invalid project session tool call")
        result["tool_calls"].append({"id": call["id"], "type": "function",
                                     "function": {key: function[key] for key in ("name", "arguments")}})
    return result


def unbound_record(value: object, session_id: str) -> dict:
    if not isinstance(value, dict) or value.get("id") != session_id:
        raise ProjectSessionError("A project session does not match its conversation ID")
    if any(not isinstance(value.get(field), str) for field in ("title", "created_at", "updated_at")):
        raise ProjectSessionError("A project session is missing its title or timestamps")
    metadata, messages, history = (value.get(field) for field in ("metadata", "messages", "history"))
    if not isinstance(metadata, dict):
        raise ProjectSessionError("Invalid project session metadata")
    if not isinstance(messages, list) or any(
        not isinstance(message, dict) or message.get("role") not in ("user", "assistant", "tool")
        for message in messages
    ):
        raise ProjectSessionError("Invalid project session messages")
    if not isinstance(history, list) or any(
        not isinstance(event, dict) or event.get("sessionUpdate") not in PUBLIC_EVENTS for event in history
    ):
        raise ProjectSessionError("Invalid project session history")
    return {
        "id": session_id,
        "title": value["title"],
        "created_at": value["created_at"],
        "updated_at": value["updated_at"],
        "metadata": {key: entry for key, entry in metadata.items() if key in PUBLIC_METADATA},
        "messages": [public_message(message) for message in messages],
        "history": history,
    }


def encode_path(value: str, root: Path) -> str:
    if value.startswith((PROJECT_PATH, LITERAL_PATH)):
        return LITERAL_PATH + value
    if not Path(value).is_absolute() or any(ord(char) < 32 for char in value):
        return value
    try:
        relative = Path(value).relative_to(root)
    except ValueError:
        return value
    if ".." in relative.parts:
        raise ProjectSessionError("A project session path escapes the project directory")
    return PROJECT_PATH + "/".join(quote(part, safe="") for part in relative.parts)


def decode_path(value: str, root: Path) -> str:
    if value.startswith(LITERAL_PATH):
        return value[len(LITERAL_PATH):]
    if not value.startswith(PROJECT_PATH):
        return value
    relative = value[len(PROJECT_PATH):]
    parts = [unquote(part, errors="strict") for part in relative.split("/")] if relative else []
    if any(not part or part in {".", ".."} or any(char in part for char in '/\\:')
           or any(ord(char) < 32 for char in part) for part in parts):
        raise ProjectSessionError("A portable session path escapes the project directory")
    return str(root.joinpath(*parts))


def convert(value, resolve_path, change_id: tuple[str, str] = ("", "")):
    if isinstance(value, list):
        return [convert(item, resolve_path, change_id) for item in value]
    if isinstance(value, dict):
        return {
            key: change_id[1] if key in {"sessionId", "session_id"} and item == change_id[0] else
            convert(item, resolve_path, change_id)
            for key, item in value.items()
        }
    return resolve_path(value) if isinstance(value, str) else value


def convert_record(record: dict, resolve_path, change_id: tuple[str, str] = ("", "")):
    result = convert(record, resolve_path, change_id)
    for message in result["messages"]:
        if message["role"] == "tool":
            normalize_json_field(message, "content", resolve_path, change_id)
        for call in message.get("tool_calls") or []:
            normalize_json_field(call["function"], "arguments", resolve_path, change_id)
    return result


def normalize_json_field(fields: dict, key: str, resolve_path, change_id: tuple[str, str]):
    try:
        value = json.loads(fields[key])
    except (KeyError, ValueError, TypeError):
        # Preserve the original text of an invalid call for its diagnostic.
        return
    fields[key] = json.dumps(convert(value, resolve_path, change_id), ensure_ascii=False, allow_nan=False)


def export_sessions(state: Path, live: Path, staged: Path) -> int:
    if live == staged:
        raise ProjectSessionError("The project archive requires a separate staging directory")
    destination = portable_snapshot(staged)
    staged_ids = bindings(staged)
    if not staged_ids:
        destination.unlink(missing_ok=True)
        return 0
    live_ids = bindings(live)
    staged_project = project_id(staged)
    database = state / "sessions.sqlite3"
    if not exists_without_link(database):
        raise ProjectSessionError("The Agent store is missing for a bound project conversation")
    rows = []
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=15.0)) as connection, connection:
        connection.execute("PRAGMA busy_timeout = 15000")
        connection.execute("BEGIN")
        for seed, target_id in staged_ids.items():
            source_id = live_ids.get(seed)
            if source_id is None:
                raise ProjectSessionError("A staged conversation has no matching live session")
            row = connection.execute("SELECT payload FROM conversations WHERE id = ?", (source_id,)).fetchone()
            if not row:
                raise ProjectSessionError("A project conversation session is missing from the Agent store")
            stored = json.loads(row[0])
            relative = conversation_path(seed)
            cwd = stored.get("cwd")
            if not isinstance(cwd, str) or not Path(cwd).is_absolute() or Path(cwd).resolve() != live / relative:
                raise ProjectSessionError("A project conversation session belongs to another working directory")
            record = convert_record(unbound_record(stored, source_id), lambda value: encode_path(value, live),
                                    (source_id, target_id))
            record.update(id=target_id, cwd=relative)
            if staged_project is not None:
                record["metadata"]["projectId"] = staged_project
            rows.append({"seed": seed, "record": record})
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=destination.parent, delete=False) as output:
        temporary = Path(output.name)
    try:
        temporary.write_text(json.dumps({"version": VERSION, "sessions": rows}, ensure_ascii=False, allow_nan=False),
                             encoding="utf-8")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return len(rows)


def import_sessions(state: Path, mounted: Path, *, temporary_id: str | None = None) -> int:
    source = portable_snapshot(mounted)
    if not source.is_file():
        return 0
    snapshot = read_object(source)
    rows = snapshot.get("sessions")
    if type(snapshot.get("version")) is not int or snapshot["version"] != VERSION or not isinstance(rows, list):
        raise ProjectSessionError("Unsupported portable project session format")
    if temporary_id is not None and (not temporary_id or len(rows) != 1):
        raise ProjectSessionError("Expected a single conversation")
    if not rows:
        return 0
    mounted_ids = bindings(mounted)
    mounted_project = project_id(mounted)
    records = {}
    for row in rows:
        seed = row.get("seed") if isinstance(row, dict) else None
        session_id = mounted_ids.get(seed) if isinstance(seed, str) else None
        if session_id is None or session_id in records:
            raise ProjectSessionError("Portable project sessions must match distinct mounted conversations")
        stored = row.get("record")
        record = unbound_record(stored, session_id)
        relative = conversation_path(seed)
        if stored.get("cwd") != relative:
            raise ProjectSessionError("A portable project session has a mismatched working directory")
        target_id = temporary_id or session_id
        record = convert_record(record, lambda value: decode_path(value, mounted), (session_id, target_id))
        record["id"] = target_id
        if temporary_id:
            record["metadata"].pop("archivedAt", None)
        record["cwd"] = str(mounted / relative)
        if mounted_project is not None:
            record["metadata"]["projectId"] = mounted_project
        records[session_id] = record
    if set(records) != set(mounted_ids.values()):
        raise ProjectSessionError("Portable project sessions do not cover all bound conversations")
    exists_without_link(state / "sessions.sqlite3")
    store = SessionStore(state)
    added = 0
    with closing(store._connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        for record in records.values():
            session_id = record["id"]
            current = connection.execute("SELECT payload FROM conversations WHERE id = ?", (session_id,)).fetchone()
            if current is not None:
                cwd = json.loads(current[0]).get("cwd")
                if not isinstance(cwd, str) or not Path(cwd).is_absolute() or Path(cwd).resolve() != Path(record["cwd"]):
                    raise ProjectSessionError("A project session ID is already bound to another working directory")
                continue
            connection.execute(
                "INSERT INTO conversations "
                "(id, version, updated_at, payload, cwd, title, created_at, message_count, metadata_json) "
                "VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, record["updated_at"], json.dumps(record, ensure_ascii=False, allow_nan=False),
                 *store._summary_fields(record)),
            )
            added += 1
    return added


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export")
    export.add_argument("state", type=Path)
    export.add_argument("live", type=Path)
    export.add_argument("staged", type=Path)
    restore = commands.add_parser("import")
    restore.add_argument("state", type=Path)
    restore.add_argument("mounted", type=Path)
    restore.add_argument("--temporary-id")
    args = parser.parse_args()
    try:
        if args.command == "export":
            count = export_sessions(args.state, args.live.resolve(strict=True), args.staged.resolve(strict=True))
        else:
            count = import_sessions(args.state, args.mounted.resolve(strict=True), temporary_id=args.temporary_id)
    except ProjectSessionError as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        print(json.dumps({"error": "Project session data could not be read or written"}), file=sys.stderr)
        return 1
    print(json.dumps({"count": count}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
