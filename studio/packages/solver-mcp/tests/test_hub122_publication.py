"""CAD publication recovery, local synthetic data only."""
import errno
import json
import os
from pathlib import Path
import subprocess
from uuid import uuid4

import pytest

from particraft_cad import preprocess as cad, service, storage
from particraft_cad.errors import CadError
from tianix_solver_mcp import precision_cad as mcp


@pytest.fixture
def source(tmp_path):
    doc = service.dispatch(tmp_path, dict(
        action="create_model", operation_id=str(uuid4()),
        features=[dict(kind="box", id="body", origin_mm=[0, 0, 0], width_mm=10, height_mm=10, depth_mm=10)],
    ))["result"]["document"]
    return dict(document_id=doc["id"], expected_revision=1, operation_id=str(uuid4()), spacing_mm=3)


@pytest.mark.parametrize("damage", ["none", "receipt", "mesh", "private", "pin", "metadata"])
def test_rigid_evidence(tmp_path, source, damage, monkeypatch):
    request = dict(source, action="prepare_solver_assets", role="rigid", feature_ids=["body"])
    private = tmp_path / ".particraft" / "cad"
    pin = private / f"rigid-{source['operation_id']}.json"
    result = cad.preprocess(tmp_path, request)["result"]
    folder = (tmp_path / result["asset_path"]).parent
    pin.unlink()
    if damage == "receipt":
        path = folder / "receipt.json"
        data = json.loads(path.read_bytes())
        data["result"]["source"]["feature_ids"] = ["foreign"]
        path.write_text(json.dumps(data), encoding="utf-8")
    if damage == "mesh":
        (folder / "rigid_surface.npz").write_bytes(b"invalid")
    if damage == "metadata":
        (folder / "rigid_surface.meta.json").unlink()
    if damage == "private":
        next(private.glob("publication-*.json")).unlink()
    if damage == "pin":
        pin.write_bytes(b'{"sha256":"wrong"}')
    with pytest.raises((CadError, OSError)):
        cad.publication_receipt(tmp_path, request)
    assert pin.exists() == (damage == "pin")
    monkeypatch.setattr(service, "document_snapshot", lambda *a: pytest.fail("unexpected shape read"))
    replay = cad.preprocess(tmp_path, request)
    assert replay["ok"] == (damage == "none")
    if damage == "none":
        assert cad.publication_receipt(tmp_path, request)["sha256"] == result["sha256"]
        for changes in [dict(spacing_mm=8), dict(max_edge_mm=8), dict(assembly=[dict(particle_spacing_m=.008)])]:
            assert cad.preprocess(tmp_path, dict(request, **changes))["error"]["code"] == "operation_conflict"
    elif damage == "pin":
        assert json.loads(pin.read_bytes())["sha256"] == "wrong"
    else:
        assert not pin.exists()


@pytest.mark.parametrize("asset", [False, True])
def test_lost_reply_is_read_only(tmp_path, source, asset, monkeypatch):
    name = "discretize_precision_cad_geometry"
    if asset:
        name = "prepare_precision_cad_solver_assets"
        source.update(role="deformable", allow_analytic=False)
    source.update(particles_per_axis=1)
    request = dict(source, action=mcp._ACTIONS[name][0])
    original = cad.preprocess(tmp_path, request)["result"]
    artifact = tmp_path / original["asset_path" if asset else "manifest"]
    calls = []

    def fail(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 37, "", "test")

    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setattr(mcp, "available", lambda: True)
    committed = mcp.invoke(tmp_path, name, source)
    assert committed["exit_code"] == 37 and committed["outcome"] == "committed"
    artifact.unlink()
    unknown = mcp.invoke(tmp_path, name, source)
    assert unknown["exit_code"] == 37 and unknown["outcome"] == "unknown"
    assert len(calls) == 2 and not artifact.exists()


@pytest.mark.parametrize("winerror,attempts", [(32, 2), (33, 2), (5, 1), (112, 1)])
def test_windows_publish_errors(tmp_path, source, monkeypatch, winerror, attempts):
    rename = Path.rename
    calls = []

    def locked(path, target):
        calls.append(target)
        if len(calls) == 1:
            exc = PermissionError(errno.EACCES, "test")
            exc.winerror = winerror
            raise exc
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", locked)
    result = cad.preprocess(tmp_path, dict(source, action="discretize_model"))
    assert len(calls) == attempts and result["ok"] == (attempts == 2)
    assert not storage._is_transient_cad_io(PermissionError(errno.EPERM, "denied"))


