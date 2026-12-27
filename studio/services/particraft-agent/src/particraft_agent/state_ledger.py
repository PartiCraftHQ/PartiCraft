"""Rebuild evidence from authoritative session rows, never from model summaries."""
import hashlib
import json
from pathlib import Path
import re
import tempfile
import threading
import weakref

from .media import (
    PRIVATE_FIELDS,
    is_private_field,
    is_verified_raster_base64,
    redact_credentials,
    redact_unverified_image_data,
)
from .tool_receipt import ANALYTICS_SCALAR_FIELDS, SUBMISSION_NOTE, bounded_tool_json, receipt_identity, warning_indices

_MEMORY_CACHE_LIMIT_BYTES = 16 * 1024 * 1024
_MAX_EVIDENCE_CACHE_BYTES = 96 * 1024 * 1024
FOLDED_TOOL_MAX_CHARS = 1800
EVIDENCE_READ_MAX_CHARS = 16384
_FOLDED_HEAVY_KEYS = frozenset({
    "stdout", "stdout_tail", "log", "logs", "log_delta", "stderr",
    "source", "script", "code", "original",
})
_FOLDED_STATIC_DOC_KEYS = frozenset({
    "published_rules",
    "quick_reference",
    "starter_templates",
    "engineering_guardrails",
    "section_overview",
    "discovery_documents",
    "default_policy",
})
_FOLDED_SCHEMA_TREE_KEYS = frozenset({
    "schema",
    "schemas",
    "definitions",
    "$defs",
})

HIGH_FREQ_RESULT_TOOLS = frozenset({
    "get_solver_job",
    "get_job_status",
    "get_solver_results",
    "get_results",
    "show_solver_result",
    "open_solver_result",
    "set_result_view",
})


def _extract_image_dict_mime(mapping: dict) -> tuple[bool, str | None]:
    if not isinstance(mapping.get("data"), str):
        return False, None
    mime_val: str | None = None
    for mime_key in ("mimeType", "mime_type", "media_type"):
        candidate = mapping.get(mime_key)
        if isinstance(candidate, str) and candidate.strip():
            mime_val = candidate.strip()
            break
    if mapping.get("type") == "image":
        if mime_val is not None and not mime_val.lower().startswith("image/"):
            return False, None
        return True, mime_val
    if mime_val is not None and mime_val.lower().startswith("image/"):
        return True, mime_val
    return False, None


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def decode(value):
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return value


