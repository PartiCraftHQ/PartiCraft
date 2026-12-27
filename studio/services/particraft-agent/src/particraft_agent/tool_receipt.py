"""Bound model-facing JSON after escaping, without turning receipts into prose."""
import json
import math
import re

from .media import redact_error_text


FAILED_NOTE = "回执时点状态"
SUBMISSION_NOTE = "这是本次回执记录的状态。最新进度见作业链接，未经后续核实不得断言当前仍在排队。"

_STATUS = (
    "isError", "outcome", "submissionState", "submission_state", "ok", "valid", "status",
    "validation_id", "job_id", "idempotency_key", "code", "error_code", "errorCode", "retryable",
    "cuda_status", "requires_user_confirmation", "restart_required", "hot_activated",
    "gateway_refreshed", "action_tool", "download_size_mb", "shared_cuda_dir",
    "exitCode", "exit_code", "returncode", "stage", "progress_phase", "composed", "input_digest", "expires_at",
    "document_id", "revision", "artifact_id", "sha256", "role", "operation_id",
    "spatial_scope", "temporal_sampling", "sampled_step_count", "valid_sample_count", "submitted", "selected_frame_path",
)
_TEXT = ("message", "summary", "hint", "error", "reason", "detail", "diagnostic", "stderr", "next_step")
_COVERAGE = ("sampling_basis", "unsampled_solid_count", "boundary_only_solid_count",
             "no_strict_interior_solid_count", "no_candidate_solid_count")
_ROW = _STATUS + _TEXT + _COVERAGE + (
    "id", "units", "prefer_octree", "uniform_cell_count", "tool", "parameter",
    "severity", "pointer", "path", "canonical_path", "wrong_path", "part_id", "solid_index", "role_tag",
    "characteristic_thickness_mm", "particle_spacing_mm", "representation", "asset_path", "particle_grid_source", "particles_per_axis", "particle_count",
    "excluded_rigid_particles", "particle_spacing_xyz_m", "phase", "particle_bounds_m", "grid_kind",
    "cell_aspect_ratio", "h_min_m", "h_root_m", "h_min_vec_m", "h_root_vec_m", "n_ppc_1d",
    "refinement_factor", "domain_bounds_m", "max_level", "particle_spacing_m", "particles", "cells",
    "particles_omitted", "planned_frames", "state", "phase_particle_counts", "solid", "deformable",
    "fluid", "total", "rigid_part_count", "combined_tight_bounds_m",
    "origin_m", "lengths_m", "bounds_m", "spacing_mm", "kind", "field", "expected", "actual",
)
_LISTS = ("issues", "warnings", "field_corrections", "assets", "prepared_parts", "distributions",
          "validation_stale_reason")
_DETAILS = ("document_asset", "asset", "effective_parameters", "resolved_input",
            "discretization_diagnostics", "discretization_guide", "estimate", "follow_up", "error")
_PREVIEWS = ("input_preview", "discretization_preview")
_SECRET_FIELD = re.compile(
    r'(?i)("(?:api[_-]?key|authorization|password|secret|(?:access_|refresh_)?token|client_secret)"\s*:\s*)'
    r'"(?:[^"\\]|\\.)*"'
)


def _dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _fields(data, keys, text_limit):
    result = {}
    for key in keys:
        value = data.get(key)
        if value is None and key in data:
            result[key] = None
        elif isinstance(value, str):
            if key in _TEXT and text_limit:
                result[key] = redact_error_text(value[:4096], max_chars=text_limit)
            elif key not in _TEXT and len(value) <= 512 and redact_error_text(value, max_chars=0) == value:
                # Never fabricate a valid-looking identifier by shortening it.
                result[key] = value
        elif isinstance(value, (bool, int)) or isinstance(value, float) and math.isfinite(value):
            result[key] = value
        elif isinstance(value, list) and len(value) <= 6 and all(
                type(n) in (int, float) and math.isfinite(n) for n in value):
            result[key] = value
    return result


