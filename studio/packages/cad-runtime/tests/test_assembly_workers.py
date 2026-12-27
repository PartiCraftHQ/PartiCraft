"""Integration checks use real interpreters and OCCT, without a solver."""
import pickle
from uuid import uuid4

import numpy as np
import pytest
from OCP.BRep import BRep_Builder
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Trsf, gp_Vec
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS_Compound

from particraft_cad import assembly_particles as ap, assembly_workers as workers, preprocess, service
from particraft_cad.errors import CadError


def _pair():
    box = BRepPrimAPI_MakeBox(10., 10., 10.).Shape()
    tr = gp_Trsf()
    tr.SetTranslation(gp_Vec(10., 0., 0.))
    return box, box.Moved(TopLoc_Location(tr))


def _track(monkeypatch):
    children = []
    launch = workers._launch

    def start():
        children.append(launch())
        return children[-1]

    monkeypatch.setattr(workers, "_launch", start)
    monkeypatch.setattr(workers.os, "cpu_count", lambda: 2)
    return children


def test_parallel_placed_seam_and_serial_fallback(monkeypatch):
    children = _track(monkeypatch)
    xyz = np.mgrid[0:21, 0:10:41j, 0:10:41j].reshape(3, -1).T / 1000
    ap.classify(_pair(), xyz[:100])
    assert not children
    with monkeypatch.context() as parallel:
        parallel.setattr(ap, "_states", lambda *args: pytest.fail("unexpected serial fallback"))
        mask, diagnostics = ap.classify(_pair(), xyz)
    assert len(children) == 2 and all(p.poll() is not None for p in children)
    assert mask.reshape(21, 41, 41)[10, 20, 20]
    assert not mask.reshape(21, 41, 41)[10, 0, 20]

    def unavailable():
        raise OSError("no process slot")

    monkeypatch.setattr(workers, "_launch", unavailable)
    reference, serial = ap.classify(_pair(), xyz)
    np.testing.assert_array_equal(mask, reference)
    assert diagnostics == serial


@pytest.mark.parametrize("publish", [preprocess._generate, preprocess._prepare_solver_assets])
@pytest.mark.parametrize("stop", ["lease", "deadline", "crash"])
def test_worker_abort_before_publication(tmp_path, monkeypatch, publish, stop):
    builder = BRep_Builder()
    shape = TopoDS_Compound()
    builder.MakeCompound(shape)
    for box in _pair():
        builder.Add(shape, box)
    info = {"model_type": service.FEATURE_MODEL_TYPE, "parameters": {"features": []}}
    monkeypatch.setattr(service, "document_shape", lambda *args: (info, shape))
    monkeypatch.setattr(service, "document_snapshot", lambda *args: (info, shape, {"pair": shape}))
    request = dict(action="discretize_model", operation_id=str(uuid4()), document_id=str(uuid4()),
                   expected_revision=1, role="deformable", feature_ids=["pair"], spacing_mm=.5,
                   particles_per_axis=2, assembly=[], density_kg_m3=1000, allow_analytic=False)
    lease = tmp_path / "lease"
    lease.mkdir()
    monkeypatch.setenv("PARTICRAFT_CAD_LEASE", str(lease))
    children = _track(monkeypatch)
    exchange = workers._exchange

    def interrupt(proc, request=None):
        if request is not None and proc is children[-1]:
            pickle.dump(request, proc.stdin, protocol=5)
            proc.stdin.flush()
            request = None
            if stop == "lease":
                lease.rmdir()
            elif stop == "deadline":
                monkeypatch.setenv("PARTICRAFT_CAD_DEADLINE", "0")
            else:
                proc.kill()
                proc.wait()
        return exchange(proc, request)

    monkeypatch.setattr(workers, "_exchange", interrupt)
    with pytest.raises(CadError) as error:
        publish(tmp_path, request)
    assert error.value.code == ("invalid_geometry" if stop == "crash" else "cad_cancelled")
    assert len(children) == 2 and all(p.poll() is not None for p in children)
    if stop == "crash":
        assert error.value.details["exit_code"] == children[-1].returncode != 0
    for folder in ("models", "inputs"):
        assert not list((tmp_path / folder).glob("*"))


@pytest.mark.parametrize("order", ["PS", "SP", "PP", "PF", "PCSP"])
def test_section_audit_across_batches(monkeypatch, order):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakePolygon
    from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
    from OCP.gp import gp_Pnt

    loft = BRepOffsetAPI_ThruSections(True, False, 1e-7)
    loft.CheckCompatibility(False)
    for z, height in [(0, 8), (5, -2), (10, 8)]:
        wire = BRepBuilderAPI_MakePolygon()
        for x, y in [(0, 0), (10, 0), (10, height), (0, height)]:
            wire.Add(gp_Pnt(x, y, z))
        wire.Close()
        loft.AddWire(wire.Wire())
    loft.Build()
    assert loft.IsDone()
    move = gp_Trsf()
    move.SetTranslation(gp_Vec(15, 0, 0))
    shape = loft.Shape()
    shapes = [shape, shape.Moved(TopLoc_Location(move)),
              BRepPrimAPI_MakeBox(gp_Pnt(35, 0, 0), 2, 2, 2).Shape()]
    grid = np.mgrid[.1:9.9:150j, .1:3.9:120j, .5:.6:1j].reshape(3, -1).T
    xyz = np.vstack((grid, grid + [15., 0, 0])) / 1000
    actual, serial = ap.WorldSelection(shapes), ap.WorldSelection(shapes)
    children = _track(monkeypatch)
    for mode in order:
        points = xyz[:2] if mode == "S" else xyz
        count = len(children)
        with monkeypatch.context() as batch:
            if mode == "F":
                start = workers._launch

                def fail_second():
                    if len(children) > count:
                        raise OSError("no second slot")
                    return start()

                batch.setattr(workers, "_launch", fail_second)
            if mode == "C":
                before = actual.diagnostics()
                ready = workers._ready

                def cancel(pending, startup_limit=None):
                    if startup_limit is None:
                        raise CadError("cad_cancelled", "Cancelled during classification")
                    return ready(pending, startup_limit)

                batch.setattr(workers, "_ready", cancel)
                with pytest.raises(CadError) as error:
                    actual.classify(points)
                assert error.value.code == "cad_cancelled"
                assert actual.diagnostics() == before
            else:
                if mode == "P":
                    batch.setattr(ap, "_states", lambda *args: pytest.fail("serial fallback"))
                mask = actual.classify(points)
        assert len(children) - count == {"P": 2, "S": 0, "F": 1, "C": 2}[mode]
        assert all(p.poll() is not None for p in children)
        if mode != "C":
            with monkeypatch.context() as ref:
                ref.setattr(workers, "parallel", lambda *args: None)
                np.testing.assert_array_equal(mask, serial.classify(points))
            assert actual.diagnostics() == serial.diagnostics()
    warnings = actual.diagnostics()["loft_section_warnings"]
    assert [event["solid_index"] for event in warnings] == [0, 0, 1, 1]
    assert warnings[2:] == [dict(event, solid_index=1) for event in warnings[:2]]
    assert warnings[0]["level_mm"] < warnings[1]["level_mm"]