def sanitize(value, *, workspace_root=None):
    """Filter entire records (including JSON text mirrors) before hashing or slicing."""
    if isinstance(value, dict):
        is_img_dict, img_mime = _extract_image_dict_mime(value)
        preserve_b64_data = is_img_dict and is_verified_raster_base64(value["data"], mime=img_mime)
        return {
            k: "[redacted]" if is_private_field(k)
            else (
                v if preserve_b64_data and k == "data"
                else (
                    redact_unverified_image_data(v, workspace_root=workspace_root)
                    if is_img_dict and k == "data" and isinstance(v, str)
                    else sanitize(v, workspace_root=workspace_root)
                )
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [sanitize(v, workspace_root=workspace_root) for v in value]
    if isinstance(value, str):
        if value.lstrip().startswith(("{", "[", '"')):
            parsed = decode(value)
            if parsed != value:
                safe = sanitize(parsed, workspace_root=workspace_root)
                return value if safe == parsed else dump(safe)
        return redact_credentials(value, workspace_root=workspace_root)
    return value


def _is_code_identifier(value):
    return type(value) is int or (isinstance(value, str) and re.fullmatch(r"[\w.:-]{1,64}", value) is not None)


def evidence(session, index, *, only_key=None):
    row = session.messages[index]
    ws_root = getattr(session, "cwd", None) or None
    if row.get("role") == "tool" and (only_key is None or only_key == "result"):
        yield "result", sanitize(row.get("content", ""), workspace_root=ws_root), "task_log"
    if row.get("role") == "user" and only_key in (None, "text") and isinstance(row.get("content"), str):
        yield "text", sanitize(row["content"], workspace_root=ws_root), "user_text"
    for n, call in enumerate(row.get("tool_calls") or []):
        if only_key is not None and not only_key.startswith(f"{n}-"):
            continue
        args = decode(call["function"].get("arguments"))
        if isinstance(args, dict):
            for key in ("source", "script", "code"):
                if key == "code" and _is_code_identifier(args.get(key)):
                    continue
                entry_key = f"{n}-{key}"
                if (only_key is None or only_key == entry_key) and isinstance(args.get(key), str):
                    yield entry_key, sanitize(args[key], workspace_root=ws_root), "script_source"
    for n, image in enumerate(row.get("_images") or []):
        entry_key = f"image-{n}"
        if only_key is None or only_key == entry_key:
            yield entry_key, dump(sanitize(image, workspace_root=ws_root)), "image"


def reference(session, index, key, text, kind):
    scope = hashlib.sha256(dump([session.cwd, session.id]).encode()).hexdigest()
    data = text.encode()
    digest = hashlib.sha256(data).hexdigest()
    return dict(handle=f"artifact://history/{index}/{key}/{scope}/{digest}",
                workspace_scope=scope, kind=kind, revision=digest, unit="bytes",
                format="json" if kind == "image" else "text/plain", byte_length=len(data))


def refs(session, index):
    return [reference(session, index, *entry) for entry in evidence(session, index)]


def _resolve_evidence_json_pointer(doc: object, raw_pointer: str) -> tuple[bool, object, object]:
    ptr = raw_pointer.strip()
    if ptr in ("", "/"):
        return True, doc, None
    norm = ptr if ptr.startswith("/") else ("/" + ptr.replace(".", "/"))
    cur = doc
    for raw_tok in norm.split("/")[1:]:
        tok = raw_tok.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and tok in cur:
            cur = cur[tok]
        elif isinstance(cur, list) and tok.isdigit() and 0 <= int(tok) < len(cur):
            cur = cur[int(tok)]
        else:
            avail = (
                list(cur.keys())[:24]
                if isinstance(cur, dict)
                else (f"list[{len(cur)}]" if isinstance(cur, list) else type(cur).__name__)
            )
            return False, None, avail
    return True, cur, None


def page_metadata(total, start, end):
    return dict(total_chars=total, returned_range=[start, end], has_more=end < total,
                next_start=end if end < total else None, tail_start_hint=max(0, total - 4096))


def _text_page(text, start, end, query):
    total = len(text)
    start, end, _ = slice(start, end).indices(total)
    end = max(start, end)
    extra = {}
    if query is not None:
        # Literal search on the sanitized representation keeps offsets in its original code points.
        hit = re.compile(re.escape(query), re.IGNORECASE).search(text, start, end)
        if hit is None:
            return {"structuredContent": dict(original="", match_found=False, **page_metadata(total, end, end))}
        extra.update(match_found=True, match_range=list(hit.span()))
        start, end = max(start, hit.start() - 240), min(end, hit.end() + 240)

    def page(stop):
        data = dict(original=text[start:stop], **page_metadata(total, start, stop), **extra)
        if stop < end:
            data.update(truncated=True, start=start, end=stop, next_offset=stop,
                        hint="Pass start=next_start for the next page or json_pointer='/...' for a field.")
        return {"structuredContent": data}

    upper = min(end, start + EVIDENCE_READ_MAX_CHARS)
    if upper == end:
        candidate = page(end)
        if len(json.dumps(candidate, ensure_ascii=False)) <= EVIDENCE_READ_MAX_CHARS:
            return candidate
    if start == 0 and text.lstrip().startswith("{"):
        top = decode(text)
        if isinstance(top, dict):
            keys = list(top)[:16]
            if isinstance(top.get("structuredContent"), dict):
                keys.extend(f"/structuredContent/{key}" for key in list(top["structuredContent"])[:16])
            extra["available_keys"] = [key for key in keys if len(key) <= 96]
            if len(json.dumps(extra, ensure_ascii=False)) > 4096:
                extra.pop("available_keys")
    # Account for escaping and the complete metadata envelope in the existing character cap.
    low, high = start, upper
    while low < high:
        mid = (low + high + 1) // 2
        if len(json.dumps(page(mid), ensure_ascii=False)) <= EVIDENCE_READ_MAX_CHARS:
            low = mid
        else:
            high = mid - 1
    return page(low)


class HistoryReader:
    name = "read_session_evidence"

    def __init__(self, session):
        self.session = session

    def model_tool(self):
        return dict(type="function", function=dict(name=self.name,
            description="Read session evidence by handle (paged character offsets, json_pointer or literal query).",
            parameters=dict(type="object", required=["handle"], properties={
                "handle": {"type": "string"},
                "start": {"type": "integer"},
                "end": {"type": "integer"},
                "query": {"type": "string", "minLength": 1, "maxLength": 512,
                          "description": "Find the first case-insensitive match within the range and return context."},
                "json_pointer": {"type": "string"},
            })))

    async def call(self, arguments, **kwargs):
        handle = arguments.get("handle")
        query = arguments.get("query")
        if query is not None and (not isinstance(query, str) or not 1 <= len(query) <= 512):
            return {"isError": True, "message": "Invalid query"}
        if any(arguments.get(k) is not None and type(arguments.get(k)) is not int for k in ("start", "end")):
            return {"isError": True, "message": "Invalid range or unavailable session evidence"}
        raw_ptr = arguments.get("json_pointer")
        if raw_ptr is None:
            raw_ptr = arguments.get("pointer")
        if raw_ptr is not None and (not isinstance(raw_ptr, str) or len(raw_ptr) > 512):
            return {"isError": True, "message": "Invalid json_pointer"}
        match = re.fullmatch(r"artifact://history/([0-9]{1,12})/([a-z0-9-]+)/.*", str(handle))
        if match and (i := int(match[1])) < len(self.session.messages):
            for key, text, kind in evidence(self.session, i, only_key=match[2]):
                if reference(self.session, i, key, text, kind)["handle"] != handle:
                    continue
                if kind == "image":
                    if query is not None:
                        return {"isError": True, "message": "query is not supported for image evidence"}
                    if isinstance(raw_ptr, str) and raw_ptr.strip():
                        return {"isError": True, "message": "json_pointer is not supported for image evidence"}
                    return {"content": [{**decode(text), "type": "image"}]}
                source_text = text
                if isinstance(raw_ptr, str) and raw_ptr.strip():
                    parsed_doc = decode(text)
                    if parsed_doc == text and not isinstance(parsed_doc, (dict, list)):
                        return {"isError": True, "message": "Target evidence is plain text, not JSON"}
                    ok_ptr, target_val, avail = _resolve_evidence_json_pointer(parsed_doc, raw_ptr)
                    if not ok_ptr:
                        return {
                            "isError": True,
                            "message": f"JSON pointer {raw_ptr!r} not found",
                            "available_keys": avail,
                        }
                    source_text = dump(target_val)
                return _text_page(source_text, arguments.get("start"), arguments.get("end"), query)
        return {"isError": True, "message": "Invalid range or unavailable session evidence"}


def project(value, folded=False, *, workspace_root=None):
    return _project(sanitize(value, workspace_root=workspace_root), folded)


def _is_schema_descriptor_dict(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    if any(k in item for k in ("vertices", "triangles", "normals", "indices")):
        return False
    return any(k in item for k in ("type", "description", "$ref", "oneOf", "anyOf", "allOf", "properties", "enum"))


def _project(value, folded, *, case_result=False):
    if isinstance(value, list):
        return [_project(v, folded, case_result=case_result) for v in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if (key in ("input_preview", "frozen_input") and isinstance(item, dict)
                and "cad_diagnostics" in value and item.get("cad_diagnostics") == value["cad_diagnostics"]):
            item = {k: v for k, v in item.items() if k != "cad_diagnostics"}
        if key in ("mesh", "vertices", "triangles", "normals", "indices") and isinstance(item, (dict, list)) and not _is_schema_descriptor_dict(item):
            result[key] = {"items": len(item)}
        elif key == "code" and _is_code_identifier(item):
            # Diagnostics use the same field name as executable tool inputs.
            result[key] = item
        elif case_result and key == "source" and isinstance(item, dict) and "document_id" in item:
            result[key] = _project(item, folded)
        elif key in _FOLDED_HEAVY_KEYS and folded:
            result[key] = {"archived": True}
        elif key == "content" and "structuredContent" in value and isinstance(item, list):
            sc = value["structuredContent"]
            sc_no_summary = (
                {sk: sv for sk, sv in sc.items() if sk != "summary"}
                if isinstance(sc, dict) and "summary" in sc
                else None
            )
            filtered_content = []
            for v in item:
                if isinstance(v, dict):
                    decoded_text = decode(v.get("text"))
                    if decoded_text == sc or (sc_no_summary is not None and decoded_text == sc_no_summary):
                        continue
                filtered_content.append(v)
            result[key] = filtered_content
        else:
            result[key] = _project(item, folded, case_result=case_result)
    return result


def tool_name_for_row(session, index) -> str | None:
    return (tool_function_for_row(session, index) or {}).get("name")


def tool_function_for_row(session, index) -> dict | None:
    """Resolve the invoking function for a role=='tool' session message row."""
    if not (0 <= index < len(session.messages)):
        return None
    row = session.messages[index]
    if row.get("role") != "tool":
        return None
    call_id = row.get("tool_call_id")
    if not call_id:
        return None
    for previous in range(index - 1, -1, -1):
        owner = session.messages[previous]
        if owner.get("role") != "tool":
            for call in owner.get("tool_calls") or []:
                if call.get("id") == call_id:
                    fn = call.get("function")
                    if isinstance(fn, dict) and isinstance(fn.get("name"), str):
                        return fn
            break
    return None


def _normalize_result_tool_name(tool_name: str | None) -> str | None:
    if not isinstance(tool_name, str) or not tool_name:
        return None
    if tool_name in HIGH_FREQ_RESULT_TOOLS:
        return tool_name
    if "__" in tool_name:
        tail = tool_name.rsplit("__", 1)[-1]
        if tail in HIGH_FREQ_RESULT_TOOLS:
            return tail
    return tool_name


def _compact_result_source(src):
    if not isinstance(src, dict):
        return src
    return {
        k: src[k]
        for k in ("kind", "job_id", "manifest_revision", "summary_path", "title", "read_only", "workspace_id")
        if k in src and src[k] is not None
    }


def _compact_job_model_view(data: dict, *, folded: bool = False) -> dict:
    out: dict = {}
    for k in ("ok", "summary", "finished", "job_link", "job_id", "validation_id", "follow_up", "error", "field_corrections",
              "returncode", "stage", "progress_phase", "warnings", "warnings_detail",
              "input_preview", "discretization_preview"):
        if k in data and data[k] is not None:
            out[k] = data[k]
    if "result_source" in data and data["result_source"] is not None:
        out["result_source"] = _compact_result_source(data["result_source"])
    job = data.get("job")
    if isinstance(job, dict):
        compact_job: dict = {}
        for k in (
            "job_id", "validation_id", "id", "status", "title", "progress", "step", "time_s", "time",
            "frame_count", "saved_frames", "elapsed_s", "created_at", "updated_at",
            "completed_at", "error", "diagnostic_summary", "diagnostics", "exit_code",
            "returncode", "stage", "progress_phase", "cancel_requested", "equilibrium",
            "warnings", "warnings_detail", "field_corrections",
        ):
            if k in job and job[k] is not None:
                compact_job[k] = job[k]
        diag_arts = job.get("diagnostic_artifacts")
        if isinstance(diag_arts, list) and diag_arts:
            cap = 4 if folded else 8
            compact_job["diagnostic_artifacts"] = [
                {k: a[k] for k in ("artifact_id", "display_name", "name", "role", "size_bytes") if isinstance(a, dict) and k in a}
                for a in diag_arts[:cap]
            ]
            if len(diag_arts) > cap:
                compact_job["diagnostic_artifacts_total"] = len(diag_arts)
        out["job"] = compact_job
    events = data.get("events")
    if isinstance(events, dict):
        ev_list = events.get("events") if isinstance(events.get("events"), list) else []
        compact_ev: dict = {}
        if "next_seq" in events:
            compact_ev["next_seq"] = events["next_seq"]
        compact_ev["total_events"] = len(ev_list)
        if ev_list:
            # Always retain error/warning/terminal events plus the latest entries.
            important = [
                e for e in ev_list
                if isinstance(e, dict) and str(e.get("level") or e.get("type") or "").lower() in ("error", "warning", "failed", "cancelled", "interrupted", "completed", "succeeded")
            ]
            ev_cap = 3 if folded else 5
            tail = ev_list[-(2 if folded else 3):]
            merged: list = []
            for item in [*important[-ev_cap:], *tail]:
                if item not in merged:
                    merged.append(item)
            compact_ev["recent"] = merged[-ev_cap:]
        out["events"] = compact_ev
    return out


def _summarize_folded_series(series: list) -> dict:
    info: dict = {"point_count": len(series)}
    if not series:
        return info
    info["first"] = series[0]
    if len(series) > 1:
        info["last"] = series[-1]
    return info


def _compact_folded_analytics_view(data: dict) -> dict:
    """Compact folded quantitative analytics (stats / probe / time_series) keeping summary, unit, source, extrema, errors."""
    q = data.get("query")
    out: dict = {}
    has_source = isinstance(data.get("result_source"), dict) and bool(data["result_source"])
    scalar_keys = (
        *ANALYTICS_SCALAR_FIELDS,
        *(() if has_source else ("job_id", "manifest_revision")),
        "step", "time_s",
        "active_count", "finite_count", "min", "max", "mean", "std", "l2_norm",
        "quantiles", "argmin", "argmax",
        "folded_series", "folded_series_by_particle", "folded_particles", "extrema_particles_omitted",
        "error", "error_code", "warnings", "issues", "field_corrections",
    )
    for k in scalar_keys:
        if k in data and data[k] is not None:
            out[k] = data[k]
    if data.get("dataset_id") not in (None, out.get("phase")):
        out["dataset_id"] = data["dataset_id"]
    if has_source:
        out["result_source"] = _compact_result_source(data["result_source"])

    if q == "time_series":
        ebp = data.get("extrema_by_particle")
        if isinstance(ebp, dict) and ("global_min" not in out or len(ebp) > 1):
            if len(ebp) <= 8:
                out["extrema_by_particle"] = ebp
            else:
                kept_keys = list(ebp.keys())[:8]
                out["extrema_by_particle"] = {k: ebp[k] for k in kept_keys}
                out["extrema_particles_omitted"] = len(ebp) - len(kept_keys)
                all_mins = [
                    (k, v["min"]) for k, v in ebp.items()
                    if isinstance(v, dict) and isinstance(v.get("min"), dict) and isinstance(v["min"].get("value"), (int, float))
                ]
                all_maxs = [
                    (k, v["max"]) for k, v in ebp.items()
                    if isinstance(v, dict) and isinstance(v.get("max"), dict) and isinstance(v["max"].get("value"), (int, float))
                ]
                if "global_min" not in out and all_mins:
                    best_k, best_min = min(all_mins, key=lambda kv: kv[1]["value"])
                    out["global_min"] = {"particle_id": best_k, **best_min}
                if "global_max" not in out and all_maxs:
                    best_k, best_max = max(all_maxs, key=lambda kv: kv[1]["value"])
                    out["global_max"] = {"particle_id": best_k, **best_max}
        if isinstance(data.get("series"), list):
            s = data["series"]
            out["folded_series"] = {"point_count": len(s)}
        if isinstance(data.get("series_by_particle"), dict):
            sbp = data["series_by_particle"]
            pts = max((len(v) for v in sbp.values() if isinstance(v, list)), default=0)
            out["folded_series_by_particle"] = {
                "particle_count": len(sbp),
                "particle_ids": list(sbp.keys())[:16],
                "point_count": pts,
            }
        return out

    if q == "probe":
        plist = data.get("particles")
        if isinstance(plist, list):
            finite_pairs = [
                (p.get("particle_id"), p["value"])
                for p in plist
                if isinstance(p, dict)
                and isinstance(p.get("value"), (int, float))
                and not isinstance(p.get("value"), bool)
            ]
            p_summary: dict = {
                "requested_count": len(plist),
                "found_count": sum(1 for p in plist if isinstance(p, dict) and p.get("found")),
                "finite_count": len(finite_pairs),
                "sample": [
                    {k: p[k] for k in ("particle_id", "found", "finite", "value", "position_m") if k in p}
                    for p in plist[:4]
                    if isinstance(p, dict)
                ],
            }
            if len(plist) > 4:
                p_summary["particles_omitted"] = len(plist) - 4
            if finite_pairs:
                min_pid, min_v = min(finite_pairs, key=lambda kv: kv[1])
                max_pid, max_v = max(finite_pairs, key=lambda kv: kv[1])
                p_summary["min"] = {"particle_id": min_pid, "value": min_v}
                p_summary["max"] = {"particle_id": max_pid, "value": max_v}
            out["folded_particles"] = p_summary
        sp = data.get("spatial_probe")
        if isinstance(sp, dict):
            nearest = sp.get("nearest") if isinstance(sp.get("nearest"), list) else []
            sp_compact: dict = {"point_m": sp.get("point_m"), "nearest_count": len(nearest)}
            for key in ("valid_sample_count", "status"):
                if key in sp:
                    sp_compact[key] = sp[key]
            if nearest and isinstance(nearest[0], dict):
                sp_compact["closest"] = {
                    k: nearest[0][k]
                    for k in ("rank", "particle_id", "distance_m", "finite", "value", "position_m")
                    if k in nearest[0]
                }
            if isinstance(sp.get("neighborhood"), dict):
                sp_compact["neighborhood"] = sp["neighborhood"]
            out["spatial_probe"] = sp_compact
        return out

    return out


def _compact_results_model_view(data: dict, *, folded: bool = False) -> dict:
    if data.get("query") in ("stats", "probe", "time_series"):
        if not folded:
            # Active turn: preserve exact lossless quantitative analytics response verbatim.
            return data
        return _compact_folded_analytics_view(data)
    # Explicit full=True manifest request: honor inline in active turn; fold in historical turns.
    if data.get("manifest_inline_complete") is True and not folded:
        return data

    out: dict = {}
    for k in ("ok", "summary", "counts", "manifest_inline_complete", "path", "error"):
        if k in data and data[k] is not None:
            out[k] = data[k]
    if folded and data.get("manifest_inline_complete") is True:
        out["manifest_folded"] = True
    if "result_source" in data and data["result_source"] is not None:
        out["result_source"] = _compact_result_source(data["result_source"])
    manifest = data.get("manifest")
    if isinstance(manifest, dict):
        compact_mf = {
            k: manifest[k]
            for k in ("job_id", "revision", "complete", "protocol_version")
            if k in manifest and manifest[k] is not None
        }
        if folded:
            if isinstance(manifest.get("datasets"), list) and "counts" not in out:
                compact_mf["dataset_count"] = len(manifest["datasets"])
            if isinstance(manifest.get("artifacts"), list) and "counts" not in out:
                compact_mf["artifact_count"] = len(manifest["artifacts"])
        out["manifest"] = compact_mf
    overview = data.get("overview")
    if isinstance(overview, list):
        ov_cap = 6 if folded else 16
        compact_ov = []
        for item in overview[:ov_cap]:
            if not isinstance(item, dict):
                continue
            entry = {
                k: item[k]
                for k in ("dataset_id", "phases", "sample_count", "declared_sample_count", "complete_index_resolved", "error")
                if k in item and item[k] is not None
            }
            for ep_key in ("first_sample", "last_sample"):
                ep = item.get(ep_key)
                if isinstance(ep, dict):
                    entry[ep_key] = {k: ep[k] for k in ("id", "coordinates") if k in ep}
            compact_ov.append(entry)
        out["overview"] = compact_ov
        if len(overview) > ov_cap:
            out["overview_total"] = len(overview)
    page = data.get("page")
    if isinstance(page, dict):
        qtype = page.get("query")
        compact_page = {
            k: page[k]
            for k in ("query", "offset", "limit", "total_count", "matched_count", "next_offset", "overview_scope")
            if k in page and page[k] is not None
        }
        items = page.get("items")
        if isinstance(items, list):
            if qtype == "datasets":
                ds_cap = 6 if folded else 16
                f_cap = 12 if folded else 24
                compact_items = []
                for ds in items[:ds_cap]:
                    if not isinstance(ds, dict):
                        continue
                    f_list = ds.get("fields") if isinstance(ds.get("fields"), list) else []
                    f_ids = [f.get("id") for f in f_list[:f_cap] if isinstance(f, dict) and f.get("id")]
                    f_units = {
                        str(f["id"]): f["unit"]
                        for f in f_list[:f_cap]
                        if isinstance(f, dict) and f.get("id") and isinstance(f.get("unit"), str) and f["unit"]
                    }
                    entry = {k: ds[k] for k in ("id", "label", "phases", "sample_count") if k in ds and ds[k] is not None}
                    if f_ids:
                        entry["field_ids"] = f_ids
                        if f_units:
                            entry["field_units"] = f_units
                        if len(f_list) > f_cap:
                            entry["field_count"] = len(f_list)
                    compact_items.append(entry)
                compact_page["items"] = compact_items
            elif qtype == "fields":
                fl_cap = 6 if folded else 32
                compact_items = []
                for row in items[:fl_cap]:
                    if not isinstance(row, dict):
                        continue
                    fobj = row.get("field")
                    if isinstance(fobj, dict):
                        compact_items.append({
                            "dataset_id": row.get("dataset_id"),
                            **{k: fobj[k] for k in ("id", "label", "unit", "components") if k in fobj and fobj[k] is not None},
                        })
                    else:
                        compact_items.append(row)
                compact_page["items"] = compact_items
            elif qtype == "samples":
                sm_cap = 6 if folded else 20
                compact_items = []
                for row in items[:sm_cap]:
                    if not isinstance(row, dict):
                        continue
                    s = row.get("sample")
                    if isinstance(s, dict):
                        compact_items.append({
                            **({k: row[k] for k in ("dataset_id", "source_id") if k in row}),
                            "id": s.get("id"),
                            "coordinates": s.get("coordinates"),
                            "field_count": len(s.get("field_ids") or []),
                        })
                    else:
                        compact_items.append(row)
                compact_page["items"] = compact_items
            elif qtype == "artifacts":
                ar_cap = 6 if folded else 24
                compact_page["items"] = [
                    {k: a[k] for k in ("artifact_id", "role", "display_name", "name", "size_bytes") if isinstance(a, dict) and k in a}
                    for a in items[:ar_cap]
                ]
            elif qtype == "display_sources":
                dsrc_cap = 6 if folded else 16
                compact_page["items"] = [
                    {k: s[k] for k in ("id", "phase", "kind", "sample_count") if isinstance(s, dict) and k in s}
                    for s in items[:dsrc_cap]
                ]
            else:
                gen_cap = 6 if folded else 16
                compact_page["items"] = items[:gen_cap]
            if len(items) > len(compact_page["items"]):
                compact_page["items_truncated_for_model"] = len(items) - len(compact_page["items"])
        out["page"] = compact_page
    ds_opts = data.get("display_sources")
    if isinstance(ds_opts, dict) and (ds_opts.get("sources") or ds_opts.get("issues")):
        src_cap = 4 if folded else 8
        out["display_sources"] = {
            "issues": (ds_opts.get("issues") or [])[:src_cap],
            "sources": [
                {k: s[k] for k in ("id", "phase", "kind", "sample_count") if isinstance(s, dict) and k in s}
                for s in (ds_opts.get("sources") or [])[:src_cap]
            ],
        }
    usage = data.get("usage")
    if isinstance(usage, dict) and usage.get("verification_checklist"):
        out["verification_checklist"] = usage["verification_checklist"]
    return out


def _compact_view_model_view(data: dict) -> dict:
    out: dict = {}
    for k in (
        "ok", "status", "applied", "pending", "in_progress", "presenter",
        "job_id", "manifest_revision", "job_link", "summary", "selection",
        "view", "visible_layers", "dataset_id", "sample_id", "field_id", "selected_frame_path",
        "component", "source_count", "display_count", "reduction",
        "error", "reason", "wait_condition", "warnings", "cad_diagnostics", "rigid_diagnostics",
    ):
        if k in data and data[k] is not None:
            out[k] = data[k]
    dual = data.get("dual_phase_series")
    if isinstance(dual, dict):
        compact_dual = {
            k: dual[k]
            for k in (
                "kind", "materialization", "frame_count", "ready_frame_count",
                "manifest_complete", "title", "job_id", "manifest_revision",
                "phases", "selected_frame_path", "series_dir",
            )
            if k in dual and dual[k] is not None
        }
        frames = dual.get("frames")
        if isinstance(frames, list) and frames:
            first_f, last_f = frames[0], frames[-1]
            if isinstance(first_f, dict):
                compact_dual["first_frame"] = {k: first_f[k] for k in ("step", "time") if k in first_f}
            if isinstance(last_f, dict):
                compact_dual["last_frame"] = {k: last_f[k] for k in ("step", "time") if k in last_f}
        out["dual_phase_series"] = compact_dual
    if "result_source" in data and data["result_source"] is not None:
        out["result_source"] = _compact_result_source(data["result_source"])
    source_assets = data.get("source_assets")
    if isinstance(source_assets, list) and source_assets:
        out["source_asset_count"] = len(source_assets)
    return out


_ERROR_OUTCOMES = frozenset({
    "error", "failed", "denied", "cancelled", "canceled",
    "not_dispatched", "unknown", "rejected", "timeout",
})
_ERROR_STATUSES = frozenset({
    "error", "failed", "tool_error", "invalid",
    "rejected", "denied", "cancelled", "canceled",
})
_DIAGNOSTIC_MAX_STR_CHARS = 4096
_DIAGNOSTIC_MAX_LIST_ITEMS = 32
_FOLDED_MAX_STR_CHARS = 1024
_FOLDED_ECHOED_INPUT_KEYS = frozenset({
    "frozen_input", "resolved_input", "effective_parameters", "parameters",
})


def _is_error_model_payload(outer: dict, payload: dict) -> bool:
    for candidate in (outer, payload):
        if not isinstance(candidate, dict):
            continue
        if candidate.get("isError") is True or candidate.get("ok") is False or candidate.get("valid") is False:
            return True
        outcome_val = candidate.get("outcome")
        if isinstance(outcome_val, str) and outcome_val.strip().lower() in _ERROR_OUTCOMES:
            return True
        status_val = candidate.get("status")
        if isinstance(status_val, str) and status_val.strip().lower() in _ERROR_STATUSES:
            return True
        if candidate.get("error") not in (None, "", False):
            return True
        if candidate.get("error_code") not in (None, "") or candidate.get("errorCode") not in (None, ""):
            return True
    if payload.get("ok") is not True:
        if isinstance(payload.get("issues"), list) and payload["issues"]:
            return True
        if "message" in payload and ("outcome" in payload or "code" in payload):
            return True
    return False


def _bound_diagnostic_view(value, *, folded: bool = False, _depth: int = 0):
    if _depth > 10:
        return "[truncated]"
    max_str = _FOLDED_MAX_STR_CHARS if folded else _DIAGNOSTIC_MAX_STR_CHARS
    max_list = 12 if folded else _DIAGNOSTIC_MAX_LIST_ITEMS
    if isinstance(value, str):
        if len(value) <= max_str:
            return value
        return value[:max_str] + f"... [+{len(value) - max_str} chars]"
    if isinstance(value, list):
        items = [_bound_diagnostic_view(v, folded=folded, _depth=_depth + 1) for v in value[:max_list]]
        if len(value) > max_list:
            items.append({"items_truncated_for_model": len(value) - max_list})
        return items
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k == "warnings" and isinstance(v, list) and len(v) > max_list:
                positions = warning_indices(v, max_list, keep_groups=True)
                out[k] = [_bound_diagnostic_view(v[i], folded=folded, _depth=_depth + 2) for i in positions]
                if len(positions) < len(v):
                    out[k].append({"items_truncated_for_model": len(v) - len(positions)})
                continue
            if k == "content" and isinstance(value.get("structuredContent"), dict):
                if v == [] or (folded and not value.get("isError")):
                    continue
            if folded and k in _FOLDED_ECHOED_INPUT_KEYS and isinstance(v, dict) and len(dump(v)) > 512:
                out[k] = {"archived": True, "keys": list(v.keys())[:16]}
                continue
            if folded and k == "series" and isinstance(v, list):
                out["folded_series"] = _summarize_folded_series(v)
                continue
            if folded and k == "series_by_particle" and isinstance(v, dict):
                pts = max((len(arr) for arr in v.values() if isinstance(arr, list)), default=0)
                out["folded_series_by_particle"] = {"particle_count": len(v), "particle_ids": list(v.keys())[:16], "point_count": pts}
                continue
            out[k] = _bound_diagnostic_view(v, folded=folded, _depth=_depth + 1)
            if (k == "warnings_detail" and isinstance(v, dict) and isinstance(out[k], dict)
                    and isinstance(v.get("indices"), list) and isinstance(value.get("warnings"), list)
                    and len(v["indices"]) == len(value["warnings"]) and all(type(i) is int for i in v["indices"])):
                out[k]["indices"] = v["indices"]
        return out
    return value


def _compact_general_folded_view(value, *, _depth: int = 0):
    """Strip heavy static docs, echoed inputs, and >1 KB schema trees for all folded tools."""
    if _depth > 8:
        return "[truncated]"
    if isinstance(value, str):
        if len(value) <= _FOLDED_MAX_STR_CHARS:
            return value
        return value[:_FOLDED_MAX_STR_CHARS] + f"... [+{len(value) - _FOLDED_MAX_STR_CHARS} chars]"
    if isinstance(value, list):
        return [_compact_general_folded_view(v, _depth=_depth + 1) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    has_structured = isinstance(value.get("structuredContent"), dict)
    for k, v in value.items():
        if k in _FOLDED_STATIC_DOC_KEYS:
            continue
        if k == "content" and has_structured and not value.get("isError"):
            if isinstance(v, list):
                kept_notes = [
                    blk for blk in v
                    if isinstance(blk, dict)
                    and blk.get("type") == "text"
                    and isinstance(blk.get("text"), str)
                    and 0 < len(blk["text"].strip()) <= 160
                    and not blk["text"].lstrip().startswith(("{", "["))
                ]
                sc_summary = value["structuredContent"].get("summary")
                if kept_notes and not (len(kept_notes) == 1 and kept_notes[0]["text"].strip() == sc_summary):
                    out[k] = kept_notes
            continue
        if k == "preview" and value.get("truncated") is True and isinstance(v, str) and len(v) > 320:
            out[k] = v[:240] + " …"
            continue
        if k in _FOLDED_ECHOED_INPUT_KEYS and isinstance(v, (dict, list)) and len(dump(v)) > 512:
            if isinstance(v, dict):
                archived_meta: dict = {"archived": True, "keys": list(v.keys())[:16]}
                if isinstance(v.get("validation_id"), str) and "validation_id" not in value:
                    archived_meta["validation_id"] = v["validation_id"]
                out[k] = archived_meta
            else:
                out[k] = {"archived": True, "items": len(v)}
            continue
        if k in _FOLDED_SCHEMA_TREE_KEYS and isinstance(v, (dict, list)) and len(dump(v)) > 512:
            out[k] = (
                {"archived": True, "keys": list(v.keys())[:16]}
                if isinstance(v, dict)
                else {"archived": True, "items": len(v)}
            )
            continue
        if k == "value" and isinstance(v, (dict, list)) and len(dump(v)) > 1024:
            if isinstance(v, dict):
                meta = {
                    sk: v[sk]
                    for sk in ("section", "canonical_section", "level", "type")
                    if sk in v and isinstance(v[sk], (str, int, float, bool))
                }
                out[k] = {**meta, "archived": True, "keys": list(v.keys())[:16]}
            else:
                out[k] = {"archived": True, "items": len(v)}
            continue
        if k == "series" and isinstance(v, list) and len(dump(v)) > 512:
            out["folded_series"] = _summarize_folded_series(v)
            continue
        if k == "series_by_particle" and isinstance(v, dict) and len(dump(v)) > 512:
            pts = max((len(arr) for arr in v.values() if isinstance(arr, list)), default=0)
            out["folded_series_by_particle"] = {
                "particle_count": len(v),
                "particle_ids": list(v.keys())[:16],
                "point_count": pts,
            }
            continue
        out[k] = _compact_general_folded_view(v, _depth=_depth + 1)
    return out


def _enforce_folded_model_view_cap(model_view: dict) -> dict:
    serialized = dump(model_view)
    if len(serialized) <= FOLDED_TOOL_MAX_CHARS:
        return model_view
    bounded = decode(bounded_tool_json(model_view, serialized, FOLDED_TOOL_MAX_CHARS))
    return bounded if isinstance(bounded, dict) else model_view


_CASE_TOOLS = {
    "discretize_precision_cad_geometry", "prepare_precision_cad_solver_assets",
    "compose_solver_case", "validate_solver_input", "import_solver_case",
}


def _project_case_receipt(data, tool, folded, arguments):
    # Work only on project()'s sanitized copy. The original result handle resolves
    # even fields omitted here, including the full registration and AMR examples.
    if folded and tool == "discretize_precision_cad_geometry" and data.get("manifest"):
        particles = data.get("particles")
        if isinstance(particles, dict):
            for key in ("positions", "volumes", "sizes", "cell_ids", "active_cell_ids", "occupancy_counts"):
                if isinstance(particles.get(key), str) and particles[key].endswith(".npy"):
                    del particles[key]
    frozen = data.get("frozen_input")
    if isinstance(frozen, dict):
        for key in ("assets", "validation_id", "effective_parameters", "resolved_input",
                    "discretization_diagnostics"):
            if key in frozen and key in data and dump(frozen[key]) == dump(data[key]):
                del frozen[key]
        if not frozen:
            del data["frozen_input"]

    params = data.get("parameters")
    if isinstance(params, dict) and arguments:
        args = decode(arguments)
        if isinstance(args, dict) and dump(args.get("parameters")) == dump(params):
            marker = {"same_as_call": "parameters"}
            if len(dump(marker)) < len(dump(params)):
                data["parameters"] = marker

    guide = data.get("discretization_guide")
    if not isinstance(guide, dict):
        return
    if folded:
        # Static how-to text remains available through the result handle.
        for key in ("asset_registration_example", "octree_refinement_guide", "octree_formula"):
            guide.pop(key, None)
    example = guide.get("asset_registration_example")
    if isinstance(example, dict):
        if tool in ("compose_solver_case", "validate_solver_input") and data.get("validation_id"):
            del guide["asset_registration_example"]
        elif "case_grid" in example and example["case_grid"] == guide.get("recommended_octree_grid"):
            del example["case_grid"]
    grid = params.get("grid") if isinstance(params, dict) else None
    if isinstance(grid, dict) and grid.get("kind") == "uniform" and not guide.get("prefer_octree"):
        for key in ("recommended_octree_grid", "octree_formula", "octree_metrics"):
            guide.pop(key, None)
        if not folded and data.get("parameters") is params and guide.get("recommended_uniform_grid") == grid:
            del guide["recommended_uniform_grid"]
    rules = guide.get("octree_refinement_guide")
    counts = guide.get("phase_particle_counts")
    if isinstance(rules, dict) and isinstance(counts, dict):
        scenarios = rules.get("scenarios")
        if guide.get("rigid_part_count") == 0:
            if isinstance(scenarios, dict):
                scenarios.pop("rigid_penetration_or_contact", None)
        if counts.get("deformable") == 0:
            rules.pop("coupled_dry_density_rule", None)
            if isinstance(scenarios, dict):
                scenarios.pop("geotechnical_slope_or_deformable", None)


def _index_diagnostics(data, prefix, folded, *, warnings_only=False):
    # Sample across the original array before generic list truncation. Preserve
    # exact source offsets for JSON Pointer reads after either budget pass.
    cap = 12 if folded else _DIAGNOSTIC_MAX_LIST_ITEMS
    for key in (("warnings",) if warnings_only else ("issues", "warnings", "field_corrections")):
        rows = data.get(key)
        if not isinstance(rows, list) or len(rows) <= cap:
            continue
        if key == "warnings":
            indices = warning_indices(rows, cap, keep_groups=True)
            if len(indices) == len(rows):
                continue
            data[key] = [rows[i] for i in indices]
            data[key + "_detail"] = dict(total=len(rows), indices=indices, json_pointer=prefix + "/" + key)
            continue
        # Give distinct error codes a chance before filling with repeated codes.
        by_code = {}
        for i, row in enumerate(rows):
            if isinstance(row, dict):
                by_code.setdefault(dump(row.get("code", row.get("error_code"))), i)
        indices = []
        seen = set()
        samples = [slot * (len(rows) - 1) // (cap - 1) for slot in range(cap)]
        for index in [0, len(rows) - 1, len(rows) // 2, *by_code.values(), *samples]:
            if len(indices) == cap:
                break
            token = dump(rows[index])
            if token not in seen:
                indices.append(index)
                seen.add(token)
        indices.sort()
        data[key] = [rows[i] for i in indices]
        data[key + "_detail"] = dict(total=len(rows), indices=indices, json_pointer=prefix + "/" + key)


def _compact_fact_state(data: dict) -> dict:
    state = receipt_identity(data)
    for key in ("op_id", "operation_id", "status"):
        if key in data and isinstance(data[key], str) and len(data[key]) <= 128:
            state[key] = data[key]
    for key, limit, fields in (
        ("artifacts", 6, ("artifact_id", "role", "display_name", "name")),
        ("field_corrections", 8, ("code", "wrong_path", "canonical_path", "path")),
    ):
        rows = data.get(key)
        if not isinstance(rows, list):
            continue
        items = []
        for row in rows[:limit]:
            if isinstance(row, dict):
                row = {k: row[k] for k in fields if k in row and isinstance(row[k], str)}
            if len(dump(row)) + len(dump(items)) > 512:
                break
            items.append(row)
        if len(items) < len(rows):
            omitted = "artifacts_omitted" if key == "artifacts" else "items_truncated_for_model"
            items.append({omitted: len(rows) - len(items)})
        state[key] = items
    return state


def project_model_view(value, *, tool_name: str | None = None, folded: bool = False, workspace_root=None,
                       arguments=None, fact_state=None):
    """Build compact, high-signal model_view while preserving full diagnostics and relative paths."""
    norm_tool = _normalize_result_tool_name(tool_name)
    tool = (norm_tool or "").rsplit("__", 1)[-1]
    sanitized = sanitize(value, workspace_root=workspace_root)
    if fact_state is not None and isinstance(sanitized, dict):
        record = sanitized.get("structuredContent", sanitized)
        if isinstance(record, dict):
            fact_state.update(_compact_fact_state(record))
    base = _project(sanitized, folded, case_result=tool in _CASE_TOOLS)
    if not isinstance(base, dict):
        return base
    wrapped = "structuredContent" in base and isinstance(base.get("structuredContent"), dict)
    payload = base["structuredContent"] if wrapped else base
    if not isinstance(payload, dict):
        return _enforce_folded_model_view_cap(base) if folded else base
    prefix = "/structuredContent" if wrapped else ""
    if tool in _CASE_TOOLS:
        _project_case_receipt(payload, tool, folded, arguments)
        for key in ("discretization_guide", "discretization_diagnostics"):
            if isinstance(payload.get(key), dict):
                _index_diagnostics(payload[key], prefix + "/" + key, folded)
    _index_diagnostics(payload, prefix, folded, warnings_only=tool not in _CASE_TOOLS)
    if isinstance(payload.get("job"), dict):
        _index_diagnostics(payload["job"], prefix + "/job", folded, warnings_only=True)
    submission = tool in {"submit_solver_job", "submit_job", "run_simulation"}
    if submission and isinstance(payload.get("job"), dict):
        job_id = payload["job"].get("job_id")
        if not job_id or payload.get("job_link") != f"tianix-job:mpm:{job_id}":
            payload.pop("job_link", None)
    if _is_error_model_payload(base, payload):
        diag_view = _bound_diagnostic_view(base, folded=folded)
        return _enforce_folded_model_view_cap(diag_view) if folded and isinstance(diag_view, dict) else diag_view
    if (submission and payload.get("ok") is True
            and payload.get("job_id") and payload.get("monitoring") == "desktop_background"):
        payload["status_note"] = SUBMISSION_NOTE
    if norm_tool not in HIGH_FREQ_RESULT_TOOLS:
        if not folded:
            return base
        general_folded = _compact_general_folded_view(base)
        return _enforce_folded_model_view_cap(general_folded) if isinstance(general_folded, dict) else general_folded
    if norm_tool in ("get_solver_job", "get_job_status"):
        compact = _compact_job_model_view(payload, folded=folded)
    elif norm_tool in ("get_solver_results", "get_results"):
        compact = _compact_results_model_view(payload, folded=folded)
    else:
        compact = _compact_view_model_view(payload)
    if payload and not compact:
        diag_view = _bound_diagnostic_view(base, folded=folded)
        return _enforce_folded_model_view_cap(diag_view) if folded and isinstance(diag_view, dict) else diag_view
    if wrapped:
        result = {"structuredContent": compact}
        if base.get("isError"):
            result["isError"] = True
        return _enforce_folded_model_view_cap(result) if folded else result
    return _enforce_folded_model_view_cap(compact) if folded else compact


def folded_tool_projection(session, index, *, fact_state=None) -> tuple[dict, list[str]]:
    """Compute lean folded (model_view, non_script_handles) for context_compiler._fold_row without building ui_view."""
    row = session.messages[index]
    ws_root = getattr(session, "cwd", None) or None
    raw = decode(row.get("content", ""))
    fn = tool_function_for_row(session, index) or {}
    tname = fn.get("name")
    model_view = project_model_view(raw, tool_name=tname, folded=True, workspace_root=ws_root,
                                    arguments=fn.get("arguments"), fact_state=fact_state)
    if not isinstance(model_view, dict):
        model_view = {"text": model_view}
    handles = [r["handle"] for r in refs(session, index) if r["kind"] != "script_source"]
    return model_view, handles


def receipt(session, index):
    row = session.messages[index]
    ws_root = getattr(session, "cwd", None) or None
    raw = decode(row["content"])
    ui_view = project(raw, True, workspace_root=ws_root)
    if not isinstance(ui_view, dict):
        ui_view = {"text": ui_view}
    fn = tool_function_for_row(session, index) or {}
    tname = fn.get("name")
    model_view = project_model_view(raw, tool_name=tname, folded=True, workspace_root=ws_root,
                                    arguments=fn.get("arguments"))
    if not isinstance(model_view, dict):
        model_view = {"text": model_view}
    handles = refs(session, index)
    for previous in range(index - 1, -1, -1):
        owner = session.messages[previous]
        if owner.get("role") != "tool":
            for position, call in enumerate(owner.get("tool_calls") or []):
                if call.get("id") == row.get("tool_call_id"):
                    handles.extend(reference(session, previous, *entry) for entry in evidence(session, previous)
                                   if entry[0].startswith(f"{position}-"))
            break
    return dict(schema_version=1, model_view=model_view, ui_view=ui_view, refs=handles)


def _str_fingerprint(value: str):
    if len(value) <= 1024 * 1024:
        return value
    # CPython caches str.__hash__ on the object header, so repeated page checks are O(1)
    # while any in-place replacement with a new string changes len/hash/head/tail immediately.
    return (len(value), hash(value), value[:256], value[-256:])


def _snapshot(row, key):
    # Preserve JSON field order and detect in-place edits even before a save.
    if (key, row.get("role")) in (("result", "tool"), ("text", "user")) and isinstance(row.get("content"), str):
        return _str_fingerprint(row["content"])
    if match := re.fullmatch(r"([0-9]+)-(script|source|code)", key):
        calls = row.get("tool_calls") or []
        if isinstance(calls, list) and (n := int(match[1])) < len(calls):
            call = calls[n]
            fn = call.get("function") if isinstance(call, dict) else None
            raw_args = fn.get("arguments") if isinstance(fn, dict) else None
            if isinstance(raw_args, str):
                return (match[2], _str_fingerprint(raw_args))
    if match := re.fullmatch(r"image-([0-9]+)", key):
        images = row.get("_images") or []
        if isinstance(images, list) and (n := int(match[1])) < len(images):
            image = images[n]
            if (isinstance(image, dict) and len(image) <= 32
                    and all(type(v) is str for v in image.values())):
                return tuple((k, _str_fingerprint(v)) for k, v in image.items())
    return None


_DEFAULT_CACHE_LOCK = threading.RLock()


def _close_stream_silent(stream) -> None:
    try:
        stream.close()
    except OSError:
        pass


class EvidenceCache(dict):
    """Thread-safe evidence pagination cache coordinated with lease lifecycle."""

    def __init__(self) -> None:
        super().__init__()
        self.lock = threading.RLock()
        self.disposed = False


def _cache_lock(cache: dict | None) -> threading.RLock:
    lock = getattr(cache, "lock", None)
    return lock if lock is not None else _DEFAULT_CACHE_LOCK


class _SpillBuffer:
    """Private anonymous disk-backed Unicode random-access buffer for >16 MiB evidence payloads."""

    def __init__(self, text: str):
        self._lock = threading.RLock()
        self.length = len(text)
        self.is_ascii = text.isascii()
        self.unit_bytes = 1 if self.is_ascii else 4
        self._encoding = "ascii" if self.is_ascii else "utf-32-le"
        self._stream = tempfile.TemporaryFile(mode="w+b")
        self._closed = False
        try:
            chunk_chars = 1024 * 1024
            for offset in range(0, self.length, chunk_chars):
                self._stream.write(text[offset:offset + chunk_chars].encode(self._encoding))
            self._stream.flush()
        except Exception:
            _close_stream_silent(self._stream)
            raise
        self._finalizer = weakref.finalize(self, _close_stream_silent, self._stream)

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed or self._stream.closed

    def read_slice(self, start: int, end: int) -> str | None:
        with self._lock:
            if self._closed or self._stream.closed:
                return None
            self._stream.seek(start * self.unit_bytes)
            raw = self._stream.read((end - start) * self.unit_bytes)
        return raw.decode(self._encoding)

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._finalizer()


def clear_evidence_cache(cache: dict | None, *, dispose: bool = False) -> None:
    if cache is None:
        return
    with _cache_lock(cache):
        if dispose and hasattr(cache, "disposed"):
            cache.disposed = True
        if not cache:
            return
        spill = cache.get("spill")
        if isinstance(spill, _SpillBuffer):
            spill.close()
        cache.clear()


def evidence_page(session, params, cache=None):
    """Desktop only. Offsets count Unicode code points in the sanitized representation."""
    handle = params.get("handle")
    start, limit = params.get("start", 0), params.get("limit", 4096)
    if (params.keys() - {"handle", "lease", "start", "limit"}
            or type(start) is not int or start < 0 or type(limit) is not int
            or not 1 <= limit <= 8192 or not isinstance(handle, str) or len(handle) > 256):
        return {"error": "invalid_request"}
    match = re.fullmatch(r"artifact://history/([0-9]{1,12})/([a-z0-9-]+)/[a-f0-9]{64}/[a-f0-9]{64}", handle)
    if match and (index := int(match[1])) < len(session.messages):
        target_key = match[2]
        source = _snapshot(session.messages[index], target_key)
        identity = (session.id, session.cwd, session.version, handle, source)
        lock = _cache_lock(cache)
        text = None
        kind = None
        with lock:
            if getattr(cache, "disposed", False):
                return {"error": "lease_expired"}
            if cache and cache.get("identity") == identity:
                kind = cache["kind"]
                spill = cache.get("spill")
                if isinstance(spill, _SpillBuffer):
                    total_len = spill.length
                    if start > total_len:
                        return {"error": "invalid_request"}
                    end = min(start + limit, total_len)
                    chunk = spill.read_slice(start, end)
                    if chunk is not None:
                        if end == total_len:
                            clear_evidence_cache(cache)
                        return {"kind": kind, "text": chunk, "next": end if end < total_len else None}
                    clear_evidence_cache(cache)
                else:
                    text = cache["text"]
            else:
                clear_evidence_cache(cache)
        if text is None:
            for key, candidate_text, candidate_kind in evidence(session, index, only_key=target_key):
                if isinstance(candidate_text, str) and reference(session, index, key, candidate_text, candidate_kind)["handle"] == handle:
                    text, kind = candidate_text, candidate_kind
                    break
            else:
                return {"error": "evidence_unavailable"}
        total_len = len(text)
        if start > total_len:
            return {"error": "invalid_request"}
        end = min(start + limit, total_len)
        chunk = text[start:end]
        if cache is not None:
            with lock:
                if getattr(cache, "disposed", False):
                    return {"error": "lease_expired"}
                if end == total_len:
                    clear_evidence_cache(cache)
                elif source is not None and not cache:
                    utf8_bytes = len(text) if text.isascii() else len(text.encode("utf-8"))
                    if utf8_bytes <= _MEMORY_CACHE_LIMIT_BYTES:
                        cache.update(identity=identity, text=text, kind=kind)
                    elif utf8_bytes <= _MAX_EVIDENCE_CACHE_BYTES:
                        cache.update(identity=identity, spill=_SpillBuffer(text), kind=kind)
        return {"kind": kind, "text": chunk, "next": end if end < total_len else None}
    return {"error": "evidence_unavailable"}
