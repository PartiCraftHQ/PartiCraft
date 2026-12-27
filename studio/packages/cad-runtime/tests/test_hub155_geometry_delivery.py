"""Regression tests for document, STEP, Boolean and offline surface consistency."""
from io import BytesIO
import math
import struct
from uuid import uuid4

from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopLoc import TopLoc_Location
from OCP.gp import gp_Trsf, gp_Vec
import pytest

from particraft_cad import exchange, geometry, model, sdk, service
from particraft_cad.assembly_particles import _solids
from particraft_cad.errors import CadError
from particraft_cad.preprocess import preprocess, publication_receipt
from particraft_cad.storage import locked_state, save_state
from particraft_cad.surface_import import register_surface_asset
from tianix_solver_sdk.integration import SolverIntegrationError


def box(fid="A", origin=(0, 0, 0), size=(100, 200, 300), **metadata):
    return dict(id=fid, kind="box", origin_mm=list(origin), width_mm=size[0],
                depth_mm=size[1], height_mm=size[2], **metadata)


def call(root, action, **args):
    handler = exchange.exchange if action in exchange.EXCHANGE_ACTIONS else service.dispatch
    reply = handler(root, {"action": action, "operation_id": str(uuid4()), **args})
    assert reply["ok"], reply.get("error")
    return reply["result"]


def export(root, result):
    doc = result["document"]
    path = root / exchange.export_committed_step(root, doc["id"], doc["revision"], None)
    assert path.parent == root / "models/.revisions"
    alias = root / "models" / (path.stem.rsplit("-r", 1)[0] + ".step")
    assert path.read_bytes() == alias.read_bytes()
    return path


def read_solids(path, count, volume):
    reader = STEPControl_Reader()
    assert reader.ReadStream("parts.step", BytesIO(path.read_bytes())) == IFSelect_RetDone
    assert reader.TransferRoots() > 0
    shape = reader.OneShape()
    solids = list(_solids(shape))
    assert len(solids) == count
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props, True)
    assert props.Mass() == pytest.approx(volume, rel=1e-10)
    return solids


@pytest.mark.parametrize("reverse", [False, True])
def test_disjoint_boxes_in_either_order_round_trip(tmp_path, reverse):
    parts = [box(label="Large", color_rgb=[.2, .6, .1]),
             box("B", (500, 0, 0), (40, 50, 60), label="Small", color_rgb=[.1, .2, .8])]
    if reverse:
        parts.reverse()
    result = call(tmp_path, "create_model", features=parts)
    assert result["measurements"]["volume_mm3"] == pytest.approx(6_120_000)
    path = export(tmp_path, result)
    read_solids(path, 2, 6_120_000)
    reopened = call(tmp_path, "import_model", source_path=path.relative_to(tmp_path).as_posix())
    assert reopened["measurements"]["bounds_mm"] == {"min": [0, 0, 0], "max": [540, 200, 300]}
    first, second, root = reopened["document"]["parameters"]["features"]
    assert [item["source"] for item in root["instances"]] == [first["id"], second["id"]]
    for actual, original in zip((first, second), parts, strict=True):
        assert actual["label"] == original["label"]
        assert actual["color_rgb"] == pytest.approx(original["color_rgb"])


def test_step_import_then_append_punch_and_repair_old_cached_revision(tmp_path):
    original = call(tmp_path, "create_model", features=[box(label="Specimen")])
    path = export(tmp_path, original)
    read_solids(path, 1, 6_000_000)
    imported = call(tmp_path, "import_model", source_path=path.relative_to(tmp_path).as_posix())
    assert imported["solver_asset_registered"] is False
    result = call(tmp_path, "append_feature", document_id=imported["document"]["id"],
                  expected_revision=1, feature=box("Punch", (103, 90, 140), (20, 20, 20)))
    assert result["document"]["revision"] == 2
    revision = export(tmp_path, result)
    left, right = read_solids(revision, 2, 6_008_000)
    assert exchange._shape_bounds(right)[0][0] - exchange._shape_bounds(left)[1][0] == pytest.approx(3)
    # Replay must not bless a pre-fix artifact containing just one leaf.
    revision.write_bytes(path.read_bytes())
    read_solids(export(tmp_path, result), 2, 6_008_000)