@pytest.mark.parametrize("terminal", ["failed", "cancelled", "completed"])
def test_task_generation(tmp_path, monkeypatch, terminal):
    base = tmp_path / ".particraft" / "python"
    directory = base / "tasks" / "t1"
    directory.mkdir(parents=True)
    (base / "current.json").write_text(json.dumps(dict(task_id="t1")))
    task = dict(task_id="t1", script_pid=os.getpid(), created_at=1, status="running")
    path = directory / "task.json"
    path.write_text(json.dumps(task))
    monkeypatch.setenv("PARTICRAFT_PYTHON_TASK_DIR", str(directory))
    service.append_live_step(tmp_path, "start", status="running")
    path.write_text(json.dumps(dict(task, status=terminal, created_at=2)))
    assert service.read_live_status(tmp_path)["status"] == "running"
    path.write_text(json.dumps(dict(task, status=terminal)))
    result = service.read_live_status(tmp_path)
    assert result["status"] == result["steps"][-1]["status"] == terminal
    (base / "current.json").write_text(json.dumps(dict(task_id="t2")))
    other = base / "tasks" / "t2"
    other.mkdir()
    (other / "task.json").write_text(json.dumps(dict(task, task_id="t2", created_at=2)))
    service.write_live_status(tmp_path, dict(task_id="t2", task_created_at=2, status="running", steps=[]))
    service.append_live_step(tmp_path, "late", status="failed")
    assert service.read_live_status(tmp_path)["steps"] == []


def test_failed_pin_write_is_not_reissued(tmp_path, source, monkeypatch):
    request = dict(source, action="prepare_solver_assets", role="rigid", feature_ids=["body"])
    save = storage.save_state

    def deny_pin(path, data):
        if path.name.startswith("rigid-"):
            raise PermissionError(errno.EACCES, "denied")
        save(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(storage, "save_state", deny_pin)
        failed = cad.preprocess(tmp_path, request)["error"]
    assert failed["code"] == "publication_incomplete"
    assert failed["details"]["io_error"] == errno.EACCES
    assert failed["details"]["outcome"] == "unknown"
    monkeypatch.setattr(Path, "rename", lambda *a: pytest.fail("must not publish again"))
    assert cad.preprocess(tmp_path, dict(request, spacing_mm=3.0))["ok"]


def test_scalar_equivalent_particle_setting(tmp_path, source):
    request = dict(source, action="prepare_solver_assets", role="deformable",
                   allow_analytic=False, particles_per_axis=1)
    first = cad.preprocess(tmp_path, request)["result"]
    replay = cad.preprocess(tmp_path, dict(request, particles_per_axis=[1, 1, 1]))
    assert replay["result"]["sha256"] == first["sha256"]


@pytest.mark.parametrize("role", ["rigid", "deformable", "fluid"])
@pytest.mark.parametrize("reverse", [False, True])
def test_asset_effective_defaults(tmp_path, source, role, reverse, monkeypatch):
    base = dict(source, action="prepare_solver_assets", feature_ids=["body"], role=role)
    explicit = dict(base, spacing_mm=3.0, particles_per_axis=[2, 2, 2],
                    exclude_rigid_overlap=True, domain_origin_m=[0, 0, 0])
    if role == "rigid":
        explicit.update(allow_analytic=False, recenter_to_centroid=False)
    else:
        base["allow_analytic"] = explicit["allow_analytic"] = False
        explicit.update(density_kg_m3=1000)
    first, retry = (explicit, base) if reverse else (base, explicit)
    result = cad.preprocess(tmp_path, first)["result"]
    receipt = (tmp_path / result["asset_path"]).parent / "receipt.json"
    raw = receipt.read_bytes()
    assert cad.publication_receipt(tmp_path, retry) == result
    if role == "rigid":
        pin = tmp_path / ".particraft" / "cad" / f"rigid-{source['operation_id']}.json"
        pin.unlink()
        with pytest.raises(CadError):
            cad.publication_receipt(tmp_path, retry)
    for change in (dict(spacing_mm=4), dict(particles_per_axis=[2, 1, 2]),
                   dict(exclude_rigid_overlap=False), dict(density_kg_m3=1200)):
        assert cad.preprocess(tmp_path, dict(retry, **change))["error"]["code"] == "operation_conflict"
    for change in (dict(exclude_rigid_overlap=0), dict(exclude_rigid_overlap=1),
                   dict(particles_per_axis=False), dict(particles_per_axis=[2, True, 2])):
        assert cad.preprocess(tmp_path, dict(retry, **change))["error"]["code"] == "invalid_parameter"
    if role == "rigid":
        assert not pin.exists()
    assert cad.preprocess(tmp_path, retry)["result"] == result
    assert cad.publication_receipt(tmp_path, dict(retry, particles_per_axis=2)) == result
    assert receipt.read_bytes() == raw
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 37, "", "lost"))
    monkeypatch.setattr(mcp, "available", lambda: True)
    args = {k: v for k, v in retry.items() if k not in ("action", "recenter_to_centroid")}
    lost = mcp.invoke(tmp_path, "prepare_precision_cad_solver_assets", args)
    assert lost["exit_code"] == 37 and lost["outcome"] == "committed"


