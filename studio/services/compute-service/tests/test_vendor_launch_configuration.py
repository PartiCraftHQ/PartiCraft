"""Installation launch settings with owned stores and fake vendor callbacks."""
import copy
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import threading
from unittest.mock import patch

import pytest

from tianix_adapter_sdk import Installation
from tianix_compute.process import launch_configuration
from tianix_compute.server import handler
from tianix_compute.store import ComputeStore
from tianix_solver_sdk.compute import ComputeClient


MODEL = dict(schema_version='abaqus-deck/v1',
    deck='*HEADING\n*NODE\n1,0,0,0\n*STEP\n*STATIC\n*END STEP\n')


@pytest.fixture
def owned(tmp_path):
    store = ComputeStore(tmp_path / 'service', 'http://127.0.0.1:9', 'owned-test-token-only')
    store.data['installations']['owned-abaqus'] = dict(id='owned-abaqus', adapter='abaqus',
        executable='owned.exe', version='test', label='Owned test fixture', status='ready')
    workspace = store.register(tmp_path / 'project')['workspace_id']
    setup = tmp_path / 'initialization with spaces.cmd'
    setup.write_text('@echo off\nexit /b 0\n', encoding='ascii')
    yield store, workspace, setup
    store.close()


def prepare(store, workspace):
    file = store.upload(workspace, MODEL)
    return store.validate(workspace, file['file_id'], 'owned-abaqus')


def configured(store, setup, arguments=None):
    result = store.configure_launch('owned-abaqus', dict(initialization=dict(
        script=str(setup), arguments=arguments or ['argument with spaces'])))
    assert result['status'] == 'unverified'
    store.data['installations']['owned-abaqus']['status'] = 'ready'  # Mocked successful discovery only.
    return result['launch']['initialization']


def test_configuration_persists_and_clear_restores_original_launcher(owned):
    store, workspace, setup = owned
    expected = configured(store, setup)
    persisted = json.loads((store.root / 'registry.json').read_text(encoding='utf-8'))
    assert persisted['installations']['owned-abaqus']['launch']['initialization'] == expected
    original_executable = store.installation('owned-abaqus')['executable']
    result = store.configure_launch('owned-abaqus', dict(initialization=None))
    assert 'launch' not in result
    assert result['executable'] == original_executable
    assert result['status'] == 'unverified'


def test_missing_old_record_configuration_is_compatible_and_unchanged(owned):
    store, workspace, setup = owned
    original = copy.deepcopy(store.installation('owned-abaqus'))
    assert store.configure_launch('owned-abaqus', None) == original
    assert store.installation('owned-abaqus') == original
    validation = prepare(store, workspace)
    assert 'launch' not in validation['installation']


def test_invalid_configuration_does_not_write_registry_or_execute(owned):
    store, _, setup = owned
    before = (store.root / 'registry.json').read_bytes()
    for bad in [dict(initialization=dict(script='relative.cmd')),
                dict(initialization=dict(script=str(setup), arguments='x64')),
                dict(initialization=dict(script=str(setup), arguments=['x64\necho changed'])),
                dict(initialization=dict(script=str(setup), unexpected=True)), dict(environment={'API_KEY':'not-accepted'})]:
        with pytest.raises(ValueError), patch('tianix_compute.process.subprocess.Popen') as launch:
            store.configure_launch('owned-abaqus', bad)
        launch.assert_not_called()
        assert (store.root / 'registry.json').read_bytes() == before


def test_configuration_does_not_race_an_active_discovery(owned):
    store, _, setup = owned
    store.discovery = dict(status='running')
    with pytest.raises(ValueError, match='检测结束'):
        store.configure_launch('owned-abaqus', dict(initialization=dict(script=str(setup))))
    assert 'launch' not in store.installation('owned-abaqus')


