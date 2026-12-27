import json
from types import SimpleNamespace

from tianix_solver_mcp import server
from tianix_solver_sdk.client import SolverApiClient


def test_submit_job_forwards_human_title_and_hides_handle(monkeypatch):
    monkeypatch.setattr(server, "_load_state", lambda: {"model_title": "坝体沉降检查"})
    adapter = server.SolverMcpAdapter.__new__(server.SolverMcpAdapter)
    adapter._resolve_handle = lambda *args: "validation-owned"
    calls = []

    def submit(validation_id, key, title=None):
        calls.append((validation_id, key, title))
        return {"job_id": "internal-job-id", "status": "queued", "progress": 0}

    adapter.client = SimpleNamespace(submit=submit)
    monkeypatch.setattr(server, "_save_state", lambda **values: None)

    result = adapter.submit_job({"validation_id": "current", "idempotency_key": "same", "title": "坝体沉降检查"})

    assert calls == [("validation-owned", "same", "坝体沉降检查")]
    assert result["title"] == "坝体沉降检查"
    assert result["job_link"].endswith(":internal-job-id")


def test_sdk_submit_encodes_optional_title_as_utf8():
    client = SolverApiClient("http://solver.invalid", "key")
    seen = {}

    def request(method, path, *, body=None, **kwargs):
        seen.update(method=method, path=path, body=body)
        return 202, b'{"job_id":"j"}', {}

    client._request = request
    assert client.submit("v", "k", "流体云图诊断") == {"job_id": "j"}
    assert json.loads(seen["body"].decode("utf-8"))["title"] == "流体云图诊断"
