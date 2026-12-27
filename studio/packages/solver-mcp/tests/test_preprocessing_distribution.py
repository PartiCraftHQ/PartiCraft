"""No-engine edition fixtures: no solver job or example is executed."""
import json
import http.client
import os
from pathlib import Path
from types import SimpleNamespace
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from tianix_solver_sdk.distribution import ReferenceClient
from tianix_solver_mcp import integration_tools, studio_mcp
from tianix_compute.server import handler

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def edition(monkeypatch):
    runtime = Path(os.environ.get('PARTICRAFT_TEST_PREPROCESSING_RUNTIME',
                                 str(ROOT / 'packaging/preprocessing')))
    if not (runtime / 'solver-reference/reference-manifest.json').is_file():
        pytest.skip('Build the independent preprocessing reference fixture first')
    monkeypatch.setenv('PARTICRAFT_RUNTIME_ROOT', str(runtime))
    monkeypatch.setenv('PARTICRAFT_EDITION', 'preprocessing')
    return runtime


@pytest.mark.parametrize('name', ['submit_solver_job', 'submit_job', 'run_simulation', 'run_geometry_simulation'])
def test_submit_aliases_report_missing_environment_before_any_workflow_or_service(edition, name):
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    response = adapter.invoke(name, {})
    assert response['code'] == 'COMPUTE_ENVIRONMENT_MISSING'
    assert '暂时缺乏计算环境' in response['message']
    assert response['retryable'] is False


def test_published_reference_is_not_advertised_as_an_installed_engine(edition, tmp_path):
    result = integration_tools.invoke(tmp_path, 'get_solver_capabilities', {})
    assert result['capabilities']['solver'] == integration_tools.PINNED_SOLVER
    assert result['capabilities']['availability']['execution_available'] is False
    profile = integration_tools.invoke(tmp_path, 'get_solver_profile', dict(parameter_path='grid'))
    assert Path(profile['path']).is_file()
    assert profile['value']


def test_reference_tampering_is_detected(edition, tmp_path, monkeypatch):
    import shutil
    shutil.copytree(edition / 'solver-reference', tmp_path / 'solver-reference')
    (tmp_path / 'solver-reference/capabilities.json').write_text('{}', encoding='utf8')
    monkeypatch.setenv('PARTICRAFT_RUNTIME_ROOT', str(tmp_path))
    with pytest.raises(ValueError, match='摘要'):
        ReferenceClient().solvers()


def test_preparation_keeps_user_parameters_and_never_produces_solver_validation(edition, tmp_path):
    parameters = dict(grid=dict(nx=2, ny=2, nz=2, Lx=.1, Ly=.1, Lz=.1), solver=dict(dt=.001))
    result = integration_tools.invoke(tmp_path, 'validate_solver_input', dict(parameters=parameters))
    assert result['ok'], result
    saved = json.loads(Path(result['input_path']).read_text(encoding='utf8'))
    assert saved['document']['parameters'] == parameters
    assert result['solver_validation'] == 'not_run'
    assert result['validation_scope'] == 'published_json_schema_only'
    assert not result.get('validation_id')
    assert not integration_tools._load(tmp_path).get('validation_id')


def test_invalid_structure_reports_real_schema_issues_and_preserves_input(edition, tmp_path):
    result = integration_tools.invoke(tmp_path, 'validate_solver_input', dict(parameters=dict(grid='wrong type')))
    assert not result['ok'] and result['issues']
    assert Path(result['input_path']).is_file()
    assert not result.get('validation_id')


def test_offline_asset_registration_roundtrips_real_bytes(edition, tmp_path):
    source = tmp_path / 'geometry.npz'
    source.write_bytes(b'owned asset bytes')
    result = integration_tools.invoke(tmp_path, 'register_solver_asset', dict(path='geometry.npz', role='input'))
    asset = result['asset']
    client = ReferenceClient(tmp_path)
    assert client.artifact_content(asset['artifact_id']) == source.read_bytes()
    assert asset['registration'] == 'local_preparation'


