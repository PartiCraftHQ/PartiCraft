import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tianix_solver_mcp import project_resources as resources


def test_resources_without_desktop_owner_do_not_claim_zero_cad_processes(monkeypatch):
    monkeypatch.delenv('PARTICRAFT_DESKTOP_OWNER', raising=False)
    monkeypatch.setattr(resources, '_system_memory', lambda: dict(total_bytes=100, available_bytes=50))
    monkeypatch.setattr(resources, '_load_probe', lambda: pytest.fail('No owner to inspect'))
    result = resources.snapshot()
    assert result['memory']['available_bytes'] == 50
    assert result['cad_sessions'] is None and result['cad_rss_bytes'] is None


@pytest.mark.parametrize('document,expected', [
    (dict(documents=[dict(features=[{}, {}]), dict(features=[{}])]), 3),
    (dict(documents=[]), 0),
    (dict(documents=[dict(features=[{}], inspection_pending=True)]), None),
    (dict(documents=[dict(features=[{}])], publication_state='synchronizing'), None),
    (dict(documents=[dict(features=None)]), None),
    (dict(documents=[None]), None),
    ({}, None),
])
def test_object_count_is_known_only_for_complete_document_snapshots(tmp_path, monkeypatch, document, expected):
    monkeypatch.delenv('PARTICRAFT_DESKTOP_OWNER', raising=False)
    monkeypatch.setattr(resources.native, 'provider_paths', lambda root: tmp_path)
    monkeypatch.setattr(resources, '_system_memory', lambda: {})
    resources.native.atomic_json(tmp_path / 'document.json', document)
    assert resources.snapshot(tmp_path)['object_count'] == expected


def test_resources_scope_dedup_stale_identity_and_unavailable_memory(tmp_path, monkeypatch):
    monkeypatch.setenv('PARTICRAFT_DESKTOP_OWNER', 'our-desktop')
    monkeypatch.setattr(resources.native, 'native_data_root', lambda: tmp_path)
    monkeypatch.setattr(resources.native, '_same_desktop', lambda state: state.get('owner') == 'our-desktop')
    monkeypatch.setattr(resources.native, 'engine_process_alive', lambda state: state.get('alive', True))
    monkeypatch.setattr(resources, '_system_memory', lambda: dict(total_bytes=100, available_bytes=50))
    identities = {10: 'gui', 20: 'worker', 30: 'reused'}
    probe = SimpleNamespace(process_created_token=lambda pid: identities.get(pid),
                            process_status=lambda pid: (True, None, 100, 200))
    monkeypatch.setattr(resources, '_load_probe', lambda: probe)
    monkeypatch.setattr(resources, '_process_memory', lambda pid: (100, 200))
    base = dict(pid=10, process_identity=dict(created_token='gui'), owner='our-desktop')
    for name, state in [('own', base), ('duplicate', base), ('other', dict(base, owner='other')),
                        ('stale', dict(base, pid=30, process_identity=dict(created_token='old'))),
                        ('dead', dict(base, alive=False))]:
        resources.native.atomic_json(tmp_path / ('native-' + name) / 'engine.json', state)
    worker = tmp_path / 'cad-worker/state.json'
    resources.native.atomic_json(worker, dict(pid=20, created_token='worker', owner_pid=10, owner_created_token='gui'))
    result = resources.snapshot()
    assert (result['cad_sessions'], result['cad_workers'], result['cad_rss_bytes'], result['cad_private_bytes']) == (1, 1, 200, 400)
    monkeypatch.setattr(resources, '_process_memory', lambda pid: None if pid == 20 else (100, 200))
    result = resources.snapshot()
    assert result['cad_sessions'] == 1 and result['cad_workers'] == 1
    assert result['cad_rss_bytes'] is None and result['cad_private_bytes'] is None
    resources.native.atomic_json(worker, dict(pid=20, created_token='worker', owner_pid=10, owner_created_token='other'))
    assert resources.snapshot()['cad_workers'] == 0


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows resource counters')
def test_actual_windows_counters_distinguish_physical_and_commit():
    memory = resources._system_memory()
    assert 0 < memory['available_bytes'] <= memory['total_bytes']
    assert 0 < memory['commit_bytes'] <= memory['commit_limit_bytes']
    used = resources._process_memory(os.getpid())
    assert used is not None and used[0] > 0 and used[1] > 0


def test_control_imports_stay_light_and_existing_numerical_api_remains_available():
    root = Path(__file__).resolve().parents[3]
    code = """import sys
sys.path[:0] = PATHS
from particraft_preprocessing import task_cancellation
from tianix_solver_mcp import project_resources
assert 'numpy' not in sys.modules
from particraft_preprocessing import build_axis, validate_axis, GenerationCancelled, generate_discretization
assert all(callable(value) for value in (build_axis, validate_axis, GenerationCancelled, generate_discretization))
print('lightweight imports and public API verified')
""".replace('PATHS', repr([str(root / path) for path in (
        'packages/preprocessing/src', 'packages/solver-mcp/src', 'packages/solver-sdk/src')]))
    result = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', '-c', code],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
