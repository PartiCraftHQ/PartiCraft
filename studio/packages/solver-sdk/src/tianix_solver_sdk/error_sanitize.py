"""Public error and diagnostic sanitizer for host gateways and MCP tools.

Strips raw Python tracebacks, file/line frames, Cython obfuscation markers
(M::* / E::*), and internal package/module/class identifiers while preserving
public business error codes, PC-ERR-* fingerprints, JSON Schema pointers, and
physical diagnostic summaries.

Zero third-party dependencies. Cython-safe (no IfExp(c_bool, BoolOp)).
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

_PC_ERR_RE = re.compile(r"\bPC-ERR-[0-9A-Fa-f]{6,16}\b")
_CREDENTIAL_NAME = (
    r"(?:authorization|(?:x[-_](?:goog[-_])?)?api[-_]?key|(?:access[-_]|refresh[-_]|id[-_])?token"
    r"|(?:client[-_])?secret|password|passwd)"
)
_CREDENTIAL_FIELD_RE = re.compile(_CREDENTIAL_NAME, re.I)
_CREDENTIAL_VALUE_RE = re.compile(
    rf"""(?i)(?P<label>(?<![a-z0-9_.-]){_CREDENTIAL_NAME}\\*["']?\s*[:=](?!=)\s*|[?&#]key=)"""
    r"""(?:(?P<quote>\\*["'])(?:(?!(?P=quote))(?:\\[^\r\n]|[^\\\r\n]))*(?P=quote)"""
    r"""|Digest\s+[^\r\n;，。；]+"""
    r"""|(?:(?:Bearer|Basic|Token)\s+)?[^\s"'\\,;#&<>{}\[\]()，。；：！？、（）]+)"""
)
_BEARER_RE = re.compile(r"(?i)(?<![a-z0-9_])Bearer\s+[a-z0-9._~+/=-]+")
_API_KEY_RE = re.compile(r"(?<![A-Za-z0-9_])(?:sk-|AIza)[A-Za-z0-9_-]{4,}")


def sanitize_credentials(text: str) -> str:
    """Mask credentials in diagnostics before truncation, preserving surrounding text."""
    if not text:
        return text
    text = _CREDENTIAL_VALUE_RE.sub(r"\g<label>\g<quote>[REDACTED]\g<quote>", text)
    text = _BEARER_RE.sub("Bearer [REDACTED]", text)
    return _API_KEY_RE.sub("[REDACTED]", text)


_TRACEBACK_HEADER_RE = re.compile(
    r"Traceback \(most recent call last\):|"
    r"During handling of the above exception, another exception occurred:|"
    r"The above exception was the direct cause of the following exception:"
)
_FILE_LINE_INLINE_RE = re.compile(
    r'''File\s+["\'][^"\']+["\'],\s*line\s*\d+(?:,\s*in\s*[^\s,;|\]]+)?'''
)
_OBFUSCATED_TOKEN_RE = re.compile(r"\b[ME]::[0-9A-Za-z_-]+\b")

# Public mpm.* namespaces that are part of UnifiedCase schema paths or public protocol IDs.
_PUBLIC_MPM_SUBKEYS = (
    "material",
    "initial",
    "regions",
    "split",
    "pre_stretch",
    "prestrain",
    "unified",
    "implicit",
    "explicit",
    "native",
    "point-cloud",
    "rigid_surface",
    "partitioned",
    "tool",
)
_PUBLIC_MPM_ALT = "|".join(re.escape(k) for k in _PUBLIC_MPM_SUBKEYS)

# Filesystem paths referencing internal packages or Python/Cython/CUDA source files.
_INTERNAL_FILEPATH_RE = re.compile(
    r"(?:[A-Za-z]:[/\\]|[/\\]|\b)"
    r"(?:[^\s\"'():;,<>|]*[/\\])?"
    r"(?:coupled_solver|mpmgpu|mpm|simhub|agent_interface|particraft_[A-Za-z0-9_]+|tianix_[A-Za-z0-9_]+)"
    r"[/\\][^\s\"'():;,<>|]*"
)
_SOURCE_FILE_EXT_ALT = r"(?i:pyx|pxd|pyd|py|cubin|cuh|cpp|cu|c|fatbin|ptx|dll|so)"
_SOURCE_EXT_PATH_RE = re.compile(
    rf"(?:(?<![A-Za-z0-9_])[A-Za-z]:[/\\](?:[^\"'():;,<>|\r\n]*?[/\\])?[^\s\"'():;,<>|/\\]+\.{_SOURCE_FILE_EXT_ALT}(?![A-Za-z0-9_]))"
    rf"|(?:(?:\.\.?[/\\]|[/\\]|[^\s\"'():;,<>|/\\]+[/\\]){{1,}}[^\s\"'():;,<>|/\\]+\.{_SOURCE_FILE_EXT_ALT}(?![A-Za-z0-9_]))"
)

# Dotted internal module/class paths (excluding public mpm.* schema paths & protocol IDs).
_INTERNAL_DOTTED_RE = re.compile(
    r"\b(?:coupled_solver|mpmgpu|simhub|agent_interface|particraft_(?!plot\b)[A-Za-z0-9_]+|tianix_[A-Za-z0-9_]+)"
    r"(?:\.[A-Za-z_][A-Za-z0-9_]*)*\b"
)
_INTERNAL_MPM_DOTTED_RE = re.compile(
    rf"\bmpm\.(?!(?:{_PUBLIC_MPM_ALT})\b)[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*\b"
)

# Known private internal kernel class/function identifiers that must never leak in raw exceptions.
_INTERNAL_PRIVATE_SYMBOL_RE = re.compile(
    r"\b(?:"
    r"RigidMotionSegment|_SolidRigidPose|SmoothRigidPose|PoseTableTrajectory|"
    r"_project_closed_rigid_tunneling_particles|_[A-Za-z][A-Za-z0-9_]*_[A-Za-z0-9_]+"
    r")\b"
)

# Match absolute JSON pointers separately from private filesystem paths such as /mpm/solver.py.
_SCHEMA_POINTER_RE = re.compile(
    rf"(?<![A-Za-z0-9_./\\])/(?:document/parameters|properties|mpm/(?![\w./~-]*\.{_SOURCE_FILE_EXT_ALT}\b)[A-Za-z0-9_~.-]+"
    r"|fluid/(?:initial|regions|material))(?:/[A-Za-z0-9_~.-]+)*"
)


_RAW_INTERNAL_EXC_RE = re.compile(
    r"\b(?:AttributeError|NameError|UnboundLocalError|ModuleNotFoundError|ImportError)\s*:"
)

# Keys whose string values are identifiers, schema paths, or hashes and must NEVER be text-scrubbed.
_PRESERVED_VALUE_KEYS = frozenset({
    "id",
    "job_id",
    "validation_id",
    "workspace_id",
    "artifact_id",
    "analysis_id",
    "document_id",
    "task_id",
    "request_id",
    "sha256",
    "input_sha256",
    "document_sha256",
    "schema_sha256",
    "manifest_revision",
    "descriptor_revision",
    "revision",
    "pointer",
    "canonical_path",
    "wrong_path",
    "parameter_path",
    "job_link",
    "protocol",
    "protocol_version",
    "format_id",
    "source_format",
    "role",
    "role_tag",
    "status",
    "protocol_status",
    "code",
    "error_code",
    "reason",
    "source_path",
    "staged_path",
    "staged_case_path",
    "case_path",
    "native_stage",
    "progress_phase",
})

_STRIP_PAYLOAD_KEYS = frozenset({
    "traceback",
    "stack_trace",
    "stacktrace",
    "exc_info",
    "exception_traceback",
})

_ERROR_TEXT_KEYS = frozenset({
    "error",
    "message",
    "summary",
    "detail",
    "stderr",
    "stdout",
    "diagnostic",
    "rigid_diagnostic",
    "display_error",
    "read_error",
})


def compute_error_fingerprint(raw_text: str) -> str:
    """Return deterministic PC-ERR-<10HEX> fingerprint for an internal exception."""
    digest = hashlib.sha256(raw_text.encode("utf-8", errors="replace")).hexdigest()[:10].upper()
    return f"PC-ERR-{digest}"


def has_internal_leak(text: str) -> bool:
    """Detect whether a string contains raw tracebacks, obfuscated markers, or internal package paths."""
    if not isinstance(text, str) or not text:
        return False
    if _TRACEBACK_HEADER_RE.search(text):
        return True
    if _FILE_LINE_INLINE_RE.search(text):
        return True
    if _OBFUSCATED_TOKEN_RE.search(text):
        return True
    text = _SCHEMA_POINTER_RE.sub("", text)
    if _INTERNAL_FILEPATH_RE.search(text) or _SOURCE_EXT_PATH_RE.search(text) or _RAW_INTERNAL_EXC_RE.search(text):
        return True
    if _INTERNAL_DOTTED_RE.search(text):
        return True
    if _INTERNAL_MPM_DOTTED_RE.search(text):
        return True
    if _INTERNAL_PRIVATE_SYMBOL_RE.search(text):
        return True
    return False


def _strip_multiline_traceback(text: str) -> tuple[str, bool]:
    """Collapse multiline Python tracebacks down to their final diagnostic line(s)."""
    if "\n" not in text and "\r" not in text:
        had_tb = bool(_TRACEBACK_HEADER_RE.search(text) or _FILE_LINE_INLINE_RE.search(text))
        return text, had_tb

    lines = text.splitlines()
    kept: list[str] = []
    in_tb = False
    skip_code_line = False
    had_tb = False

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            continue
        if _TRACEBACK_HEADER_RE.search(stripped):
            in_tb = True
            had_tb = True
            skip_code_line = False
            continue
        if _FILE_LINE_INLINE_RE.match(stripped):
            in_tb = True
            had_tb = True
            skip_code_line = True
            continue
        if in_tb and skip_code_line:
            # Indented source snippet or caret marker immediately following File "...", line N
            is_indented = raw_line.startswith(("  ", "\t"))
            is_caret = all(ch in "^~ " for ch in stripped)
            if is_indented and not re.match(r"^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|Exit)\s*:", stripped):
                if not is_caret:
                    # Next line might still be a Python 3.11+ ^^^ caret underline
                    skip_code_line = True
                continue
            skip_code_line = False
        if in_tb and all(ch in "^~ " for ch in stripped):
            continue
        in_tb = False
        kept.append(stripped)

    if not kept:
        return "", had_tb
    return " | ".join(kept), had_tb


def sanitize_public_error_text(text: str, *, max_chars: int = 0) -> str:
    """Scrub internal stack frames, source paths, M::*/E::*, and private symbols from error text."""
    if not isinstance(text, str) or not text:
        return ""

    existing_pc_errs = _PC_ERR_RE.findall(text)
    collapsed, had_tb = _strip_multiline_traceback(sanitize_credentials(text))
    had_obf = bool(_OBFUSCATED_TOKEN_RE.search(text))
    had_raw_internal_exc = bool(_RAW_INTERNAL_EXC_RE.search(text))
    had_pkg_leak = bool(
        _INTERNAL_FILEPATH_RE.search(text)
        or _SOURCE_EXT_PATH_RE.search(text)
        or _INTERNAL_DOTTED_RE.search(text)
        or _INTERNAL_MPM_DOTTED_RE.search(text)
        or _INTERNAL_PRIVATE_SYMBOL_RE.search(text)
    )

    pointers: dict[str, str] = {}

    def protect_pointer(match):
        token = f"@@POINTER{len(pointers)}@@"
        pointers[token] = match.group()
        return token

    cleaned = _SCHEMA_POINTER_RE.sub(protect_pointer, collapsed)
    cleaned = _TRACEBACK_HEADER_RE.sub(" ", cleaned)
    cleaned = _FILE_LINE_INLINE_RE.sub(" ", cleaned)
    cleaned = _OBFUSCATED_TOKEN_RE.sub(" ", cleaned)
    cleaned = _INTERNAL_FILEPATH_RE.sub(" ", cleaned)
    cleaned = _SOURCE_EXT_PATH_RE.sub(" ", cleaned)
    cleaned = _INTERNAL_MPM_DOTTED_RE.sub(" ", cleaned)
    cleaned = _INTERNAL_DOTTED_RE.sub(" ", cleaned)
    cleaned = _INTERNAL_PRIVATE_SYMBOL_RE.sub(" ", cleaned)

    # Scrub standalone internal root module names when surrounded by boundaries (never touching mpm.* schema pointers).
    cleaned = re.sub(r"\b(?:coupled_solver|mpmgpu|simhub|agent_interface)\b", " ", cleaned)
    cleaned = re.sub(
        r"\b(?:AttributeError|NameError|UnboundLocalError)\s*:\s*(?:'[^']*'\s+object\s+has\s+no\s+attribute\s+'[^']*'|name\s+'[^']*'\s+is\s+not\s+defined)",
        "内部运行期异常",
        cleaned,
    )
    cleaned = _RAW_INTERNAL_EXC_RE.sub("内部运行期异常", cleaned)

    # Clean up orphaned punctuation left behind after frame removal.
    cleaned = re.sub(r"(?:\s*\|\s*)+", " | ", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    cleaned = " ".join(cleaned.split()).strip(" |")
    cleaned = cleaned.strip()
    for token, pointer in pointers.items():
        cleaned = cleaned.replace(token, pointer)

    needs_fingerprint = False
    if not existing_pc_errs:
        if had_tb or had_obf or had_raw_internal_exc:
            needs_fingerprint = True
        elif had_pkg_leak and not cleaned:
            needs_fingerprint = True

    if needs_fingerprint:
        fp = compute_error_fingerprint(text)
        if cleaned:
            cleaned = f"{cleaned} [{fp}]"
        else:
            cleaned = f"内部求解或宿主执行异常 [{fp}]"
    elif not cleaned and existing_pc_errs:
        cleaned = f"内部求解或宿主执行异常 [{existing_pc_errs[0]}]"

    for code_tok in existing_pc_errs:
        if code_tok not in cleaned:
            cleaned = f"{cleaned} [{code_tok}]".strip()

    if max_chars > 0 and len(cleaned) > max_chars:
        # Preserve trailing PC-ERR-* tag if truncation would cut it off.
        pc_tail = _PC_ERR_RE.findall(cleaned)
        if pc_tail:
            tag_suffix = f" [{pc_tail[-1]}]"
            budget = max(16, max_chars - len(tag_suffix) - 1)
            head = cleaned[:budget].rstrip()
            if pc_tail[-1] in head:
                cleaned = cleaned[: max_chars - 1].rstrip() + "…"
            else:
                cleaned = head + "…" + tag_suffix
        else:
            cleaned = cleaned[: max_chars - 1].rstrip() + "…"
    return cleaned


_PRODUCT_LOCK_ALLOWED_KEYS = frozenset({"kind", "path", "sha256"})
_SHA256_HEX_RE = re.compile(r"^[0-9A-Fa-f]{64}\Z")
_SAFE_ABS_LOCK_PATH_RE = re.compile(r'^(?:[A-Za-z]:[/\\]|/)[^:\r\n\x00"<>|?*;\'(),]+\Z')
_LOCK_FORBIDDEN_PKG_RE = re.compile(r"(?i)\b(?:coupled_solver|mpmgpu|mpm|simhub|agent_interface)\b")
_LOCK_FORBIDDEN_SYMBOL_RE = re.compile(
    r"(?:RigidMotionSegment|_SolidRigidPose|SmoothRigidPose|PoseTableTrajectory|"
    r"_project_closed_rigid_tunneling_particles|"
    r"(?i:_(?:private|secret|internal|kernel|solver|core)(?:\b|_)))"
)


def _is_safe_product_lock_path(payload: dict[str, Any], value: Any, key: str = "path") -> bool:
    """Allow exact read-only mpm-runtime.lock.json provenance paths in product_lock records."""
    if not isinstance(payload, dict) or key != "path" or not isinstance(value, str):
        return False
    if payload.get("kind") != "product_lock":
        return False
    if not set(payload.keys()).issubset(_PRODUCT_LOCK_ALLOWED_KEYS):
        return False
    if "sha256" in payload:
        sha_val = payload.get("sha256")
        if not isinstance(sha_val, str) or _SHA256_HEX_RE.fullmatch(sha_val) is None:
            return False
    if value != value.strip() or _SAFE_ABS_LOCK_PATH_RE.fullmatch(value) is None:
        return False
    normalized = value.replace("\\", "/")
    if not normalized.endswith("/mpm-runtime.lock.json"):
        return False
    for seg in normalized.split("/")[1:]:
        if not seg or seg in (".", "..") or seg != seg.strip():
            return False
    parent_dir = normalized[: -len("/mpm-runtime.lock.json")]
    if _LOCK_FORBIDDEN_PKG_RE.search(parent_dir) or _LOCK_FORBIDDEN_SYMBOL_RE.search(value):
        return False
    for leak_re in (
        _TRACEBACK_HEADER_RE,
        _FILE_LINE_INLINE_RE,
        _OBFUSCATED_TOKEN_RE,
        _RAW_INTERNAL_EXC_RE,
        _SOURCE_EXT_PATH_RE,
        _INTERNAL_FILEPATH_RE,
        _INTERNAL_DOTTED_RE,
        _INTERNAL_MPM_DOTTED_RE,
    ):
        if leak_re.search(value):
            return False
    return True


def sanitize_public_error_payload(payload: Any, *, _in_error_context: bool = False) -> Any:
    """Recursively sanitize error/diagnostic payloads without altering schema pointers or IDs."""
    if isinstance(payload, str):
        if _in_error_context or has_internal_leak(payload):
            return sanitize_public_error_text(payload)
        return sanitize_credentials(payload)

    if isinstance(payload, list):
        return [sanitize_public_error_payload(item, _in_error_context=_in_error_context) for item in payload]

    if not isinstance(payload, dict):
        return payload

    extracted_fp: str | None = None
    for tb_key in _STRIP_PAYLOAD_KEYS:
        raw_tb = payload.get(tb_key)
        if isinstance(raw_tb, str) and raw_tb.strip():
            found = _PC_ERR_RE.findall(raw_tb)
            if found:
                extracted_fp = found[0]
            else:
                extracted_fp = compute_error_fingerprint(raw_tb)
            break

    is_err_dict = _in_error_context
    if payload.get("ok") is False:
        is_err_dict = True
    elif payload.get("status") in ("failed", "tool_error", "error", "invalid"):
        is_err_dict = True

    out: dict[str, Any] = {}
    for key, value in payload.items():
        if key in _STRIP_PAYLOAD_KEYS:
            continue
        if isinstance(key, str) and _CREDENTIAL_FIELD_RE.fullmatch(key) and isinstance(value, str):
            out[key] = "[REDACTED]"
            continue
        if key in _PRESERVED_VALUE_KEYS:
            if key == "code" and value in ("AttributeError", "NameError", "UnboundLocalError"):
                out[key] = "internal_solver_error"
            elif key == "reason" and isinstance(value, str) and has_internal_leak(value):
                out[key] = sanitize_public_error_text(value)
            else:
                out[key] = sanitize_credentials(value) if isinstance(value, str) else value
            continue
        if key == "error_type" and isinstance(value, str):
            if value in ("AttributeError", "NameError", "UnboundLocalError", "KeyError"):
                out[key] = "RuntimeError"
            else:
                out[key] = value
            continue
        if key == "path" and isinstance(value, list):
            # JSON Schema validation issue path array, e.g. ["mpm", "material", "E_pa"]
            out[key] = list(value)
            continue
        if key == "path" and _is_safe_product_lock_path(payload, value, key):
            out[key] = value
            continue
        if key in ("parameters", "effective_parameters", "resolved_input", "frozen_input", "starter_templates"):
            out[key] = value
            continue
        if key in _ERROR_TEXT_KEYS:
            if isinstance(value, str):
                out[key] = sanitize_public_error_text(value)
            elif isinstance(value, (dict, list)):
                out[key] = sanitize_public_error_payload(value, _in_error_context=True)
            else:
                out[key] = value
            continue
        if key in ("issues", "warnings", "events", "details", "upstream_missing", "refresh_error"):
            out[key] = sanitize_public_error_payload(value, _in_error_context=True)
            continue
        out[key] = sanitize_public_error_payload(value, _in_error_context=is_err_dict)

    if extracted_fp is not None:
        target_msg_key = None
        for cand_k in ("message", "summary", "error", "detail"):
            if isinstance(out.get(cand_k), str):
                target_msg_key = cand_k
                break
        if target_msg_key is not None:
            if extracted_fp not in out[target_msg_key]:
                if out[target_msg_key]:
                    out[target_msg_key] = f"{out[target_msg_key]} [{extracted_fp}]"
                else:
                    out[target_msg_key] = f"内部求解或宿主执行异常 [{extracted_fp}]"
        elif is_err_dict:
            out["message"] = f"内部求解或宿主执行异常 [{extracted_fp}]"
        if is_err_dict and not out.get("code"):
            out["code"] = "internal_solver_error"

    return out
