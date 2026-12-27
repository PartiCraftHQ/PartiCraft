import json

from tianix_solver_sdk.client import SolverApiClient


def test_authenticated_job_resolution_does_not_register_a_reader_workspace(monkeypatch):
    client = SolverApiClient('https://configured-service', 'test-token')
    calls = []

    def request(method, route):
        calls.append((method, route, client.workspace_id))
        return 200, json.dumps({'workspace_id': 'original-workspace'}).encode(), {}

    monkeypatch.setattr(client, '_request', request)
    assert client.job_detail('job:opaque/id')['workspace_id'] == 'original-workspace'
    assert calls == [('GET', '/v1/jobs/job%3Aopaque%2Fid/detail', '')]
