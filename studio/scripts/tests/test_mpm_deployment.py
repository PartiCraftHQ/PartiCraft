"""Deployment-only tests; no solver execution, example, GPU or service."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from unittest.mock import Mock
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prepare = load('mpm_prepare_test', 'scripts/prepare-mpm-runtime.py')
launcher = load('mpm_launcher_test', 'packaging/windows/mpm-launcher.py')
cleanup = load('mpm_cleanup_test', 'scripts/retire-legacy-mpm.py')


@pytest.fixture
def delivery(tmp_path):
    directory = tmp_path / 'delivery'
    directory.mkdir()
    payload = b'immutable delivery payload'
    (directory / 'module.txt').write_bytes(payload)
    manifest = {'solver': {'id': 'mpm.partitioned.solid-water', 'version': '2.0.0', 'build': 'pinned'},
                'delivery_revision': 'integration.1',
                'files': {'module.txt': hashlib.sha256(payload).hexdigest()}}
    (directory / 'manifest.json').write_text(json.dumps(manifest), encoding='utf8')
    lock = {k: manifest[k] for k in ('solver', 'delivery_revision')}
    lock.update(directory='mpm-2.0.0', delivery_directory='mpm-delivery',
                delivery_manifest_sha256=prepare.digest(directory / 'manifest.json'))
    return directory, lock


def test_delivery_integrity_and_pin(delivery):
    directory, lock = delivery
    assert prepare.verify_delivery(directory, lock)['solver'] == lock['solver']
    lock['delivery_manifest_sha256'] = 'wrong'
    with pytest.raises(ValueError, match='pinned SHA256'):
        prepare.verify_delivery(directory, lock)


@pytest.mark.parametrize('change', ['modified', 'extra', 'missing'])
def test_delivery_rejects_modified_missing_or_extra_file(delivery, change):
    directory, lock = delivery
    if change == 'modified':
        (directory / 'module.txt').write_text('changed')
    elif change == 'extra':
        (directory / 'injected.py').write_text('raise SystemExit')
    else:
        (directory / 'module.txt').unlink()
    with pytest.raises(ValueError):
        prepare.verify_delivery(directory, lock)


def test_archive_hash_rejected_before_extraction(tmp_path, delivery):
    directory, lock = delivery
    archive = tmp_path / 'input.zip'
    archive.write_bytes(b'not a zip')
    lock['archive_sha256'] = 'different'
    with pytest.raises(ValueError, match='pinned SHA256'):
        prepare.extract_delivery(archive, tmp_path / 'output', lock)
    assert not (tmp_path / 'output').exists()


@pytest.mark.parametrize('member', ['../escape.py', '/absolute.py', 'mpm-delivery/../../escape.py', 'other/module.py', 'mpm-delivery/C:drive.py'])
def test_archive_rejects_unsafe_members_before_publishing(tmp_path, delivery, member):
    _, lock = delivery
    archive = tmp_path / 'input.zip'
    with zipfile.ZipFile(archive, 'w') as zipped:
        zipped.writestr(member, 'unsafe')
    lock['archive_sha256'] = prepare.digest(archive)
    with pytest.raises(ValueError, match='Unsafe integration ZIP'):
        prepare.extract_delivery(archive, tmp_path / 'output', lock)
    assert not (tmp_path / 'output').exists()
    assert not (tmp_path / 'escape.py').exists()


def test_safe_archive_keeps_original_and_reuses_verified_directory(tmp_path, delivery):
    directory, lock = delivery
    archive = tmp_path / 'input.zip'
    with zipfile.ZipFile(archive, 'w') as zipped:
        for path in directory.iterdir():
            zipped.write(path, 'mpm-delivery/' + path.name)
    lock['archive_sha256'] = prepare.digest(archive)
    output = tmp_path / 'output'
    assert prepare.extract_delivery(archive, output, lock) == output
    assert prepare.extract_delivery(archive, output, lock) == output
    assert prepare.digest(archive) == lock['archive_sha256']


def test_service_limits_default_and_explicit_override(tmp_path):
    lock = {'directory': 'mpm-2.0.0'}
    default = launcher.service_arguments(['service', '--port', '0'], tmp_path, lock)
    assert default[-2:] == ['--limits-file', str(tmp_path / 'solver-bundles/mpm-2.0.0/service-limits.json')]
    for arguments in (['service', '--limits-file', 'custom.json'], ['service', '--limits-file=custom.json'], ['cli', 'doctor']):
        assert launcher.service_arguments(arguments, tmp_path, lock) == arguments


@pytest.fixture
def runtime(tmp_path, delivery, monkeypatch):
    source, lock = delivery
    root = tmp_path / 'runtime'
    root.mkdir()
    (root / 'mpm-runtime.lock.json').write_text(json.dumps(lock), encoding='utf8')
    destination = root / 'solver-bundles/mpm-2.0.0/delivery'
    destination.parent.mkdir(parents=True)
    import shutil
    shutil.copytree(source, destination)
    python = root / 'python/python.exe'
    python.parent.mkdir()
    python.write_bytes(b'not executed')
    monkeypatch.setattr(sys, 'executable', str(python))
    monkeypatch.setattr(launcher, 'installation_lock', lambda path: contextlib.nullcontext())
    monkeypatch.setattr(launcher, 'user_cache', lambda: tmp_path / 'user-cache')
    return root, lock


def test_matching_installation_reused_without_writing_or_installing(runtime, monkeypatch):
    root, _ = runtime
    existing = root / 'solvers/mpm-2.0.0'
    monkeypatch.setattr(launcher, 'installation_matches', lambda path, *_: path == existing)
    install = Mock()
    monkeypatch.setattr(launcher, 'install', install)
    assert launcher.ensure_installation(root) == existing
    install.assert_not_called()


@pytest.mark.parametrize('copied_installation_exists', [False, True])
def test_portable_runtime_installs_in_user_cache_not_application(runtime, monkeypatch, copied_installation_exists):
    root, _ = runtime
    local = root / 'solvers/mpm-2.0.0'
    if copied_installation_exists:
        local.mkdir(parents=True)
        (local / 'installation.json').write_text('original absolute binding')
    installed = set()
    monkeypatch.setattr(launcher, 'installation_matches', lambda path, *_: path in installed)
    def install(runtime_path, source, target):
        assert runtime_path == root
        assert target.is_relative_to(root.parent / 'user-cache')
        installed.add(target)
    monkeypatch.setattr(launcher, 'install', install)
    result = launcher.ensure_installation(root)
    assert result in installed
    assert launcher.ensure_installation(root) == result
    if copied_installation_exists:
        assert (local / 'installation.json').read_text() == 'original absolute binding'


def test_explicit_prepare_does_not_overwrite_invalid_installation(runtime, monkeypatch):
    root, _ = runtime
    local = root / 'solvers/mpm-2.0.0'
    local.mkdir(parents=True)
    (local / 'keep.txt').write_text('must survive')
    monkeypatch.setattr(launcher, 'installation_matches', lambda *_: False)
    monkeypatch.setattr(launcher, 'install', Mock(side_effect=AssertionError('must not install')))
    with pytest.raises(RuntimeError, match='inspect it before replacing'):
        launcher.ensure_installation(root, destination=local)
    assert (local / 'keep.txt').read_text() == 'must survive'


def test_wrong_interpreter_rejected_before_install(runtime, monkeypatch):
    root, _ = runtime
    monkeypatch.setattr(sys, 'executable', str(root.parent / 'external-python.exe'))
    with pytest.raises(RuntimeError, match='managed Python'):
        launcher.ensure_installation(root)


def test_tampered_portable_manifest_never_invokes_installer(runtime, monkeypatch):
    root, _ = runtime
    (root / 'solver-bundles/mpm-2.0.0/delivery/manifest.json').write_text('{}')
    installer = Mock()
    monkeypatch.setattr(launcher, 'install', installer)
    with pytest.raises(RuntimeError, match='pinned SHA256'):
        launcher.ensure_installation(root)
    installer.assert_not_called()


def test_cleanup_preserves_projects_results_and_nonempty_state(tmp_path):
    engine = tmp_path / 'products/solver/engine/src/mpm'
    engine.mkdir(parents=True)
    (engine / 'old.py').write_text('old')
    state = tmp_path / 'products/solver/.mpm-studio'
    state.mkdir()
    (state / 'result.npz').write_bytes(b'real-result')
    user = tmp_path / '.local/data/projects/conversations/real-task'
    user.mkdir(parents=True)
    (user / 'source.py').write_text('user task')
    (tmp_path / '.local/runtime/cuda/bin').mkdir(parents=True)
    dry = cleanup.retire(tmp_path)
    assert engine.exists() and not dry['applied']
    done = cleanup.retire(tmp_path, apply=True)
    assert not engine.exists()
    assert (state / 'result.npz').read_bytes() == b'real-result'
    assert (user / 'source.py').read_text() == 'user task'
    assert any(item.get('skipped') for item in done['directories'])


def test_cleanup_rejects_outside_workspace(tmp_path):
    with pytest.raises(ValueError, match='escaped'):
        cleanup.checked_target(tmp_path, '../outside')


def test_legacy_facade_cleanup_keeps_new_private_solver_and_user_results(tmp_path):
    source = tmp_path / 'adapters/mpm/tianix_mpm_adapter'
    runtime = tmp_path / '.local/runtime/python/Lib/site-packages/tianix_mpm_adapter'
    current = tmp_path / '.local/runtime/solvers/mpm-2.0.0/packages/mpm_integration'
    results = tmp_path / '.local/data/projects/conversations/actual/results'
    for directory in (source, runtime, current, results):
        directory.mkdir(parents=True)
        (directory / 'keep-marker').write_bytes(b'original')
    (source / '__pycache__').mkdir()
    (source / '__pycache__/__init__.cpython-313.pyc').write_bytes(b'old cache')
    (source.parent / 'pyproject.toml').write_text('name="tianix-mpm-adapter"')
    (tmp_path / '.local/runtime/cuda/bin').mkdir(parents=True)
    cleanup.retire(tmp_path, apply=True)
    assert not source.parent.exists()
    assert not runtime.exists()
    assert (current / 'keep-marker').read_bytes() == b'original'
    assert (results / 'keep-marker').read_bytes() == b'original'


def test_staging_cannot_resurrect_legacy_facade():
    source = (ROOT / 'scripts/sync-python-modules.py').read_text(encoding='utf8')
    assert "('adapters/mpm', 'tianix_mpm_adapter')" not in source


def test_only_identical_generated_cuda_alias_is_removed(tmp_path):
    directory = tmp_path / '.local/runtime/cuda/bin'
    directory.mkdir(parents=True)
    (directory / 'nvrtc64_120_0.dll').write_bytes(b'CUDA12')
    (directory / 'nvrtc64_130_0.dll').write_bytes(b'CUDA12')
    (directory / 'nvrtc-builtins64_129.dll').write_bytes(b'CUDA12-builtins')
    (directory / 'nvrtc-builtins64_130.dll').write_bytes(b'actual-different-library')
    result = cleanup.retire(tmp_path, apply=True)
    assert not (directory / 'nvrtc64_130_0.dll').exists()
    assert (directory / 'nvrtc-builtins64_130.dll').exists()
    assert any(item.get('skipped') for item in result['cuda_aliases'])


@pytest.mark.skipif(sys.platform != 'win32', reason='Native Windows runtime junction')
def test_cleanup_deduplicates_qa_runtime_junctions(tmp_path):
    import _winapi
    site = tmp_path / '.local/runtime/python/Lib/site-packages'
    (site / 'mpm').mkdir(parents=True)
    (site / 'mpm/old.py').write_text('old')
    qa_runtime = tmp_path / '.local/tmp/private/.local/runtime'
    qa_runtime.mkdir(parents=True)
    _winapi.CreateJunction(str(tmp_path / '.local/runtime/python'), str(qa_runtime / 'python'))
    (tmp_path / '.local/runtime/cuda/bin').mkdir(parents=True)
    paths = cleanup.legacy_directories(tmp_path)
    assert len(paths) == 1
    assert cleanup.retire(tmp_path, apply=True)['directories'][0]['removed']
    assert (qa_runtime / 'python').is_junction()