@pytest.mark.parametrize("loose_part", ["before", "after", None])
def test_nested_shared_prototypes_survive_implicit_root(tmp_path, loose_part):
    parts = [
        box("beam", size=(2, 3, 4), label="Beam", color_rgb=[.4, .5, .8]),
        dict(id="pair", kind="assembly", label="Pair", instances=[
            dict(id="first", source="beam"),
            dict(id="second", source="beam", label="Turned", translation_mm=[12, 0, 0],
                 rotation=dict(angle_deg=90, axis_direction=[0, 0, 1])),
        ]),
        dict(id="frame", kind="assembly", label="Frame", instances=[
            dict(id="placed", source="pair", translation_mm=[0, 20, 0]),
        ]),
    ]
    if loose_part:
        parts.insert(0 if loose_part == "before" else len(parts), box("loose", (40, 0, 0), (1, 1, 1)))
    result = call(tmp_path, "create_model", features=parts)
    path = export(tmp_path, result)
    solids = read_solids(path, 3 if loose_part else 2, 49 if loose_part else 48)
    assert sorted(exchange._shape_bounds(s)[0] for s in solids)[:2] == [(0, 20, 0), (9, 20, 0)]
    reopened = call(tmp_path, "import_model", source_path=path.relative_to(tmp_path).as_posix())
    features = reopened["document"]["parameters"]["features"]
    by_label = {f["label"]: f for f in features}
    assert len(features) == (5 if loose_part else 3)
    instances = by_label["Pair"]["instances"]
    assert [i["source"] for i in instances] == [by_label["Beam"]["id"]] * 2
    assert instances[1]["label"] == "Turned"
    assert instances[1]["rotation"]["angle_deg"] == pytest.approx(90)
    assert by_label["Frame"]["instances"][0]["translation_mm"] == [0, 20, 0]


def test_mismatched_step_is_never_promoted(tmp_path, monkeypatch):
    first = call(tmp_path, "create_model", features=[box()])
    good = export(tmp_path, first)
    second = call(tmp_path, "replace_feature", expected_revision=1, document_id=first["document"]["id"],
                  feature=box(size=(100, 200, 310)))
    monkeypatch.setattr(exchange, "_write_step_assembly",
                        lambda doc, shape, shapes, target: target.write_bytes(good.read_bytes()))
    with pytest.raises(CadError, match="STEP read-back mismatch"):
        export(tmp_path, second)
    assert not list(good.parent.glob("*-r2.step"))
    assert not list(good.parent.glob(".exchange-*"))
    assert next((tmp_path / "models").glob("*.step")).read_bytes() == good.read_bytes()


def test_located_brep_keeps_its_own_placement_color_and_shared_name(tmp_path):
    shift = gp_Trsf()
    shift.SetTranslation(gp_Vec(100, 20, 30))
    shape = sdk.box(1, 2, 3).Moved(TopLoc_Location(shift))
    features = [
        dict(kind="brep", id="part", label="Placed", color_rgb=[.1, .2, .9], data=exchange.serialize_shape(shape)),
        box("loose", size=(2, 2, 2)),
        dict(kind="assembly", id="pair", instances=[
            dict(id="same", source="part"),
            dict(id="other", source="part", translation_mm=[0, 50, 0], rotation=dict(angle_deg=90)),
        ]),
    ]
    reply = service.dispatch(tmp_path, dict(action="create_model", features=features,
                                            operation_id=str(uuid4())), allow_embedded_brep=True)
    assert reply["ok"]
    path = export(tmp_path, reply["result"])
    solids = read_solids(path, 3, 20)
    assert sorted(exchange._shape_bounds(s)[0] for s in solids) == [(-22, 150, 30), (0, 0, 0), (100, 20, 30)]
    _, _, definitions = exchange._read_step_assembly(path.read_bytes())
    placed = next(f for f in definitions if f["label"] == "Placed")
    assert placed["color_rgb"] == pytest.approx([.1, .2, .9])
    pair = next(f for f in definitions if f["label"] == "pair")
    assert [i["source"] for i in pair["instances"]] == [placed["id"]] * 2


@pytest.mark.parametrize("kind,wrong,correct", [
    ("cylinder", "center_mm", "origin_mm (base center)"),
    ("cone", "center_mm", "origin_mm (base center)"),
    ("sphere", "origin_mm", "center_mm"),
    ("box", "center_mm", "origin_mm (minimum corner)"),
    ("box", "transform", "origin_mm"), ("sphere", "unit_mm", "radius_mm"),
    ("cylinder", "r", "radius_mm"), ("cone", "h", "height_mm"),
    ("cylinder", "axis", "axis_direction"),
])
def test_primitive_diagnostics(kind, wrong, correct):
    with pytest.raises(ValueError) as caught:
        model.validate_feature({"id": "Hole", "kind": kind, wrong: [2, 3, 0]})
    assert all(text in str(caught.value) for text in ("Hole", kind, repr(wrong), correct))


