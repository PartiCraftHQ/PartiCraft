"""Python mirror and runtime validators for contracts/host_public v1.

Keep SCHEMA_SHA256 and enums strictly synchronized with
``frontend-studio/contracts/host_public/*.schema.json`` (verified offline by
``contracts/host_public/check-host-contract.cjs`` and
``tests/test_host_public_contracts.py``).
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

CONTRACT_VERSION = "0.0.1"
SCHEMA_VERSION = 1

SCHEMA_SHA256: dict[str, str] = {
    "operation.schema.json": "45f5ca386e39f6203133030f6a3a8cf3cdf5fb902c33dba112624ef29438fd2e",
    "resource_handle.schema.json": "4d852f3b143262a8b2f60a5901c09f6bb76b545bd2344e6cb8fa7ce5235d7734",
    "telemetry_record.schema.json": "43f9e5fa5fb8d379cafbfcecf769df68ceca0b0f6ef2bd538e8338000cc2109c",
    "tool_receipt.schema.json": "44555aae1107322e98bc430b913e19a5700e908b41a2f2c82b6e20c5e6fa59c6",
}

OPERATION_KINDS = frozenset({
    "project_python",
    "solver_job",
    "cad_read",
    "discretization",
    "export",
    "cuda_setup",
})

OPERATION_STATUSES = frozenset({
    "queued",
    "running",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
    "unknown",
})

CONTINUATION_STATES = frozenset({
    "waiting",
    "running",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
})

RESOURCE_KINDS = frozenset({
    "cad_mesh",
    "cad_summary",
    "result_frame",
    "octree_grid",
    "discretization_layer",
    "task_log",
    "script_source",
    "image",
})

RESOURCE_FORMATS = frozenset({
    "mpb1",
    "json",
    "text/plain",
    "image/png",
    "image/jpeg",
    "image/webp",
})

RESOURCE_UNITS = frozenset({"mm", "m", "bytes", "dimensionless"})
RESOURCE_PRECISIONS = frozenset({"float64", "float32", "uint32", "exact"})

TRIGGER_REASONS = frozenset({
    "new_turn",
    "await_resume",
    "tool_loop",
    "correction",
    "truncation_continue",
    "wrap",
    "title",
    "schedule",
    "transport_retry",
    "image_fallback_retry",
})

COST_SOURCES = frozenset({"provider_reported", "estimated", "mixed", "unknown"})

FORBIDDEN_TELEMETRY_KEYS = frozenset({
    "prompt",
    "messages",
    "conversation_text",
    "script_source",
    "api_key",
    "access_token",
})

_OP_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_HANDLE_RE = re.compile(r"^(?:resource|artifact)://[A-Za-z0-9_.:/-]{8,256}$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _is_non_negative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_non_negative_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def validate_operation(payload: dict[str, Any]) -> list[str]:
    """Validate an operation record against operation.schema.json v1."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["operation payload must be an object"]
    op_id = payload.get("op_id")
    if not isinstance(op_id, str) or not _OP_ID_RE.match(op_id):
        errors.append("op_id must match ^[A-Za-z0-9_.:-]{1,128}$")
    if payload.get("kind") not in OPERATION_KINDS:
        errors.append(f"kind must be one of {sorted(OPERATION_KINDS)}")
    if payload.get("status") not in OPERATION_STATUSES:
        errors.append(f"status must be one of {sorted(OPERATION_STATUSES)}")
    if not _is_non_negative_int(payload.get("seq")):
        errors.append("seq must be a non-negative integer")
    for int_field in ("log_offset", "log_bytes"):
        if int_field in payload and not _is_non_negative_int(payload[int_field]):
            errors.append(f"{int_field} must be a non-negative integer")
    if "log_delta" in payload and not isinstance(payload["log_delta"], str):
        errors.append("log_delta must be a string")
    if "unchanged" in payload and not isinstance(payload["unchanged"], bool):
        errors.append("unchanged must be a boolean")
    if "exit_code" in payload and payload["exit_code"] is not None:
        if not isinstance(payload["exit_code"], int) or isinstance(payload["exit_code"], bool):
            errors.append("exit_code must be an integer or null")
    continuation = payload.get("continuation")
    if continuation is not None:
        if not isinstance(continuation, dict):
            errors.append("continuation must be an object or null")
        else:
            if "state" in continuation and continuation["state"] not in CONTINUATION_STATES:
                errors.append(f"continuation.state must be one of {sorted(CONTINUATION_STATES)}")
            if "intent_revision" in continuation and not _is_non_negative_int(continuation["intent_revision"]):
                errors.append("continuation.intent_revision must be a non-negative integer")
    return errors


