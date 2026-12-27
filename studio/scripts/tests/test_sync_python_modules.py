"""Mirroring retires importable code without touching other runtime assets."""
import importlib.util
import os
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('python_sync_test', Path(__file__).parents[1] / 'sync-python-modules.py')
syncer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(syncer)


def put(root, name, text='fixture'):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def test_mirror_retires_deleted_modules_in_every_managed_package(tmp_path):
    for _, package in syncer.PACKAGES:
        source, target = tmp_path / 'source' / package, tmp_path / 'runtime' / package
        put(source, '__init__.py', '# maintained')
        put(source, 'nested/live.py', '# new')
        put(target, 'nested/live.py', '# old')
        put(target, 'nested/retired.py', '# no longer importable')
        put(target, 'obsolete_pkg/stale_only.py', '# stale subpackage')
        put(target, 'obsolete_pkg/__pycache__/stale_only.cpython-313.pyc')
        put(target, 'other-asset.dat', 'keep data')
        put(target, '__pycache__/retired.cpython-313.pyc')
        put(target, 'nested/__pycache__/live.cpython-313.pyc')
        put(target, 'retired.pyc')
        syncer.mirror_python_package(source, target, tmp_path / 'runtime')
        assert {p.relative_to(target).as_posix() for p in target.rglob('*.py')} == {'__init__.py', 'nested/live.py'}
        assert not (target / 'obsolete_pkg').exists()
        assert (target / 'nested/live.py').read_text('utf-8') == '# new'
        assert (target / 'other-asset.dat').read_text('utf-8') == 'keep data'
        assert not list(target.rglob('__pycache__'))
        assert not list(target.rglob('*.pyc'))


def test_studio_mirror_includes_native_package_and_retires_renamed_module(tmp_path):
    source, target = tmp_path / 'studio-source', tmp_path / 'runtime/studio'
    put(source, 'native_bridge.dat', '# bootstrap')
    put(source, 'particraft_native/__init__.py')
    put(source, 'particraft_native/context.py')
    put(source, 'particraft_native/runtime.py')
    put(source, 'particraft_native/__pycache__/runtime.cpython-313.pyc')
    put(target, 'particraft_native/renamed.py')
    syncer.mirror_python_package(source, target, tmp_path / 'runtime')
    assert (target / 'native_bridge.dat').read_text('utf-8') == '# bootstrap'
    assert {p.name for p in (target / 'particraft_native').iterdir()} == {'__init__.py', 'context.py', 'runtime.py'}


def test_destination_escape_is_rejected_before_any_file_is_removed(tmp_path):
    source = tmp_path / 'source'
    put(source, '__init__.py')
    outside = tmp_path / 'outside'
    retired = put(outside, 'retired.py', 'protected')
    with pytest.raises(RuntimeError, match='escaped'):
        syncer.mirror_python_package(source, outside, tmp_path / 'runtime')
    assert retired.read_text('utf-8') == 'protected'


@pytest.mark.parametrize('linked_tree', ['source', 'destination'])
def test_reparse_point_is_rejected_without_following_it(tmp_path, linked_tree):
    source, target, external = tmp_path / 'source', tmp_path / 'runtime/package', tmp_path / 'external'
    put(source, '__init__.py')
    protected = put(external, 'retired.py', 'protected')
    linked = (source if linked_tree == 'source' else target) / 'linked'
    linked.parent.mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        import subprocess
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(linked), str(external)], capture_output=True)
        assert result.returncode == 0, result.stderr
    else:
        linked.symlink_to(external, target_is_directory=True)
    try:
        with pytest.raises(RuntimeError, match='escaped|link'):
            syncer.mirror_python_package(source, target, tmp_path / 'runtime')
        assert protected.read_text('utf-8') == 'protected'
        assert not (target / '__init__.py').exists()
    finally:
        # Remove only the link itself, never its target.
        linked.rmdir() if os.name == 'nt' else linked.unlink()


def test_missing_source_does_not_retire_destination(tmp_path):
    target = tmp_path / 'runtime/package'
    existing = put(target, 'existing.py', 'protected')
    with pytest.raises(FileNotFoundError, match='Missing maintained'):
        syncer.mirror_python_package(tmp_path / 'missing', target, tmp_path / 'runtime')
    assert existing.read_text('utf-8') == 'protected'


def test_forged_sibling_unified_mpm_solver_is_ignored_unless_opted_in(tmp_path, monkeypatch):
    monkeypatch.delenv('PARTICRAFT_DEV_SOLVER_SOURCE', raising=False)
    workspace = tmp_path / 'public_parent'
    studio = workspace / 'frontend-studio'
    forged_sibling = workspace / 'unified-mpm-solver'
    site = studio / '.local/runtime/python/Lib/site-packages'
    site.mkdir(parents=True)

    # Authoritative committed public contracts inside frontend-studio
    put(studio, 'contracts/solver_public/VERSION', '1.9.16\n')
    put(studio, 'contracts/solver_public/case.schema.json', '{"title": "OfficialPublic"}\n')
    put(studio, 'contracts/solver_public/unified_mpm_sdk/__init__.py', 'SDK_ORIGIN = "contracts_solver_public"\n')
    put(studio, 'contracts/solver_public/particraft_udf_sdk/__init__.py', 'UDF_ORIGIN = "contracts_solver_public"\n')

    # Forged adjacent ../unified-mpm-solver with tampered VERSION, schema, and SDK code
    put(forged_sibling, 'VERSION', '9.9.9-TAMPERED\n')
    put(forged_sibling, 'simhub/schema/case.schema.json', '{"title": "TamperedSibling"}\n')
    put(forged_sibling, 'unified_mpm_sdk/__init__.py', 'SDK_ORIGIN = "TAMPERED_SIBLING"\n')
    put(forged_sibling, 'particraft_udf_sdk/__init__.py', 'UDF_ORIGIN = "TAMPERED_SIBLING"\n')

    # Default (no PARTICRAFT_DEV_SOLVER_SOURCE=1, no sync_from_sibling=True): MUST ignore ../unified-mpm-solver
    contracts_dir = syncer.sync_solver_public_contracts(studio)
    assert (contracts_dir / 'VERSION').read_text('utf-8').strip() == '1.9.16'
    assert 'OfficialPublic' in (contracts_dir / 'case.schema.json').read_text('utf-8')
    assert 'contracts_solver_public' in (contracts_dir / 'unified_mpm_sdk/__init__.py').read_text('utf-8')

    staged = syncer.stage_public_solver_sdks(studio, site)
    assert staged == ['unified_mpm_sdk', 'particraft_udf_sdk']
    assert 'contracts_solver_public' in (site / 'unified_mpm_sdk/__init__.py').read_text('utf-8')
    assert 'contracts_solver_public' in (site / 'particraft_udf_sdk/__init__.py').read_text('utf-8')

    # Explicit opt-in via PARTICRAFT_DEV_SOLVER_SOURCE=1 refreshes contracts/solver_public/
    monkeypatch.setenv('PARTICRAFT_DEV_SOLVER_SOURCE', '1')
    syncer.stage_public_solver_sdks(studio, site)
    assert (contracts_dir / 'VERSION').read_text('utf-8').strip() == '9.9.9-TAMPERED'
    assert 'TAMPERED_SIBLING' in (site / 'unified_mpm_sdk/__init__.py').read_text('utf-8')
