"""HUB-021 coverage from Studio dispatch to public solver validation."""
from copy import deepcopy
from hashlib import sha256
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
from threading import Thread

import numpy as np
import pytest
import yaml

from particraft_agent.model_protocol import sanitize_tool_schema_for_provider
from particraft_cad import preprocess, service
from tianix_compute.protocol_gateway import ProtocolGateway
from tianix_solver_mcp import integration_tools, input_preview, precision_cad
from tianix_solver_mcp.studio_workflow_tools import WorkflowTools
from tianix_solver_sdk.error_sanitize import (
    has_internal_leak,
    sanitize_public_error_payload,
    sanitize_public_error_text,
)
from test_studio_dispatch import adapter_with_workflow
from test_studio_tool_inventory import studio_tool_inventory


@pytest.fixture
def solver_http(tmp_path, monkeypatch):
    solver_root = Path(__file__).resolve().parents[4] / 'unified-mpm-solver'
    if (solver_root / 'agent_interface' / 'rest.py').is_file():
        if 'agent_interface' not in sys.modules:
            monkeypatch.syspath_prepend(str(solver_root))
    elif 'agent_interface' not in sys.modules:
        pytest.skip('Closed-source unified-mpm-solver source directory is not present in open-host mode')
    from agent_interface.rest import Handler, Service

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        server.auth = b'Bearer hub021-test'
        server.service = Service(tmp_path / 'solver-service')
        monkeypatch.setenv('SOLVER_API_URL', f'http://127.0.0.1:{server.server_port}')
        monkeypatch.setenv('SOLVER_API_KEY', 'hub021-test')
        monkeypatch.delenv('PARTICRAFT_SOLID_BUILD', raising=False)
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            yield server.service
        finally:
            server.shutdown()
            worker.join(timeout=5)
            assert not worker.is_alive()


def test_import_case_validates_without_cad_and_only_show_writes_visibility(tmp_path, monkeypatch, solver_http):
    root = tmp_path / 'conversation'
    root.mkdir()
    case_dir = tmp_path / 'package'
    case_dir.mkdir()
    adapter, _ = adapter_with_workflow(monkeypatch, root)
    request_file = root / '.particraft/precision-cad/view-request.json'
    case = deepcopy(integration_tools.UNIFIED_STARTER_TEMPLATES['solid_geotech_geostatic'])
    del case['loads']['geostatic']
    del case['fluid'], case['coupling']
    case['grid'] = dict(kind='uniform', origin_m=[0, 0, 0], lengths_m=[0.4, 0.3, 0.3], cells=[8, 6, 6])
    case['mpm']['initial'] = dict(kind='distribution', file='asset:soil')
    case_path = case_dir / 'case.json'
    case_path.write_text(json.dumps({'document': {'parameters': case, 'assets': []}}), encoding='utf-8')
    points = np.array([[0.125, 0.125, 0.125], [0.175, 0.125, 0.125]])
    volume = np.full(2, 0.05**3)
    np.savez(case_dir / 'soil.npz', version=np.int32(1), positions=points, volume=volume,
             domain_sizes=np.full_like(points, 0.05), mass=volume * 1720.0, particle_id=np.arange(2))

    with pytest.raises(ValueError, match='已授权'):
        integration_tools.invoke(root, 'import_solver_case', {'case_path': str(case_dir)})
    monkeypatch.setattr(adapter, 'workflow', lambda *args, **kwargs: {'allowedImports': [str(case_dir)]})
    assert precision_cad.available()
    result = adapter.invoke('import_solver_case', {'case_path': str(case_dir), 'overrides': {'time': {'end_s': 0.25}}})
    assert result['valid'], result['issues']
    validation_id = result['validation_id']
    assert result['parameters']['time']['end_s'] == 0.25
    assert result['parameters']['mpm']['initial']['file'] == 'asset:soil'
    assert len(result['imported_assets']) == 1
    assert result['input_preview']['particles'] == 2
    assert WorkflowTools.require_simulation_geometry(root, validation_id)[1] is None
    assert not request_file.exists()

    actual = solver_http.facade.validate_case(
        {**result['parameters'], 'mpm': {**case['mpm'], 'initial': {
            'kind': 'distribution', 'file': str(case_dir / 'soil.npz')
        }}}, check_geometry=True, base_dir=case_dir,
    )
    assert actual['ok'], actual

    shown = adapter.invoke('show_solver_input_preview', {
        'validation_id': validation_id, 'layers': {'grid': False, 'solid_particles': True},
    })
    assert shown['displayed'], shown
    first = json.loads(request_file.read_text(encoding='utf-8'))
    assert first['show_domain'] and first['show_solid_particles']
    assert not first['show_grid'] and not first['show_fluid_particles']
    assert service.dispatch(root, {'action': 'workspace_state'})['result']['view_request'] == first
    second = adapter.invoke('show_discretization', {
        'manifest_path': shown['manifest_path'], 'layers': {'grid': True, 'particles': False},
    })['view_request']
    assert second['nonce'] != first['nonce']
    assert second['show_grid'] and not second['show_solid_particles']

    denied = adapter.invoke('import_solver_case', {
        'case_path': str(case_path), 'overrides': {'time': {'end_s': -1}},
    })
    assert denied['valid'] is False and denied['validation_id'] is None
    assert denied['issues']
    assert json.loads(request_file.read_text(encoding='utf-8')) == second
    assert WorkflowTools.require_simulation_geometry(root)[1]['status'] == 'model_required'