@pytest.mark.parametrize('configured_first', [False, True])
def test_preflight_uses_its_immutable_launch_snapshot(owned, configured_first):
    store, workspace, setup = owned
    expected = configured(store, setup) if configured_first else None
    validation = prepare(store, workspace)
    configured(store, setup, ['different setup arguments'])
    captured = []

    def fake_run(*args, **kwargs): captured.append(copy.deepcopy(kwargs))
    def fake_preflight(installation, directory, run, progress):
        run(['owned.exe'], directory, 'owned.log', 10)
        (directory / 'model.dat').write_text('Owned datacheck complete', encoding='utf-8')
        return dict(status='passed')

    with patch.object(store.adapters['abaqus'], 'preflight', side_effect=fake_preflight), \
            patch('tianix_compute.store.run_vendor', side_effect=fake_run):
        actual = store.preflight(workspace, validation['validation_id'])
    assert actual['status'] == 'passed'
    assert captured == [dict(initialization=expected)]
    assert (validation['installation'].get('launch') or {}).get('initialization') == expected
    fresh = prepare(store, workspace)
    assert fresh['installation']['launch']['initialization']['arguments'] == ['different setup arguments']


@pytest.mark.parametrize('configured_first', [False, True])
def test_execution_uses_its_job_snapshot_without_mutating_old_records(owned, configured_first):
    store, workspace, setup = owned
    expected = configured(store, setup) if configured_first else None
    validation = prepare(store, workspace)
    with patch.object(store, '_launch'):
        job = store.submit(workspace, validation['validation_id'], 'owned-execution-only')
    configured(store, setup, ['new configuration'])
    captured = []
    def fake_run(*args, **kwargs): captured.append(copy.deepcopy(kwargs))
    def fake_execute(installation, directory, run, progress):
        run(['owned.exe'], directory, 'owned.log', 10)
        return dict(fields=['displacement'], frames=[dict(time=0)])
    with patch.object(store.adapters['abaqus'], 'execute', side_effect=fake_execute), \
            patch('tianix_compute.store.run_vendor', side_effect=fake_run):
        store.execute(job['job_id'], threading.Event())
    assert store.data['jobs'][job['job_id']]['status'] == 'completed'
    assert captured == [dict(initialization=expected)]


@pytest.mark.parametrize('configured_first', [False, True])
def test_discovery_preserves_and_uses_selected_launch_configuration(owned, configured_first):
    store, _, setup = owned
    expected = configured(store, setup) if configured_first else None
    store.discovery = dict(status='running', checked=0, found=0)
    captured = []
    installation = Installation('owned-abaqus', 'abaqus', 'owned.exe', 'test', 'Owned test fixture')
    def fake_execute(installation, directory, run, progress):
        run(['owned.exe'], directory, 'owned.log', 10)
        return dict(fields=['displacement'], frames=[dict(time=0)])
    with patch.object(store.adapters['abaqus'], 'discover', return_value=[installation]), \
            patch.object(store.adapters['mapdl'], 'discover', return_value=[]), \
            patch.object(store.adapters['abaqus'], 'execute', side_effect=fake_execute), \
            patch('tianix_compute.store.run_vendor', side_effect=lambda *a, **k: captured.append(copy.deepcopy(k))):
        store._discover([], threading.Event())
    assert store.discovery['status'] == 'completed'
    assert store.installation('owned-abaqus')['status'] == 'ready'
    assert (store.installation('owned-abaqus').get('launch') or {}).get('initialization') == expected
    assert captured == [dict(initialization=expected)]


def test_sdk_configuration_crosses_authenticated_owned_http_endpoint(owned):
    store, _, setup = owned
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler(store, 'owned-test-token-only',
        'http://127.0.0.1:9', 'owned-test-token-only'))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = ComputeClient('http://127.0.0.1:' + str(server.server_port), 'owned-test-token-only')
    try:
        result = client.configure_launch('owned-abaqus', dict(script=str(setup), arguments=['with spaces']))
        assert result['launch']['initialization']['arguments'] == ['with spaces']
        assert result['status'] == 'unverified'
        cleared = client.configure_launch('owned-abaqus')
        assert 'launch' not in cleared
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)
