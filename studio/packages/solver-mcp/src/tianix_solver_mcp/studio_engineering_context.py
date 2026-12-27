"""Bounded read-only context from the current project's native publications."""
from __future__ import annotations

import json
import math
from pathlib import Path

from . import native_geometry

MAX_INDEX_INPUT_BYTES = 16 * 1024 * 1024


def _record(root: Path, path: Path) -> dict:
    try:
        if not path.resolve().is_relative_to(root):
            return {}
        with path.open('rb') as stream:
            raw = stream.read(MAX_INDEX_INPUT_BYTES + 1)
        if len(raw) > MAX_INDEX_INPUT_BYTES:
            return {}
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except (OSError, RuntimeError, ValueError):
        return {}


def _entries(value) -> list:
    return value if isinstance(value, list) else []


def _fields(item: dict, *keys: str) -> dict:
    result = {}
    for key in keys:
        value = item.get(key)
        if isinstance(value, (int, float)) or isinstance(value, str) and len(value) <= 512:
            result[key] = value
    return result


def _object_record(row: dict) -> dict:
    result = _fields(row, 'name', 'label', 'shape_fingerprint', 'visible', 'volume',
                     'solids', 'valid', 'bounds_method', 'measurement_state')
    dimensions = row.get('dimensions')
    if (isinstance(dimensions, list) and len(dimensions) == 3
            and all(type(value) in (int, float) and abs(value) < math.inf for value in dimensions)):
        result['bounds_dimensions'] = dimensions
    return result


def read(project: Path) -> dict:
    root = project.resolve()
    geometry = native_geometry.paths(root)
    current = _record(root, geometry / 'current.json')
    provider = current.get('provider') or 'native'
    if not isinstance(provider, str):
        provider = 'native'
    base = native_geometry.provider_paths(root, provider)
    publication = _record(root, base / 'document.json')
    revision = publication.get('revision')
    active = publication.get('active_document')
    documents = [row for row in _entries(publication.get('documents')) if isinstance(row, dict)]
    document = next((row for row in documents if active and row.get('name') == active), {})
    synchronizing = (publication.get('publication_state') == 'synchronizing'
                     or document.get('inspection_pending') is True)

    references = []
    for row in _entries(_record(root, base / 'selected-references.json').get('items')):
        if not isinstance(row, dict) or not row.get('document') or not row.get('object'):
            continue
        model = next((item for item in documents if item.get('name') == row['document']), {})
        version_matches = bool(
            not synchronizing and model.get('saved_current') is True and row.get('source_sha256')
            and row.get('source_sha256') == model.get('sha256') and revision is not None
            and row.get('revision') == revision
        )
        references.append({
            **_fields(row, 'id', 'document', 'object', 'label', 'revision', 'source_sha256'),
            'subelements': [value for value in _entries(row.get('subelements'))[:4]
                            if isinstance(value, str) and len(value) <= 64],
            'matches_published_revision': version_matches,
        })
        if len(references) == 8:
            break

    selected = {item.get('object') for item in references if item.get('document') == active}
    objects = [] if synchronizing else [
        row for row in _entries(document.get('features')) if isinstance(row, dict)
    ]
    preferred = ([row for row in objects if row.get('name') in selected]
                 + [row for row in objects if row.get('name') not in selected][:8])

    products = []
    tree = _record(root, root / '.particraft/engineering/tree.json')
    for node in reversed(_entries(tree.get('nodes'))):
        if not isinstance(node, dict) or node.get('kind') not in {'grid', 'particles', 'artifact'}:
            continue
        action = node.get('action')
        source = node.get('source')
        product = _fields(node, 'id', 'kind', 'label', 'status')
        if isinstance(action, dict):
            product.update(_fields(action, 'manifest_path', 'path', 'expected_sha256'))
        if isinstance(source, dict):
            product['source'] = _fields(source, 'document', 'sha256', 'revision', 'path')
        products.append(product)
        if len(products) == 6:
            break

    return dict(
        ok=True,
        status='synchronizing' if synchronizing else 'published' if publication else 'unavailable',
        **_fields(publication, 'provider', 'revision', 'active_document'),
        document_count=len(documents),
        active_document_info=_fields(document, 'uid', 'name', 'label', 'units', 'path',
                                     'sha256', 'saved_current'),
        object_count=None if synchronizing else len(objects),
        objects=[_object_record(row) for row in preferred[:8]],
        selected_references=references,
        current_native_task=_fields(current, 'task_id', 'provider'),
        current_discretization_task=_fields(
            _record(root, root / '.particraft/discretization/current.json'), 'task_id', 'operation'),
        engineering_tree_revision=tree.get('revision') if isinstance(tree.get('revision'), int) else None,
        recorded_products=products,
        evidence_scope=('Last native publication and recorded products. Bounds are extents; '
                        'volume uses the cube of the document unit. Check present task status '
                        'and target revision before writing. Re-resolve unverified face references.'),
    )
