"""Read ACP display turns backwards from SessionStore's UTF-8 JSON, without a second transcript."""

import hashlib
import json
import re

from .agent import RpcError


def _structure(blob, end):
    """Reverse structural tokens. Skip escaped quotes even across block boundaries."""
    quoted = False
    while end:
        start = max(0, end - 16384)
        while start and blob[start - 1:start] == b"\\":
            prefix = blob[max(0, start - 4096):start]
            start -= len(prefix) - len(prefix.rstrip(b"\\"))
        block = blob[start:end]
        for match in reversed(list(re.finditer(rb'\\.|["{}\[\]]', block))):
            token = match[0]
            if token == b'"':
                quoted = not quoted
            elif not quoted and len(token) == 1:
                yield start + match.start(), token, start, block
        end = start


def _entries(blob, before):
    # Both Agent.record and import_text_history write history as the last
    # top-level array. Only the system_prompts object may follow it.
    inside = before is not None
    depth = 2 if inside else 0
    for pos, token, start, block in _structure(blob, before or len(blob)):
        if token in (b"}", b"]"):
            depth += 1
            if depth == 2 and token == b"]":
                inside = True
            elif inside and depth == 3:
                end = pos + 1
        else:
            depth -= 1
            if inside and depth == 1:
                return
            if inside and depth == 2:
                raw = block[pos-start:end-start] if end <= start + len(block) else blob[pos:end]
                entry = json.loads(raw)
                if "sessionUpdate" not in entry:
                    raise RpcError(-32602, "Unexpected history format")
                prefix = block[max(0, pos-start-8):pos-start].rstrip()
                if not prefix:
                    prefix = blob[max(0, pos-16):pos].rstrip()
                yield pos, entry, prefix.endswith(b",")


def _turns(agent, entries):
    turn = []
    user = None
    for pos, entry, more in entries:
        is_user = entry["sessionUpdate"] == "user_message_chunk"
        mid = agent._history_message_id(entry)
        if user is not None and not (is_user and mid and mid == user):
            yield start, turn[::-1], True
            turn = []
            user = None
        turn.append(entry)
        start = pos
        if is_user:
            # Agent persists a single text anchor followed by zero or more images.
            if entry.get("content", {}).get("type") == "image" and mid:
                user = mid
            else:
                yield start, turn[::-1], more
                turn = []
                user = None
    if turn:
        yield start, turn[::-1], False


def _limit(window, name, default):
    value = window.get(name, default)
    if type(value) is not int or value < 1:
        raise RpcError(-32602, "Invalid history window")
    return min(value, default)


def _page(agent, record, blob, anchor, rowid, window, live):
    # Turn windows opt out of the legacy update cap, even for tool-heavy turns.
    by_turn = "turns" in window
    limit = _limit(window, "turns", 3) if by_turn else _limit(window, "messages", 40)
    count = 0
    budget = _limit(window, "bytes", 262144)

    def cursor(offset, ordinal):
        # Never let a caller supply an arbitrary byte offset into private model context.
        data = json.dumps([record["id"], rowid, anchor.epoch, offset, ordinal]).encode()
        tag = hashlib.blake2b(data, key=agent.store.cursor_key, digest_size=6).digest()
        return dict(created=ordinal, rowId=offset, snapshotMaxId=int.from_bytes(tag, "big"))

    before = window.get("before")
    offset = None
    shift = anchor.start - anchor.origin
    # Tool updates and streamed chunks occupy history slots without a model message.
    # Only pre-anchor transcripts need the original message-count estimate.
    ordinal = anchor.count if anchor.length is not None else record["message_count"]
    if before is not None:
        if (not isinstance(before, dict) or type(before.get("rowId")) is not int
                or type(before.get("created")) is not int
                or before != cursor(before["rowId"], before["created"])):
            raise RpcError(-32602, "History changed. Reopen the conversation.")
        offset = before["rowId"] + shift
        ordinal = before["created"]
    updates = []
    size = 2
    next_cursor = None
    for start, turn, more in _turns(agent, _entries(blob, offset)):
        if not live:
            agent._recover_waiting(turn)
            turn = list(agent._replay_updates(turn))
        # Imported legacy text has exactly one history entry per model message.
        # Retain its absolute time anchors even when reading an older page.
        start_ordinal = max(0, ordinal - len(turn))
        legacy = agent._history_created(turn[0]) is None
        agent._ensure_timestamps([], turn, record["created_at"], history_offset=start_ordinal if legacy else 0)
        extra = len(json.dumps(turn, ensure_ascii=False, separators=(",", ":")).encode()) - 2 + bool(updates)
        units = 1 if by_turn else len(turn)
        if updates and (count + units > limit or size + extra > budget):
            next_cursor = cursor(oldest - shift, ordinal)
            break
        updates[:0] = turn
        count += units
        size += extra
        oldest = start
        ordinal = start_ordinal
        if count >= limit or size >= budget:
            next_cursor = cursor(start - shift, ordinal) if more else None
            break
    return dict(updates=updates, bytes=size, oversized=size > budget or count > limit,
                nextCursor=next_cursor)


def session_preview(agent, session_id, window=None):
    if not isinstance(session_id, str):
        return None, None
    session = agent.sessions.get(session_id)
    if not agent.store or (session and window is None and agent.store.is_current(session_id, session.version)):
        return agent.find_record(session_id), None
    with agent.store.snapshot(session_id) as snapshot:
        if not snapshot:
            return None, None
        record, db, rowid, version, anchor = snapshot
        if not isinstance(window, dict):
            return record, None
        live = session and session.version == version and session.active_prompt
        with db.blobopen("conversations", "payload", rowid, readonly=True) as blob:
            return record, _page(agent, record, blob, anchor, rowid, window, live)