def test_strict_edits_and_legacy_replay(tmp_path):
    hole = dict(id="hole", kind="cylinder", radius_mm=1, height_mm=2)
    ambiguous = dict(hole, center_mm=[99, 50, 0])
    with pytest.raises(ValueError, match="center_mm"):
        model.compile_model([ambiguous])
    doc = call(tmp_path, "create_model", features=[hole])["document"]
    edits = dict(document_id=doc["id"], expected_revision=1)
    for action, payload in [
        ("create_model", dict(features=[ambiguous])),
        ("replace_model", dict(**edits, features=[ambiguous])),
        ("append_feature", dict(**edits, feature=dict(ambiguous, id="extra"))),
        ("replace_feature", dict(**edits, feature=dict(ambiguous, origin_mm=[1, 2, 3]))),
    ]:
        reply = service.dispatch(tmp_path, dict(action=action, operation_id=str(uuid4()), **payload))
        assert reply["error"]["code"] == "invalid_parameter"
        assert reply["error"]["details"]["unsupported_fields"] == ["center_mm"]
    with locked_state(tmp_path) as (path, state):
        assert list(state["documents"]) == [doc["id"]]
        saved = state["documents"][doc["id"]]
        assert saved["head"] == 1
        saved["revisions"]["1"]["features"] = [ambiguous]
        save_state(path, state)
    old = call(tmp_path, "get_document", document_id=doc["id"], revision=1)
    assert old["measurements"]["centroid_mm"] == pytest.approx([0, 0, 1], abs=1e-10)
    updated = call(tmp_path, "append_feature", **edits, feature=box("other", (10, 0, 0)))
    assert updated["document"]["revision"] == 2


def test_failed_boolean_keeps_last_revision_and_disjoint_fuse_succeeds(tmp_path):
    result = call(tmp_path, "create_model", features=[box(), box("B", (500, 0, 0))])
    saved = tmp_path / ".particraft/cad/workspace-v1.json"
    original = saved.read_bytes()
    edit = dict(action="append_feature", document_id=result["document"]["id"], expected_revision=1)
    combine = dict(id="combine", kind="boolean", operation="common", left="A", right="B")
    failed = service.dispatch(tmp_path, dict(**edit, feature=combine, operation_id=str(uuid4())))
    assert failed["error"]["code"] == "empty_geometry"
    assert failed["error"]["details"]["feature_id"] == "combine"
    assert all(t in failed["error"]["message"] for t in ("combine", "common", "A", "B"))
    assert saved.read_bytes() == original
    fused = call(tmp_path, **edit, feature=dict(combine, operation="fuse"))
    read_solids(export(tmp_path, fused), 2, 12_000_000)
    multiple = sdk.fuse(sdk.box(1, 2, 3), sdk.box(1, 2, 3, origin=(20, 0, 0)))
    assert BRepCheck_Analyzer(multiple).IsValid() and len(list(_solids(multiple))) == 2


@pytest.mark.parametrize("operation", ["fuse", "cut", "common"])
def test_boolean_topology_and_volume_guards(monkeypatch, operation):
    base, tool = sdk.box(3, 3, 3), sdk.box(3, 3, 3, origin=(1, 0, 0))
    with monkeypatch.context() as patch:
        class Invalid:
            def __init__(self, shape):
                self.shape = shape

            def IsValid(self):
                return False

        patch.setattr(geometry, "BRepCheck_Analyzer", Invalid)
        with pytest.raises(CadError, match="BRepCheck_Analyzer") as error:
            getattr(sdk, operation)(base, tool)
        assert error.value.details["operation"] == operation
        assert error.value.details["left"] == "base"
    monkeypatch.setattr(geometry, "_volume", lambda shape: 0.0)
    with pytest.raises(CadError, match="positive volume"):
        getattr(sdk, operation)(base, tool)


def test_invalid_elbow_stops_before_next_cut():
    # Slot 1: the sweep and both extensions are valid in isolation.
    angles = [2 * math.pi * k / 64 for k in range(64)]
    profile = sdk.spline_wire([[0, 50 * math.cos(t), 50 * math.sin(t)] for t in angles], closed=True)
    arc = [-math.pi / 2 + math.pi / 2 * (k / 40) for k in range(41)]
    spine = sdk.spline_wire([[150 * math.cos(t), 150 + 150 * math.sin(t), 0] for t in arc], closed=False)
    elbow = sdk.sweep_profile(profile, spine, solid=True, frenet=True, smooth_profile=False)
    inlet = sdk.cylinder(50, 50, origin=(-50, 0, 0), axis=(1, 0, 0))
    outlet = sdk.cylinder(50, 50, origin=(150, 150, 0), axis=(0, 1, 0))
    with pytest.raises(CadError, match="BRepCheck_Analyzer") as error:
        sdk.fuse(elbow, inlet, outlet)
    assert error.value.details == dict(operation="fuse", step=2, left="result #1", right="other #2")


