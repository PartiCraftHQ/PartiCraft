"""Export source changes or inspect/apply a developer's return without local state."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
from uuid import uuid4
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('development_export', Path(__file__).with_name('export-development.py'))
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)
IGNORED = {'particraft-development.json', 'DEVELOPMENT-MANIFEST.json', 'packaging/windows/mpm-runtime.lock.json'}


def editable(name: str) -> bool:
    p = PurePosixPath(name)
    lower = name.casefold()
    if (not name or p.is_absolute() or '..' in p.parts or '\\' in name or ':' in name
            or lower in IGNORED or exporter.generated_source_path(name)
            or not exporter.source_path_allowed(name)
            or lower.startswith(('packaging/preprocessing/', 'products/solver/public-sdk-patches/', 'handoff/', 'deliveries/'))
            or p.name.casefold() in exporter.PRIVATE_NAMES or p.name.casefold().startswith('.env') and p.name.casefold() != '.env.example'
            or any(part.endswith((' ', '.')) for part in p.parts)):
        return False
    return name in exporter.ROOT_FILES or p.parts[0] in exporter.SOURCE_DIRECTORIES


def checked(root: Path, name: str) -> Path:
    if not editable(name):
        raise ValueError('Not a transferable source path: ' + name)
    target = root / name
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError('Source path escapes checkout: ' + name)
    if target.is_symlink() or target.is_junction():
        raise ValueError('Source path is a link: ' + name)
    return target


def digest(path: Path) -> str | None:
    return exporter.sha(path) if path.is_file() else None


def export_return(root: Path, output: Path) -> dict:
    if output.exists():
        raise FileExistsError('Use a new return ZIP filename.')
    base_raw = (root / 'DEVELOPMENT-MANIFEST.json').read_bytes()
    baseline = json.loads(base_raw)
    original = {item['path']: item for item in baseline['files'] if editable(item['path'])}
    current = {name: root / name for name in exporter.ROOT_FILES if (root / name).is_file() and editable(name)}
    for directory in exporter.SOURCE_DIRECTORIES:
        folder = root / directory
        if folder.is_dir() and not exporter.is_link(folder):
            current.update({p.relative_to(root).as_posix(): p for p in exporter.source_files(folder)
                            if editable(p.relative_to(root).as_posix())})
    changes, data = [], {}
    secrets = exporter.local_secret_values()
    for name in sorted(original.keys() | current.keys()):
        old_hash = original.get(name, {}).get('sha256')
        path = checked(root, name)
        raw = path.read_bytes() if path.is_file() else None
        new_hash = hashlib.sha256(raw).hexdigest() if raw is not None else None
        if old_hash == new_hash:
            continue
        if raw is not None:
            if any(secret in raw for secret in secrets):
                raise ValueError('A local credential appears in source: ' + name)
            data[name] = raw
        changes.append(dict(path=name, action='delete' if raw is None else 'add' if old_hash is None else 'modify',
                            base_sha256=old_hash, new_sha256=new_hash))
    manifest = dict(format='particraft.development-return/1', created_at=datetime.now(timezone.utc).isoformat(),
                    baseline_manifest_sha256=hashlib.sha256(base_raw).hexdigest(), changes=changes,
                    local_state_included=False, edition_marker_included=False, installed_solver_included=False)
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        bundle.writestr('RETURN-MANIFEST.json', json.dumps(manifest, ensure_ascii=False, indent=2))
        for name, raw in data.items():
            bundle.writestr('changes/' + name, raw)
    return dict(archive=str(output), sha256=exporter.sha(output), changes=len(changes),
                added=sum(c['action'] == 'add' for c in changes), deleted=sum(c['action'] == 'delete' for c in changes))


def apply_return(root: Path, archive: Path, *, apply: bool = False) -> dict:
    root = root.resolve()
    with zipfile.ZipFile(archive) as bundle:
        names = bundle.namelist()
        if len(names) != len(set(names)):
            raise ValueError('Duplicate return ZIP member.')
        manifest = json.loads(bundle.read('RETURN-MANIFEST.json'))
        if manifest.get('format') != 'particraft.development-return/1':
            raise ValueError('Unknown return manifest format.')
        entries, payloads, conflicts, seen = [], {}, [], set()
        expected_members = {'RETURN-MANIFEST.json'}
        for entry in manifest['changes']:
            name = entry['path']
            if name.lower() in seen:
                raise ValueError('Duplicate source change: ' + name)
            seen.add(name.lower())
            target = checked(root, name)
            before, after = entry.get('base_sha256'), entry.get('new_sha256')
            action = entry['action']
            if action not in {'add', 'modify', 'delete'} or (action == 'add') != (before is None) or (action == 'delete') != (after is None):
                raise ValueError('Invalid source change: ' + name)
            if after is not None:
                member = 'changes/' + name
                expected_members.add(member)
                raw = bundle.read(member)
                if hashlib.sha256(raw).hexdigest() != after:
                    raise ValueError('Returned source hash mismatch: ' + name)
                payloads[name] = raw
            actual = digest(target)
            status = 'already_applied' if actual == after else 'ready' if actual == before else 'conflict'
            if target.exists() and not target.is_file():
                status = 'conflict'
            if status == 'conflict':
                conflicts.append(name)
            entries.append({**entry, 'status': status, 'current_sha256': actual})
        if set(names) != expected_members:
            raise ValueError('Unexpected member in return ZIP.')
    result = dict(ok=not conflicts, applied=False, conflicts=conflicts, changes=entries)
    if not apply or conflicts:
        return result
    receipt_dir = root / '.local/development-returns' / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8])
    if not receipt_dir.resolve().is_relative_to(root):
        raise ValueError('Backup path escapes checkout.')
    receipt_dir.mkdir(parents=True)
    original = receipt_dir / 'original'
    ready = [entry for entry in entries if entry['status'] == 'ready']
    for entry in ready:
        target = checked(root, entry['path'])
        if digest(target) != entry['base_sha256']:
            raise RuntimeError('Source changed after inspection; no source writes performed.')
        if target.is_file():
            backup = original / entry['path']
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup)
    receipt = receipt_dir / 'receipt.json'
    result.update(archive_sha256=exporter.sha(archive), receipt=str(receipt), state='applying')
    receipt.write_text(json.dumps(result, ensure_ascii=False, indent=2), 'utf8')
    completed = []
    try:
        for entry in ready:
            target = checked(root, entry['path'])
            if digest(target) != entry['base_sha256']:
                raise RuntimeError('Source changed during apply: ' + entry['path'])
            if entry['action'] == 'delete':
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                handle, name = tempfile.mkstemp(prefix='.particraft-return-', dir=target.parent)
                temporary = Path(name)
                try:
                    with os.fdopen(handle, 'wb') as stream:
                        stream.write(payloads[entry['path']])
                    temporary.replace(target)
                finally:
                    if temporary.exists():
                        temporary.unlink()
            completed.append(entry)
    except Exception:
        rollback_conflicts = []
        for entry in reversed(completed):
            target = checked(root, entry['path'])
            if digest(target) != entry['new_sha256']:
                rollback_conflicts.append(entry['path'])
            elif entry['base_sha256'] is None:
                target.unlink()
            else:
                shutil.copy2(original / entry['path'], target)
        result.update(state='rolled_back' if not rollback_conflicts else 'rollback_needs_review', rollback_conflicts=rollback_conflicts)
        receipt.write_text(json.dumps(result, ensure_ascii=False, indent=2), 'utf8')
        raise
    result.update(applied=True, state='applied')
    receipt.write_text(json.dumps(result, ensure_ascii=False, indent=2), 'utf8')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('export').add_argument('--output', type=Path, required=True)
    for command in ('inspect', 'apply'):
        commands.add_parser(command).add_argument('--archive', type=Path, required=True)
    args = parser.parse_args()
    result = export_return(ROOT, args.output.absolute()) if args.command == 'export' else apply_return(ROOT, args.archive, apply=args.command == 'apply')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result.get('ok', True):
        raise SystemExit(2)