@pytest.mark.parametrize("role", ["rigid", "fluid"])
def test_resolved_asset_receipt_replay(tmp_path, source, role):
    request = dict(source, action="prepare_solver_assets", role=role, allow_analytic=False,
                   particles_per_axis=1)
    result = cad.preprocess(tmp_path, request)["result"]
    receipt = (tmp_path / result["asset_path"]).with_name("receipt.json")
    raw = receipt.read_bytes()
    replay = dict(json.loads(raw)["arguments"], operation_id=source["operation_id"])
    assert cad.publication_receipt(tmp_path, replay) == result
    assert cad.preprocess(tmp_path, replay)["result"] == result
    for change in (dict(revision=2), dict(expected_revision=2), dict(spacing_mm=4),
                   dict(particles_per_axis=2), dict(assembly=[{"particle_spacing_m": .005}])):
        changed = dict(replay, **change)
        assert cad.preprocess(tmp_path, changed)["error"]["code"] == "operation_conflict"
        with pytest.raises(CadError) as exc:
            cad.publication_receipt(tmp_path, changed)
        assert exc.value.code == "operation_conflict"
    assert receipt.read_bytes() == raw


def test_direct_grid_is_distinct(tmp_path, source):
    request = dict(source, action="discretize_model")
    grid = cad.preprocess(tmp_path, request)["result"]
    assert cad.publication_receipt(tmp_path, request) == grid
    assert cad.preprocess(tmp_path, dict(request, particles_per_axis=2))["error"]["code"] == "operation_conflict"


def test_compose_effective_defaults(tmp_path, monkeypatch):
    from tianix_solver_mcp import integration_tools as it

    part = dict(name="piece", role="deformable", allow_analytic=False)
    base = dict(parts=[part], spacing_mm=3, operation_id="parent")
    explicit = dict(base, validate=True, particles_per_axis=2, parts=[dict(
        part, particles_per_axis=[2, 2, 2], spacing_mm=3.0, material={"density_kg_m3": 2000})])
    monkeypatch.setattr(it, "_resolve_active_cad_document", lambda *a: ("doc", 1))
    monkeypatch.setattr(it, "_load", lambda *a: {})
    parents = []

    class Interrupted(Exception):
        pass

    def stop(*a, journal, **kw):
        parents.append(journal[1]["parent"])
        raise Interrupted

    monkeypatch.setattr(it, "_compose_once", stop)
    for first, retry in ((base, explicit), (explicit, base)):
        key = str(uuid4())
        for q in (first, retry):
            with pytest.raises(Interrupted):
                it._compose_solver_case(tmp_path, dict(q, operation_id=key))
        assert parents[-1] == parents[-2]
        for change in (dict(spacing_mm=4), dict(parts=[dict(part, material={"density_kg_m3": 1200})])):
            with pytest.raises(ValueError, match="operation_conflict"):
                it._compose_solver_case(tmp_path, dict(base, operation_id=key, **change))
        for invalid in (False, 0, [2, 2, False]):
            with pytest.raises(ValueError):
                it._compose_solver_case(tmp_path, dict(base, operation_id=key, particles_per_axis=invalid))
