"""Convenience file imports through the existing native task/receipt protocol."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from . import native_geometry


NAMES = frozenset({'import_geometry', 'create_heightfield_solid'})
OUTPUT_PREFIX = 'TIANIX_NATIVE_IMPORT '

# Self-contained native Python, executed by the same bridge as run_native_geometry.
# Native modeling APIs remain available without any new modeling language or gate.
NATIVE_SOURCE = r'''
import hashlib, json, math
from pathlib import Path

request = _native_import_request
source = Path(request['snapshot_path'])
digest = hashlib.sha256(source.read_bytes()).hexdigest()
if digest != request['sha256']:
    raise ValueError('导入源副本的SHA与已接受字节不一致。')
units = request['units']
known_units = units != 'model units'
_UNIT_MM = {
    'mm': 1.0, 'millimeter': 1.0, 'millimeters': 1.0,
    'cm': 10.0, 'centimeter': 10.0, 'centimeters': 10.0,
    'm': 1000.0, 'meter': 1000.0, 'meters': 1000.0,
    'in': 25.4, 'inch': 25.4, 'inches': 25.4,
    'ft': 304.8, 'foot': 304.8, 'feet': 304.8,
}
if known_units:
    factor = _UNIT_MM.get(units.strip().lower(), 0.0)
    if not math.isfinite(factor) or factor <= 0:
        raise ValueError('源长度单位未产生正的有限长度换算。')
else:
    factor = 1.0
raise RuntimeError('外部原生网格导入引擎已退役；请使用内置精确几何导入接口。')
'''


def _freeze(root: Path, path: Path, content: bytes) -> tuple[Path, str]:
    """Publish complete accepted bytes atomically; never overwrite a SHA conflict."""
    digest = hashlib.sha256(content).hexdigest()
    snapshot = native_geometry.paths(root) / 'assets' / (digest + path.suffix.lower())
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    if not snapshot.is_file():
        temporary = snapshot.with_name(snapshot.name + '.' + uuid4().hex + '.tmp')
        try:
            temporary.write_bytes(content)
            try:
                # Atomic no-replace publication on both Windows and POSIX.
                # Unlike competing Windows renames, this does not request
                # delete access to a destination another importer is reading.
                os.link(temporary, snapshot)
            except FileExistsError:
                pass
        finally:
            temporary.unlink(missing_ok=True)
    if hashlib.sha256(snapshot.read_bytes()).hexdigest() != digest:
        raise ValueError('现有导入源副本与其SHA不一致。')
    return snapshot, digest


def launch(root: Path, path: Path, content: bytes, args: dict, operation: str) -> dict:
    """Freeze accepted bytes and reuse native queueing, publication and full receipts."""
    root, path = root.resolve(), path.resolve()
    snapshot, digest = _freeze(root, path, content)
    request = dict(operation=operation, source_path=str(path), snapshot_path=str(snapshot),
                   sha256=digest, units=str(args.get('units') or 'model units'),
                   title=str(args.get('title') or path.stem))
    if operation == 'create_heightfield_solid':
        request['base_z'] = args['base_z']
    source = '_native_import_request = ' + repr(request) + '\n' + NATIVE_SOURCE
    result = native_geometry.run_task(root, dict(title=request['title'], source=source))
    result = native_geometry.agent_result(result, directory=root)
    result['source_asset'] = {key: request[key] for key in ('source_path', 'snapshot_path', 'sha256', 'units')}
    task = result.get('task') or {}
    if task.get('status') == 'completed':
        for line in str(task.get('stdout') or '').splitlines():
            if line.startswith(OUTPUT_PREFIX):
                result['geometry_summary'] = json.loads(line[len(OUTPUT_PREFIX):])
    return result
