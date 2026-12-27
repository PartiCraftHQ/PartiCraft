"""Exercise the one-shot CAD worker without an Agent session or solver."""
import subprocess
import time
import uuid

import pytest

from tianix_solver_mcp import precision_cad as cad


def test_wait_budget_and_legacy_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(cad, "available", lambda: True)
    budgets = []

    def run(command, **kwargs):
        budgets.append(kwargs["timeout"])
        return subprocess.CompletedProcess(command, 1, '{"ok":false,"error":{"code":"test","message":"test"}}', "")

    monkeypatch.setattr(subprocess, "run", run)
    for name, args in (
        ("import_precision_cad_geometry", {"source_path": "models/in.step"}),
        ("list_precision_cad_documents", {}),
    ):
        assert cad.invoke(tmp_path, name, args)["code"] == "test"
    assert budgets == [180, 30]
    with cad.wait_scope({"cadWait": {"token": uuid.uuid4().hex, "deadline": time.monotonic() + 30}}):
        result = cad.invoke(tmp_path, "import_precision_cad_geometry", {"source_path": "models/in.step"})
        assert result["outcome"] == "cancelled"
    assert len(budgets) == 2
    with pytest.raises(ValueError):
        cad.invoke(tmp_path, "import_precision_cad_geometry", {})


def test_receipt_after_lost_reply(tmp_path, monkeypatch):
    pytest.importorskip("OCP")
    from particraft_cad import service

    monkeypatch.setattr(cad, "available", lambda: True)
    doc = service.dispatch(tmp_path, {
        "action": "create_model", "operation_id": str(uuid.uuid4()),
        "features": [{"id": "box", "kind": "box", "width_mm": 100, "depth_mm": 100,
                      "height_mm": 100, "origin_mm": [0, 0, 0]}],
    })["result"]["document"]
    name = "discretize_precision_cad_geometry"
    args = dict(document_id=doc["id"], expected_revision=1, spacing_mm=10,
                particles_per_axis=2, operation_id=str(uuid.uuid4()))
    real_run = subprocess.run

    def expire_before_publish(command, **kwargs):
        kwargs["env"]["PARTICRAFT_CAD_DEADLINE"] = "0"
        return real_run(command, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", expire_before_publish)
        assert cad.invoke(tmp_path, name, args)["outcome"] == "cancelled"
        assert not list(tmp_path.glob("models/discretization-*"))

    def lose_reply(command, **kwargs):
        assert real_run(command, **kwargs).returncode == 0
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", lose_reply)
        first = cad.invoke(tmp_path, name, args)
        assert first["outcome"] == "committed"
    assert cad.invoke(tmp_path, name, args)["manifest"] == first["manifest"]
    assert cad.invoke(tmp_path, name, dict(args, spacing_mm=20))["code"] == "operation_conflict"
    assert cad.invoke(tmp_path, name, dict(args, operation_id=str(uuid.uuid4())))["manifest"] != first["manifest"]
    assert len(list(tmp_path.glob("models/discretization-*/receipt.json"))) == 2

    def timeout(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    assert cad.invoke(tmp_path, name, dict(args, spacing_mm=20))["outcome"] == "unknown"
    assert cad.invoke(tmp_path, name, dict(args, operation_id=str(uuid.uuid4())))["outcome"] == "unknown"
    assert len(list(tmp_path.glob("models/discretization-*/receipt.json"))) == 2