def receipt_identity(data, *, header=False):
    """Read only known output locations. Never infer identity from arguments or preview text."""
    result = _fields(data, ("document_id", "revision", "validation_id", "job_id"), 0)
    job = data.get("job")
    if isinstance(job, dict):
        for key, value in _fields(job, ("job_id", "validation_id"), 0).items():
            result.setdefault(key, value)
    doc = data.get("document")
    if not isinstance(doc, dict):
        doc = {}
    identity = _fields(doc, ("id", "revision"), 0)
    if identity.get("id") is not None:
        result["document_id"] = identity["id"]
    if identity.get("revision") is not None:
        result["document_revision"] = identity["revision"]
        if header:
            result.setdefault("revision", identity["revision"])
    params = doc.get("parameters")
    for kind in ("feature", "entity", "solid", "face"):
        plural = "entities" if kind == "entity" else kind + "s"
        rows = data.get(kind + "_ids")
        if not isinstance(rows, list):
            rows = doc.get(plural, data.get(plural))
        if not isinstance(rows, list) and isinstance(params, dict):
            rows = params.get(plural)
        if isinstance(rows, list):
            result[kind + "_count"] = len(rows)
            if kind in ("feature", "entity"):
                ids = []
                for row in rows if len(rows) <= 6 else [*rows[:5], rows[-1]]:
                    key = row.get("id") if isinstance(row, dict) else row
                    if isinstance(key, str) and len(key) <= 64 and redact_error_text(key, max_chars=0) == key:
                        ids.append(key)
                if ids:
                    result[kind + "_ids"] = ids
    if isinstance(data.get("measurements"), dict):
        result.update(_fields(data["measurements"], ("instance_count", "solid_count"), 0))
    return result


def _warning_risk(row):
    """Rank comparable samples within one warning code, using measured coverage."""
    def number(key, default):
        value = row.get(key)
        return value if type(value) in (int, float) and math.isfinite(value) else default

    particles = number("particle_count", math.inf)
    spacing = number("particle_spacing_mm", 0)
    thickness = number("characteristic_thickness_mm", math.inf)
    ratio = thickness / spacing if spacing > 0 else math.inf
    return (particles == 0, number("unsampled_solid_count", 0),
            number("boundary_only_solid_count", 0), -particles, -ratio)


