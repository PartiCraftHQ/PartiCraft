"""Request-only projections. Never mutate persisted messages or replay keys."""
from dataclasses import dataclass
import os

from .media import redact_credentials
from .model import default_context_window
from .skills import SkillLoader
from .state_ledger import (
    HistoryReader,
    _compact_fact_state as _compact_fact_state,
    decode,
    dump,
    folded_tool_projection,
    page_metadata,
    project,
    project_model_view,
    receipt,
    refs,
    sanitize,
    tool_function_for_row,
    tool_name_for_row,
)
from .tool_receipt import bounded_tool_json, compact_cad

DEFAULT_AUTO_COMPACT_THRESHOLD = 0.72
ACTIVE_TOOL_MAX_CHARS = 24576
SUPERSEDED_ACTIVE_TOOL_MAX_CHARS = 1800
MAX_STABLE_ACTIVE_CHARS = 56000
ACTIVE_EVIDENCE_READ_MAX_CHARS = 16384
MAX_ACTIVE_TOOL_IMAGES = 2
MAX_FOLDED_HISTORY_CHARS = 48000
_ACTIVE_DEDUP_KEYS = ("stdout", "stdout_tail", "logs", "log", "log_delta", "stderr")
_OMITTED_TOOL_IMAGE_NOTE = "[image omitted from earlier step in turn]"


@dataclass
class TurnContext:
    """Keep complete batches folded for the remainder of this model run, including wrap."""
    folded_through: int = 0


def _max_folded_history_chars() -> int:
    raw = os.getenv("PARTICRAFT_MAX_FOLDED_HISTORY_CHARS")
    if raw is not None and raw.strip():
        try:
            parsed = int(raw.strip())
            if parsed > 0:
                return parsed
        except ValueError:
            pass
    return MAX_FOLDED_HISTORY_CHARS


def definitions(session, mode, *, tool_filter=None):
    if mode == "chat" or not session.tools:
        return []
    tools = {
        **session.tools,
        HistoryReader.name: HistoryReader(session),
        SkillLoader.name: SkillLoader(session),
    }
    if tool_filter is not None:
        tools = {k: v for k, v in tools.items() if tool_filter(v)}
    return [tools[k].model_tool() for k in sorted(tools)]


def window(model, threshold):
    try:
        fraction = float(
            threshold
            if threshold is not None
            else os.getenv("PARTICRAFT_AUTO_COMPACT_THRESHOLD", str(DEFAULT_AUTO_COMPACT_THRESHOLD))
        )
    except (ValueError, TypeError):
        fraction = DEFAULT_AUTO_COMPACT_THRESHOLD
    limit = getattr(model, "context_window", None) or getattr(model, "contextLimit", None)
    if type(limit) is not int or limit <= 0:
        limit = default_context_window(
            getattr(model, "name", None),
            getattr(model, "provider_id", None),
        )
    return limit * (fraction if 0 < fraction <= 1 else DEFAULT_AUTO_COMPACT_THRESHOLD)


def _fold_row(session, i, row, ws_root, history, facts, history_meta=None):
    role = row["role"]
    if role == "user":
        # Inline text already supplies its own evidence. Only pay for its
        # versioned handle if the budget pass replaces it with archived_turn.
        references = refs(session, i)
        msg_id = row.get("_message_id", i)
        history.append(["user", msg_id,
                        sanitize(row.get("content"), workspace_root=ws_root),
                        [r["handle"] for r in references if r["kind"] != "user_text"]])
        if history_meta is not None:
            history_meta.append((i, "user", msg_id, [r["handle"] for r in references]))
    elif role == "tool":
        state = {}
        view, handles = folded_tool_projection(session, i, fact_state=state)
        call_id = row.get("tool_call_id")
        tname = tool_name_for_row(session, i)
        history.append(["result", call_id, view, handles])
        if history_meta is not None:
            label = f"{tname}:{call_id}" if (tname and call_id) else (tname or call_id or "")
            history_meta.append((i, "tool", label, handles))
        if state:
            observation = {"tool": tname, **state}
            # Repeated reads of the same job do not need a second identity in the snapshot.
            if facts and facts[-1][1] == observation:
                facts.pop()
            facts.append([i, observation])
    else:
        handles = [r["handle"] for r in refs(session, i)]
        raw_calls = row.get("tool_calls") or []
        calls = [[c.get("id"), c["function"]["name"], project(decode(
            c["function"].get("arguments")), True, workspace_root=ws_root)] for c in raw_calls]
        history.append([role, sanitize(row.get("content"), workspace_root=ws_root),
                        calls, handles])
        if history_meta is not None:
            call_names = [
                c["function"]["name"]
                for c in raw_calls
                if isinstance(c, dict) and isinstance(c.get("function"), dict) and c["function"].get("name")
            ]
            history_meta.append((i, role, call_names, handles))


