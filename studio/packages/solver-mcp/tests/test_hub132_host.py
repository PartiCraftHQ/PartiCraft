import hashlib
from types import SimpleNamespace

import numpy as np
import pytest

from tianix_solver_mcp import input_preview, integration_tools as tools, precision_cad, studio_tool_contracts


@pytest.mark.parametrize("kind", ["uniform", "octree"])
def test_utm_precision(tmp_path, kind):
    lo = np.array([520000., 3100000., 120.])
    grid = dict(origin_m=lo.tolist(), lengths_m=[.4]*3, cells=[4]*3, kind=kind, max_level=0)
    params = dict(grid=grid, fluid=dict(initial=dict(kind="box", npp_cell=1, bounds_m=[*lo, *(lo+.4)])))
    path, manifest = input_preview._unified_preview(tmp_path, params, "valid", "")
    assert manifest["origin_offset_m"] == manifest["particles"]["origin_offset_m"] == lo.tolist()
    from particraft_cad import preprocess
    for layer in ("grid", "particles"):
        meta, packet = preprocess.load_discretization_layer_binary(
            tmp_path, dict(document_id=preprocess.SOLVER_INPUT_DOCUMENT_ID, manifest_path=str(path), layer=layer))
        assert meta["origin_offset_m"] == lo.tolist()
        assert max(abs(np.frombuffer(packet, dtype="<f4", count=64*3))) < .5
    pts = np.load(path.parent / "positions.npy")
    np.testing.assert_allclose(np.unique(pts[:, 1]), [.05, .15, .25, .35], atol=1e-7)
    if kind == "octree":
        assert manifest["grid"]["origin_offset_m"] == lo.tolist()
        lower = np.load(path.parent / "octree_leaf_lower.npy")
        np.testing.assert_allclose(np.unique(lower[:, 1]), [0, .1, .2, .3], atol=1e-7)


@pytest.mark.parametrize("mode,count", [("auto", 56), ("closed", 56), ("solid", 56), ("open", 64)])
def test_npz_box_exclusion(tmp_path, mode, count):
    v, t = input_preview._box_mesh([.25]*3, [.75]*3)
    np.savez(tmp_path / "box.npz", vertices=v, triangles=t)
    params = dict(grid=dict(kind="uniform", cells=[4]*3, lengths_m=[1.]*3),
                  fluid=dict(initial=dict(kind="box", npp_cell=1, bounds_m=[0]*3+[1]*3)),
                  rigids=[dict(mesh="box.npz", surface_mode=mode)])
    path, manifest = input_preview._unified_preview(tmp_path, params, "valid", "")
    assert manifest["origin_offset_m"] == [0.]*3
    assert len(np.load(path.parent / "positions.npy")) == count


def test_filter_and_density(monkeypatch):
    monkeypatch.setattr(precision_cad, "independent", lambda: True)
    monkeypatch.setenv("PARTICRAFT_UNIFIED_SOLVER", "1")
    keep = ["run_project_python", "get_workflow", "compose_solver_case", "get_solver_results", "plot_result_curve"]
    old = ["import_geometry", "import_native_geometry", "create_model", "read_model_receipt", "create_fem_model"]
    assert [x[0] for x in studio_tool_contracts.unified_discovery([(n, "", {}) for n in keep + old])] == keep
    material = dict(density_kg_m3=7800)
    case = dict(mpm=dict(regions=[dict(material=material, impermeable=True), dict(material=material)]),
                fluid={}, rigids=[{}])
    assert [w["path"] for w in tools.evaluate_modeling_guardrails(case)] == ["mpm.regions[1].material.density_kg_m3"]
    assert not tools.evaluate_modeling_guardrails(dict(case, coupling=dict(impermeable=True)))


def test_asset_reuse(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "_save", lambda *_: None)
    monkeypatch.setattr(tools.engineering, "reconcile", lambda *_: None)
    state = {}
    def upload(path, **kwargs):
        return dict(artifact_id=str(len(state.get("assets", {}))), role=kwargs["role"],
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    client = SimpleNamespace(upload_artifact=upload)
    (tmp_path / "a.npz").write_bytes(b"mesh")
    for role in ("one", "one", "two"):
        tools._register_solver_asset(tmp_path, client, state, dict(path="a.npz", role=role))
    assert len(state["assets"]) == 2


def test_mesh_mcp_registers_surface(tmp_path, monkeypatch):
    path = tmp_path / "地形.obj"
    path.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3")
    def register(root, name, args):
        assert name == "register_solver_asset" and (root / args["path"]).is_file()
        return dict(document_asset=dict(role=args["role"], artifact_id="surface"))
    monkeypatch.setattr(tools, "invoke", register)
    result = precision_cad.invoke(tmp_path, "import_precision_cad_geometry",
                                  dict(source_path=path.name, unit="m", role_tag="terrain"))
    assert result["document_asset"]["role"] == "terrain"
    assert result["unified_case_snippet"]["rigids"][0]["mesh"] == "asset:terrain"


def test_utm_rigid_binary_precision(tmp_path):
    from particraft_cad import preprocess

    origin = np.array([520000., 3100000.03125, 120.])
    corner = np.array([520012.345, 3100004.567, 121.89])
    vertices, faces = input_preview._box_mesh(corner, corner + .1)
    np.savez(tmp_path / "body.npz", vertices=vertices, triangles=faces)
    grid = dict(kind="uniform", origin_m=origin.tolist(), cells=[4]*3, lengths_m=[16., 8., 4.])
    params = dict(grid=grid, rigids=[dict(mesh="body.npz", surface_mode="closed")])
    path, manifest = input_preview._unified_preview(tmp_path, params, "valid", "")
    assert manifest["rigids"][0]["origin_offset_m"] == manifest["origin_offset_m"] == origin.tolist()
    local = np.load(path.parent / "rigid_0_vertices.npy")
    assert local.dtype == np.dtype("<f4")
    assert np.max(np.abs(local + origin - vertices)) < 1e-5
    meta, packet = preprocess.load_discretization_layer_binary(
        tmp_path, dict(document_id=preprocess.SOLVER_INPUT_DOCUMENT_ID, manifest_path=str(path), layer="rigids"))
    assert meta["origin_offset_m"] == origin.tolist()
    np.testing.assert_array_equal(np.frombuffer(packet, dtype="<f4", count=local.size).reshape(-1, 3), local)
