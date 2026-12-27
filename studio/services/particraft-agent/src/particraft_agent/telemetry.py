"""Privacy-preserving local metering, trigger classification, and offline trajectory analysis (J0)."""
from __future__ import annotations

import json
import math
import os
from contextvars import ContextVar
from typing import Any, Mapping, MutableMapping, Sequence

_BLOCKED_TELEMETRY_ENV_EXACT = frozenset({
    "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT",
})
_BLOCKED_TELEMETRY_ENV_PREFIXES = (
    "OTEL_INSTRUMENTATION_GENAI_",
    "OTEL_EXPORTER_",
    "OTEL_SDK_",
    "POSTHOG_",
    "PARTICRAFT_TELEMETRY_",
    "TIANIX_TELEMETRY_",
)


def is_blocked_telemetry_env_key(name: str) -> bool:
    """Return True if an environment variable could enable outbound/content telemetry."""
    upper = str(name or "").strip().upper()
    if not upper:
        return False
    if upper in _BLOCKED_TELEMETRY_ENV_EXACT:
        return True
    return any(upper.startswith(prefix) for prefix in _BLOCKED_TELEMETRY_ENV_PREFIXES)


def sanitize_telemetry_env(env: MutableMapping[str, str] | None = None) -> list[str]:
    """Remove outbound/content telemetry environment variables in-place and return stripped keys."""
    target = os.environ if env is None else env
    stripped = [key for key in list(target.keys()) if is_blocked_telemetry_env_key(key)]
    for key in stripped:
        target.pop(key, None)
    return stripped

# Task-local so overlapping title and answer requests cannot exchange attribution.
active_attempts = ContextVar("active_attempts", default=None)


def note_attempt(attempt):
    pending = active_attempts.get()
    if pending is not None:
        pending.append(attempt)


def note_usage(usage):
    """Keep one cumulative snapshot per physical request, even on cancellation."""
    pending = active_attempts.get()
    if pending and usage:
        attempt = pending[-1]
        attempt["usage"] = {**attempt.get("usage", {}), **usage}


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

_IMAGE_EST_TOKENS = 765


def _utf8_json_bytes(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError):
        return len(str(value).encode("utf-8"))


def _strip_images_for_text_size(messages: Sequence[Mapping[str, Any]]) -> tuple[int, int]:
    """Return (text_payload_bytes, image_count) without persisting any raw text or base64 data."""
    total_bytes = 0
    image_count = 0
    for msg in messages:
        if not isinstance(msg, Mapping):
            continue
        imgs = msg.get("_images")
        if isinstance(imgs, list):
            image_count += sum(1 for item in imgs if isinstance(item, Mapping))
        # Exclude internal metadata / base64 blobs from text byte accounting
        compact = {
            k: v
            for k, v in msg.items()
            if k not in {"_images", "_inference", "_created", "_message_id"}
        }
        total_bytes += _utf8_json_bytes(compact)
    return total_bytes, image_count


def estimate_input_tokens(total_text_bytes: int, image_count: int = 0) -> int:
    """Deterministic coarse estimate for offline attribution when provider usage is absent."""
    text_tokens = math.ceil(max(0, int(total_text_bytes)) / 3.5) if total_text_bytes > 0 else 0
    return text_tokens + max(0, int(image_count)) * _IMAGE_EST_TOKENS


def measure_request_segments(
    instructions: Sequence[Mapping[str, Any]],
    tools: Sequence[Mapping[str, Any]],
    messages: Sequence[Mapping[str, Any]],
    *,
    folded_bytes: int = 0,
    snapshot_bytes: int = 0,
) -> dict[str, int]:
    """Compute segment byte breakdown and coarse token estimate (counts only, zero raw text)."""
    seg1_system_bytes = _utf8_json_bytes(list(instructions)) if instructions else 0
    seg2_tools_bytes = _utf8_json_bytes(list(tools)) if tools else 0
    if messages and messages[0].get("_segment") == "folded":
        folded_bytes = _utf8_json_bytes(messages[0])
        messages = messages[1:]
        if messages and messages[0].get("_segment") == "snapshot":
            snapshot_bytes = _utf8_json_bytes(messages[0])
            messages = messages[1:]
    seg3_folded_bytes = max(0, int(folded_bytes))
    seg4_snapshot_bytes = max(0, int(snapshot_bytes))
    seg5_active_bytes, image_count = _strip_images_for_text_size(messages)
    total_text_bytes = (
        seg1_system_bytes
        + seg2_tools_bytes
        + seg3_folded_bytes
        + seg4_snapshot_bytes
        + seg5_active_bytes
    )
    return {
        "seg1_system_bytes": seg1_system_bytes,
        "seg2_tools_bytes": seg2_tools_bytes,
        "seg3_folded_bytes": seg3_folded_bytes,
        "seg4_snapshot_bytes": seg4_snapshot_bytes,
        "seg5_active_bytes": seg5_active_bytes,
        "image_count": image_count,
        "est_input_tokens": estimate_input_tokens(total_text_bytes, image_count),
    }


