"""Persistent Agent records and an import boundary for legacy transcripts."""

from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import secrets
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import NamedTuple
import sqlite3


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class StoreConflict(Exception):
    """The persisted version changed while the session was open."""


class _HistoryAnchor(NamedTuple):
    epoch: str | list
    origin: int
    length: int | None = None
    digest: str | None = None
    start: int = 0
    count: int = 0
    tail_chars: int | None = None


def _anchor(raw, version, updated):
    # Writers unaware of the anchor table invalidate the previous mapping.
    if raw:
        anchor = json.loads(raw)
        if anchor[:2] == [version, updated]:
            return _HistoryAnchor(*anchor[2:])
    return _HistoryAnchor([version, updated], 0)


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _stream_text(entry):
    if isinstance(entry, dict) and entry.get("sessionUpdate") == "agent_message_chunk":
        content = entry.get("content")
        if isinstance(content, dict) and content.get("type") == "text" and isinstance(content.get("text"), str):
            return content["text"]


def _history_digest(previous, entries, data):
    """Hash the shared prefix once, branching only for a streamed final message."""
    length = previous.length
    if length is None or length > len(data):
        return False, hashlib.sha256(data).hexdigest()

    boundary = length
    suffix = b""
    if previous.tail_chars is not None and len(entries) >= previous.count:
        tail = entries[previous.count - 1]
        text = _stream_text(tail)
        if text is not None and len(text) > previous.tail_chars:
            old = dict(tail, content=dict(tail["content"], text=text[:previous.tail_chars]))
            suffix = _encode(old).encode()
            boundary -= len(suffix)
            current = _encode(tail).encode()
            if boundary < 1 or data[boundary:boundary + len(current)] != current:
                return False, hashlib.sha256(data).hexdigest()
    if not suffix and length != len(data) and data[length:length+2] != b", ":
        return False, hashlib.sha256(data).hexdigest()
    digest = hashlib.sha256(data[:boundary])
    check = digest.copy()
    check.update(suffix)
    digest.update(data[boundary:])
    return check.hexdigest() == previous.digest, digest.hexdigest()


def _history_payload(connection, session_id, version, record):
    """Carry a signed coordinate system forward only across exact prefix extensions."""

    if not isinstance(record.get("history"), list):
        return _encode(record), None
    # Serialize each field once. Keep the array last so nested metadata keys
    # cannot be mistaken for its start, even with non-ASCII model context.
    prefix = (_encode({k: v for k, v in record.items() if k != "history"})[:-1] + ', "history": ').encode()
    entries = record["history"]
    history = _encode(entries).encode()
    data = memoryview(history)[:-1]  # Exclude the array closer so appends preserve the prefix.
    start = len(prefix)
    previous = _HistoryAnchor("", start)
    if version:
        row = connection.execute(
            "SELECT a.anchor, c.updated_at FROM conversations c "
            "LEFT JOIN history_anchors a ON a.session_id=c.id WHERE c.id=? AND c.version=?",
            (session_id, version),
        ).fetchone()
        if row:
            previous = _anchor(row[0], version, row[1])
            if previous.length is None:
                # One-time upgrade on first edit of an old database. Only rebase
                # byte offsets if the original serializer can be reproduced exactly.
                legacy = connection.execute(
                    "SELECT payload FROM conversations WHERE id=? AND version=?", (session_id, version)
                ).fetchone()
                if not legacy:
                    raise StoreConflict("The session changed in another window. Reopen it before editing.")
                raw = legacy[0]
                old = json.loads(raw)
                if isinstance(old.get("history"), list) and _encode(old) == raw:
                    preceding = dict(list(old.items())[:list(old).index("history")])
                    header = (_encode(preceding)[:-1] + ", " if preceding else "{") + '"history": '
                    base = len(header.encode())
                    prior = _encode(old["history"])[:-1].encode()
                    items = old["history"]
                    tail = _stream_text(items[-1]) if items else None
                    previous = _HistoryAnchor(previous.epoch, base, len(prior), hashlib.sha256(prior).hexdigest(),
                                              base, len(items), len(tail) if tail is not None else None)
    extends, digest = _history_digest(previous, entries, data)
    epoch, origin = (previous.epoch, previous.origin) if extends else (secrets.token_hex(16), start)
    text = _stream_text(entries[-1]) if entries else None
    anchor = _HistoryAnchor(epoch, origin, len(data), digest,
                            start, len(entries), len(text) if text is not None else None)
    return b"".join((prefix, history, b"}")), _encode([version + 1, record["updated_at"], *anchor])


