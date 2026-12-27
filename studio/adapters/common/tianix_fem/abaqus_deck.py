"""Open Abaqus keyword-deck support used by the native adapter.

The legacy ``fem-solid/v1`` profile intentionally keeps a small typed model for
the existing probe and compatibility path.  This module is the escape hatch for
the real preprocessor: an Abaqus deck is preserved as an ordered document and
only receives structural checks that are independent of the solver version.

It is deliberately not an Abaqus solver implementation.  The installed Abaqus
version remains authoritative for keyword semantics.  Unknown keywords and
options are retained instead of being silently dropped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import base64
import binascii
from collections import Counter
import difflib
import hashlib
import json
import math
from pathlib import PurePosixPath
import re
from typing import Any, Iterable


MAX_DECK_BYTES = 64 * 1024 * 1024
_KEYWORD_RE = re.compile(r"^\s*\*([A-Za-z][A-Za-z0-9 _-]*)(?:,|\s*$)")


class AbaqusDeckError(ValueError):
    """A structural error in a generated or imported Abaqus input deck."""


@dataclass(frozen=True)
class DeckMesh:
    nodes: list[list[float]]
    elements: list[list[int]]
    element_type: str | None
    element_types: tuple[str, ...]
    element_count: int = 0
    preview_faces: list[list[int]] = field(default_factory=list)
    preview_face_cells: list[int] = field(default_factory=list)
    preview_edges: list[list[int]] = field(default_factory=list)

    @property
    def preview_cell_type(self) -> str | None:
        if self.element_type in {"C3D8", "C3D8R", "C3D8I", "C3D20", "C3D20R"}:
            return "hex8"
        if self.element_type in {"C3D4", "C3D4H", "C3D10", "C3D10H"}:
            return "tet4"
        return None


@dataclass(frozen=True)
class KeywordBlock:
    """One ordered Abaqus keyword block, including untouched data lines."""

    header: str
    keyword: str
    lines: tuple[str, ...]
    start_line: int
    end_line: int

    @property
    def raw(self) -> str:
        return "\n".join((self.header, *self.lines))

    @property
    def data_line_count(self) -> int:
        return sum(1 for line in self.lines if line.strip() and not line.lstrip().startswith("**"))


@dataclass(frozen=True)
class AbaqusDocument:
    """A lossless-enough ordered document for local input editing."""

    preamble: tuple[str, ...]
    blocks: tuple[KeywordBlock, ...]

    def render(self) -> str:
        lines = list(self.preamble)
        for block in self.blocks:
            lines.extend((block.header, *block.lines))
        return "\n".join(lines).rstrip() + "\n"


def parse_document(text: str) -> AbaqusDocument:
    """Parse keyword boundaries without interpreting or filtering any keyword."""
    if not isinstance(text, str):
        raise AbaqusDeckError("Abaqus 文档必须是字符串")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    preamble: list[str] = []
    blocks: list[KeywordBlock] = []
    current_header: str | None = None
    current_keyword: str | None = None
    current_lines: list[str] = []
    current_start = 0

    def flush(end_line: int) -> None:
        nonlocal current_header, current_keyword, current_lines, current_start
        if current_header is not None and current_keyword is not None:
            blocks.append(KeywordBlock(current_header, current_keyword, tuple(current_lines), current_start, end_line))
        current_header = None
        current_keyword = None
        current_lines = []

    for line_number, raw in enumerate(normalized.splitlines(), 1):
        keyword = _keyword_name(raw)
        if keyword:
            flush(line_number - 1)
            current_header = raw.rstrip("\n")
            current_keyword = keyword
            current_start = line_number
        elif current_header is None:
            preamble.append(raw)
        else:
            current_lines.append(raw)
    flush(len(normalized.splitlines()))
    if not blocks and not any(line.strip() for line in preamble):
        raise AbaqusDeckError("Abaqus 文档为空")
    return AbaqusDocument(tuple(preamble), tuple(blocks))


def document_summary(document: AbaqusDocument) -> dict[str, Any]:
    """Return user-facing structure without returning large raw data blocks."""
    occurrences: dict[str, int] = {}
    blocks: list[dict[str, Any]] = []
    includes: list[dict[str, Any]] = []
    semantic: dict[str, list[dict[str, Any]]] = {
        'parts': [], 'assemblies': [], 'instances': [], 'sets': [],
        'surfaces': [], 'materials': [], 'steps': [], 'contacts': [],
    }
    contexts: dict[str, str | None] = {'part': None, 'assembly': None, 'step': None, 'material': None}

    def context_for(keyword: str, header: str) -> str:
        if contexts['step']:
            return f"step:{contexts['step']}"
        if contexts['part']:
            return f"part:{contexts['part']}"
        if contexts['assembly']:
            return f"assembly:{contexts['assembly']}"
        if contexts['material']:
            return f"material:{contexts['material']}"
        return 'root'

    def family_for(keyword: str) -> str:
        if keyword in {'NODE', 'ELEMENT', 'NSET', 'ELSET', 'SURFACE', 'SHELL SECTION', 'SOLID SECTION', 'BEAM SECTION'}:
            return 'mesh_and_regions'
        if keyword in {'MATERIAL', 'ELASTIC', 'PLASTIC', 'DENSITY', 'CONDUCTIVITY', 'SPECIFIC HEAT'}:
            return 'material'
        if keyword in {'STEP', 'END STEP', 'STATIC', 'DYNAMIC', 'HEAT TRANSFER', 'COUPLED TEMPERATURE-DISPLACEMENT'}:
            return 'analysis_step'
        if keyword.startswith('CONTACT') or keyword in {'FRICTION', 'SURFACE INTERACTION', 'SURFACE BEHAVIOR'}:
            return 'contact'
        if keyword in {'BOUNDARY', 'CLOAD', 'DLOAD', 'DSLOAD', 'TEMPERATURE', 'AMPLITUDE'}:
            return 'loads_and_conditions'
        if keyword.startswith('OUTPUT') or keyword.endswith('OUTPUT'):
            return 'output'
        if keyword in {'PART', 'END PART', 'ASSEMBLY', 'END ASSEMBLY', 'INSTANCE', 'END INSTANCE'}:
            return 'assembly'
        return 'other'

    def option_value(header: str, wanted: str) -> str | None:
        for item in header.split(',')[1:]:
            key, separator, value = item.partition('=')
            if separator and key.strip().upper() == wanted.upper() and value.strip():
                return value.strip()
        return None

    for index, block in enumerate(document.blocks):
        occurrence = occurrences.get(block.keyword, 0)
        occurrences[block.keyword] = occurrence + 1
        options = [item.strip() for item in block.header.split(",")[1:] if item.strip()]
        context = context_for(block.keyword, block.header)
        if block.keyword == "INCLUDE":
            input_option = next((item.split("=", 1)[1].strip() for item in options
                                 if item.upper().startswith("INPUT=") and "=" in item), None)
            includes.append(dict(index=index, path=input_option, start_line=block.start_line))
        blocks.append(dict(index=index, keyword=block.keyword, occurrence=occurrence,
                           options=options, start_line=block.start_line, end_line=block.end_line,
                           data_line_count=block.data_line_count, context=context,
                           family=family_for(block.keyword)))
        name = option_value(block.header, 'NAME')
        entity = dict(name=name, keyword=block.keyword, start_line=block.start_line,
                      end_line=block.end_line, context=context)
        if block.keyword == 'PART':
            contexts['material'] = None
            contexts['part'] = name or f'part-{occurrence + 1}'
            entity['name'] = contexts['part']
            semantic['parts'].append(entity)
        elif block.keyword == 'END PART':
            contexts['part'] = None
        elif block.keyword == 'ASSEMBLY':
            contexts['material'] = None
            contexts['assembly'] = name or f'assembly-{occurrence + 1}'
            entity['name'] = contexts['assembly']
            semantic['assemblies'].append(entity)
        elif block.keyword == 'END ASSEMBLY':
            contexts['assembly'] = None
        elif block.keyword == 'INSTANCE':
            entity['name'] = name or option_value(block.header, 'INSTANCE') or f'instance-{occurrence + 1}'
            entity['part'] = option_value(block.header, 'PART')
            semantic['instances'].append(entity)
        elif block.keyword == 'STEP':
            contexts['material'] = None
            contexts['step'] = name or f'step-{occurrence + 1}'
            entity['name'] = contexts['step']
            semantic['steps'].append(entity)
        elif block.keyword == 'END STEP':
            contexts['step'] = None
        elif block.keyword == 'MATERIAL':
            contexts['material'] = name or f'material-{occurrence + 1}'
            entity['name'] = contexts['material']
            semantic['materials'].append(entity)
        elif block.keyword in {'NSET', 'ELSET'}:
            entity['name'] = option_value(block.header, block.keyword)
            entity['generate'] = any(item.strip().upper() == 'GENERATE' for item in options)
            semantic['sets'].append(entity)
        elif block.keyword == 'SURFACE':
            entity['name'] = name or option_value(block.header, 'SURFACE')
            entity['surface_type'] = option_value(block.header, 'TYPE')
            semantic['surfaces'].append(entity)
        elif family_for(block.keyword) == 'contact':
            entity['interaction'] = option_value(block.header, 'INTERACTION')
            semantic['contacts'].append(entity)
    return dict(schema_version="abaqus-deck/v1", block_count=len(blocks), blocks=blocks,
                keywords=[block["keyword"] for block in blocks], includes=includes,
                semantic=semantic)


def _select_block(blocks: list[KeywordBlock], operation: dict[str, Any]) -> int:
    if "index" in operation:
        index = operation["index"]
        if type(index) is not int or not 0 <= index < len(blocks):
            raise AbaqusDeckError("Abaqus 文档块索引无效")
        return index
    keyword = str(operation.get("keyword") or "").strip().lstrip("*").upper()
    if not keyword:
        raise AbaqusDeckError("编辑操作需要 keyword 或 index")
    occurrence = operation.get("occurrence", 0)
    if type(occurrence) is not int or occurrence < 0:
        raise AbaqusDeckError("Abaqus 关键字 occurrence 必须是非负整数")
    matches = [index for index, block in enumerate(blocks) if block.keyword == keyword]
    if occurrence >= len(matches):
        raise AbaqusDeckError(f"没有找到第 {occurrence + 1} 个 *{keyword} 块")
    return matches[occurrence]


def _replacement_blocks(text: Any) -> list[KeywordBlock]:
    if not isinstance(text, str) or not text.strip():
        raise AbaqusDeckError("编辑操作需要非空 text")
    replacement = parse_document(text)
    if replacement.preamble and any(line.strip() for line in replacement.preamble):
        raise AbaqusDeckError("替换关键字块的 text 不能包含关键字前的独立文本")
    return list(replacement.blocks)


def edit_document(document: AbaqusDocument, operations: list[dict[str, Any]]) -> AbaqusDocument:
    """Apply explicit document edits while preserving all untouched blocks."""
    if not isinstance(operations, list):
        raise AbaqusDeckError("Abaqus 编辑 operations 必须是数组")
    blocks = list(document.blocks)
    for operation in operations:
        if not isinstance(operation, dict):
            raise AbaqusDeckError("每个 Abaqus 编辑操作必须是对象")
        action = str(operation.get("action") or "").lower()
        if action == "remove":
            blocks.pop(_select_block(blocks, operation))
            continue
        if action == "replace":
            index = _select_block(blocks, operation)
            replacements = _replacement_blocks(operation.get("text"))
            blocks[index:index + 1] = replacements
            continue
        if action in {"insert_before", "insert_after"}:
            if "keyword" not in operation and "index" not in operation:
                raise AbaqusDeckError(f"{action} 操作需要目标关键字或索引")
            index = _select_block(blocks, operation)
            replacements = _replacement_blocks(operation.get("text"))
            insert_at = index if action == "insert_before" else index + 1
            blocks[insert_at:insert_at] = replacements
            continue
        if action == "append":
            blocks.extend(_replacement_blocks(operation.get("text")))
            continue
        raise AbaqusDeckError(f"不支持的 Abaqus 文档编辑操作：{action}")
    return AbaqusDocument(document.preamble, tuple(blocks))


def document_diff(before: AbaqusDocument, after: AbaqusDocument) -> dict[str, Any]:
    """Describe a local edit without exposing the full input deck."""
    before_blocks = list(before.blocks)
    after_blocks = list(after.blocks)
    matcher = difflib.SequenceMatcher(
        a=[block.raw for block in before_blocks],
        b=[block.raw for block in after_blocks],
        autojunk=False,
    )
    changes: list[dict[str, Any]] = []
    for tag, start_before, end_before, start_after, end_after in matcher.get_opcodes():
        if tag == "equal":
            continue
        old = before_blocks[start_before:end_before]
        new = after_blocks[start_after:end_after]
        changes.append({
            "action": "insert" if tag == "insert" else "remove" if tag == "delete" else "replace",
            "before_indices": list(range(start_before, end_before)),
            "after_indices": list(range(start_after, end_after)),
            "before_keywords": [block.keyword for block in old],
            "after_keywords": [block.keyword for block in new],
            "before_lines": [[block.start_line, block.end_line] for block in old],
            "after_lines": [[block.start_line, block.end_line] for block in new],
        })
    before_text = before.render()
    after_text = after.render()
    before_summary = document_summary(before)
    after_summary = document_summary(after)
    semantic_changes: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for category in before_summary['semantic']:
        old_items = before_summary['semantic'][category]
        new_items = after_summary['semantic'][category]
        # Ignore line locations when matching entities. Inserting a block near
        # the top must not report every following PART/STEP as removed+added.
        # The returned records still carry their current line ranges.
        def identity(item: dict[str, Any]) -> str:
            stable = {key: value for key, value in item.items()
                      if key not in {'start_line', 'end_line'}}
            return json.dumps(stable, ensure_ascii=False, sort_keys=True)
        old_json = [identity(item) for item in old_items]
        new_json = [identity(item) for item in new_items]
        old_counts = Counter(old_json)
        new_counts = Counter(new_json)
        added: list[dict[str, Any]] = []
        removed: list[dict[str, Any]] = []
        for item, count in (new_counts - old_counts).items():
            matches = [entry for entry in new_items if identity(entry) == item]
            added.extend(matches[:count])
        for item, count in (old_counts - new_counts).items():
            matches = [entry for entry in old_items if identity(entry) == item]
            removed.extend(matches[:count])
        if added or removed:
            semantic_changes[category] = {'added': added, 'removed': removed}
    changed_families: set[str] = set()
    changed_line_ranges: list[dict[str, Any]] = []
    for item in changes:
        for side, summary, indices in (('before', before_summary, item['before_indices']),
                                       ('after', after_summary, item['after_indices'])):
            for index in indices:
                block = summary['blocks'][index]
                changed_families.add(block['family'])
                changed_line_ranges.append({
                    'side': side,
                    'keyword': block['keyword'],
                    'family': block['family'],
                    'lines': [block['start_line'], block['end_line']],
                })
    family_impacts = {
        'mesh_and_regions': '网格、节点或区域定义可能受影响',
        'assembly': '装配或几何实例可能受影响',
        'material': '材料参数或材料定义可能受影响',
        'analysis_step': '分析步和增量控制可能受影响',
        'contact': '接触定义或接触属性可能受影响',
        'loads_and_conditions': '边界、载荷或幅值可能受影响',
        'output': '输出请求可能受影响',
        'other': '其他 Abaqus 关键字可能受影响',
    }
    affected_entities: list[dict[str, Any]] = []
    for category, item in semantic_changes.items():
        for action in ('added', 'removed'):
            for entity in item[action]:
                affected_entities.append(dict(action=action, category=category,
                                              name=entity.get('name'), keyword=entity.get('keyword'),
                                              context=entity.get('context'),
                                              lines=[entity.get('start_line'), entity.get('end_line')]))
    impact = {
        'schema_version': 'abaqus-deck-impact/v1',
        'affected_families': sorted(changed_families),
        'family_impacts': [family_impacts.get(family, family_impacts['other'])
                           for family in sorted(changed_families)],
        'affected_entities': affected_entities,
        'changed_line_ranges': changed_line_ranges,
        'requires_revalidation': bool(changes) or before.preamble != after.preamble,
        'preview_may_change': bool(changed_families & {'mesh_and_regions', 'assembly'}),
        'solver_behavior_may_change': bool(changed_families - {'output'}),
    }
    return {
        "schema_version": "abaqus-deck-diff/v1",
        "before_sha256": hashlib.sha256(before_text.encode("utf-8")).hexdigest(),
        "after_sha256": hashlib.sha256(after_text.encode("utf-8")).hexdigest(),
        "before_block_count": len(before_blocks),
        "after_block_count": len(after_blocks),
        "changed": bool(changes) or before.preamble != after.preamble,
        "changed_keywords": sorted({keyword for item in changes for keyword in item["before_keywords"] + item["after_keywords"]}),
        "changes": changes,
        "semantic_changes": semantic_changes,
        "impact": impact,
    }


def _as_row(value: Any) -> str:
    if isinstance(value, str):
        return value.rstrip()
    if isinstance(value, (list, tuple)):
        return ", ".join(_format_scalar(item) for item in value)
    raise AbaqusDeckError("关键字数据行必须是字符串或数组")


def _format_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "YES" if value else "NO"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise AbaqusDeckError("关键字数据不能包含 NaN 或无穷大")
        return format(value, ".16g")
    return str(value)


def _render_block(block: dict[str, Any]) -> str:
    raw = block.get("raw")
    if raw is not None:
        if not isinstance(raw, str):
            raise AbaqusDeckError("关键字块 raw 必须是字符串")
        return raw.rstrip("\r\n")
    keyword = block.get("keyword")
    if not isinstance(keyword, str) or not keyword.strip():
        raise AbaqusDeckError("关键字块缺少 keyword")
    keyword = keyword.strip()
    if not keyword.startswith("*"):
        keyword = "*" + keyword
    options = block.get("options", [])
    rendered_options: list[str] = []
    if isinstance(options, str):
        rendered_options = [options.strip()] if options.strip() else []
    elif isinstance(options, list):
        for item in options:
            if not isinstance(item, str):
                raise AbaqusDeckError("关键字 options 数组只能包含字符串")
            if item.strip():
                rendered_options.append(item.strip())
    elif isinstance(options, dict):
        for key, value in options.items():
            if not isinstance(key, str) or not key.strip():
                raise AbaqusDeckError("关键字 option 名称无效")
            if value is None or value is False:
                continue
            rendered_options.append(key if value is True else f"{key}={_format_scalar(value)}")
    else:
        raise AbaqusDeckError("关键字 options 必须是字符串、数组或对象")
    header = keyword + ("," + ",".join(rendered_options) if rendered_options else "")
    rows = block.get("data", block.get("lines", []))
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise AbaqusDeckError("关键字 data 必须是数组")
    return "\n".join([header, *(_as_row(row) for row in rows)])


def render_deck(source: dict[str, Any]) -> str:
    """Render a v1 deck document without filtering solver keywords."""

    if not isinstance(source, dict):
        raise AbaqusDeckError("Abaqus 输入必须是对象")
    value = source.get("deck", source.get("input"))
    if isinstance(value, str):
        text = value
    elif isinstance(value, dict) and isinstance(value.get("text"), str):
        text = value["text"]
    elif isinstance(value, dict) and isinstance(value.get("blocks"), list):
        if any(not isinstance(block, dict) for block in value["blocks"]):
            raise AbaqusDeckError("Abaqus blocks 数组只能包含对象")
        text = "\n".join(_render_block(block) for block in value["blocks"])
    elif isinstance(value, list):
        if any(not isinstance(block, dict) for block in value):
            raise AbaqusDeckError("Abaqus blocks 数组只能包含对象")
        text = "\n".join(_render_block(block) for block in value)
    else:
        raise AbaqusDeckError("Abaqus 输入需要 deck 字符串或 blocks 数组")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if "\x00" in text:
        raise AbaqusDeckError("Abaqus 输入不能包含空字符")
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_DECK_BYTES:
        raise AbaqusDeckError("Abaqus 输入文件超过 64 MB")
    if not any(_KEYWORD_RE.match(line) for line in text.splitlines()):
        raise AbaqusDeckError("Abaqus 输入中没有找到关键字行")
    _validate_structure(text)
    return text.rstrip() + "\n"


def deck_assets(source: dict[str, Any]) -> list[tuple[str, bytes]]:
    """Validate auxiliary files referenced by ``*INCLUDE`` or data options.

    Assets are stored relative to the generated input file.  Absolute paths and
    parent traversal are rejected so an input deck cannot write outside its
    owned validation/job directory.
    """
    value = source.get("assets", [])
    if value is None:
        return []
    if not isinstance(value, list):
        raise AbaqusDeckError("Abaqus assets 必须是数组")
    result: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    total = 0
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise AbaqusDeckError("每个 Abaqus asset 都需要 path 和 content 或 content_base64")
        has_text = isinstance(item.get("content"), str)
        has_base64 = isinstance(item.get("content_base64"), str)
        if has_text == has_base64:
            raise AbaqusDeckError("每个 Abaqus asset 必须且只能提供 content 或 content_base64")
        raw_path = item["path"].replace("\\", "/").strip()
        path = PurePosixPath(raw_path)
        if not raw_path or ":" in raw_path or path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
            raise AbaqusDeckError("Abaqus asset 路径必须是当前输入目录下的相对路径")
        normalized = str(path)
        if normalized in seen:
            raise AbaqusDeckError(f"Abaqus asset 重复：{normalized}")
        seen.add(normalized)
        if has_text:
            encoded = item["content"].encode("utf-8")
        else:
            try:
                encoded = base64.b64decode(item["content_base64"].encode("ascii"), validate=True)
            except (UnicodeEncodeError, ValueError, binascii.Error) as exc:
                raise AbaqusDeckError(f"Abaqus asset {normalized} 的 content_base64 无效") from exc
        total += len(encoded)
        if total > MAX_DECK_BYTES:
            raise AbaqusDeckError("Abaqus 输入及辅助文件总大小超过 64 MB")
        result.append((normalized, encoded))
    return result


def validate_user_subroutine(source: dict[str, Any], assets: list[tuple[str, bytes]] | None = None,
                             external_paths: set[str] | None = None) -> str | None:
    """Validate the optional Abaqus ``user=`` source against owned assets."""
    value = source.get("user_subroutine")
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise AbaqusDeckError("user_subroutine 必须是项目内辅助文件的相对路径")
    raw = value.replace("\\", "/").strip()
    path = PurePosixPath(raw)
    if not raw or ":" in raw or path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise AbaqusDeckError("user_subroutine 必须是当前输入目录下的相对路径")
    available = {relative for relative, _ in (assets if assets is not None else deck_assets(source))}
    available.update(external_paths or ())
    if raw not in available:
        raise AbaqusDeckError(f"user_subroutine {raw} 必须同时作为 Abaqus asset 提供")
    return raw


def _safe_asset_name(value: Any, label: str = "Abaqus asset") -> str:
    """Normalize an input-relative asset name without touching the filesystem."""
    if not isinstance(value, str):
        raise AbaqusDeckError(f"{label} 路径必须是字符串")
    raw = value.replace("\\", "/").strip()
    path = PurePosixPath(raw)
    if not raw or ":" in raw or path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise AbaqusDeckError(f"{label} 路径必须是当前输入目录下的安全相对路径")
    return str(path)


def _include_target(header: str) -> str | None:
    """Extract the INPUT option from an Abaqus *INCLUDE header."""
    if _keyword_name(header) != "INCLUDE":
        return None
    for item in header.split(",")[1:]:
        key, separator, value = item.partition("=")
        if separator and key.strip().upper() == "INPUT":
            return value.strip().replace("\\", "/")
    return None


def _include_closure(deck_text: str, assets: dict[str, bytes]) -> list[dict[str, str]]:
    """Verify that every project-owned *INCLUDE target is present.

    Abaqus resolves an include relative to the file containing the keyword.  We
    perform the same path calculation for the root deck and recursively inspect
    UTF-8 text assets.  Binary assets are valid inputs but cannot contain a
    nested keyword block, so they are left opaque.  This check is deliberately
    structural; Abaqus remains authoritative for keyword semantics.
    """
    dependencies: list[dict[str, str]] = []
    visited: set[str] = set()
    pending: list[tuple[str, str]] = [("<model.inp>", deck_text)]
    missing: list[str] = []
    while pending:
        source_name, text = pending.pop()
        base = PurePosixPath(source_name).parent if source_name != "<model.inp>" else PurePosixPath(".")
        for raw_line in text.splitlines():
            target_raw = _include_target(raw_line)
            if target_raw is None:
                continue
            target = _safe_asset_name(str(base / target_raw), "*INCLUDE INPUT")
            dependency = {"source": source_name, "path": target}
            dependencies.append(dependency)
            if target not in assets:
                missing.append(f"{source_name} -> {target}")
                continue
            if target in visited:
                continue
            visited.add(target)
            try:
                nested = assets[target].decode("utf-8")
            except UnicodeDecodeError:
                continue
            pending.append((target, nested))
    if missing:
        raise AbaqusDeckError("Abaqus *INCLUDE 资产不完整：" + "；".join(missing))
    return dependencies


def _keyword_name(line: str) -> str | None:
    match = _KEYWORD_RE.match(line)
    return match.group(1).strip().upper() if match else None


def _validate_structure(text: str) -> None:
    steps = 0
    ended = 0
    for line in text.splitlines():
        name = _keyword_name(line)
        if name == "STEP":
            steps += 1
        elif name == "END STEP":
            ended += 1
            if ended > steps:
                raise AbaqusDeckError("Abaqus 输入中的 *END STEP 没有对应的 *STEP")
    if ended != steps:
        raise AbaqusDeckError(f"Abaqus 输入的分析步不完整：*STEP {steps} 个，*END STEP {ended} 个")


def keyword_summary(text: str) -> dict[str, Any]:
    names = [_keyword_name(line) for line in text.splitlines()]
    keywords = [name for name in names if name]
    return {
        "schema_version": "abaqus-deck/v1",
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "bytes": len(text.encode("utf-8")),
        "keywords": keywords,
        "keyword_count": len(keywords),
    }


def _data_sections(text: str) -> Iterable[tuple[str, dict[str, str], list[str]]]:
    current_name: str | None = None
    current_options: dict[str, str] = {}
    rows: list[str] = []

    def flush():
        nonlocal current_name, current_options, rows
        if current_name is not None:
            yield current_name, current_options, rows
        current_name = None
        current_options = {}
        rows = []

    for raw in text.splitlines():
        line = raw.strip()
        name = _keyword_name(line)
        if name:
            yield from flush()
            current_name = name
            for item in line.split(",")[1:]:
                item = item.strip()
                if "=" in item:
                    key, value = item.split("=", 1)
                    current_options[key.strip().upper()] = value.strip()
                elif item:
                    current_options[item.upper()] = ""
        elif current_name and line and not line.startswith("**"):
            rows.append(line)
    yield from flush()


def parse_mesh(text: str) -> DeckMesh:
    """Read common solid nodes/elements for preview, retaining all deck text.

    This parser is intentionally conservative.  Unsupported element types are
    still valid deck content; they simply do not get converted into the current
    finite-element surface preview.
    """

    node_labels: dict[int, list[float]] = {}
    element_rows: list[tuple[str, list[int]]] = []
    for name, options, rows in _data_sections(text):
        if name == "NODE":
            for row in rows:
                parts = [part.strip() for part in row.split(",")]
                if len(parts) < 4:
                    raise AbaqusDeckError("*NODE 数据行至少需要编号和三个坐标")
                try:
                    label = int(parts[0])
                    coords = [float(parts[index]) for index in range(1, 4)]
                except (TypeError, ValueError) as exc:
                    raise AbaqusDeckError("*NODE 数据行包含无效数值") from exc
                if label <= 0 or label in node_labels or not all(math.isfinite(value) for value in coords):
                    raise AbaqusDeckError("*NODE 编号重复或坐标无效")
                node_labels[label] = coords
        elif name == "ELEMENT":
            element_type = options.get("TYPE", "").upper()
            if not element_type:
                raise AbaqusDeckError("*ELEMENT 缺少 TYPE 参数")
            for row in rows:
                parts = [part.strip() for part in row.split(",") if part.strip()]
                if len(parts) < 2:
                    raise AbaqusDeckError("*ELEMENT 数据行缺少节点连接")
                try:
                    label = int(parts[0])
                    nodes = [int(value) for value in parts[1:]]
                except (TypeError, ValueError) as exc:
                    raise AbaqusDeckError("*ELEMENT 数据行包含无效编号") from exc
                if label <= 0 or not nodes or any(value <= 0 for value in nodes):
                    raise AbaqusDeckError("*ELEMENT 编号或节点连接无效")
                element_rows.append((element_type, nodes))
    if not node_labels and not element_rows:
        return DeckMesh([], [], None, (), 0)
    labels = set(node_labels)
    if any(node not in labels for _, nodes in element_rows for node in nodes):
        raise AbaqusDeckError("*ELEMENT 引用了不存在的 *NODE")
    ordered_labels = sorted(node_labels)
    index = {label: position for position, label in enumerate(ordered_labels)}
    element_types = tuple(dict.fromkeys(kind for kind, _ in element_rows))
    preview_type = element_types[0] if len(element_types) == 1 else None
    elements = [[index[node] for node in nodes] for _, nodes in element_rows]
    solid_types = {"C3D8", "C3D8R", "C3D8I", "C3D20", "C3D20R", "C3D4", "C3D4H", "C3D10", "C3D10H"}
    if preview_type not in solid_types:
        preview_type = None
        preview_elements: list[list[int]] = []
    else:
        # Quadratic solid cells keep all connectivity in the source deck, but
        # the lightweight viewer uses their corner nodes to draw the same
        # exterior topology without pretending to solve the quadratic model.
        corners = 8 if preview_type in {"C3D20", "C3D20R"} else 4 if preview_type in {"C3D10", "C3D10H"} else None
        preview_elements = [cell[:corners] for cell in elements] if corners else elements
    preview_faces: list[list[int]] = []
    preview_face_cells: list[int] = []
    preview_edges: list[list[int]] = []
    solid_faces: dict[tuple[int, ...], tuple[list[int], int] | None] = {}
    hex_faces = ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
                 (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))
    tet_faces = ((0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3))
    quadratic_solid_corners = {"C3D20": 8, "C3D20R": 8, "C3D10": 4, "C3D10H": 4}
    for element_index, (kind, cell) in enumerate(zip((item[0] for item in element_rows), elements)):
        if kind in solid_types:
            corner_count = quadratic_solid_corners.get(kind, 8 if kind.startswith("C3D8") else 4)
            corners = cell[:corner_count]
            local_faces = hex_faces if corner_count == 8 else tet_faces
            for local in local_faces:
                face = [corners[position] for position in local]
                key = tuple(sorted(face))
                solid_faces[key] = None if key in solid_faces else (face, element_index)
            continue
        if kind.startswith("SPRING") or kind.startswith("DASHPOT"):
            continue
        if kind.startswith("B") or kind.startswith("T3D"):
            # B32/T3D3 carry a middle node; displaying consecutive segments
            # keeps the centreline visible without fabricating a beam surface.
            for start in range(max(1, len(cell) - 1)):
                if start + 1 < len(cell):
                    preview_edges.append([cell[start], cell[start + 1]])
            continue
        if kind.startswith("S") or kind.startswith("M3D"):
            corner_count = 3 if kind.startswith(("S3", "S6", "STRI")) else 4
            if len(cell) >= corner_count:
                preview_faces.append(cell[:corner_count])
                preview_face_cells.append(element_index)
    for value in solid_faces.values():
        if value is not None:
            preview_faces.append(value[0])
            preview_face_cells.append(value[1])
    return DeckMesh(
        nodes=[node_labels[label] for label in ordered_labels],
        elements=preview_elements,
        element_type=preview_type,
        element_types=element_types,
        element_count=len(element_rows),
        preview_faces=preview_faces,
        preview_face_cells=preview_face_cells,
        preview_edges=preview_edges,
    )

