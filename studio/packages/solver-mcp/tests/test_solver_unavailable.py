import hashlib
import json
import socket

import pytest

from tianix_solver_mcp import integration_tools as tools, studio_mcp
from tianix_solver_sdk.error_sanitize import has_internal_leak, sanitize_public_error_payload
from tianix_solver_sdk.integration import SolverIntegrationError


@pytest.fixture
def locked_runtime(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    lock = runtime / 'mpm-runtime.lock.json'
    value = dict(solver=dict(id=tools.SOLVER_ID, version='9.3.2', build='current-build'),
                 delivery_revision='current-delivery-revision', descriptor_revision='a' * 64)
    lock.write_text(json.dumps(value), encoding='utf8')
    monkeypatch.setenv('PARTICRAFT_RUNTIME_ROOT', str(runtime))
    monkeypatch.delenv('TIANIX_SOLVER_URL', raising=False)
    return lock, value


def receipt(code='SOLVER_SERVICE_UNAVAILABLE', name='get_solver_capabilities', details=None):
    error = SolverIntegrationError(502, dict(code=code, message='无法连接已选择的公共求解服务。',
        retryable=True, details=details or {'reason': '[WinError 10061] connection refused'}))
    return studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter).tool_failure_result(name, {}, error)


@pytest.mark.parametrize('code', ['SERVICE_UNAVAILABLE', 'SOLVER_SERVICE_UNAVAILABLE'])
@pytest.mark.parametrize('name', ['get_solver_capabilities', 'get_solver_profile', 'get_material_schema',
    'validate_solver_input', 'create_model', 'submit_solver_job', 'submit_job', 'run_simulation',
    'register_solver_asset', 'get_solver_results'])
def test_outage_keeps_actual_cause_and_exact_read_only_identity(locked_runtime, code, name):
    lock, value = locked_runtime
    before = lock.read_bytes()
    result = receipt(code, name)
    assert not result['ok'] and result['status'] == 'tool_error'
    assert result['code'] == code and result['retryable']
    assert result['reason'] == result['details']['reason'] == '[WinError 10061] connection refused'
    current = result['current_solver']
    assert current['solver'] == value['solver']
    assert current['delivery_revision'] == value['delivery_revision']
    assert current['descriptor_revision'] == value['descriptor_revision']
    assert current['source'] == dict(kind='product_lock', path=str(lock), sha256=hashlib.sha256(before).hexdigest())
    assert current['verified'] and not result['capability_evidence']['verified']
    assert result['can_continue'] and result['must_not']
    assert not result['recovery']['automatic_retry_scheduled']
    assert lock.read_bytes() == before
    assert result['loaded_solver'] == tools.PINNED_SOLVER
    # The actual MCP serializer must retain the recovery and provenance fields.
    assert studio_mcp.shared._tool_result(result)['structuredContent'] == result


@pytest.mark.parametrize('external', [False, True])
def test_recovery_distinguishes_managed_and_external_services(locked_runtime, monkeypatch, external):
    if external:
        monkeypatch.setenv('TIANIX_SOLVER_URL', 'http://127.0.0.1:29999')
    recovery = receipt()['recovery']
    assert recovery['service_mode'] == ('external' if external else 'studio_managed')
    assert ('不会自动启动' if external else '正常重启PartiCraft') in recovery['instruction']
    assert '幂等键' in recovery['submission']


@pytest.mark.parametrize('broken', ['missing', 'invalid_json', 'invalid_shape', 'permission'])
def test_unreadable_current_lock_reports_uncertainty_without_old_package_fallback(locked_runtime, monkeypatch, broken):
    lock, _ = locked_runtime
    if broken == 'missing':
        lock.unlink()
    elif broken == 'invalid_json':
        lock.write_text('{', encoding='utf8')
    elif broken == 'invalid_shape':
        lock.write_text('[]', encoding='utf8')
    else:
        monkeypatch.setattr(type(lock), 'read_bytes', lambda *_: (_ for _ in ()).throw(PermissionError('denied')))
    result = receipt()
    assert result['code'] == 'SOLVER_SERVICE_UNAVAILABLE'
    assert not result['current_solver']['verified']
    assert result['current_solver']['read_error']
    assert result['current_solver']['solver'] == tools.PINNED_SOLVER
    assert not result['capability_evidence']['verified']


def test_reads_only_the_selected_lock_without_scanning_or_writing(locked_runtime, monkeypatch):
    lock, _ = locked_runtime
    reads = []
    read_bytes = type(lock).read_bytes
    def read(path):
        reads.append(path)
        return read_bytes(path)
    monkeypatch.setattr(type(lock), 'read_bytes', read)
    monkeypatch.setattr(type(lock), 'rglob', lambda *_: pytest.fail('no environment search'))
    monkeypatch.setattr(type(lock), 'write_text', lambda *_a, **_k: pytest.fail('read only'))
    receipt()
    assert reads == [lock]