def test_recursive_import_scans_extensions_and_deduplicates_files(tmp_path, monkeypatch, solver_http):
    root = tmp_path / 'conversation'
    root.mkdir()
    adapter, _ = adapter_with_workflow(monkeypatch, root)
    (root / 'soil.npz').write_bytes(b'fixture asset bytes')
    (root / 'controller.py').write_text('def controller(): pass\n', encoding='utf-8')
    case = {
        'mpm': {'regions': [{'initial': {'file': 'soil.npz'}}, {'initial': {'file': './soil.npz'}}]},
        'extensions': {'controller': {'source': 'controller.py'}},
    }
    (root / 'case.yml').write_text(yaml.safe_dump({'parameters': case}), encoding='utf-8')
    result = adapter.invoke('import_solver_case', {'case_path': 'case.yml', 'validate': False})
    assert result['ok'] and result['valid'] is None
    assert len(result['imported_assets']) == 2
    assert result['parameters']['mpm']['regions'] == [{'initial': {'file': 'asset:soil'}}] * 2
    assert result['parameters']['extensions']['controller']['source'] == 'asset:controller'
    assert not (root / '.particraft/precision-cad/view-request.json').exists()


@pytest.mark.parametrize('sampler', [preprocess._uniform_sample_points, input_preview._uniform_sample_points])
def test_meshgrid_sampling_has_no_axis_stripes(sampler):
    shape = (60, 32, 50)
    points = np.stack(np.meshgrid(*(np.arange(n) for n in shape), indexing='ij'), axis=-1).reshape(-1, 3)
    sampled, stride = sampler(points, max_points=24000)
    assert len(sampled) == 24000 and stride == 4
    assert len(np.unique(sampled, axis=0)) == len(sampled)
    np.testing.assert_array_equal(sampled, sampler(points, max_points=24000)[0])
    for axis, bins in enumerate(shape):
        counts = np.bincount(sampled[:, axis], minlength=bins)
        assert np.max(np.abs(counts / counts.mean() - 1)) < 0.2


@pytest.mark.parametrize('suffix', ['.json', '.yaml', '.yml'])
def test_build_preview_from_json_and_yaml_envelopes(tmp_path, suffix):
    case = deepcopy(integration_tools.UNIFIED_STARTER_TEMPLATES['solid_geotech_geostatic'])
    path = tmp_path / ('input' + suffix)
    envelope = {'document': {'parameters': case}}
    path.write_text(json.dumps(envelope) if suffix == '.json' else yaml.safe_dump(envelope), encoding='utf-8')
    manifest_path, manifest = input_preview.load_input_preview_from_path(tmp_path, path)
    assert manifest_path.is_file() and manifest['particles']['count'] > 0


def test_full_inventory_is_flat_for_each_model_protocol():
    inventory = studio_tool_inventory()
    imported = next(item for item in inventory if item['name'] == 'import_solver_case')
    assert imported['inputSchema']['required'] == ['case_path']
    for dialect in ('chat', 'anthropic', 'gemini'):
        for item in inventory:
            transformed = sanitize_tool_schema_for_provider(item['inputSchema'], dialect)
            assert not any(f'"{keyword}":' in json.dumps(transformed) for keyword in ('oneOf', 'anyOf', 'allOf')), item['name']


@pytest.mark.parametrize('rms', [[0.002, 0.031], {'solid': 0.031, 'fluid': 0.002}])
def test_equilibrium_progress_managed_and_solver_tool(rms):
    progress = {'phase': 'equilibrating', 'fraction': 0.0, 'diagnostics': {
        'equilibrium_time_s': 0.1, 'equilibrium_end_s': 0.4, 'equilibrium_dt_s': 0.02,
        'equilibrium_step': 5, 'equilibrium_retries': 2, 'equilibrium_damping_per_s': 8.0,
        'equilibrium_rms_speeds_m_s': rms, 'eta_seconds': 140,
    }}
    job = {'solver': {'id': 'mpm.unified.implicit', 'version': '1.9.5'}, 'status': 'running', 'progress': progress}
    gateway = ProtocolGateway.__new__(ProtocolGateway)
    gateway.index = {'workspaces': {}}
    managed = gateway._managed('job-a', {'workspace_id': 'ws', 'title': '平衡', 'response': job})
    diag = managed['progress_diagnostics']
    assert managed['progress_phase'] == 'equilibrating' and managed['progress'] == 0.25
    assert diag['eta_seconds'] is None and diag['equilibrium_max_rms_speed_m_s'] == 0.031
    assert diag['equilibrium_total_time'] == {'value': 0.4, 'unit': 's'}
    assert diag['equilibrium_time_step'] == {'value': 0.02, 'unit': 's'}
    assert diag['equilibrium_retries'] == 2 and diag['equilibrium_damping_per_s'] == 8
    assert '初始地应力平衡中' in managed['message']
    assert '最大 RMS 速度 3.100e-02 m/s' in integration_tools._format_equilibrium_job_summary(job)


