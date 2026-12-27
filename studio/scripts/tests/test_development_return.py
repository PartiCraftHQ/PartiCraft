"""Developer return tests on isolated source trees; never alter the product."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import zipfile

import pytest

spec = importlib.util.spec_from_file_location('development_return_test', Path(__file__).parents[1] / 'development-return.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def put(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, 'utf8')
    return path


@pytest.fixture
def checkout(tmp_path):
    source = tmp_path / 'developer'
    put(source, 'apps/studio/src/a.ts', 'original a')
    put(source, 'apps/studio/src/z.ts', 'original z')
    put(source, 'particraft-development.json', '{"edition":"preprocessing"}')
    put(source, 'packaging/windows/mpm-runtime.lock.json', 'reference lock')
    records = [{'path': p.relative_to(source).as_posix(), 'sha256': module.digest(p)} for p in source.rglob('*') if p.is_file()]
    put(source, 'DEVELOPMENT-MANIFEST.json', json.dumps({'files': records}))
    receiver = tmp_path / 'receiver'
    shutil.copytree(source, receiver)
    (receiver / 'particraft-development.json').unlink()
    put(receiver, '.local/runtime/solvers/keep.bin', 'installed engine must survive')
    put(receiver, '.local/data/projects/keep.txt', 'personal model must survive')
    return source, receiver, tmp_path / 'return.zip'


def test_roundtrip_add_modify_delete_backup_and_reapply_preserves_full_edition(checkout):
    source, receiver, archive = checkout
    put(source, 'apps/studio/src/a.ts', 'developer fix')
    (source / 'apps/studio/src/z.ts').unlink()
    put(source, 'scripts/new-check.py', 'new test')
    put(source, 'particraft-development.json', 'package-only marker changed')
    put(source, 'packaging/windows/mpm-runtime.lock.json', 'must not change receiver engine version')
    result = module.export_return(source, archive)
    assert result['changes'] == 3
    inspected = module.apply_return(receiver, archive)
    assert inspected['ok'] and not inspected['applied']
    assert (receiver / 'apps/studio/src/a.ts').read_text() == 'original a'
    applied = module.apply_return(receiver, archive, apply=True)
    assert applied['applied']
    assert (receiver / 'apps/studio/src/a.ts').read_text() == 'developer fix'
    assert not (receiver / 'apps/studio/src/z.ts').exists()
    assert (receiver / 'scripts/new-check.py').read_text() == 'new test'
    assert not (receiver / 'particraft-development.json').exists()
    assert (receiver / 'packaging/windows/mpm-runtime.lock.json').read_text() == 'reference lock'
    assert (receiver / '.local/runtime/solvers/keep.bin').read_text() == 'installed engine must survive'
    assert (receiver / '.local/data/projects/keep.txt').read_text() == 'personal model must survive'
    backup = Path(applied['receipt']).parent / 'original'
    assert (backup / 'apps/studio/src/a.ts').read_text() == 'original a'
    assert (backup / 'apps/studio/src/z.ts').read_text() == 'original z'
    again = module.apply_return(receiver, archive, apply=True)
    assert all(e['status'] == 'already_applied' for e in again['changes'])


def test_conflict_stops_whole_return_before_any_source_write(checkout):
    source, receiver, archive = checkout
    put(source, 'apps/studio/src/a.ts', 'developer fix')
    put(source, 'apps/studio/src/z.ts', 'another fix')
    put(receiver, 'apps/studio/src/a.ts', 'my simultaneous fix')
    module.export_return(source, archive)
    result = module.apply_return(receiver, archive, apply=True)
    assert result['conflicts'] == ['apps/studio/src/a.ts']
    assert not result['applied']
    assert (receiver / 'apps/studio/src/z.ts').read_text() == 'original z'
    assert not (receiver / '.local/development-returns').exists()


@pytest.mark.parametrize('name', ['../outside.py', '.local/runtime/agent/replace.exe', 'particraft-development.json', 'packaging/windows/mpm-runtime.lock.json'])
def test_private_or_package_only_source_paths_are_rejected(checkout, name):
    _, receiver, archive = checkout
    data = b'bad payload'
    manifest = {'format': 'particraft.development-return/1', 'changes': [dict(path=name, action='add', base_sha256=None, new_sha256=hashlib.sha256(data).hexdigest())]}
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('RETURN-MANIFEST.json', json.dumps(manifest))
        z.writestr('changes/' + name, data)
    with pytest.raises(ValueError, match='source path'):
        module.apply_return(receiver, archive, apply=True)


def test_corrupt_payload_is_rejected(checkout):
    source, receiver, archive = checkout
    put(source, 'apps/studio/src/a.ts', 'fix')
    module.export_return(source, archive)
    with zipfile.ZipFile(archive) as z:
        manifest = z.read('RETURN-MANIFEST.json')
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('RETURN-MANIFEST.json', manifest)
        z.writestr('changes/apps/studio/src/a.ts', 'corrupted')
    with pytest.raises(ValueError, match='hash mismatch'):
        module.apply_return(receiver, archive, apply=True)
    assert (receiver / 'apps/studio/src/a.ts').read_text() == 'original a'


def test_failed_later_write_rolls_back_earlier_source(checkout, monkeypatch):
    source, receiver, archive = checkout
    put(source, 'apps/studio/src/a.ts', 'fix')
    (source / 'apps/studio/src/z.ts').unlink()
    module.export_return(source, archive)
    unlink = Path.unlink
    def denied(path, *args, **kwargs):
        if path == receiver / 'apps/studio/src/z.ts':
            raise PermissionError('simulated locked file')
        return unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', denied)
    with pytest.raises(PermissionError):
        module.apply_return(receiver, archive, apply=True)
    assert (receiver / 'apps/studio/src/a.ts').read_text() == 'original a'
    assert (receiver / 'apps/studio/src/z.ts').read_text() == 'original z'
    receipt = next((receiver / '.local/development-returns').glob('*/receipt.json'))
    assert json.loads(receipt.read_text())['state'] == 'rolled_back'