@pytest.mark.parametrize("suffix,closed", [(".obj", True), (".stl", False)])
def test_offline_surface_commit_and_idempotent_preparation(tmp_path, monkeypatch, suffix, closed):
    monkeypatch.setenv("SOLVER_API_URL", "http://127.0.0.1:0")
    source = tmp_path / ("mesh" + suffix)
    if suffix == ".obj":
        source.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 2 3\nf 1 2 4\nf 2 3 4\nf 3 1 4\n")
    else:
        source.write_bytes(bytes(80) + struct.pack("<I12fH", 1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0))
    req = dict(action="import_model", operation_id=str(uuid4()), source_path=source.name, role_tag="sample")
    imported = call(tmp_path, **req)
    assert imported["solver_asset_registered"] is False and imported["solver_asset_pending_reason"]
    assert "document_asset" not in imported
    assert call(tmp_path, **req) == imported
    doc = imported["document"]
    assert doc["revision"] == 1 and doc["model_type"] == "surface_mesh"

    def offline(root, tool, args):
        assert tool == "register_solver_asset" and (root / args["path"]).is_file()
        assert call(root, "get_document", document_id=doc["id"])["document"] == doc
        raise SolverIntegrationError(None, {"code": "SERVICE_UNAVAILABLE"})

    assert register_surface_asset(tmp_path, imported, offline) is imported
    assert imported["solver_asset_registered"] is False
    assert imported["solver_asset_pending_reason"] == "SERVICE_UNAVAILABLE"
    reopened = call(tmp_path, "get_document", document_id=doc["id"])
    assert len(reopened["mesh"]["triangles"]) == (4 if closed else 1)
    prepare = dict(action="prepare_solver_assets", operation_id=str(uuid4()), document_id=doc["id"],
                   expected_revision=1, role="rigid", feature_ids=["sample"])
    reply = preprocess(tmp_path, prepare)
    assert reply["ok"], reply
    ready = reply["result"]
    assert ready["source"]["model_type"] == "surface_mesh"
    assert ready["is_closed"] is closed and ready["surface_mode"] == imported["surface_mode"]
    assert ready["sha256"] == imported["sha256"]
    assert ready["role_tag"] == imported["role_tag"]
    assert ready["world_bounds_m"] == imported["world_bounds_m"]
    assert ready["solver_asset_registered"] is False
    assert preprocess(tmp_path, prepare) == reply
    assert publication_receipt(tmp_path, prepare) == ready
    assert len(list((tmp_path / "inputs").glob("cad-assets-*"))) == 1

    def online(root, tool, args):
        assert tool == "register_solver_asset" and args["role"] == "sample"
        assert (root / args["path"]).read_bytes() == (root / imported["asset_path"]).read_bytes()
        return dict(document_asset=dict(role=args["role"], artifact_id="mesh-1", sha256=imported["sha256"]))

    register_surface_asset(tmp_path, ready, online)
    assert ready["solver_asset_registered"] is True
    assert "solver_asset_pending_reason" not in ready
    assert register_surface_asset(tmp_path, ready, offline)["document_asset"]["artifact_id"] == "mesh-1"
    conflict = exchange.exchange(tmp_path, dict(req, scale=2))
    assert conflict["error"]["code"] == "operation_conflict"
    (tmp_path / imported["asset_path"]).write_bytes(b"corrupt")
    failure = preprocess(tmp_path, dict(prepare, operation_id=str(uuid4())))
    assert failure["error"]["code"] == "invalid_workspace_state"


def test_registration_does_not_hide_authentication_or_digest_errors(tmp_path):
    result = dict(asset_path="mesh.npz", role_tag="sample", sha256="expected")

    def denied(*args):
        raise SolverIntegrationError(403, {"code": "FORBIDDEN"})

    with pytest.raises(SolverIntegrationError, match="FORBIDDEN"):
        register_surface_asset(tmp_path, result, denied)
    with pytest.raises(CadError, match="committed surface"):
        register_surface_asset(tmp_path, result, lambda *args: {
            "document_asset": dict(role="sample", artifact_id="id", sha256="changed"),
        })
    unavailable = register_surface_asset(tmp_path, result, lambda *args: {
        "ok": False, "error": {"code": "SOLVER_SERVICE_UNAVAILABLE"},
    })
    assert unavailable["solver_asset_pending_reason"] == "SOLVER_SERVICE_UNAVAILABLE"
