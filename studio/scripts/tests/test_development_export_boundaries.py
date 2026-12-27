"""Transfer decisions on isolated trees, without exporting the real checkout."""
import importlib.util
import json
from pathlib import Path
import zipfile

import pytest


spec = importlib.util.spec_from_file_location('return_boundary_test', Path(__file__).parents[1]/'development-return.py')
returned = importlib.util.module_from_spec(spec)
spec.loader.exec_module(returned)
exporter = returned.exporter


def put(root, name):
    path = root/name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('controlled test fixture', encoding='utf-8')


def candidates(root):
    return {file.relative_to(root).as_posix()
            for name in exporter.SOURCE_DIRECTORIES if (root/name).is_dir()
            for file in exporter.source_files(root/name)
            if exporter.source_path_allowed(file.relative_to(root).as_posix())}


@pytest.mark.parametrize('name', [
    'services/control/work/bugfix-20261029/cache/nodeids',
    'services/control/reports/old-audit.md',
    'docs/qa/issue-ledger-20261029.md',
    'docs/qa/issue-ledger.md',
    'docs/qa/汇总.md',
])
def test_operational_work_is_neither_exported_nor_accepted_as_a_return(tmp_path, name):
    put(tmp_path, name)
    assert name not in candidates(tmp_path)
    assert not returned.editable(name)


@pytest.mark.parametrize('cache', [
    'pytest-cache', 'pytest-memory-cache', 'pytest-cache-run7',
    'isolation-pytest-cache', 'pytest_cache', 'unit_pytest_memory_cache',
    '.pytest_cache', '.ruff_cache',
])
def test_generated_caches_scattered_under_real_source_subdirectories_do_not_transfer(tmp_path, cache):
    names = [f'apps/studio/src/deep/{cache}/nodeids',
             f'services/compute-service/tests/run/{cache}/README.md']
    for name in names:
        put(tmp_path, name)
    assert not candidates(tmp_path)
    assert all(not returned.editable(name) for name in names)


def test_product_control_modules_formal_test_fixtures_and_entrypoints_survive(tmp_path):
    kept = [
        'services/compute-service/src/control/commands.py',
        'services/control-plane/src/controller.py',
        'apps/studio/src/control/index.ts',
        'packages/solver-mcp/tests/fixtures/services/control/work/input.json',
        'packages/solver-mcp/tests/fixtures/artifacts/sample.json',
        'packages/solver-mcp/tests/fixtures/target/native.json',
        'packages/solver-mcp/tests/fixtures/dist/generated-example.js',
        'packages/solver-mcp/tests/fixtures/test-results/expected.xml',
        'packages/solver-mcp/tests/fixtures/coverage/expected.json',
        'packages/solver-mcp/tests/fixtures/runtime.log',
        'docs/qa/maintainer-testing-guide.md',
        'docs/next-work-plan.md',  # Stable scope required by AGENTS.md.
    ]
    for name in kept:
        put(tmp_path, name)
    assert candidates(tmp_path) == set(kept)
    assert all(returned.editable(name) for name in kept)
    assert all(name in exporter.ROOT_FILES and returned.editable(name) for name in ('PartiCraft.cmd', 'Tianix.cmd'))


def test_homepage_transfer_keeps_current_imports_and_excludes_iteration_media(tmp_path):
    prefix = 'apps/studio/src/assets/showcase/'
    kept = {prefix+name for name in exporter.SHOWCASE_FILES}
    old = {prefix+name for name in ('cylinder-wake.gif', 'shear-aura-approved.webm',
                                    'kelvin-helmholtz-detail.webm', 'drafts/preview.png')}
    for name in kept | old:
        put(tmp_path, name)
    assert candidates(tmp_path) == kept
    assert all(returned.editable(name) for name in kept)
    assert all(not returned.editable(name) for name in old)


def test_return_manifest_does_not_reintroduce_process_files_from_an_old_baseline(tmp_path, monkeypatch):
    monkeypatch.setattr(exporter, 'ROOT', tmp_path)
    kept = 'packages/solver-mcp/tests/fixtures/artifacts/expected.json'
    removed = ['services/control/work/old/README.md', 'docs/qa/issue-ledger.md',
               'apps/studio/tests/run/pytest-memory-cache/nodeids']
    for name in [kept, *removed]:
        put(tmp_path, name)
    # Old exports could contain operational files. They are out of scope, not
    # delete operations that would remove the recipient's process records.
    (tmp_path/'DEVELOPMENT-MANIFEST.json').write_text(json.dumps({'files': [
        {'path': name, 'sha256': 'old-baseline'} for name in removed]}), encoding='utf-8')
    archive = tmp_path/'controlled-test-return.zip'
    returned.export_return(tmp_path, archive)
    with zipfile.ZipFile(archive) as bundle:
        changes = json.loads(bundle.read('RETURN-MANIFEST.json'))['changes']
        assert [item['path'] for item in changes] == [kept]
        assert set(bundle.namelist()) == {'RETURN-MANIFEST.json', 'changes/'+kept}
    assert all((tmp_path/name).is_file() for name in removed), 'Filtering never deletes original process records'
