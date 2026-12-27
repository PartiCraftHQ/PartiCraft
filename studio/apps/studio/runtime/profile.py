"""Refresh existing product adapter paths without replacing session choices.

Runs before Agent opens its database. Never changes messages, models, or results.
User extensions, explicit empty selections, and disabled choices are preserved.
"""
import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

PRIMARY_BUNDLED_SKILL = 'particraft-unified'


def _load_known_digests() -> dict[str, list[str]]:
    try:
        loaded = json.loads(
            (Path(__file__).parent / 'bundled-skill-digests.json').read_text(encoding='utf-8')
        )
    except (FileNotFoundError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _retire_confirmed_file(
    skills_root: Path,
    item: Path,
    known_hashes: set[str],
    backup_root: Path,
) -> str | None:
    if (
        not item.is_file()
        or item.is_symlink()
        or not item.resolve().is_relative_to(skills_root)
    ):
        return None
    content = item.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    relative = item.relative_to(skills_root)
    if digest not in known_hashes:
        return None
    backup = backup_root / relative.parent / (relative.name + '.' + digest + '.retired')
    if not backup.resolve().is_relative_to(backup_root.resolve()):
        return None
    backup.parent.mkdir(parents=True, exist_ok=True)
    if backup.exists() and backup.read_bytes() != content:
        raise RuntimeError('内置参考资料备份不一致，已保留原文件。')
    if not backup.exists():
        backup.write_bytes(content)
    item.unlink()
    return str(relative).replace('\\', '/')


def _prune_empty_dirs(root: Path, stop_at: Path) -> None:
    current = root
    while current != stop_at and current.is_relative_to(stop_at):
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


def retire_obsolete_bundled_files(
    skills_root: Path,
    current_keys: set[str],
    known_digests: dict[str, list[str]],
    previous_receipt: dict[str, str],
    backup_root: Path | None = None,
) -> list[str]:
    """Retire confirmed unmodified bundled files that are no longer shipped in source_root."""
    skills_root = skills_root.resolve()
    if not skills_root.is_dir():
        return []
    if backup_root is None:
        backup_root = skills_root.parent / 'retired-bundled-skill-assets'
        if not backup_root.resolve().is_relative_to(skills_root.parent):
            return []
    backup_root = backup_root.resolve()
    if backup_root.is_relative_to(skills_root):
        return []

    obsolete_keys = (set(known_digests.keys()) | set(previous_receipt.keys())) - current_keys
    retired: list[str] = []
    for file_key in sorted(obsolete_keys):
        target = skills_root / file_key
        if not target.is_file():
            continue
        known_hashes = set(known_digests.get(file_key, []))
        prev_hash = previous_receipt.get(file_key)
        if isinstance(prev_hash, str) and prev_hash:
            known_hashes.add(prev_hash)
        removed = _retire_confirmed_file(skills_root, target, known_hashes, backup_root)
        if removed is not None:
            retired.append(removed)
            _prune_empty_dirs(target.parent, skills_root)
    return retired


def stage_bundled_skills(agent_root: Path, source_root: Path | None = None):
    """Update supplied Skill files (prioritizing particraft-unified), retaining user Skills."""
    source_root = source_root or Path(__file__).resolve().parent.parent / 'skills'
    if not source_root.is_dir():
        return []
    target_root = (agent_root / 'config/skills').resolve()
    receipt_path = agent_root / 'config/bundled-skill-digests.json'
    try:
        previous = json.loads(receipt_path.read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        previous = {}
    if not isinstance(previous, dict):
        previous = {}
    releases = _load_known_digests()
    current: dict[str, str] = {}
    installed: list[str] = []

    skill_dirs = [
        entry
        for entry in sorted(source_root.iterdir())
        if entry.is_dir() and (entry / 'SKILL.md').is_file()
    ]
    skill_dirs.sort(key=lambda entry: (0 if entry.name == PRIMARY_BUNDLED_SKILL else 1, entry.name))

    for source in skill_dirs:
        destination = target_root / source.name
        # Do not follow a user-created link outside the intended Skill directory.
        if not destination.resolve().is_relative_to(target_root):
            continue
        for item in source.rglob('*'):
            if not item.is_file() or not item.resolve().is_relative_to(source.resolve()):
                continue
            relative = item.relative_to(source)
            if '__pycache__' in relative.parts or item.suffix == '.pyc':
                continue
            target = destination / relative
            if not target.resolve().is_relative_to(destination.resolve()):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            content = item.read_bytes()
            file_key = str(item.relative_to(source_root)).replace('\\', '/')
            digest = hashlib.sha256(content).hexdigest()
            current[file_key] = digest
            if target.is_file():
                existing = hashlib.sha256(target.read_bytes()).hexdigest()
                known = set(releases.get(file_key, [])) | {previous.get(file_key), digest}
                if existing not in known:
                    continue  # A customized bundled file remains user-owned.
            if not target.is_file() or target.read_bytes() != content:
                target.write_bytes(content)
        archive = destination / 'references/upstream'
        if archive.is_dir() and archive.resolve().is_relative_to(destination.resolve()):
            for obsolete in archive.rglob('SKILL.md'):
                original = source / obsolete.relative_to(destination).with_name('SKILL.original.md')
                if (
                    not obsolete.is_symlink()
                    and obsolete.resolve().is_relative_to(archive.resolve())
                    and original.is_file()
                    and obsolete.read_bytes() == original.read_bytes()
                ):
                    obsolete.unlink()
        installed.append(source.name)

    retire_obsolete_bundled_files(target_root, set(current.keys()), releases, previous)
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(json.dumps(current, indent=2), encoding='utf-8')
    return installed


def bind_extensions(agent_root: Path, python: Path):
    database = agent_root / 'data/sessions/sessions.db'
    if not database.is_file():
        return
    extension = {
        'type': 'stdio', 'name': 'mpm-solver-api', 'cmd': str(python),
        'args': ['-I', '-m', 'tianix_solver_mcp.studio_mcp'],
        'envs': {}, 'env_keys': ['MPM_STUDIO_BRIDGE_URL', 'MPM_STUDIO_BRIDGE_TOKEN',
                                'SOLVER_API_URL', 'SOLVER_API_KEY'] +
                                (['PARTICRAFT_SOLID_BUILD'] if os.environ.get('PARTICRAFT_SOLID_BUILD') else []),
        'timeout': 360,
    }
    with closing(sqlite3.connect(database, timeout=10)) as db, db:
        for identity, encoded in db.execute('SELECT id,extension_data FROM sessions').fetchall():
            data = json.loads(encoded or '{}')
            selection = data.get('enabled_extensions.v0')
            if not isinstance(selection, dict) or not isinstance(selection.get('extensions'), list):
                continue
            changed = False
            for index, entry in enumerate(selection['extensions']):
                if not isinstance(entry, dict) or entry.get('name') != 'mpm-solver-api':
                    continue
                updated = {**entry, **extension}
                if updated != entry:
                    selection['extensions'][index] = updated
                    changed = True
            if changed:
                db.execute('UPDATE sessions SET extension_data=? WHERE id=?',
                           (json.dumps(data, ensure_ascii=False), identity))


if __name__ == '__main__':
    task_agent_root = Path(sys.argv[1])
    stage_bundled_skills(task_agent_root)
    bind_extensions(task_agent_root, Path(sys.executable))