class SessionStore:
    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15.0)
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.cursor_key = secrets.token_bytes(32)
        self.path = directory / "sessions.sqlite3"
        with closing(self._connect()) as connection, connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    cwd TEXT,
                    title TEXT,
                    created_at TEXT,
                    message_count INTEGER,
                    metadata_json TEXT
                )
            """)
            self._ensure_summary_columns(connection)
            # Keep cursor checks off the payload overflow pages, including on UPDATE.
            connection.execute(
                "CREATE TABLE IF NOT EXISTS history_anchors "
                "(session_id TEXT PRIMARY KEY, anchor TEXT) WITHOUT ROWID"
            )
            connection.execute("CREATE TABLE IF NOT EXISTS migrated_sources (source TEXT PRIMARY KEY)")
            connection.execute("CREATE TABLE IF NOT EXISTS preferences (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS usage_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    model TEXT,
                    provider TEXT,
                    created_timestamp INTEGER NOT NULL,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    cost_source TEXT
                )
            """)
            self._ensure_usage_ledger_columns(connection)
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_usage_ledger_created ON usage_ledger(created_timestamp)"
            )
            self._backfill_usage_ledger(connection)

    @staticmethod
    def _ensure_usage_ledger_columns(connection: sqlite3.Connection) -> None:
        existing = {row[1] for row in connection.execute("PRAGMA table_info(usage_ledger)")}
        for col_name, col_type in (
            ("user_action_id", "TEXT"),
            ("model_turn_id", "TEXT"),
            ("attempt_id", "TEXT"),
            ("trigger_reason", "TEXT"),
            ("seg1_system_bytes", "INTEGER NOT NULL DEFAULT 0"),
            ("seg2_tools_bytes", "INTEGER NOT NULL DEFAULT 0"),
            ("seg3_folded_bytes", "INTEGER NOT NULL DEFAULT 0"),
            ("seg4_snapshot_bytes", "INTEGER NOT NULL DEFAULT 0"),
            ("seg5_active_bytes", "INTEGER NOT NULL DEFAULT 0"),
            ("image_count", "INTEGER NOT NULL DEFAULT 0"),
            ("est_input_tokens", "INTEGER"),
            ("cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
            ("cache_write_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col_name not in existing:
                connection.execute(f"ALTER TABLE usage_ledger ADD COLUMN {col_name} {col_type}")

    @staticmethod
    def _ensure_summary_columns(connection: sqlite3.Connection) -> None:
        existing = {row[1] for row in connection.execute("PRAGMA table_info(conversations)")}
        for col_name, col_type in (
            ("cwd", "TEXT"),
            ("title", "TEXT"),
            ("created_at", "TEXT"),
            ("message_count", "INTEGER"),
            ("metadata_json", "TEXT"),
        ):
            if col_name not in existing:
                connection.execute(f"ALTER TABLE conversations ADD COLUMN {col_name} {col_type}")
        connection.execute(
            """
            UPDATE conversations
            SET
                cwd = COALESCE(json_extract(payload, '$.cwd'), ''),
                title = COALESCE(json_extract(payload, '$.title'), ''),
                created_at = COALESCE(json_extract(payload, '$.created_at'), updated_at),
                message_count = COALESCE(json_array_length(payload, '$.messages'), 0),
                metadata_json = COALESCE(json_extract(payload, '$.metadata'), '{}')
            WHERE cwd IS NULL OR title IS NULL OR created_at IS NULL
               OR message_count IS NULL OR metadata_json IS NULL
            """
        )

    @staticmethod
    def _summary_fields(record: dict) -> tuple[str, str, str, int, str]:
        cwd = str(record.get("cwd") or "")
        title = str(record.get("title") or "")
        created_at = str(record.get("created_at") or record.get("updated_at") or "")
        messages = record.get("messages")
        message_count = len(messages) if isinstance(messages, list) else int(record.get("message_count") or 0)
        metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
        metadata_json = json.dumps(metadata, ensure_ascii=False, allow_nan=False)
        return cwd, title, created_at, message_count, metadata_json

    def is_current(self, session_id: str, version: int) -> bool:
        with closing(self._connect()) as connection:
            return connection.execute(
                "SELECT 1 FROM conversations WHERE id = ? AND version = ?", (session_id, version)
            ).fetchone() is not None

    @contextmanager
    def snapshot(self, session_id: str):
        """Keep summary, cursor validation and incremental blob reads on one WAL snapshot."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT id, cwd, title, created_at, updated_at, message_count, metadata_json, rowid, version, "
                "(SELECT anchor FROM history_anchors WHERE session_id=conversations.id) "
                "FROM conversations WHERE id = ?", (session_id,),
            ).fetchone()
            if not row:
                yield None
                return
            anchor = _anchor(row[9], row[8], row[4])
            yield self._summary(row), db, row[7], row[8], anchor

    def read(self, session_id: str) -> tuple[int, dict] | None:
        with closing(self._connect()) as connection:
            record = connection.execute(
                "SELECT version, payload FROM conversations WHERE id = ?", (session_id,),
            ).fetchone()
        return (record[0], json.loads(record[1])) if record else None

    def write(self, session_id: str, version: int, record: dict) -> int:
        updated_at = record["updated_at"]
        cwd, title, created_at, message_count, metadata_json = self._summary_fields(record)
        with closing(self._connect()) as connection, connection:
            payload, anchor = _history_payload(connection, session_id, version, record)
            if version == 0:
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO conversations "
                    "(id, version, updated_at, payload, cwd, title, created_at, message_count, metadata_json) "
                    "VALUES (?, 1, ?, CAST(? AS TEXT), ?, ?, ?, ?, ?)",
                    (session_id, updated_at, payload, cwd, title, created_at, message_count, metadata_json),
                )
            else:
                cursor = connection.execute(
                    "UPDATE conversations SET version = version + 1, updated_at = ?, payload = CAST(? AS TEXT), "
                    "cwd = ?, title = ?, created_at = ?, message_count = ?, metadata_json = ? "
                    "WHERE id = ? AND version = ?",
                    (updated_at, payload, cwd, title, created_at, message_count, metadata_json, session_id, version),
                )
            if cursor.rowcount != 1:
                raise StoreConflict("The session changed in another window. Reopen it before editing.")
            connection.execute("INSERT OR REPLACE INTO history_anchors VALUES (?, ?)", (session_id, anchor))
        return version + 1

    def list(self) -> list[dict]:
        with closing(self._connect()) as connection:
            return [json.loads(record[0]) for record in connection.execute(
                "SELECT payload FROM conversations ORDER BY updated_at DESC, id",
            )]

    def list_summaries(self, *, cwd: str | None = None, query: str | None = None) -> list[dict]:
        """Return lightweight session summaries without reading or deserializing messages/history JSON."""
        sql = (
            "SELECT id, cwd, title, created_at, updated_at, message_count, metadata_json "
            "FROM conversations"
        )
        params: list[object] = []
        if cwd is not None:
            sql += " WHERE cwd = ?"
            params.append(cwd)
        sql += " ORDER BY updated_at DESC, id"
        summaries: list[dict] = []
        with closing(self._connect()) as connection:
            for row in connection.execute(sql, params):
                title = row[2] or ""
                if query and query.casefold() not in title.casefold():
                    continue
                summaries.append(self._summary(row))
        return summaries

    @staticmethod
    def _summary(row):
        try:
            meta = json.loads(row[6] or "{}")
        except (TypeError, ValueError):
            meta = {}
        return dict(id=row[0], cwd=row[1] or "", title=row[2] or "",
                    created_at=row[3] or row[4], updated_at=row[4],
                    message_count=int(row[5] or 0), metadata=meta if isinstance(meta, dict) else {})

    def delete(self, session_id: str, version: int):
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute("DELETE FROM conversations WHERE id = ? AND version = ?", (session_id, version))
            if cursor.rowcount != 1:
                raise StoreConflict("The session changed in another window. Reopen it before deleting.")
            connection.execute("DELETE FROM history_anchors WHERE session_id=?", (session_id,))

    def preferences(self) -> dict:
        with closing(self._connect()) as connection:
            return {key: json.loads(value) for key, value in connection.execute("SELECT key, value FROM preferences")}

    def set_preference(self, key: str, value):
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT INTO preferences VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    def remove_preference(self, key: str):
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM preferences WHERE key = ?", (key,))

    def record_usage(
        self,
        session_id: str,
        *,
        model: str | None,
        provider: str | None,
        created_timestamp: int,
        usage: dict | None,
        user_action_id: str | None = None,
        model_turn_id: str | None = None,
        attempt_id: str | None = None,
        trigger_reason: str | None = None,
        segments: dict | None = None,
        cost_source: str | None = None,
    ) -> None:
        usage_dict = usage if isinstance(usage, dict) else {}
        seg = segments if isinstance(segments, dict) else {}

        def _nn_int(val: object, default: int = 0) -> int:
            return int(val) if isinstance(val, int) and not isinstance(val, bool) and val >= 0 else default

        def _opt_nn_int(val: object) -> int | None:
            return int(val) if isinstance(val, int) and not isinstance(val, bool) and val >= 0 else None

        in_val = _nn_int(usage_dict.get("inputTokens"))
        out_val = _nn_int(usage_dict.get("outputTokens"))
        raw_tot = _opt_nn_int(usage_dict.get("totalTokens"))
        tot_val = raw_tot if raw_tot is not None else in_val + out_val
        cache_read = _nn_int(usage_dict.get("cacheReadTokens"))
        cache_write = _nn_int(usage_dict.get("cacheWriteTokens"))
        est_input = _opt_nn_int(seg.get("est_input_tokens"))

        has_provider_usage = raw_tot is not None or any(
            _opt_nn_int(usage_dict.get(key)) is not None for key in ("inputTokens", "outputTokens")
        ) or cache_read > 0 or cache_write > 0
        has_structured_meta = bool(trigger_reason or attempt_id or model_turn_id or est_input is not None)
        if not has_provider_usage and not has_structured_meta:
            return

        resolved_cost_source = cost_source
        if not resolved_cost_source:
            if has_provider_usage:
                resolved_cost_source = "provider_reported"
            elif est_input is not None:
                resolved_cost_source = "estimated"
            else:
                resolved_cost_source = "unknown"

        ts = int(created_timestamp) if isinstance(created_timestamp, (int, float)) and created_timestamp > 0 else int(datetime.now(timezone.utc).timestamp())
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT INTO usage_ledger ("
                "session_id, model, provider, created_timestamp, input_tokens, output_tokens, total_tokens, cost_source, "
                "user_action_id, model_turn_id, attempt_id, trigger_reason, "
                "seg1_system_bytes, seg2_tools_bytes, seg3_folded_bytes, seg4_snapshot_bytes, seg5_active_bytes, "
                "image_count, est_input_tokens, cache_read_tokens, cache_write_tokens"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    model or None,
                    provider or None,
                    ts,
                    in_val,
                    out_val,
                    tot_val,
                    resolved_cost_source,
                    user_action_id or None,
                    model_turn_id or None,
                    attempt_id or None,
                    trigger_reason or None,
                    _nn_int(seg.get("seg1_system_bytes")),
                    _nn_int(seg.get("seg2_tools_bytes")),
                    _nn_int(seg.get("seg3_folded_bytes")),
                    _nn_int(seg.get("seg4_snapshot_bytes")),
                    _nn_int(seg.get("seg5_active_bytes")),
                    _nn_int(seg.get("image_count")),
                    est_input,
                    cache_read,
                    cache_write,
                ),
            )

    def summarize_provider_windows(self, provider: str, windows_seconds: tuple[int, ...] = (18000, 604800),
                                   *, now_ts: int | None = None) -> list[dict]:
        now = int(datetime.now(timezone.utc).timestamp()) if now_ts is None else now_ts
        sql = """SELECT ? AS seconds, COALESCE(SUM(total_tokens), 0) AS totalTokens,
                        COALESCE(SUM(MAX(0, input_tokens - cache_read_tokens)), 0) AS uncachedInputTokens,
                        COALESCE(SUM(output_tokens), 0) AS outputTokens, COUNT(*) AS requests
                 FROM usage_ledger WHERE provider = ? AND created_timestamp >= ?"""
        with closing(self._connect()) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(connection.execute(sql, (sec, provider, now - sec)).fetchone())
                    for sec in sorted(windows_seconds)]

    def list_usage_records(self, session_id: str | None = None, *, limit: int = 500) -> list[dict]:
        """Return privacy-safe ai_request telemetry rows matching contracts/host_public/telemetry_record.schema.json."""
        sql = (
            "SELECT session_id, user_action_id, model_turn_id, attempt_id, trigger_reason, "
            "provider, model, created_timestamp, "
            "seg1_system_bytes, seg2_tools_bytes, seg3_folded_bytes, seg4_snapshot_bytes, seg5_active_bytes, "
            "image_count, est_input_tokens, input_tokens, cache_read_tokens, cache_write_tokens, "
            "output_tokens, total_tokens, cost_source "
            "FROM usage_ledger"
        )
        params: list[object] = []
        if session_id is not None:
            sql += " WHERE session_id = ?"
            params.append(session_id)
        sql += " ORDER BY id ASC LIMIT ?"
        params.append(max(1, int(limit)))
        records: list[dict] = []
        valid_cost = {"provider_reported", "estimated", "mixed", "unknown"}
        with closing(self._connect()) as connection:
            for row in connection.execute(sql, params):
                raw_cost = row[20]
                if raw_cost == "live" or raw_cost == "backfill":
                    mapped_cost = "provider_reported" if (row[19] or 0) > 0 else "unknown"
                elif raw_cost in valid_cost:
                    mapped_cost = raw_cost
                else:
                    mapped_cost = "unknown"
                in_tok_row = int(row[15] or 0)
                cache_read_row = int(row[16] or 0)
                records.append({
                    "record_type": "ai_request",
                    "session_id": row[0],
                    "user_action_id": row[1],
                    "model_turn_id": row[2],
                    "attempt_id": row[3],
                    "trigger_reason": row[4] or "new_turn",
                    "provider": row[5] or "",
                    "model": row[6] or "",
                    "created_timestamp": int(row[7] or 0),
                    "seg1_system_bytes": int(row[8] or 0),
                    "seg2_tools_bytes": int(row[9] or 0),
                    "seg3_folded_bytes": int(row[10] or 0),
                    "seg4_snapshot_bytes": int(row[11] or 0),
                    "seg5_active_bytes": int(row[12] or 0),
                    "image_count": int(row[13] or 0),
                    "est_input_tokens": row[14],
                    "input_tokens": in_tok_row,
                    "uncached_input_tokens": max(0, in_tok_row - cache_read_row),
                    "cache_read_tokens": cache_read_row,
                    "cache_write_tokens": int(row[17] or 0),
                    "output_tokens": int(row[18] or 0),
                    "total_tokens": int(row[19] or 0),
                    "cost_source": mapped_cost,
                })
        return records

    def _backfill_usage_ledger(self, connection: sqlite3.Connection) -> None:
        marker = "usage_ledger_backfill_v1"
        if connection.execute("SELECT 1 FROM migrated_sources WHERE source = ?", (marker,)).fetchone():
            return
        rows = connection.execute("SELECT id, payload FROM conversations").fetchall()
        inserted: list[tuple] = []
        for session_id, raw_payload in rows:
            try:
                rec = json.loads(raw_payload)
            except Exception:
                continue
            meta = rec.get("metadata") if isinstance(rec.get("metadata"), dict) else {}
            fallback_model = meta.get("modelId") if isinstance(meta.get("modelId"), str) else None
            fallback_provider = meta.get("providerId") if isinstance(meta.get("providerId"), str) else None
            fallback_ts = 0
            for key in ("updated_at", "created_at"):
                raw_dt = rec.get(key)
                if isinstance(raw_dt, str) and raw_dt:
                    try:
                        fallback_ts = int(datetime.fromisoformat(raw_dt.replace("Z", "+00:00")).timestamp())
                        break
                    except Exception:
                        pass
            for update in rec.get("history") or ():
                if not isinstance(update, dict):
                    continue
                umeta = update.get("_meta")
                if not isinstance(umeta, dict):
                    continue
                ext_meta = umeta.get("particraft") if isinstance(umeta.get("particraft"), dict) else {}
                usage = umeta.get("usage") if isinstance(umeta.get("usage"), dict) else ext_meta.get("usage")
                if not isinstance(usage, dict):
                    continue
                in_tok = usage.get("inputTokens")
                out_tok = usage.get("outputTokens")
                tot_tok = usage.get("totalTokens")
                in_val = int(in_tok) if isinstance(in_tok, int) and not isinstance(in_tok, bool) and in_tok >= 0 else 0
                out_val = int(out_tok) if isinstance(out_tok, int) and not isinstance(out_tok, bool) and out_tok >= 0 else 0
                tot_val = int(tot_tok) if isinstance(tot_tok, int) and not isinstance(tot_tok, bool) and tot_tok >= 0 else in_val + out_val
                if tot_val <= 0:
                    continue
                created = umeta.get("created")
                ts = int(created) if isinstance(created, (int, float)) and created > 0 else fallback_ts
                if ts <= 0:
                    continue
                model = umeta.get("model") if isinstance(umeta.get("model"), str) and umeta.get("model") else fallback_model
                provider = umeta.get("provider") if isinstance(umeta.get("provider"), str) and umeta.get("provider") else fallback_provider
                inserted.append((session_id, model, provider, ts, in_val, out_val, tot_val, "backfill"))
        if inserted:
            connection.executemany(
                "INSERT INTO usage_ledger (session_id, model, provider, created_timestamp, input_tokens, output_tokens, total_tokens, cost_source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                inserted,
            )
        connection.execute("INSERT OR IGNORE INTO migrated_sources (source) VALUES (?)", (marker,))

    def import_text_history(self, source: Path) -> int:
        source_id = str(source.resolve())
        schedule_marker = f"{source_id}#schedule-id"
        with closing(self._connect()) as target, target:
            target.execute("BEGIN IMMEDIATE")
            marked = target.execute("SELECT 1 FROM migrated_sources WHERE source = ?", (source_id,)).fetchone()
            schedule_marked = target.execute("SELECT 1 FROM migrated_sources WHERE source = ?",
                                             (schedule_marker,)).fetchone()
            if marked and schedule_marked:
                return 0
            updated = 0
            with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as old:
                old.row_factory = sqlite3.Row
                old.execute("BEGIN")
                columns = {column["name"] for column in old.execute("PRAGMA table_info(sessions)")}
                if marked:
                    if "schedule_id" in columns:
                        self._backfill_schedule_ids(target, old)
                    target.execute("INSERT INTO migrated_sources (source) VALUES (?)", (schedule_marker,))
                    return 0
                schedule_column = "schedule_id" if "schedule_id" in columns else "NULL AS schedule_id"
                sessions = old.execute(
                    "SELECT id, name, working_dir, created_at, updated_at, project_id, user_set_name, "
                    f"{schedule_column} FROM sessions"
                )
                for session in sessions:
                    record = {
                        "id": session["id"], "cwd": str(Path(session["working_dir"]).resolve()),
                        "title": session["name"] or "", "created_at": session["created_at"] or timestamp(),
                        "updated_at": session["updated_at"] or timestamp(),
                        "metadata": {"userSetName": bool(session["user_set_name"])},
                        "messages": [], "history": [],
                    }
                    if session["project_id"]:
                        record["metadata"]["projectId"] = session["project_id"]
                    if session["schedule_id"]:
                        record["metadata"]["scheduleId"] = session["schedule_id"]
                    records = old.execute(
                        "SELECT id, message_id, role, content_json, metadata_json FROM messages "
                        "WHERE session_id = ? ORDER BY created_timestamp, id", (record["id"],),
                    )
                    for item in records:
                        text = visible_text(item["content_json"], item["metadata_json"])
                        if item["role"] not in {"user", "assistant"} or not text:
                            continue
                        role = item["role"]
                        record["messages"].append({"role": role, "content": text})
                        record["history"].append({
                            "sessionUpdate": "user_message_chunk" if role == "user" else "agent_message_chunk",
                            "messageId": item["message_id"] or f"legacy-{item['id']}",
                            "content": {"type": "text", "text": text},
                        })
                    cwd, title, created_at, message_count, metadata_json = self._summary_fields(record)
                    inserted = target.execute(
                        "INSERT OR IGNORE INTO conversations "
                        "(id, version, updated_at, payload, cwd, title, created_at, message_count, metadata_json) "
                        "VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            record["id"],
                            record["updated_at"],
                            json.dumps(record, ensure_ascii=False),
                            cwd,
                            title,
                            created_at,
                            message_count,
                            metadata_json,
                        ),
                    )
                    updated += inserted.rowcount
            target.execute("INSERT INTO migrated_sources (source) VALUES (?)", (source_id,))
            target.execute("INSERT INTO migrated_sources (source) VALUES (?)", (schedule_marker,))
        return updated

    @staticmethod
    def _backfill_schedule_ids(target, old):
        for session in old.execute("SELECT id, schedule_id FROM sessions WHERE schedule_id != ''"):
            target.execute(
                "UPDATE conversations SET version = version + 1, "
                "payload = json_set(payload, '$.metadata.scheduleId', ?) "
                "WHERE id = ? AND json_extract(payload, '$.metadata.scheduleId') IS NULL",
                (session["schedule_id"], session["id"]),
            )

    def scheduled_sessions(self, schedule_id: str, limit: int) -> list[dict]:
        with closing(self._connect()) as connection:
            records = connection.execute(
                "SELECT payload FROM conversations WHERE json_extract(payload, '$.metadata.scheduleId') = ? "
                "ORDER BY json_extract(payload, '$.created_at') DESC LIMIT ?", (schedule_id, limit),
            )
            return [json.loads(record[0]) for record in records]


def visible_text(content: str, metadata: str | None) -> str:
    flags = json.loads(metadata or "{}")
    if isinstance(flags, dict) and flags.get("userVisible") is False:
        return ""
    parts = []
    for block in json.loads(content):
        if not isinstance(block, dict) or block.get("type") != "text" or not isinstance(block.get("text"), str):
            continue
        annotations = block.get("annotations")
        audience = annotations.get("audience") if isinstance(annotations, dict) else None
        if not isinstance(audience, list) or "user" in audience:
            parts.append(block["text"])
    return "\n".join(parts)
