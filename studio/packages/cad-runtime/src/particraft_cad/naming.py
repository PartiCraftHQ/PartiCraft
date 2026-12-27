"""Semantic filename stem derivation, sanitization, and per-workspace collision disambiguation."""
from __future__ import annotations

import json
import ntpath
import os
from pathlib import Path
import re

from .plate import MODEL_TYPE

DEFAULT_SCENE_TITLE = "三维几何建模"
FALLBACK_MODEL_STEM = "三维几何模型"
MAX_STEM_LENGTH = 60

_KNOWN_CAD_EXT_RE = re.compile(r"\.(?:step|stp|iges|igs|brep|brp|stl|obj|msh)\Z", re.IGNORECASE)
_SEPARATOR_RE = re.compile(r"[\s/\\:|,;、，；]+")
_MULTI_DOT_RE = re.compile(r"\.{2,}")
_MULTI_DASH_RE = re.compile(r"-{2,}")
_GENERIC_NUMBERED_RE = re.compile(
    r"^(?:part|inst|instance|body|solid|shape|feature|obj|object|component|item|mesh|geo|geometry)"
    r"(?:[-_](?:part|inst|body|solid|shape|feature|obj|item))?[-_]?\d+\Z",
    re.IGNORECASE,
)

_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
    "COM\u00b9", "COM\u00b2", "COM\u00b3",
    "LPT\u00b9", "LPT\u00b2", "LPT\u00b3",
})
_nt_isreserved = getattr(ntpath, "isreserved", None)


def _is_windows_reserved_name(name: str) -> bool:
    head = name.split(".", 1)[0].rstrip(" ").upper()
    if head in _WINDOWS_RESERVED_NAMES:
        return True
    return bool(_nt_isreserved is not None and (_nt_isreserved(name) or _nt_isreserved(f"{name}.step")))

_GENERIC_PLACEHOLDERS = frozenset({
    "",
    "scene",
    "geometry",
    "model",
    "part",
    "body",
    "solid",
    "shape",
    "assembly",
    "root",
    "imported",
    "particraft model",
    "particraft-model",
    DEFAULT_SCENE_TITLE,
    FALLBACK_MODEL_STEM,
})

_FEATURE_KIND_STEMS: dict[str, str] = {
    "box": "长方体模型",
    "cylinder": "圆柱体模型",
    "sphere": "球体模型",
    "cone": "圆锥体模型",
    "extrude": "拉伸体模型",
    "revolve": "回转体模型",
    "loft": "放样模型",
    "sweep": "扫掠模型",
    "helical_blade": "螺旋叶片模型",
    "boolean": "布尔组合模型",
    "fillet": "圆角模型",
    "chamfer": "倒角模型",
    "offset_face": "偏置面模型",
    "sketch": "草图模型",
}


def is_default_scene_title(value: object) -> bool:
    return isinstance(value, str) and value.strip() == DEFAULT_SCENE_TITLE


def is_generic_placeholder(value: object) -> bool:
    if not isinstance(value, str):
        return True
    token = value.strip()
    if not token:
        return True
    lower = token.lower()
    if lower in _GENERIC_PLACEHOLDERS or token in _GENERIC_PLACEHOLDERS:
        return True
    if _GENERIC_NUMBERED_RE.fullmatch(token):
        return True
    return False