def test_sanitize_error_and_download_keeps_hashes_and_business_diagnostics():
    trace = (
        'Traceback (most recent call last):\n'
        '  File "C:/private/coupled_solver/run.py", line 29, in step\n'
        '    internal_churn()\n'
        'RuntimeError: STEP_REJECTED E::aa3bd4: RMS=0.002 m/s at /document/parameters/mpm/material/E_pa [PC-ERR-AABBCCDDEE]'
    )
    clean = sanitize_public_error_text(trace)
    for needle in ('Traceback', 'run.py', 'coupled_solver', 'internal_churn', 'E::aa3bd4'):
        assert needle not in clean
    assert 'RMS=0.002 m/s' in clean and 'PC-ERR-AABBCCDDEE' in clean
    payload = sanitize_public_error_payload({'code': 'STEP_REJECTED', 'message': trace, 'returncode': 1,
                                            'pointer': '/document/parameters/mpm/material/E_pa'})
    assert payload['returncode'] == 1 and payload['code'] == 'STEP_REJECTED'
    assert payload['pointer'] in clean and payload['pointer'].endswith('mpm/material/E_pa')
    raw = trace.encode('utf-8')

    class LogClient:
        def download_artifact(self, identity, target, expected):
            assert identity == 'artifact-1' and expected == sha256(raw).hexdigest()
            target.write_bytes(raw)

    downloaded = integration_tools._download_public_diagnostic(LogClient(), 'artifact-1', sha256(raw).hexdigest(), '.log')
    assert downloaded.decode().strip() == clean


@pytest.mark.parametrize(
    'sample',
    [
        r'C:\Program Files\研发\_private_solver\_core_kernel.pyd',
        'solver/_private_kernel.py',
        './_private_kernel.py',
        r'build\_private_kernel.cu',
        '/_private_kernel.py',
        r'F:\solver\_secret_mod\kernel.cubin',
        r'F:\solver\_secret_mod\lib_private_core.dll',
        r'F:\solver\kernel.PYD',
        r'F:\solver\_secret_mod\lib_private_core.DLL',
        r'F:\solver\_secret_mod\kernel.CUBIN',
        '/opt/_private_solver/_core_kernel.so',
        r'F:\solver\_secret_mod',
        'Failed in foo/_private_kernel',
        'Failed in _private_kernel/bar',
    ],
)
def test_sanitize_blocks_closed_source_paths_and_private_symbols(sample):
    forbidden_tokens = (
        '_private_solver',
        '_core_kernel',
        '_private_kernel',
        '_secret_mod',
        'lib_private_core',
        '.pyd',
        '.cubin',
        '.dll',
        '.so',
        '.cu',
    )
    assert has_internal_leak(sample) is True
    cleaned = sanitize_public_error_text(sample)
    assert cleaned.strip()
    assert ('[PC-ERR-' in cleaned) or ('Failed in' in cleaned) or cleaned.startswith('F:\\solver')
    assert has_internal_leak(cleaned) is False
    payload = sanitize_public_error_payload({'ok': False, 'message': sample})
    for forbidden in forbidden_tokens:
        assert forbidden.lower() not in cleaned.lower()
        assert forbidden.lower() not in payload['message'].lower()


def test_sanitize_pure_binary_paths_emit_fingerprint_and_preserve_json_pointers():
    for pure_path in (
        r'F:\solver\kernel.cubin',
        r'F:\solver\kernel.PYD',
        r'F:\solver\kernel.DLL',
        r'F:\solver\kernel.CUBIN',
        'solver/kernel.ptx',
        '/opt/solver/kernel.fatbin',
    ):
        assert has_internal_leak(pure_path) is True
        scrubbed = sanitize_public_error_text(pure_path)
        assert scrubbed.startswith('内部求解或宿主执行异常 [PC-ERR-')
        assert has_internal_leak(scrubbed) is False

    pointer_msg = 'Invalid parameter at /document/parameters/mpm/material/E_pa (must be > 0)'
    assert has_internal_leak(pointer_msg) is False
    assert sanitize_public_error_text(pointer_msg) == pointer_msg