def test_gateway_stops_all_submissions_without_contacting_an_upstream(edition, tmp_path):
    store = SimpleNamespace(root=tmp_path)
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler(store, 'test-auth-key', 'http://127.0.0.1:1', 'none'))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for path in ('/solver/v1/jobs', '/compute/v1/jobs', '/v1/jobs/old/retry',
                     '/compute/v1/validations/old/preflight'):
            request = Request(f'http://127.0.0.1:{server.server_port}' + path, data=b'{}',
                              headers={'Authorization': 'Bearer test-auth-key', 'Content-Type': 'application/json'})
            with pytest.raises(HTTPError) as caught:
                urlopen(request, timeout=3)
            assert caught.value.code == 503
            assert json.load(caught.value)['code'] == 'COMPUTE_ENVIRONMENT_MISSING'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.mark.parametrize('path', ['/solver/v1/jobs', '/compute/v1/jobs', '/v1/jobs/old/retry',
                                  '/compute/v1/validations/old/preflight'])
@pytest.mark.parametrize('body', [b'{}', b'\xff' * (128 * 1024)], ids=['two-bytes', 'large-invalid-json'])
def test_gateway_refusal_consumes_split_post_before_reply_without_parsing_or_upstream(edition, tmp_path, monkeypatch, path, body):
    from tianix_compute import server as gateway
    upstream_calls = []
    def forbidden_upstream(*args, **kwargs):
        upstream_calls.append((args, kwargs))
        raise AssertionError('Preprocessing rejection must not contact an upstream')
    monkeypatch.setattr(gateway, 'urlopen', forbidden_upstream)
    reading, replied = threading.Event(), threading.Event()
    consumed, requests, reply_sizes = [], [], []
    base = handler(SimpleNamespace(root=tmp_path), 'test-auth-key', 'http://127.0.0.1:1', 'none')
    class BodyReader:
        def __init__(self, stream): self.stream = stream
        def __getattr__(self, name): return getattr(self.stream, name)
        def read(self, size=-1):
            requests.append(size)
            reading.set()
            data = self.stream.read(size)
            consumed.append(len(data))
            return data
    class Observed(base):
        def setup(self):
            super().setup()
            self.rfile = BodyReader(self.rfile)
        def reply(self, *args, **kwargs):
            reply_sizes.append(sum(consumed))
            replied.set()
            return super().reply(*args, **kwargs)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Observed)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
    thread.start()
    connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
    try:
        connection.putrequest('POST', path)
        for key, value in {'Authorization': 'Bearer test-auth-key', 'Content-Type': 'application/json',
                           'Content-Length': str(len(body)), 'Connection': 'close'}.items():
            connection.putheader(key, value)
        connection.endheaders()
        # A server-side read event, rather than a timing-sensitive sleep, proves
        # the handler waits for the body before declaring the request rejected.
        assert reading.wait(3), 'The refusal returned without consuming the declared POST body'
        assert not replied.is_set()
        split = len(body) // 2
        connection.send(body[:split])
        connection.send(body[split:])
        with connection.getresponse() as response:
            assert response.status == 503
            assert json.load(response)['code'] == 'COMPUTE_ENVIRONMENT_MISSING'
        assert reply_sizes == [len(body)]
        assert sum(consumed) == len(body)
        assert requests and all(0 < size <= 64 * 1024 for size in requests)
        assert not upstream_calls
    finally:
        connection.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.mark.parametrize('length', [-1, 24 * 1024 * 1024 + 1])
def test_preprocessing_refusal_keeps_size_gate_before_reading_body(edition, tmp_path, length):
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler(SimpleNamespace(root=tmp_path),
        'test-auth-key', 'http://127.0.0.1:1', 'none'))
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
    thread.start()
    connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
    try:
        connection.putrequest('POST', '/solver/v1/jobs')
        connection.putheader('Authorization', 'Bearer test-auth-key')
        connection.putheader('Content-Length', str(length))
        connection.endheaders()
        with connection.getresponse() as response:
            assert response.status == 413
            assert '24 MiB' in json.load(response)['error']['message']
    finally:
        connection.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