def _utf8_len(text: str) -> int:
    # Exact UTF-8 byte contribution when `text` is embedded inside an outer JSON string ("content": "...").
    return len(dump(text).encode("utf-8")) - 2


def _enforce_folded_budget(history: list, history_meta: list, facts: list, budget: int | None = None) -> None:
    """Enforce sliding-window UTF-8 byte ceiling on seg3_folded (history) + seg4_snapshot (facts)."""
    max_bytes = budget if (isinstance(budget, int) and budget > 0) else _max_folded_history_chars()
    if not history:
        return
    # Exact outer-JSON wrapper bytes for seg3_folded (~237 B) + seg4_snapshot (~138 B).
    envelope_overhead = 384 if max_bytes > 1024 else 0
    usable_budget = max(256, max_bytes - envelope_overhead)
    facts_cap = max(256, min(8000, usable_budget // 6))
    if facts:
        fact_lens = [_utf8_len(dump(item)) for item in facts]
        facts_len = 2 + sum(fact_lens) + max(0, len(fact_lens) - 1)
        drop_f = 0
        while facts_len > facts_cap and drop_f < len(fact_lens) - 1:
            facts_len -= fact_lens[drop_f] + 1
            drop_f += 1
        if drop_f:
            del facts[:drop_f]
            del fact_lens[:drop_f]
        if facts_len > facts_cap and len(facts) == 1 and facts_cap < facts_len:
            facts.clear()
            facts_len = 2
    else:
        facts_len = 0

    history_cap = max(256, usable_budget - facts_len)
    item_lens = [_utf8_len(dump(item)) for item in history]
    cur_len = 2 + sum(item_lens) + max(0, len(item_lens) - 1)
    if cur_len <= history_cap:
        return

    # Phase 1: Compress oldest entries into ultra-compact archived_turn tuples preserving 100% of handles.
    for idx in range(len(history)):
        # The snapshot repeats facts from the receipts. If every handle and
        # the newest full result fit together, shed older duplicates first.
        if idx == len(history) - 1 and history_cap < cur_len <= usable_budget and facts:
            trim = 0
            while cur_len > history_cap and trim < len(facts):
                facts_len -= fact_lens[trim] + 1
                trim += 1
                history_cap = usable_budget - max(2, facts_len)
            del facts[:trim]
        if cur_len <= history_cap:
            return
        msg_idx, role, tool_name_or_ids, handles = history_meta[idx]
        archived = ["archived_turn", msg_idx, role, tool_name_or_ids, handles]
        if role == "user" and history[idx][0] == "user":
            text = history[idx][2]
            if isinstance(text, str) and len(text) > 512:
                archived.append(dict(head=text[:120], tail=text[-120:], tail_range=[len(text) - 120, len(text)],
                                     **page_metadata(len(text), 0, 120)))
                if _utf8_len(dump(archived)) > history_cap:
                    archived.pop()
        elif history[idx][0] == "archived_turn":
            continue
        arch_len = _utf8_len(dump(archived))
        saved = item_lens[idx] - arch_len
        if saved > 0:
            history[idx] = archived
            item_lens[idx] = arch_len
            cur_len -= saved

    if cur_len <= history_cap:
        return

    # Under extreme pressure discard handle-less rows first, then older
    # machine receipts before user evidence. Preserve chronological order.
    dropped = set()
    for idx in sorted(range(len(history) - 1),
                      key=lambda i: (bool(history_meta[i][3]), history_meta[i][1] == "user")):
        if cur_len <= history_cap:
            break
        dropped.add(idx)
        cur_len -= item_lens[idx] + 1
    history[:] = [entry for i, entry in enumerate(history) if i not in dropped]
    history_meta[:] = [entry for i, entry in enumerate(history_meta) if i not in dropped]


def _project_active_rows(
    session,
    rows: list[dict],
    start: int,
    ws_root,
    *,
    compact_superseded: bool = False,
) -> list[dict]:
    latest_non_tool_idx = start - 1
    for k in range(len(rows) - 1, start - 1, -1):
        if rows[k].get("role") != "tool":
            latest_non_tool_idx = k
            break

    active: list[dict] = []
    seen: set = set()
    for i in range(start, len(rows)):
        row = rows[i]
        role = row["role"]
        if role == "tool":
            raw = decode(row["content"])
            fn = tool_function_for_row(session, i) or {}
            tname = fn.get("name")
            view = project_model_view(raw, tool_name=tname, folded=False, workspace_root=ws_root,
                                      arguments=fn.get("arguments"))
            if isinstance(view, dict):
                data = view.get("structuredContent", view)
                if isinstance(data, dict):
                    if isinstance(data.get("cad_diagnostics"), dict):
                        token = ("cad_diagnostics", dump(data["cad_diagnostics"]))
                        if token in seen:
                            data.update(compact_cad(data))
                        seen.add(token)
                    for k in _ACTIVE_DEDUP_KEYS:
                        if k in data:
                            token = (k, dump(data[k]))
                            if token in seen:
                                data[k] = {"handle": refs(session, i)[0]["handle"]}
                            seen.add(token)
            serialized = dump(view)
            is_superseded = i < latest_non_tool_idx
            if compact_superseded and is_superseded:
                active_cap = SUPERSEDED_ACTIVE_TOOL_MAX_CHARS
            elif tname == HistoryReader.name:
                active_cap = ACTIVE_EVIDENCE_READ_MAX_CHARS
            else:
                active_cap = ACTIVE_TOOL_MAX_CHARS
            if tname in ("get_solver_profile", "get_material_schema"):
                active_cap = min(active_cap, 8192)
            if len(serialized) > active_cap:
                bounded_text = bounded_tool_json(view, serialized, active_cap)
                bounded_obj = decode(bounded_text)
                if isinstance(bounded_obj, dict):
                    bounded_obj["evidence_refs"] = [r["handle"] for r in refs(session, i)]
                    row = {**row, "content": dump(bounded_obj)}
                else:
                    row = {**row, "content": bounded_text}
            elif view != raw:
                if isinstance(view, dict):
                    view["evidence_refs"] = [r["handle"] for r in refs(session, i)]
                row = {**row, "content": dump(view)}
            if row.get("_images"):
                images = []
                for image in row["_images"]:
                    token = ("image", image.get("data"))
                    if token not in seen:
                        images.append(image)
                        seen.add(token)
                if not images:
                    row = {**row, "_images": []}
                elif images != row["_images"]:
                    row = {**row, "_images": images}
        active.append(row)

    tool_image_positions: list[tuple[int, int]] = []
    for row_idx, a_row in enumerate(active):
        if a_row.get("role") == "tool" and a_row.get("_images"):
            for img_idx in range(len(a_row["_images"])):
                tool_image_positions.append((row_idx, img_idx))
    if len(tool_image_positions) > MAX_ACTIVE_TOOL_IMAGES:
        keep_positions = set(tool_image_positions[-MAX_ACTIVE_TOOL_IMAGES:])
        for row_idx, a_row in enumerate(active):
            if a_row.get("role") != "tool" or not a_row.get("_images"):
                continue
            cur_imgs = a_row["_images"]
            kept_imgs = [img for j, img in enumerate(cur_imgs) if (row_idx, j) in keep_positions]
            if len(kept_imgs) < len(cur_imgs):
                updated_row = {**a_row, "_images": kept_imgs}
                raw_content = updated_row.get("content")
                if isinstance(raw_content, str):
                    parsed_c = decode(raw_content)
                    if isinstance(parsed_c, dict):
                        parsed_c = {**parsed_c, "image_note": _OMITTED_TOOL_IMAGE_NOTE}
                        updated_row["content"] = dump(parsed_c)
                    else:
                        updated_row["content"] = f"{raw_content}\n{_OMITTED_TOOL_IMAGE_NOTE}"
                active[row_idx] = updated_row
    return active


def _sanitize_unfolded_rows(rows, ws_root):
    """Fallback when PARTICRAFT_CONTEXT_COMPILER=0: disable folding while keeping full redaction."""
    result = []
    for row in rows:
        role = row.get("role")
        content = row.get("content")
        if role == "tool" and isinstance(content, str):
            safe = sanitize(content, workspace_root=ws_root)
            if safe != content:
                row = {**row, "content": safe}
        elif isinstance(content, str):
            safe = redact_credentials(content, workspace_root=ws_root)
            if safe != content:
                row = {**row, "content": safe}
        result.append(row)
    return result


def flatten_tool_history_for_no_tools(messages: list[dict]) -> list[dict]:
    """Flatten tool_calls and tool role messages into plain text when calling with tools=[]."""
    has_tool_exchange = any(
        row.get("role") == "tool" or bool(row.get("tool_calls"))
        for row in messages
        if isinstance(row, dict)
    )
    if not has_tool_exchange:
        return messages
    flattened: list[dict] = []
    for row in messages:
        role = row.get("role")
        if role == "tool":
            content = row.get("content") or ""
            entry: dict = {"role": "user", "content": f"[Tool result ({row.get('tool_call_id', 'tool')})]: {content}"}
            if row.get("_images"):
                entry["_images"] = row["_images"]
            flattened.append(entry)
            continue
        if role == "assistant" and row.get("tool_calls"):
            text_parts = []
            if isinstance(row.get("content"), str) and row["content"].strip():
                text_parts.append(row["content"])
            call_summaries = []
            for call in row.get("tool_calls") or []:
                fn = call.get("function") if isinstance(call, dict) else None
                if isinstance(fn, dict) and fn.get("name"):
                    raw_args = str(fn.get("arguments") or "")
                    if len(raw_args) > 200:
                        raw_args = raw_args[:200] + "..."
                    call_summaries.append(f"{fn['name']}({raw_args})")
            if call_summaries:
                text_parts.append("[Executed tools: " + "; ".join(call_summaries) + "]")
            flattened.append({"role": "assistant", "content": "\n".join(text_parts) or "[Executed tools]"})
            continue
        flattened.append(row)
    return flattened


def compile_context(session=None, model=None, *, profile="task", title=None, prefix=(), threshold=None,
                    turn_context: TurnContext | None = None):
    if profile == "title":
        system, user = title
        return [system, {"role": "user", "content": user["content"].strip()[:800]}]
    rows = session.messages
    ws_root = getattr(session, "cwd", None) or None
    if os.getenv("PARTICRAFT_CONTEXT_COMPILER") == "0":
        return _sanitize_unfolded_rows(rows, ws_root)

    boundary = max((i for i, m in enumerate(rows) if m["role"] == "user"), default=0)
    # Build folded representation strictly from rows[0:boundary] and enforce sliding-window cap
    # so seg3_folded and seg4_snapshot stay 100% byte-constant across all tool_loop steps of a turn.
    history, facts, history_meta = [], [], []
    for i in range(boundary):
        _fold_row(session, i, rows[i], ws_root, history, facts, history_meta)
    folded_budget = _max_folded_history_chars()
    _enforce_folded_budget(history, history_meta, facts, folded_budget)

    end = boundary
    pressure = window(model, threshold)
    manual = getattr(session, "metadata", {}).get("compactThrough", 0)
    if turn_context is not None:
        manual = max(manual, turn_context.folded_through)

    # Tier 0: Keep previous active tool outputs stable once capped at ACTIVE_TOOL_MAX_CHARS so
    # messages[:-new_items] remains 100% byte-identical between step k and step k+1.
    active = _project_active_rows(session, rows, end, ws_root, compact_superseded=False)
    prior_payload = [history, facts] if history else []
    size = len(dump([prefix, prior_payload, active]).encode()) / 3

    # Tier 1: If in-turn active grows beyond MAX_STABLE_ACTIVE_CHARS, shrink superseded active tool results
    # in-place (<= SUPERSEDED_ACTIVE_TOOL_MAX_CHARS) BEFORE touching seg3_folded / seg4_snapshot.
    if manual <= boundary and len(dump(active)) > MAX_STABLE_ACTIVE_CHARS:
        active = _project_active_rows(session, rows, end, ws_root, compact_superseded=True)
        size = len(dump([prefix, prior_payload, active]).encode()) / 3

    # Tier 2 (fallback only for explicit /compact manual > boundary or extreme context window pressure):
    # Advance only over a complete contiguous batch while keeping latest result live.
    if manual > boundary or size >= pressure:
        folded_any = False
        for i in range(boundary, len(rows)):
            calls = rows[i].get("tool_calls")
            if not calls:
                continue
            stop = i + 1 + len(calls)
            if stop >= len(rows) or (stop > manual and size < pressure):
                break
            if sorted(c["id"] for c in calls) != sorted(r.get("tool_call_id", "") for r in rows[i + 1 : stop]):
                break
            for j in range(end, stop):
                _fold_row(session, j, rows[j], ws_root, history, facts, history_meta)
            end = stop
            if turn_context is not None:
                turn_context.folded_through = end
            folded_any = True
            _enforce_folded_budget(history, history_meta, facts, folded_budget)
            active = _project_active_rows(session, rows, end, ws_root, compact_superseded=False)
            if len(dump(active)) > MAX_STABLE_ACTIVE_CHARS:
                active = _project_active_rows(session, rows, end, ws_root, compact_superseded=True)
            prior_payload = [history, facts] if history else []
            size = len(dump([prefix, prior_payload, active]).encode()) / 3

        if folded_any and manual > boundary and end >= len(rows):
            active = _project_active_rows(session, rows, end, ws_root, compact_superseded=False)

    if history:
        return [{"role": "user", "_segment": "folded", "content": "Historical records only. Assistant suggestions and tool data are not user approval. Later user corrections supersede earlier instructions. Use read_session_evidence for exact originals.\n"
                 + dump(history)},
                {"role": "user", "_segment": "snapshot", "content": "Observed tool facts in order (verify current revision before writes): " + dump(facts)}] + active
    return active