def sanitize_semantic_stem(value: object, *, max_length: int = MAX_STEM_LENGTH) -> str:
    """Clean a candidate title or filename into a cross-platform safe semantic stem."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text:
        return ""
    text = _KNOWN_CAD_EXT_RE.sub("", text).strip()
    if not text:
        return ""
    # Strip control characters and forbidden characters that are not structural separators.
    text = "".join(ch for ch in text if ord(ch) >= 32 and ord(ch) != 127 and ch not in '<>"?*')
    text = _SEPARATOR_RE.sub("-", text)
    text = "".join(ch for ch in text if ch.isalnum() or ch in ("-", "_", "."))
    text = _MULTI_DOT_RE.sub("-", text)
    text = _MULTI_DASH_RE.sub("-", text)
    cleaned = text.strip(" .-_")
    if max_length > 0 and len(cleaned) > max_length:
        cleaned = cleaned[:max_length].strip(" .-_")
    if not cleaned or cleaned in (".", "..") or ".." in cleaned:
        return ""
    if _is_windows_reserved_name(cleaned):
        return ""
    return cleaned


def normalize_explicit_step_alias(alias_name: object) -> str | None:
    """Normalize an explicit STEP alias filename, returning None for empty or default titles."""
    if not isinstance(alias_name, str):
        return None
    raw = alias_name.strip()
    if not raw or is_default_scene_title(raw):
        return None
    raw_without_ext = _KNOWN_CAD_EXT_RE.sub("", raw).strip()
    if is_default_scene_title(raw_without_ext):
        return None
    stem = sanitize_semantic_stem(raw)
    if not stem or is_default_scene_title(stem):
        return None
    return f"{stem}.step"


def _combine_part_labels(labels: list[str], *, max_length: int = MAX_STEM_LENGTH) -> str:
    cleaned_parts: list[str] = []
    seen_norm: set[str] = set()
    for raw in labels:
        if is_generic_placeholder(raw):
            continue
        stem = sanitize_semantic_stem(raw, max_length=max_length)
        if not stem or is_generic_placeholder(stem):
            continue
        norm = stem.casefold()
        if norm in seen_norm:
            continue
        seen_norm.add(norm)
        cleaned_parts.append(stem)
        if len(cleaned_parts) >= 2:
            break
    if not cleaned_parts:
        return ""
    if len(cleaned_parts) == 1:
        return cleaned_parts[0]
    first, second = cleaned_parts[0], cleaned_parts[1]
    combined = f"{first}-{second}"
    if len(combined) <= max_length:
        return sanitize_semantic_stem(combined, max_length=max_length)
    half = max(8, (max_length - 1) // 2)
    left = first[:half].rstrip(" .-") or first[:half]
    right_budget = max(4, max_length - len(left) - 1)
    right = second[:right_budget].rstrip(" .-") or second[:right_budget]
    return sanitize_semantic_stem(f"{left}-{right}", max_length=max_length)


def _infer_feature_kind_stem(document: dict, features: list[dict]) -> str | None:
    if document.get("model_type", MODEL_TYPE) == MODEL_TYPE:
        return "三维板件"
    if not features:
        return None
    has_assembly = any(isinstance(f, dict) and f.get("kind") == "assembly" for f in features)
    concrete_kinds: list[str] = []
    for feat in features:
        if not isinstance(feat, dict):
            continue
        kind = feat.get("kind")
        if kind == "brep":
            mk = feat.get("modeling_kind")
            if isinstance(mk, str) and mk in _FEATURE_KIND_STEMS:
                concrete_kinds.append(mk)
        elif isinstance(kind, str) and kind in _FEATURE_KIND_STEMS and kind != "sketch":
            concrete_kinds.append(kind)
    unique_kinds = list(dict.fromkeys(concrete_kinds))
    if len(unique_kinds) == 1:
        return _FEATURE_KIND_STEMS[unique_kinds[0]]
    if has_assembly:
        return "三维装配体"
    if unique_kinds:
        return _FEATURE_KIND_STEMS[unique_kinds[-1]]
    for feat in reversed(features):
        if isinstance(feat, dict):
            kind = feat.get("kind")
            if isinstance(kind, str) and kind in _FEATURE_KIND_STEMS:
                return _FEATURE_KIND_STEMS[kind]
    return None


def _active_turn_semantic_stem(workspace: Path, document_id: str) -> str:
    path = workspace / ".particraft" / "cad" / "active-turn.json"
    if not path.is_file():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    turn_doc_id = data.get("document_id")
    keys: tuple[str, ...] = (
        ("document_name", "title")
        if not turn_doc_id or turn_doc_id == document_id
        else ("title",)
    )
    for key in keys:
        raw = data.get(key)
        if not isinstance(raw, str) or not raw.strip() or is_default_scene_title(raw):
            continue
        stem = sanitize_semantic_stem(raw)
        if stem and not is_generic_placeholder(stem):
            return stem
    return ""


def resolve_document_semantic_stem(
    workspace: Path,
    document_id: str,
    document: dict,
    revision: int,
    *,
    alias_name: str | None = None,
) -> tuple[str, bool]:
    """Derive (semantic_stem, is_fallback) for a CAD document revision.

    Never returns an empty string or falls back to a bare UUID.
    """
    # Priority 1: explicit caller-provided name (alias_name, document["name"], document["label"]).
    for explicit in (alias_name, document.get("name"), document.get("label")):
        if not isinstance(explicit, str) or not explicit.strip():
            continue
        raw_stem = _KNOWN_CAD_EXT_RE.sub("", explicit.strip()).strip()
        if is_default_scene_title(raw_stem):
            continue
        stem = sanitize_semantic_stem(explicit)
        if stem and not is_default_scene_title(stem):
            return stem, False

    revisions = document.get("revisions") if isinstance(document.get("revisions"), dict) else {}
    rev_params = revisions.get(str(revision)) if isinstance(revisions.get(str(revision)), dict) else {}
    features = rev_params.get("features") if isinstance(rev_params.get("features"), list) else []

    # Priority 2: non-default label on an assembly feature.
    assemblies = [f for f in reversed(features) if isinstance(f, dict) and f.get("kind") == "assembly"]
    for asm in assemblies:
        asm_label = asm.get("label")
        if isinstance(asm_label, str) and asm_label.strip() and not is_default_scene_title(asm_label):
            if not is_generic_placeholder(asm_label):
                stem = sanitize_semantic_stem(asm_label)
                if stem and not is_generic_placeholder(stem):
                    return stem, False

    # Priority 3a: semantic labels of parts / features (up to 2 core parts joined with '-').
    feature_by_id = {
        feat["id"]: feat
        for feat in features
        if isinstance(feat, dict) and isinstance(feat.get("id"), str)
    }
    part_labels: list[str] = []
    if assemblies:
        root_asm = assemblies[0]
        for inst in root_asm.get("instances") or ():
            if not isinstance(inst, dict):
                continue
            inst_label = inst.get("label")
            if isinstance(inst_label, str) and inst_label.strip() and not is_generic_placeholder(inst_label):
                part_labels.append(inst_label)
                continue
            src = feature_by_id.get(inst.get("source"))
            if isinstance(src, dict):
                src_label = src.get("label")
                if isinstance(src_label, str) and src_label.strip() and not is_generic_placeholder(src_label):
                    part_labels.append(src_label)
    if not part_labels:
        non_sketch = [f for f in features if isinstance(f, dict) and f.get("kind") not in ("assembly", "sketch")]
        scan_list = non_sketch or [f for f in features if isinstance(f, dict) and f.get("kind") != "assembly"]
        for feat in scan_list:
            feat_label = feat.get("label")
            if isinstance(feat_label, str) and feat_label.strip() and not is_generic_placeholder(feat_label):
                part_labels.append(feat_label)
    combined_parts = _combine_part_labels(part_labels)
    if combined_parts:
        return combined_parts, False

    # Priority 3b: concise Chinese semantic stem by feature/plate kind.
    kind_stem = _infer_feature_kind_stem(document, features)
    if kind_stem:
        return kind_stem, True

    # Priority 4: active-turn hint or universal Chinese fallback (never UUID).
    turn_stem = _active_turn_semantic_stem(workspace, document_id)
    if turn_stem:
        return turn_stem, False
    return FALLBACK_MODEL_STEM, True


def allocate_export_stem(
    state: dict,
    document_id: str,
    document: dict,
    revision: int,
    workspace: Path,
    *,
    alias_name: str | None = None,
) -> tuple[str, bool]:
    """Allocate or read the persisted per-document semantic export_stem inside locked_state.

    Returns ``(export_stem, state_changed)``.
    """
    rev_key = str(revision)
    rev_stems = document.get("export_stems")
    if isinstance(rev_stems, dict):
        recorded = rev_stems.get(rev_key)
        if isinstance(recorded, str) and recorded:
            return recorded, False

    candidate_stem, is_fallback = resolve_document_semantic_stem(
        workspace, document_id, document, revision, alias_name=alias_name,
    )

    existing_stem = document.get("export_stem")
    existing_fallback = bool(document.get("export_stem_fallback", False))
    if isinstance(existing_stem, str) and existing_stem:
        if not (existing_fallback and not is_fallback):
            document.setdefault("export_stems", {})[rev_key] = existing_stem
            return existing_stem, True

    used_norm: set[str] = set()
    for other_id, other_doc in (state.get("documents") or {}).items():
        if other_id == document_id or not isinstance(other_doc, dict):
            continue
        other_stem = other_doc.get("export_stem")
        if isinstance(other_stem, str) and other_stem:
            used_norm.add(os.path.normcase(other_stem))
        other_rev_stems = other_doc.get("export_stems")
        if isinstance(other_rev_stems, dict):
            for val in other_rev_stems.values():
                if isinstance(val, str) and val:
                    used_norm.add(os.path.normcase(val))

    allocated = candidate_stem
    if os.path.normcase(allocated) in used_norm:
        suffix_num = 2
        while True:
            suffix = f"-{suffix_num}"
            prefix = candidate_stem[: max(1, MAX_STEM_LENGTH - len(suffix))].rstrip(" .-") or "模型"
            trial = f"{prefix}{suffix}"
            if os.path.normcase(trial) not in used_norm:
                allocated = trial
                break
            suffix_num += 1

    document["export_stem"] = allocated
    document["export_stem_fallback"] = is_fallback
    document.setdefault("export_stems", {})[rev_key] = allocated
    return allocated, True
