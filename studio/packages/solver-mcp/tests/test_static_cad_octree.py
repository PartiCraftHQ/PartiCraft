"""End-to-end local preparation, NPZ registration and optional sealed CLI validation."""
import json
import os
from pathlib import Path
import subprocess
import sys
from time import perf_counter

import numpy as np
import pytest
from jsonschema import Draft202012Validator

from tianix_solver_mcp import integration_tools as tools, precision_cad


def _publish_vehicle(root):
    from particraft_cad.sdk import Scene, box, cylinder, loft_sections, sphere

    scene = Scene(workspace=root)
    sections = []
    for x, w, roof in [(-2350, 730, 850), (-1800, 875, 980), (-950, 925, 1360),
                       (0, 925, 1490), (1000, 920, 1270), (1650, 880, 920), (2350, 740, 755)]:
        sections.append((x, [(-w, 380), (-w, 750), (-.71*w, roof), (.71*w, roof), (w, 750), (w, 380)]))
    scene.add("body", loft_sections(sections, ruled=False))
    tire = cylinder(335, 215, center=(0, 0, 0), axis="y")
    tread = box(55, 62, 26, center=(0, 0, 346))
    for wheel, (x, y) in enumerate([(-1500, -880), (1500, -880), (-1500, 880), (1500, 880)]):
        scene.add(f"wheel_{wheel}", tire, translation_mm=(x, y, 350))
        for i in range(90):
            row, index = divmod(i, 30)
            a = 12 * index + 2 * row
            scene.add(f"tread_{wheel}_{i}", tread, translation_mm=(x, y + (row-1) * 69, 350),
                      rotation=dict(axis_direction=[0, 1, 0], angle_deg=a) if a else None)
    for side in [-1, 1]:
        scene.add(f"mirror_{side}", sphere(85), translation_mm=(675, side * 1020, 1110))
        scene.add(f"door_{side}", box(178, 48, 44), label="Door Handle",
                  translation_mm=(-425, side * 935, 885))
    scene.add("badge", cylinder(42, 10, axis="x"), translation_mm=(2350, 0, 600))
    scene.publish(export_step=False)


def _resume(root):
    from particraft_cad.sdk import Scene, cylinder

    start = perf_counter()
    scene = Scene(workspace=root, resume=True)
    for i in range(15):
        scene.add(f"sensor_{i}", cylinder(15, 12, axis="x"), translation_mm=(2350, 80*i - 560, 530))
    result = scene.publish(export_step=False)
    elapsed = perf_counter() - start
    assert len(result["instance_ids"]) == 385
    print(elapsed)


def _local_registration(root, monkeypatch):
    monkeypatch.setenv("PARTICRAFT_EDITION", "preprocessing")
    monkeypatch.setenv("PARTICRAFT_RUNTIME_ROOT", str(root))
    reference = root / "solver-reference"
    reference.mkdir()
    (reference / "reference-manifest.json").write_text('{"files":{}}', encoding="utf-8")