def test_real_connection_refusal_and_subsequent_call_are_not_latched(locked_runtime, tmp_path, monkeypatch):
    from test_integration_tools import PublicClient
    # Reserve a local port without listening: never contact a user's service.
    with socket.socket() as endpoint:
        endpoint.bind(('127.0.0.1', 0))
        monkeypatch.setenv('SOLVER_API_URL', 'http://127.0.0.1:' + str(endpoint.getsockname()[1]))
        with pytest.raises(SolverIntegrationError) as failure:
            tools.invoke(tmp_path, 'get_solver_capabilities', {})
    assert failure.value.code == 'SERVICE_UNAVAILABLE'
    result = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter).tool_failure_result(
        'get_solver_capabilities', {}, failure.value)
    assert result['availability'] == 'unavailable' and result['reason']
    assert not (tmp_path / '.solver-integration/state.json').exists()
    client = PublicClient()
    monkeypatch.setattr(tools, '_client', lambda root: (client, {}))
    assert tools.invoke(tmp_path, 'get_solver_capabilities', {})['capabilities'] == client.descriptor


def test_unrelated_error_or_geometry_tool_does_not_receive_solver_guidance(locked_runtime):
    assert 'current_solver' not in receipt(code='VALIDATION_FAILED')
    assert 'current_solver' not in receipt(name='run_native_geometry')


def test_capability_tool_descriptions_do_not_publish_fixed_step_rules():
    definitions = dict((name, description) for name, description, _ in tools.tool_definitions([
        ('get_solver_capabilities', '', {}), ('get_material_schema', '', {})]))
    for name in ['get_solver_capabilities', 'get_material_schema', 'get_solver_profile', 'validate_solver_input']:
        assert '当前' in definitions[name] and 'descriptor' in definitions[name]
    assert 'solver.dt与solver.cfl不生效' not in definitions['validate_solver_input']


def test_product_lock_preserves_underscore_runtime_path_without_weakening_sanitization(tmp_path, monkeypatch):
    runtime = tmp_path / '_app_tmp' / 'PartiCraft 研发沙盒' / '_my_app_dir' / 'runtime'
    runtime.mkdir(parents=True)
    lock = runtime / 'mpm-runtime.lock.json'
    value = dict(
        solver=dict(id=tools.SOLVER_ID, version='9.3.2', build='current-build'),
        delivery_revision='current-delivery-revision',
        descriptor_revision='a' * 64,
    )
    lock.write_text(json.dumps(value), encoding='utf8')
    before = lock.read_bytes()
    monkeypatch.setenv('PARTICRAFT_RUNTIME_ROOT', str(runtime))
    monkeypatch.delenv('TIANIX_SOLVER_URL', raising=False)

    leaked_reason = r'Failed loading C:\Program Files\研发\_private_solver\_core_kernel.pyd'
    result = receipt(details={'reason': leaked_reason})
    assert result['current_solver']['source'] == dict(
        kind='product_lock',
        path=str(lock),
        sha256=hashlib.sha256(before).hexdigest(),
    )
    for forbidden in ('_private_solver', '_core_kernel', '.pyd'):
        assert forbidden not in result['reason']
        assert forbidden not in result['details']['reason']

    forged_binary = sanitize_public_error_payload(
        {'ok': False, 'source': {'kind': 'product_lock', 'path': r'F:\_private_solver\_core_kernel.pyd'}}
    )
    assert '_private_solver' not in forged_binary['source']['path']
    assert '.pyd' not in forged_binary['source']['path']

    forged_kind = sanitize_public_error_payload(
        {'ok': False, 'source': {'kind': 'other_source', 'path': str(lock)}}
    )
    assert '_app_tmp' not in forged_kind['source']['path']
    assert '_my_app_dir' not in forged_kind['source']['path']

    forged_tb = sanitize_public_error_payload(
        {
            'ok': False,
            'source': {
                'kind': 'product_lock',
                'path': 'Traceback (most recent call last): /mpm-runtime.lock.json',
            },
        }
    )
    assert 'Traceback' not in forged_tb['source']['path']

    forged_appended_samples = [
        (
            {'ok': False, 'source': {'kind': 'product_lock', 'path': r'C:\Program Files\研发\_private_solver\_core_kernel.pyd /mpm-runtime.lock.json'}},
            ('_private_solver', '_core_kernel', '.pyd', 'Program Files', '研发'),
        ),
        (
            {'ok': False, 'source': {'kind': 'product_lock', 'path': 'AttributeError: RigidMotionSegment in coupled_solver.core /mpm-runtime.lock.json'}},
            ('AttributeError', 'RigidMotionSegment', 'coupled_solver'),
        ),
        (
            {'ok': False, 'source': {'kind': 'product_lock', 'path': r'F:\coupled_solver\kernel.cubin\mpm-runtime.lock.json'}},
            ('coupled_solver', 'kernel', '.cubin'),
        ),
    ]
    for forged_payload, leaked_tokens in forged_appended_samples:
        sanitized = sanitize_public_error_payload(forged_payload)
        sanitized_path = sanitized['source']['path']
        assert sanitized_path != forged_payload['source']['path']
        assert has_internal_leak(sanitized_path) is False
        for token in leaked_tokens:
            assert token.lower() not in sanitized_path.lower()

    for valid_lock_path in (
        str(tmp_path / 'pytest-0' / 'runtime' / 'mpm-runtime.lock.json'),
        r'C:\Program Files\PartiCraft 研发版\_work_dir\runtime\mpm-runtime.lock.json',
    ):
        preserved = sanitize_public_error_payload(
            {'ok': False, 'source': {'kind': 'product_lock', 'path': valid_lock_path, 'sha256': 'a' * 64}}
        )
        assert preserved['source']['path'] == valid_lock_path


