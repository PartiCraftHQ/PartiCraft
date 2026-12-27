from types import SimpleNamespace

import pytest

from tianix_compute.protocol_gateway import ProtocolGateway
from tianix_solver_sdk.integration import SolverIntegrationError


def gateway(tmp_path):
    service = ProtocolGateway.__new__(ProtocolGateway)
    service.root = tmp_path
    service.legacy = SimpleNamespace(has=lambda _: False)
    service._ensure_runtime_caches()
    service.index = dict(jobs={}, workspaces={}, validations={})
    return service


def job(status, attempt=1, **diagnostics):
    return dict(job_id="a", workspace_id="ws", validation_id="v", status=status,
                solver=dict(version="1"), created_at="2026-12-12T00:00:00Z",
                progress=dict(fraction=None, diagnostics=dict(attempt=attempt, **diagnostics)))


def test_queued_command_no_blocking_read_and_real_failure_wins(tmp_path):
    service = gateway(tmp_path)
    estimate = {"resources": {"device_live": {"expected_bytes": 2**34}, "host_commit": None}}
    service.observe("POST", "/solver/v1/validations", {"workspace_id": "ws"}, dict(validation_id="v", estimate=estimate))
    public = job("queued", queue_position=2, queue_reason="device_busy", worker_state="not_started")
    service.observe("POST", "/solver/v1/jobs", {}, public)
    current = lambda: service._managed("a", service._record("a"))
    assert current()["public_job"] == public and current()["estimate"] == estimate
    assert current()["started_at"] is None and current()["progress"] is None
    assert current()["progress_diagnostics"] == public["progress"]["diagnostics"]
    ack = job("cancel_requested", worker_state="active", lifecycle={"ack": "2026-12-12T00:00:01Z"})
    service.client = lambda _: SimpleNamespace(command=lambda *_: ack, job=lambda *_: pytest.fail("blocking refresh"))
    with pytest.raises(SolverIntegrationError):
        service.cancel("a", "other")
    managed = service.cancel("a", "ws")
    assert "cancel" not in managed["available_actions"]
    assert managed["progress_diagnostics"]["lifecycle"] == ack["progress"]["diagnostics"]["lifecycle"]
    service.observe("GET", "/solver/v1/jobs/a", {}, public)
    assert current()["status"] == "cancel_requested"
    failed = job("failed", worker_state="reaped", host_commit_bytes=None, gpu_pool_used_bytes=0)
    failed["error"] = dict(code="FAULT", details=dict(classification="cuda_launch_failure", returncode=-1))
    service.observe("GET", "/solver/v1/jobs/a", {}, failed)
    service.observe("POST", "/solver/v1/jobs/a/commands", {}, ack)
    assert current()["error"] == failed["error"] and current()["status"] == "failed"
    assert current()["progress_diagnostics"]["host_commit_bytes"] is None
    assert current()["progress_diagnostics"]["gpu_pool_used_bytes"] == 0


def test_observations_respect_attempt_identity_and_event_order(tmp_path):
    service = gateway(tmp_path)
    observe = lambda value: service.observe("GET", "/solver/v1/jobs/a", {}, value, workspace="ws")
    expected = dict(job("running", attempt=2), event_seq=9)
    observe(expected)
    observe(job("interrupted", attempt=1))
    observe(dict(job("preparing", attempt=2), event_seq=8))
    with pytest.raises(ValueError):
        observe(dict(expected, job_id="b"))
    with pytest.raises(SolverIntegrationError):
        observe(dict(expected, workspace_id="other"))
    assert service._record("a")["response"] == expected
    assert list(service.index["jobs"]) == ["a"]