def _validate(root, case):
    params = case["parameters"]
    schema = Path(__file__).resolve().parents[3] / "contracts/solver_public/case.schema.json"
    Draft202012Validator(json.loads(schema.read_bytes())).validate(params)
    exe = os.environ.get("PARTICRAFT_TEST_SOLVER")
    if exe:
        native = json.loads(json.dumps(params))
        native["mpm"]["initial"]["file"] = case["prepared_parts"][0]["asset_path"]
        path = root / "case.json"
        path.write_text(json.dumps(native), encoding="utf-8")
        result = subprocess.run([exe, "validate", str(path), "--check-geometry"], cwd=root,
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr


def test_vehicle_octree(tmp_path, monkeypatch):
    pytest.importorskip("OCP")
    from particraft_cad.preprocess import _preview, load_discretization_layer_binary, publication_receipt
    from tianix_solver_mcp.discretization import show

    _publish_vehicle(tmp_path)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    child = subprocess.run([sys.executable, "-B", __file__, str(tmp_path)], env=env,
                           capture_output=True, text=True, timeout=60)
    assert child.returncode == 0, child.stderr
    _local_registration(tmp_path, monkeypatch)
    publish = float(child.stdout.strip().splitlines()[-1])
    count = 2
    start = perf_counter()
    case = tools.invoke(tmp_path, "compose_solver_case", dict(
        parts=[dict(name="car", role="deformable")], spacing_mm=40, particles_per_axis=count,
        grid_mode="octree", octree_refinement=dict(enable=True, static_only=True), validate=False))
    compose = perf_counter() - start
    assert case["ok"], case
    grid = case["parameters"]["grid"]
    assert "adapt" not in grid
    assert 4 < len(grid["refinement"]) <= 64
    part = case["prepared_parts"][0]
    assert part["octree_graded"]
    with np.load(tmp_path / part["asset_path"]) as data:
        receipt = json.loads((tmp_path / part["asset_path"]).with_name("receipt.json").read_bytes())["result"]
        assert receipt["assembly_solid_count"] == 385 and receipt["unsampled_solid_count"] == 0
        sizes = data["domain_sizes"]
        assert data["coordinate_frame"] == "world"
        np.testing.assert_allclose(data["volume"], sizes.prod(1))
        print("levels", part["octree_leaf_levels"], len(sizes), "particles", len(grid["refinement"]), "boxes")
        assert 0 in part["octree_leaf_levels"] and 2 in part["octree_leaf_levels"]
        positions = data["positions"]

        def pitch(point):
            return sizes[np.linalg.norm(positions - point, axis=1).argmin(), 0]

        assert pitch([0, 0, 1]) == pytest.approx(grid["lengths_m"][0] / grid["cells"][0] / count)
        for xyz in ([.675, 1.02, 1.11], [-.35, .95, .905], [1.5, .88, .695]):
            assert pitch(xyz) <= pitch([0, 0, 1]) / 3.99
    _validate(tmp_path, case)
    doc = dict(document_id=case["document_id"], expected_revision=2)
    view = tmp_path / ".particraft/precision-cad/view-request.json"
    view.parent.mkdir(parents=True, exist_ok=True)
    view.write_text('{"nonce":"old","show_grid":true,"show_solid_particles":true}', encoding="utf-8")
    args = dict(**doc, grid_mode="octree", spacing_mm=40, particles_per_axis=count)
    start = perf_counter()
    saved = precision_cad.invoke(tmp_path, "discretize_precision_cad_geometry", args)
    direct = perf_counter() - start
    assert saved["ok"], saved
    assert saved["preview_policy"] == "on_demand" and saved["visible_layers"] == []
    assert not view.exists()
    shown = show(tmp_path, dict(manifest_path=saved["manifest"]))
    assert shown["visible_layers"] == ["grid", "particles"]
    args["operation_id"] = saved["operation_id"]
    assert publication_receipt(tmp_path, dict(action="discretize_model", **args))["manifest"] == saved["manifest"]
    assert json.loads(view.read_bytes()) == shown["view_request"]
    reused = precision_cad.invoke(tmp_path, "discretize_precision_cad_geometry", args)
    assert reused["manifest"] == saved["manifest"] and not view.exists()
    preview = _preview(tmp_path, dict(**doc, manifest_path=saved["manifest"]))["preview"]
    assert preview["grid_kind"] == "octree" and preview["grid_edges_mm"]
    assert preview["total_particles"] == saved["particles"]["count"] > 0
    assert saved["validation"]["unsampled_solid_count"] == 0
    for layer, key in [("grid", "leaf_count"), ("particles", "total_particles")]:
        meta, payload = load_discretization_layer_binary(tmp_path, dict(**doc, manifest_path=saved["manifest"], layer=layer))
        assert meta[key] == preview[key] and meta["unit"] == "m" and payload
    print("385 solids", dict(publish=publish, compose=compose, direct=direct, leaves=preview["leaf_count"],
                             direct_particles=preview["total_particles"]))
    if os.environ.get("PARTICRAFT_CAD_BENCHMARK"):
        assert publish < 3 and compose < 6 and direct < 6


@pytest.mark.parametrize("mode", ["refinement", "particle_refinement", "static"])
def test_auto_domain_defers_particles(tmp_path, monkeypatch, mode):
    pytest.importorskip("OCP")
    from particraft_cad.sdk import Scene, box

    scene = Scene(workspace=tmp_path)
    scene.add("plate", box(800, 80, 80, origin=(100, 50, 50)))
    scene.publish(export_step=False)
    _local_registration(tmp_path, monkeypatch)
    part = dict(name="plate", role="deformable")
    grid = dict(max_level=2)
    if mode != "static":
        grid[mode] = [dict(level=2, bounds_m=[.12, .055, .055, .20, .125, .125])]
    case = tools.invoke(tmp_path, "compose_solver_case", dict(
        parts=[part], grid_mode="octree", grid_override=grid, spacing_mm=20, validate=False,
        octree_refinement=dict(static_only=True) if mode == "static" else False))
    assert case["ok"], case
    actual = case["parameters"]["grid"]
    assert "adapt" not in actual
    assert "origin_m" in actual and "cells" in actual
    prepared = case["prepared_parts"][0]
    assert prepared["particle_grid_source"] == "grid"
    if mode == "static":
        assert not actual["refinement"] and actual["max_level"] == 0
    else:
        assert prepared["octree_graded"] and 2 in prepared["octree_leaf_levels"]
        assert actual[mode] == grid[mode]
        assert 0 in prepared["octree_leaf_levels"]
    with np.load(tmp_path / prepared["asset_path"]) as data:
        assert data["volume"].sum() == pytest.approx(.8 * .08 * .08)
    _validate(tmp_path, case)


def test_hanging_face_reaches_opposite_master():
    from particraft_cad.support import particle_cells, support
    from particraft_preprocessing.octree_preview import CpuOctreeForest
    tree = CpuOctreeForest({axis: [0, 1, 2] for axis in "xyz"}, 1)
    tree.refine(tree.key == 0)
    for x, count in [(.25, 2), (.75, 1)]:
        pts = np.array([[x, .25, .25], [1.5, 1.5, 1.5]])
        stats, _ = support(tree, particle_cells(tree, pts), pts, np.arange(2), ["a", "b"], np.ones(2), {"fixed": True})
        assert stats["component_count"] == count


def test_combined_disconnection_threshold():
    from particraft_cad.errors import CadError
    from particraft_cad.support import particle_cells, support
    from particraft_preprocessing.octree_preview import CpuOctreeForest
    tree = CpuOctreeForest(dict(x=np.arange(7), y=[0,1], z=[0,1]), 0)
    pts = np.array([[.5,.5,.5], [2.5,.5,.5], [5.5,.5,.5]])
    args = tree, particle_cells(tree, pts), pts, np.arange(3), ["base","a","b"], np.array([90.,6.,4.])
    with pytest.raises(CadError, match="10.0%") as err:
        support(*args, {})
    assert err.value.details["solid_names"] == ["a", "b"]
    stats, keep = support(*args, dict(boundary=dict(walls=[dict(plane="x_max")])))
    assert keep.tolist() == [True, False, True] and stats["disconnected_volume_fraction"] == .06
    endpoints = (*args[:-1], np.array([5., 90., 5.]))
    for bc in (dict(walls=["x_sides", "y_sides", "z_min"]), dict(walls=[dict(plane="x_sides")]),
               dict(prescribed_displacements=["xmin", "xmax"])):
        assert support(*endpoints, dict(boundary=bc))[1] is None
    for kind in ("wall", "slip"):
        bc = dict(walls=["unknown", dict(plane="x_min", axes=[])], faces=[dict(plane="x_max", kind=kind)])
        assert support(*endpoints, dict(boundary=bc))[1].tolist() == [False, True, True]
    with pytest.raises(CadError, match="10.0%"):
        support(*endpoints, dict(boundary=None))


@pytest.mark.parametrize("n", [9, 16, 49])
def test_floating_cad_support(tmp_path, monkeypatch, n):
    from uuid import uuid4
    from particraft_cad.errors import CadError
    from particraft_cad.preprocess import _generate, _prepare_solver_assets
    from particraft_cad.sdk import Scene, box
    _local_registration(tmp_path, monkeypatch)
    scene = Scene(workspace=tmp_path)
    scene.add("base", box(n*10, 10, 10, origin=(0, 0, 0)))
    scene.add("fin", box(10, 10, 10, origin=(n*10+20, 0, 0)))
    doc = scene.publish(export_step=False)["document"]
    def generate(action="prepare_solver_assets", **kw):
        handler = _generate if action == "discretize_model" else _prepare_solver_assets
        return handler(tmp_path, dict(action=action, operation_id=str(uuid4()), document_id=doc["id"],
            role="deformable", expected_revision=1, particles_per_axis=2, spacing_mm=10, **kw))
    def register(asset, role):
        return tools.invoke(tmp_path, "register_solver_asset", dict(path=asset["asset_path"], role=role))["document_asset"]
    grid = dict(kind="uniform", cells=[n+3,1,1], lengths_m=[(n+3)/100,.01,.01])
    monkeypatch.setenv("PARTICRAFT_STUDIO_ROOT", str(Path(__file__).resolve().parents[3]))
    monkeypatch.setattr(tools.ReferenceClient, "solvers", lambda _: dict(solvers=[dict(revision=1, input_profiles=[dict(id="mpm.explicit")])]))
    plate = Scene("Platen", workspace=tmp_path)
    plate.add("plate", box(10, 10, 1, origin=(0, 0, 20)))
    mesh = _prepare_solver_assets(tmp_path, dict(document_id=plate.publish(export_step=False)["document"]["id"],
                                  operation_id=str(uuid4()), expected_revision=1, role="rigid"))
    rigid = register(mesh, "plate")
    platen = [dict(id="plate", mesh="asset:plate", motion=dict(kind="constant_velocity", velocity_m_s=[0,0,-1]))]
    def validate(assets, **kw):
        params = dict(schema_version="1.1", grid=grid, rigids=platen, mpm=dict(contact=dict(enabled=True), **kw),
                      loads=dict(gravity_m_s2=[0,0,-9.81]), time=dict(end_s=1))
        monkeypatch.chdir(tmp_path)
        result = tools.invoke(Path("."), "validate_solver_input", dict(parameters=params, assets=assets+[rigid]))
        if result.get("input_path"):
            assert result["ok"], result["issues"]
            result.update(json.loads(Path(result["input_path"]).read_bytes())["document"])
            result["assets"].remove(rigid)
        return result

    if n == 49:  # Separate projectile is only 2% of the scene.
        parts = [generate(feature_ids=[role], allow_analytic=False) for role in ("fin", "base")]
        refs = [register(a, r) for a, r in zip(parts, ("fin", "base"))]
        result = validate(refs, regions=[dict(kind="distribution", file="asset:fin", velocity_m_s=[10,0,0]),
                                         dict(kind="distribution", file="asset:base")])
        assert result["ok"] and result["assets"] == refs and "pruned_floating_islands" not in result
        assert [a["particle_count"] for a in parts] == [8, 392]
        return

    anchor = dict(prescribed_displacements=[dict(plane="x_max", axes=["x"])])
    original = generate(boundary=anchor)
    assert original["particle_count"] == (n+1)*8
    ref = register(original, "part")
    seed = dict(kind="distribution", file="asset:part")
    assert validate([ref], regions=[dict(seed, fixed=True)])["assets"] == [ref]
    result = validate([ref], initial=seed, material=dict(model="linear_elastic", density_kg_m3=2000))
    if n == 9:
        for action in ("discretize_model", "prepare_solver_assets"):
            with pytest.raises(CadError, match="10.0%") as err:
                generate(action)
            assert err.value.code == "major_disconnected_component"
        reply = precision_cad.invoke(tmp_path, "discretize_precision_cad_geometry", dict(
            document_id=doc["id"], expected_revision=1, spacing_mm=10, particles_per_axis=2, shape_ids=["base", "fin"]))
        assert reply["code"] == "major_disconnected_component" and reply["solid_names"] == ["fin"]
        assert not result["ok"] and result["code"] == "MAJOR_DISCONNECTED_COMPONENT"
        assert result["solid_names"] == ["inst_fin"] and "mpm.regions" in result["summary"]
        return

    assert result["ok"] and result["parameters"]["rigids"] == platen
    assert result["pruned_floating_islands"][0]["pruned_particle_count"] == 8
    filtered = Path(tools._load(tmp_path)["asset_sources"][result["assets"][0]["artifact_id"]]["path"])
    assert len(np.load(filtered.with_name("solid_owners.npy"))) == n*8
    with np.load(filtered) as data, np.load(tmp_path/original["asset_path"]) as raw:
        for field in ("positions", "domain_sizes", "volume", "mass", "particle_id"):
            assert len(data[field]) == n*8 and len(raw[field]) == (n+1)*8
    for options in ({}, dict(grid_mode="octree", max_level=2, root_spacing_mm=10,
                             refinement=[dict(level=2, bounds_m=[.18, 0, 0, .19, .01, .01])])):
        report = generate("discretize_model", **options)
        pruned = report["pruned_floating_islands"]
        assert pruned["solid_names"] == ["inst_fin"] and pruned["pruned_volume_fraction"] == pytest.approx(1/17)
        assert pruned["pruned_particle_count"] == (512 if options else 8)
        folder = (tmp_path/report["manifest"]).parent
        assert json.loads((folder/"manifest.json").read_bytes())["pruned_floating_islands"] == pruned
        assert len(np.load(folder/"positions.npy")) == len(np.load(folder/"cell_ids.npy")) == report["particles"]["count"]
        assert np.load(folder/"occupancy_counts.npy").sum() == report["particles"]["count"]
        assert np.load(folder/"volumes.npy").sum() == pytest.approx(n*1e-6)
        asset = generate()
        assert asset["particle_count"] == n*8 and asset["pruned_floating_islands"]["pruned_particle_count"] == 8


if __name__ == "__main__":
    _resume(Path(sys.argv[1]))