def classify_trigger_reason(
    *,
    round_index: int = 0,
    is_schedule: bool = False,
    is_await_resume: bool = False,
    is_correction: bool = False,
    is_truncation_continue: bool = False,
    is_wrap: bool = False,
    is_title: bool = False,
) -> str:
    """Classify the exact trigger reason for a logical model call."""
    if is_title:
        return "title"
    if is_wrap:
        return "wrap"
    if round_index <= 0:
        if is_schedule:
            return "schedule"
        if is_await_resume:
            return "await_resume"
        return "new_turn"
    if is_truncation_continue:
        return "truncation_continue"
    if is_correction:
        return "correction"
    return "tool_loop"


def detect_await_resume_prompt(user_text: str, metadata: Mapping[str, Any] | None = None) -> bool:
    """Detect whether a user prompt is a host/continuation resume rather than a fresh user turn."""
    if isinstance(metadata, Mapping) and metadata.get("continuationResume"):
        return True
    text = (user_text or "").lstrip()
    if not text.startswith("<turn-context>"):
        return False
    try:
        event = json.loads(text.split(">", 1)[1].split("</turn-context>", 1)[0])
    except ValueError:
        return False
    return isinstance(event, dict) and event.get("type") in {
        "authorized_job_follow_up", "authorized_project_python_follow_up",
    }


def replay_offline_trajectory(
    rounds: Sequence[Mapping[str, Any]],
    *,
    system_bytes: int,
    tools_bytes: int,
) -> dict[str, Any]:
    """Offline synthetic trajectory breakdown for J0/T0 attribution without live API calls.

    Each round entry may contain:
      - ``trigger_reason`` (str)
      - ``active_bytes`` (int)
      - ``folded_bytes`` (int, optional)
      - ``snapshot_bytes`` (int, optional)
      - ``image_count`` (int, optional)
      - ``is_silent_wait_poll`` (bool, optional)
      - ``input_tokens`` (int, optional)
      - ``cache_read_tokens`` (int, optional)
    """
    per_round: list[dict[str, Any]] = []
    by_reason: dict[str, dict[str, int]] = {}
    total_est_input = 0
    total_reported_input = 0
    total_cache_read = 0
    silent_wait_rounds = 0
    silent_wait_est_input = 0

    for idx, item in enumerate(rounds):
        reason = str(item.get("trigger_reason") or "tool_loop")
        if reason not in TRIGGER_REASONS:
            reason = "tool_loop"
        folded = max(0, int(item.get("folded_bytes") or 0))
        snapshot = max(0, int(item.get("snapshot_bytes") or 0))
        active = max(0, int(item.get("active_bytes") or 0))
        images = max(0, int(item.get("image_count") or 0))
        seg_total = max(0, int(system_bytes)) + max(0, int(tools_bytes)) + folded + snapshot + active
        est_in = estimate_input_tokens(seg_total, images)
        rep_in = item.get("input_tokens")
        rep_in_int = int(rep_in) if isinstance(rep_in, int) and rep_in >= 0 else None
        cache_read = max(0, int(item.get("cache_read_tokens") or 0))
        is_wait = bool(item.get("is_silent_wait_poll", False))

        total_est_input += est_in
        if rep_in_int is not None:
            total_reported_input += rep_in_int
        total_cache_read += cache_read
        if is_wait:
            silent_wait_rounds += 1
            silent_wait_est_input += est_in

        bucket = by_reason.setdefault(reason, {"rounds": 0, "est_input_tokens": 0, "reported_input_tokens": 0})
        bucket["rounds"] += 1
        bucket["est_input_tokens"] += est_in
        if rep_in_int is not None:
            bucket["reported_input_tokens"] += rep_in_int

        per_round.append({
            "round_index": idx,
            "trigger_reason": reason,
            "seg1_system_bytes": max(0, int(system_bytes)),
            "seg2_tools_bytes": max(0, int(tools_bytes)),
            "seg3_folded_bytes": folded,
            "seg4_snapshot_bytes": snapshot,
            "seg5_active_bytes": active,
            "image_count": images,
            "est_input_tokens": est_in,
            "input_tokens": rep_in_int,
            "cache_read_tokens": cache_read,
            "is_silent_wait_poll": is_wait,
        })

    return {
        "round_count": len(per_round),
        "silent_wait_rounds": silent_wait_rounds,
        "silent_wait_est_input_tokens": silent_wait_est_input,
        "total_est_input_tokens": total_est_input,
        "total_reported_input_tokens": total_reported_input,
        "total_cache_read_tokens": total_cache_read,
        "by_trigger_reason": by_reason,
        "rounds": per_round,
    }