def warning_indices(rows, count, *, keep_groups=False):
    """Select representatives before filling spare slots, retaining original row order."""
    if len(rows) <= count:
        return list(range(len(rows)))
    groups = {}
    priority = {"fatal": 0, "error": 1, "warning": 2, "warn": 2, "info": 4}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        key = (str(row.get("severity", "")).lower(), str(row.get("code", row.get("error_code", ""))))
        risk = _warning_risk(row)
        first, _, worst_risk = groups.setdefault(key, (index, index, risk))
        if risk > worst_risk:
            groups[key] = (first, index, risk)
    ordered = sorted(groups, key=lambda key: priority.get(key[0], 3))
    indices = dict.fromkeys(groups[key][slot] for slot in (0, 1) for key in ordered)
    if keep_groups and len(indices) >= count:
        return sorted(indices)
    indices.update(dict.fromkeys(i * (len(rows) - 1) // max(1, count - 1) for i in range(count)))
    return sorted(list(indices)[:count])


def _preview_links(data, limit):
    links = data.get("view_links")
    if limit and isinstance(links, dict):
        return {"view_links": {str(k): redact_error_text(v[:512], max_chars=limit)
                               for k, v in list(links.items())[:6] if isinstance(v, str)}}
    if limit and isinstance(links, list):
        return {"view_links": [redact_error_text(v[:512], max_chars=limit) for v in links[:6] if isinstance(v, str)]}
    return {}


def _preview_fields(data, limit):
    result = {}
    for key in _PREVIEWS:
        block = data.get(key)
        if not isinstance(block, dict):
            continue
        fields = _ROW if limit else ("ok", "message", "reason", "error", "code")
        preview = _fields(block, fields + ("generated", "preview_requested", "active_cad_revision"), limit or 48)
        if isinstance(block.get("error"), dict):
            preview["error"] = _fields(block["error"], ("code", "message", "reason"), limit or 48)
        if isinstance(block.get("phase_particle_counts"), dict) and limit:
            preview["phase_particle_counts"] = _fields(block["phase_particle_counts"], _ROW, limit)
        result[key] = {**preview, **_preview_links(block, limit)}
    if result:
        result.update(_preview_links(data, limit))
    return result


def compact_cad(data, count=0):
    block = data.get("cad_diagnostics")
    if not isinstance(block, dict):
        return {}
    result = _fields(block, _COVERAGE + ("severity", "sampling_partial",
                             "affected_part_count", "section_issue", "section_policy",
                             "section_group_count", "section_level_count"), 0)
    if not result:
        return {}
    for key in ("parts", "sections"):
        rows = block.get(key)
        if count and isinstance(rows, list):
            result[key] = [_fields(row, _COVERAGE + ("part_id", "receipt", "solid_index", "axis", "levels_mm",
                                         "level_count", "boundary_only_solid_indices", "no_strict_interior_solid_indices",
                                         "unsampled_solid_indices", "no_candidate_solid_indices"), 0)
                           for row in rows[:count] if isinstance(row, dict)]
    return {"cad_diagnostics": result}


def _project(data, count, limit, prefix):
    result = {**receipt_identity(data, header=True), **compact_cad(data, count),
              **_fields(data, _STATUS + _TEXT + _COVERAGE + ("path",), limit)}
    if not count:
        result.pop("feature_ids", None)
        result.pop("entity_ids", None)
    result.update(_preview_fields(data, limit))
    vision = data.get("vision_context")
    if isinstance(vision, dict) and any(key in vision for key in _PREVIEWS):
        result["vision_context"] = {**_fields(vision, ("kind",), 0), **_preview_fields(vision, limit)}
    if isinstance(data.get("action_args"), dict):
        result["action_args"] = _fields(data["action_args"], ("action",), 0)
    validation = data.get("validation")
    if isinstance(validation, dict) and (coverage := _fields(validation, _COVERAGE, 0)):
        result["validation"] = coverage
    if not count:
        return result
    if isinstance(data.get("per_part_particle_counts"), dict):
        result["per_part_particle_counts"] = dict(list(data["per_part_particle_counts"].items())[:count])
    if isinstance(data.get("discretization_guide"), dict):
        result.update(_fields(data, ("role_tag", "representation", "asset_path", "particle_count",
                                     "particle_spacing_m", "spacing_mm", "particles_per_axis",
                                     "world_bounds_m"), limit))
        features = data.get("feature_ids")
        if isinstance(features, list):
            result["feature_ids"] = [f for f in features[:count] if isinstance(f, str)
                                     and redact_error_text(f, max_chars=0) == f]
    if isinstance(data.get("task"), dict):
        task_fields = _fields(
            data["task"],
            ("task_id", "title", "status", "exit_code", "seq", "log_bytes", "error"),
            limit,
        )
        if task_fields:
            result["task"] = task_fields
    for key in _DETAILS:
        block = data.get(key)
        if isinstance(block, dict):
            result[key] = _fields(block, _ROW, limit)
            if isinstance(block.get("phase_particle_counts"), dict):
                result[key]["phase_particle_counts"] = _fields(block["phase_particle_counts"], _ROW, limit)
            if key == "discretization_guide":
                for sub_k in ("recommended_octree_grid", "recommended_uniform_grid"):
                    sub_blk = block.get(sub_k)
                    if isinstance(sub_blk, dict):
                        result[key][sub_k] = _fields(sub_blk, _ROW, limit)
                        for axis in ("origin_m", "lengths_m"):
                            if axis in result[key] and result[key][sub_k].get(axis) == result[key][axis]:
                                del result[key][sub_k][axis]
    for key in (None, "discretization_diagnostics", "discretization_guide"):
        source, target = (data, result) if key is None else (data.get(key), result.get(key))
        if not isinstance(target, dict) or not isinstance(source, dict):
            continue
        for name in _LISTS:
            rows = source.get(name)
            if isinstance(rows, list):
                projected_rows = []
                detail = source.get(name + "_detail")
                positions = list(range(min(count, len(rows))))
                if name in ("issues", "warnings", "field_corrections") and (detail or len(rows) > count):
                    if name == "warnings":
                        # Shorten verbose messages before dropping distinct groups.
                        positions = warning_indices(rows, count, keep_groups=count > 1)
                    elif len(rows) > count:
                        positions = ([0, len(rows) - 1] if count == 1 else
                                     [i * (len(rows) - 1) // (count - 1) for i in range(count)])
                        if count >= 4:
                            positions[count // 2] = len(rows) // 2
                    indices = detail.get("indices") if isinstance(detail, dict) else None
                    total = detail.get("total") if isinstance(detail, dict) else None
                    if (not isinstance(indices, list) or len(indices) != len(rows)
                            or type(total) is not int or not all(type(i) is int for i in indices)):
                        indices, total = range(len(rows)), len(rows)
                    path = prefix if key is None else prefix + "/" + key
                    target[name + "_detail"] = dict(total=total, indices=[indices[i] for i in positions],
                                                    json_pointer=path + "/" + name)
                for pos in positions:
                    row = rows[pos]
                    if isinstance(row, dict):
                        item_proj = _fields(row, _ROW, limit)
                        if name == "field_corrections" and "example" in row and limit:
                            ex_raw = row["example"]
                            try:
                                ex_dump = _dump(ex_raw)
                            except (TypeError, ValueError):
                                ex_dump = ""
                            if ex_dump and len(ex_dump) <= max(160, limit) and not _SECRET_FIELD.search(ex_dump):
                                item_proj["example"] = ex_raw
                        projected_rows.append(item_proj)
                    elif isinstance(row, str):
                        projected_rows.append(redact_error_text(row[:4096], max_chars=limit))
                target[name] = projected_rows
                total_rows = target.get(name + "_detail", {}).get("total", len(rows))
                if total_rows > len(target[name]):
                    target[name + "_omitted"] = total_rows - len(target[name])
    return result


def _job_fields(source, *keys):
    """Status codes, opaque public handles and finite scalar diagnostics only."""
    if not isinstance(source, dict):
        return {}
    return {k: v for k, v in _fields(source, keys, 0).items()
            if not isinstance(v, list) and (not isinstance(v, str) or re.fullmatch(r"[\w.:-]+", v))}


def _job_text(source, *keys):
    result = {}
    for key in keys:
        value = source.get(key)
        if isinstance(value, str):
            text = redact_error_text(value[:4096], max_chars=480)
            # No local paths, credentials, or verbatim log tails in model receipts.
            text = re.sub(r"""(?i)(?:[a-z]:)?[/\\].*|\b[\w.-]*(?:token|secret|password|api[_-]?key|authorization)"""
                          r"""["']?\s*[:=].*""", "[REDACTED]", text)
            result[key] = text
    return result


def _bounded_job(outer, data, wrapper, budget):
    """Keep the public job envelope, in priority order even on a second compaction."""
    job = data["job"]
    public = {"job": {}}
    result = public if outer is data else {"structuredContent": public}
    if len(_dump(result)) > budget:
        return "{}"

    def add(target, values):
        for key, value in values.items():
            if isinstance(value, dict):
                child = target.setdefault(key, {})
                if not isinstance(child, dict):
                    continue
                add(child, value)
                if not child:
                    target.pop(key)
            elif key not in target:
                target[key] = value
                if len(_dump(result)) > budget:
                    target.pop(key)

    # ok describes the tool call. Only job.status describes the calculation.
    state = ("isError", "outcome", "submissionState", "submission_state")
    if outer is not data:
        add(result, _job_fields(outer, *state))
    add(public, _job_fields(data, *state))
    item = public["job"]
    add(item, _job_fields(job, "status", "job_id", "validation_id", *state))
    add(public, _job_fields(data, "validation_id", "document_id", "revision"))
    exit_codes = ("returncode", "exit_code", "exitCode")
    codes = ("code", "error_code", *exit_codes)
    error = job.get("error") if isinstance(job.get("error"), dict) else {}
    details = error.get("details") if isinstance(error.get("details"), dict) else {}
    add(item, _job_fields(job, *exit_codes, "stage", "progress_phase"))
    add(public, _job_fields(data, *exit_codes, "stage", "progress_phase"))
    add(public, _preview_fields(data, 96))
    add(item, {"error": {**_job_fields(error, *exit_codes), "details": _job_fields(details, *exit_codes)}})
    # Preserve the snapshot and its destination before optional revision and progress data.
    job_id = item.get("job_id")
    matching_link = job_id and data.get("job_link") == f"tianix-job:mpm:{job_id}"
    failed = item.get("status") == "failed"
    if data.get("status_note") in (SUBMISSION_NOTE, FAILED_NOTE):
        add(public, {"status_note": FAILED_NOTE if failed else SUBMISSION_NOTE})
    if matching_link and (failed or "status_note" in public):
        add(public, {"job_link": data["job_link"]})
    add(public, _job_fields(data, "ok", "finished"))
    add(item, _job_fields(job, *codes))
    add(item, {"error": {**_job_fields(error, *codes), "details": _job_fields(details, *codes)}})
    if failed:
        # Reserve the JSON envelope first, then fit the already-redacted text.
        key = "message" if error else "error"
        text = _job_text(error or job, key).get(key)
        if text:
            target = item.setdefault("error", {}) if error else item
            target[key] = ""
            room = budget - len(_dump(result))
            if room > 0:
                if len(_dump(text)) - 2 <= room:
                    target[key] = text
                else:
                    used = 1  # ellipsis
                    for index, char in enumerate(text):
                        used += len(_dump(char)) - 2
                        if used > room:
                            break
                    target[key] = text[:index] + "…"
            else:
                target.pop(key)
                if error and not target:
                    item.pop("error")
    add(item, _job_fields(job, "cancel_requested", "cancelled"))
    add(public, _job_fields(data, "idempotency_key"))
    prefix = "" if outer is data else "/structuredContent"
    for source, target, path in ((job, item, prefix + "/job"), (data, public, prefix)):
        if not isinstance(source.get("warnings"), list) or not source["warnings"]:
            continue
        diagnostics = {k: source[k] for k in ("warnings", "warnings_detail") if k in source}
        for count, limit in ((12, 192), (4, 96), (2, 48), (1, 48)):
            projected = _project(diagnostics, count, limit, path)
            if len(_dump(result)) + len(_dump(projected)) <= budget:
                target.update(projected)
                break
    if outer is not data:
        add(result, _job_fields(outer, "idempotency_key"))
    add(item, _job_fields(job, "result_revision"))
    progress = job.get("progress") if isinstance(job.get("progress"), dict) else {}
    diag = progress.get("diagnostics")
    add(item, {"progress": {**_job_fields(progress, "fraction", "phase", "step"),
                            "diagnostics": _job_fields(diag, "step", "time_s", "end_time_s", "saved_frames")}})
    follow = data.get("follow_up")
    if job_id and isinstance(follow, dict) and follow.get("job_id") == job_id:
        add(public, {"follow_up": _job_fields(follow, "state", "id", "intentRevision", "job_id", "validation_id")})
    source = data.get("result_source")
    if job_id and isinstance(source, dict) and source.get("job_id") == job_id:
        add(public, {"result_source": _job_fields(source, "read_only", "manifest_revision", "job_id", "workspace_id")})
    add(result, wrapper)
    add(public, _job_fields(data, "validation_id", "analysis_id", "manifest_revision", *codes))
    if job_id and data.get("job_id") == job_id:
        add(public, _job_fields(data, "job_id", "status"))
    if matching_link:
        add(public, {"job_link": data["job_link"]})
    add(item, _job_fields(job, "resumable", "validation_id", "workspace_id", "operation_id", "input_digest",
                          "manifest_revision", "started_at", "completed_at"))
    add(item, {"error": {**_job_fields(error, "retryable", "fault_id"),
                         "details": _job_fields(details, "fault_id", "classification", "last_stage", "cuda_status")}})
    refs = job.get("diagnostic_artifacts")
    if isinstance(refs, list):
        add(item, {"diagnostic_artifacts": [_job_fields(r, "artifact_id", "role", "sha256") for r in refs[:4]]})
    add(item, {"progress": {"diagnostics": _job_fields(
        diag, "dt_s", "elapsed_seconds", "eta_seconds", "native_stage", "worker_state", "queue_position",
        "equilibrium_step", "equilibrium_time_s", "equilibrium_end_s")}})
    add(item, {"error": {**_job_text(error, "message", "hint", "summary"),
                         "details": _job_text(details, "public_summary")}})
    add(item, _job_text(job, "cancel_reason", "error"))
    add(item, {"progress": _job_text(progress, "message")})
    add(public, {"events": _job_fields(data.get("events"), "next_seq", "has_more")})
    add(public, _job_text(data, "summary", "message"))
    return _dump(result)


ANALYTICS_SCALAR_FIELDS = (
    "ok", "query", "mode", "metric", "summary",
    "status", "valid_sample_count",
    "spatial_scope", "temporal_sampling", "sampled_step_count",
    "phase", "field_id", "component", "unit", "lossy",
    "frame_index", "frame_count", "selected_count", "evaluated_count",
    "sampled_count", "inline_truncated", "auto_eval_stride",
    "point_m", "radius_m", "csv_path", "global_min", "global_max",
)


def _bounded_analytics(outer, data, wrapper, budget):
    """Preserve quantitative analytics summary, unit, source, and extrema when multi-particle series exceed budget."""
    public = {}
    for k in (
        *ANALYTICS_SCALAR_FIELDS,
        "job_id", "manifest_revision", "dataset_id", "precision", "columns",
        "extrema_by_metric", "extrema_by_particle", "result_source", "quantiles",
    ):
        if k in data and data[k] is not None:
            public[k] = data[k]
    result = {**wrapper, **public} if outer is data else {**wrapper, "structuredContent": public}
    encoded = _dump(result)
    if len(encoded) <= budget:
        return encoded
    # If extrema_by_particle itself pushed past a tight budget, trim particle extrema list before dropping core scalars.
    ebp = public.get("extrema_by_particle")
    if isinstance(ebp, dict) and len(ebp) > 8:
        kept = list(ebp.keys())[:8]
        public["extrema_by_particle"] = {k: ebp[k] for k in kept}
        public["extrema_particles_omitted"] = len(ebp) - len(kept)
        encoded = _dump(result)
        if len(encoded) <= budget:
            return encoded
    for drop_k in ("extrema_by_particle", "extrema_by_metric", "summary", "quantiles"):
        public.pop(drop_k, None)
        encoded = _dump(result)
        if len(encoded) <= budget:
            return encoded
    return "{}"


def _schema_catalog(data, structured, budget):
    value = data["value"]
    selection = data["selection"] if isinstance(data.get("selection"), dict) else {}
    pointers = selection.get("pointers") or [""]
    prefix = pointers[0] if isinstance(pointers[0], str) else ""
    props = value.get("properties")
    if isinstance(props, dict):
        prefix += "/properties"
    else:
        props = value
    fields = {}
    catalog = {"fields": fields, "field_count": len(props)}
    result = {"truncated": True, "value": catalog}
    if structured:
        result = {"structuredContent": result}
    for key, spec in props.items():
        path = prefix + "/" + key.replace("~", "~0").replace("/", "~1")
        item = {"pointer": path, "required": isinstance(value.get("required"), list) and key in value["required"]}
        if isinstance(spec, dict):
            item["type"] = spec.get("type", "object" if "properties" in spec else "schema")
            if "enum" in spec:
                item["enum"] = spec["enum"]
            if spec.get("required"):
                item["required_fields"] = spec["required"]
        else:
            item["type"] = type(spec).__name__
        fields[key] = item
        if len(_dump(result).encode()) > min(8191, budget):
            item.pop("enum", None)
            item.pop("required_fields", None)
            if len(_dump(result).encode()) > min(8191, budget):
                del fields[key]
                break
    return _dump(result) if fields else None


def _first_error(data, outer, budget):
    for key in ("issues", "errors", "field_corrections"):
        rows = data.get(key)
        if not isinstance(rows, list):
            continue
        issue = next((row for row in rows if isinstance(row, dict)
                      and row.get("severity") not in ("warning", "info")), None)
        if not issue:
            continue
        for limit in (96, 64, 32, 16):
            row = _fields(issue, ("code", "path", "pointer"), 0)
            row["message"] = redact_error_text(str(issue.get("message", ""))[:4096], max_chars=0)[:limit]
            core = {**_fields(data, ("ok", "error_code", "outcome"), 0), key: [row]}
            result = {"structuredContent": core} if data is not outer else core
            if outer.get("isError"):
                result["isError"] = True
            encoded = _dump({"truncated": True, **result})
            if len(encoded) <= budget:
                return encoded


def bounded_tool_json(compact, serialized, budget):
    """Project only explicit receipt fields. Never recover IDs from nested inputs or text."""
    outer = compact if isinstance(compact, dict) else {}
    structured = outer.get("structuredContent")
    data = structured if isinstance(structured, dict) else outer
    if (isinstance(data.get("value"), dict) and len(serialized) > 8192
            and ("properties" in data["value"] or "selection" in data or "top_level" in data)
            and not outer.get("isError") and not data.get("error_code")):
        catalog = _schema_catalog(data, data is not outer, budget)
        if catalog:
            return catalog
    wrapper = {"truncated": True, "originalChars": len(serialized)}
    if outer.get("isError"):
        wrapper["isError"] = True
    if isinstance(data.get("job"), dict) and ("job_id" in data["job"] or "status" in data["job"]):
        return _bounded_job(outer, data, wrapper, budget)
    if not outer.get("isError") and data.get("ok") is True and data.get("query") in ("stats", "probe", "time_series"):
        return _bounded_analytics(outer, data, wrapper, budget)
    receipt = any(k in data for k in ("validation_id", "job_id", "outcome", "submissionState", "submission_state",
                               "issues", "errors", "warnings", "cad_diagnostics", "discretization_guide", "assets", "prepared_parts", "document_asset", "error_code",
                               "field_corrections", "idempotency_key"))
    vision = data.get("vision_context")
    has_preview = any(key in data or (isinstance(vision, dict) and key in vision) for key in _PREVIEWS)
    if receipt or has_preview or outer.get("isError") or "outcome" in outer:
        if budget <= 300 and (error := _first_error(data, outer, budget)):
            return error
        for count, limit in ((12, 640), (8, 360), (4, 192), (2, 48), (1, 48), (0, 0)):
            if not count and (error := _first_error(data, outer, budget)):
                return error
            public = _project(data, count, limit, "" if data is outer else "/structuredContent")
            if data is outer:
                result = {**wrapper, **public}
            else:
                result = {**wrapper, **_fields(outer, _STATUS, 0), "structuredContent": public}
            encoded = _dump(result)
            if len(encoded) <= budget:
                return encoded
        # Very small contexts still need the actual status, not an excerpt
        # containing a different validation from a diagnostic or prior input.
        for target in (public, result):
            for key in reversed(tuple(target)):
                if key not in ("structuredContent", "outcome", "isError", "ok", "submissionState", "submission_state"):
                    target.pop(key)
                    if data is outer:
                        result.pop(key, None)
                    encoded = _dump(result)
                    if len(encoded) <= budget:
                        return encoded
        return "{}"
    # Other tools (logs, catalogs, etc.) still need a readable head and tail.
    # Escape expansion is data-dependent, so measure the complete JSON object.
    header_keys = _STATUS + ("path", "summary", "message", "error")
    identity = receipt_identity(data, header=True)
    header = {**wrapper, **_fields(outer, header_keys, 240)}
    if isinstance(structured, dict):
        header["structuredContent"] = {**identity, **_fields(structured, header_keys, 240)}
        if isinstance(structured.get("task"), dict):
            compact_task = _fields(
                structured["task"],
                ("task_id", "title", "status", "exit_code", "seq", "log_bytes", "error"),
                160,
            )
            if compact_task:
                header["structuredContent"]["task"] = compact_task
    else:
        header.update(identity)
    for key in ("originalChars", "truncated"):
        if len(_dump(header)) <= budget:
            break
        header.pop(key, None)
    if len(_dump(header)) > budget:
        if identity:
            for key in ("feature_ids", "entity_ids", None):
                if key:
                    identity.pop(key, None)
                core = {**_fields(data, _STATUS, 0), **identity}
                minimal = {**wrapper, "structuredContent": core} if data is not outer else {**wrapper, **core}
                if len(_dump(minimal)) <= budget:
                    return _dump(minimal)
        header = {"isError": True} if outer.get("isError") else {"truncated": True}
        return _dump(header) if len(_dump(header)) <= budget else "{}"
    safe = _SECRET_FIELD.sub(r'\1"[REDACTED]"', serialized)
    preview = redact_error_text(safe[:budget] + " … " + safe[-budget:], max_chars=0)
    low, high = 0, min(budget, len(preview))
    best = _dump(header)
    while low < high:
        size = (low + high + 1) // 2
        head = size * 2 // 3
        encoded = _dump(dict(header, preview=preview[:head] + " … " + preview[-(size-head):]))
        if len(encoded) <= budget:
            best, low = encoded, size
        else:
            high = size - 1
    return best