def validate_resource_handle(payload: dict[str, Any]) -> list[str]:
    """Validate a resource handle against resource_handle.schema.json v1."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["resource_handle payload must be an object"]
    handle = payload.get("handle")
    if not isinstance(handle, str) or not _HANDLE_RE.match(handle):
        errors.append("handle must match ^(?:resource|artifact)://[A-Za-z0-9_.:/-]{8,256}$")
    workspace_scope = payload.get("workspace_scope")
    if not isinstance(workspace_scope, str) or not workspace_scope:
        errors.append("workspace_scope must be a non-empty string")
    if payload.get("kind") not in RESOURCE_KINDS:
        errors.append(f"kind must be one of {sorted(RESOURCE_KINDS)}")
    revision = payload.get("revision")
    if not (isinstance(revision, (int, str)) and not isinstance(revision, bool)):
        errors.append("revision must be an integer or string")
    if payload.get("format") not in RESOURCE_FORMATS:
        errors.append(f"format must be one of {sorted(RESOURCE_FORMATS)}")
    if payload.get("unit") not in RESOURCE_UNITS:
        errors.append(f"unit must be one of {sorted(RESOURCE_UNITS)}")
    if "precision" in payload and payload["precision"] not in RESOURCE_PRECISIONS:
        errors.append(f"precision must be one of {sorted(RESOURCE_PRECISIONS)}")
    if not _is_non_negative_int(payload.get("byte_length")):
        errors.append("byte_length must be a non-negative integer")
    if "content_sha256" in payload:
        sha = payload["content_sha256"]
        if not isinstance(sha, str) or not _SHA256_RE.match(sha):
            errors.append("content_sha256 must be a 64-char hex digest")
    return errors


def validate_tool_receipt(payload: dict[str, Any]) -> list[str]:
    """Validate a three-way tool receipt against tool_receipt.schema.json v1."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["tool_receipt payload must be an object"]
    if payload.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must equal {SCHEMA_VERSION}")
    if not isinstance(payload.get("model_view"), dict):
        errors.append("model_view must be an object")
    if "ui_view" in payload and payload["ui_view"] is not None and not isinstance(payload["ui_view"], dict):
        errors.append("ui_view must be an object or null")
    refs = payload.get("refs")
    if not isinstance(refs, list):
        errors.append("refs must be a list")
    else:
        for idx, ref in enumerate(refs):
            for err in validate_resource_handle(ref):
                errors.append(f"refs[{idx}]: {err}")
    if "truncated" in payload and not isinstance(payload["truncated"], bool):
        errors.append("truncated must be a boolean")
    return errors


def validate_telemetry_record(payload: dict[str, Any]) -> list[str]:
    """Validate a local telemetry record against telemetry_record.schema.json v1."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["telemetry_record payload must be an object"]
    leaked = sorted(FORBIDDEN_TELEMETRY_KEYS.intersection(payload.keys()))
    if leaked:
        errors.append(f"forbidden raw/secret telemetry fields present: {leaked}")
    record_type = payload.get("record_type")
    if record_type == "ai_request":
        if not isinstance(payload.get("session_id"), str) or not payload["session_id"]:
            errors.append("session_id must be a non-empty string")
        if payload.get("trigger_reason") not in TRIGGER_REASONS:
            errors.append(f"trigger_reason must be one of {sorted(TRIGGER_REASONS)}")
        if not isinstance(payload.get("provider"), str):
            errors.append("provider must be a string")
        if not isinstance(payload.get("model"), str):
            errors.append("model must be a string")
        if not _is_non_negative_int(payload.get("created_timestamp")):
            errors.append("created_timestamp must be a non-negative integer")
        if "cost_source" in payload and payload["cost_source"] not in COST_SOURCES:
            errors.append(f"cost_source must be one of {sorted(COST_SOURCES)}")
        for int_key in (
            "seg1_system_bytes",
            "seg2_tools_bytes",
            "seg3_folded_bytes",
            "seg4_snapshot_bytes",
            "seg5_active_bytes",
            "image_count",
        ):
            if int_key in payload and not _is_non_negative_int(payload[int_key]):
                errors.append(f"{int_key} must be a non-negative integer")
    elif record_type == "desktop_trace":
        if not isinstance(payload.get("trace_id"), str) or not payload["trace_id"]:
            errors.append("trace_id must be a non-empty string")
        if payload.get("category") not in {"cad_open", "frame_playback"}:
            errors.append("category must be 'cad_open' or 'frame_playback'")
        if payload.get("cold_or_warm") not in {"cold", "warm"}:
            errors.append("cold_or_warm must be 'cold' or 'warm'")
        for num_key in (
            "spawn_ms",
            "disk_read_ms",
            "decode_ms",
            "ipc_ms",
            "first_interactive_ms",
            "full_ready_ms",
            "edge_worker_ms",
            "main_rss_mb",
            "renderer_js_mb",
            "python_rss_mb",
            "frame_ms_p95",
        ):
            if num_key in payload and payload[num_key] is not None and not _is_non_negative_number(payload[num_key]):
                errors.append(f"{num_key} must be a non-negative number or null")
    else:
        errors.append("record_type must be 'ai_request' or 'desktop_trace'")
    return errors


def compute_schema_sha256(path: Path) -> str:
    """Compute LF-normalized UTF-8 SHA-256 digest of a schema file."""
    raw = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def make_workspace_scope(workspace: str | Path) -> str:
    """Derive a stable, opaque workspace scope ID without exposing raw absolute paths."""
    normalized = str(Path(workspace).resolve()).replace("\\", "/").lower()
    return "ws-" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
