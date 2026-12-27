from uuid import uuid4

import numpy as np
import pytest
from OCP.BRepCheck import BRepCheck_Analyzer

from particraft_cad import assembly_particles as ap, geometry, model, preprocess as cad, service
from particraft_cad.errors import CadError
from particraft_cad.sdk import (Scene, box, cylinder, project_point_to_shape, project_points_to_shape,
                               sphere, sweep, sweep_profile)


@pytest.mark.parametrize("transition,smooth", [("transformed", True), ("right", False), ("round", False)])
def test_section_frame_and_bends(transition, smooth):
    assert sweep is sweep_profile
    profile = [(-1, -1), (1, -1), (1, 1), (-1, 1)]
    shape = sweep(profile, [(10, 20, 30), (10, 20, 55), (23, 20, 65)], smooth_spine=smooth, transition=transition)
    assert BRepCheck_Analyzer(shape).IsValid()
    assert shape.Volume() > 100
    with pytest.raises(CadError, match="transition"):
        sweep(profile, [(10, 20, 30), (10, 20, 55)], transition="bad")


def test_forward_intersection_fallback_and_outward_normals():
    target = sphere(10, center=(15, 0, 0))
    points, normals = project_points_to_shape([(15, 0, 30), (15, 0, -25)], target,
                                               direction=(0, 0, -1), return_normals=True)
    np.testing.assert_allclose(points, [(15, 0, 10), (15, 0, -10)], atol=1e-7)
    np.testing.assert_allclose(normals, [(0, 0, 1), (0, 0, -1)], atol=1e-7)
    point, normal = project_point_to_shape((1, 5, 5), box(10, 10, 10), return_normals=True)
    assert point == pytest.approx((0, 5, 5))
    assert normal == pytest.approx((-1, 0, 0))
    assert project_point_to_shape((25, 12, 5), box(10, 10, 10)) == pytest.approx((10, 10, 5))


def test_resumed_profiles_and_placed_brep(tmp_path, monkeypatch):
    scene = Scene(workspace=tmp_path)
    scene.add("mount", box(4, 10, 8), translation_mm=(15, 0, 0))
    scene.add("mirror", source="mount", translation_mm=(50, 0, 0),
              rotation=dict(axis_direction=[0, 0, 1], angle_deg=90))
    assert scene.get_shape("mirror").Volume() == pytest.approx(320)
    scene.publish(export_step=False)
    model._read_profile.cache_clear()
    monkeypatch.setattr(geometry, "_base_profile", lambda *_: pytest.fail("expected a persisted profile"))
    monkeypatch.setattr(model, "BRepCheck_Analyzer", lambda *_: pytest.fail("repeated validity check"))
    resumed = Scene(workspace=tmp_path, resume=True)
    for part, x in [("mount", 15), ("inst_mount", 15), ("mirror", 40)]:
        point = project_point_to_shape((0, 2, 3), resumed.get_shape(part), direction="x")
        assert point == pytest.approx((x, 2, 3))
    with pytest.raises(CadError):
        resumed.get_shape("missing")
    receipt = resumed.publish(export_step=False)
    doc = service.dispatch(tmp_path, dict(action="get_document", document_id=receipt["document"]["id"]))
    mirror = doc["result"]["entities"][1]
    assert mirror["centroid_mm"] == pytest.approx([45, 2, 4])
    assert mirror["bounds_mm"]["min"] == pytest.approx([40, 0, 0], abs=1e-7)
    assert mirror["volume_mm3"] == pytest.approx(320)


def test_mesh_band_keeps_exact_boundary_and_reuses_prototype(monkeypatch):
    shape = cylinder(10, 20)
    other = shape.Moved(model_location([50, 0, 0]))
    seen = []
    mesh = cad._tessellate_solid_m

    def observe(*args):
        seen.append(1)
        return mesh(*args)

    monkeypatch.setattr(cad, "_tessellate_solid_m", observe)
    selection = ap.WorldSelection([shape, other])
    xyz = np.random.default_rng(1).uniform([-10, -10, 0], [10, 10, 20], (300, 3))
    xyz[:5] = [[10, 0, 10], [-10, 0, 10], [0, 0, 10], [0, 0, 20], [9.999, 0, 10]]
    pts = np.vstack([xyz, xyz + [50, 0, 0]]) * .001
    widths = np.broadcast_to([.001]*3, pts.shape)
    inside = selection.particle_mask(pts, widths)
    assert seen == [1]
    assert selection.exterior_on == 6
    assert inside[:5].tolist() == [False, True, True, False, True]
    np.testing.assert_array_equal(inside[:300], inside[300:])
    monkeypatch.setattr(cad, "_tessellate_solid_m", lambda *_: {"is_closed": False})
    np.testing.assert_array_equal(ap.WorldSelection([shape, other]).particle_mask(pts, widths), inside)


def model_location(offset):
    from OCP.TopLoc import TopLoc_Location
    return TopLoc_Location(model.placement_transform(dict(translation_mm=offset)))


def test_clustered_union_skips_separated_instances(monkeypatch):
    first = box(10, 10, 10)
    shapes = [first.Moved(model_location([x, 0, 0])) for x in [0, 5, 12, 40, 60, 80]]
    calls, original = [], ap._batch_fuse

    def observe(parts):
        calls.append(len(parts))
        return original(parts)

    monkeypatch.setattr(ap, "_batch_fuse", observe)
    result = cad._closed_union(shapes)
    assert calls == [3]
    assert len(list(ap._solids(result))) == 4
    assert cad._volume(result) == pytest.approx(5200)


def test_leaf_fields_volume_and_publication_identity(tmp_path):
    scene = Scene(workspace=tmp_path)
    scene.add("main", box(256, 64, 64))
    doc = scene.publish(export_step=False)["document"]
    req = dict(action="discretize_model", operation_id=str(uuid4()), document_id=doc["id"],
               expected_revision=1, spacing_mm=32, particles_per_axis=2)
    first = cad._generate(tmp_path, req)
    assert cad._generate(tmp_path, dict(req, grid_mode="uniform")) == first
    opts = dict(req, operation_id=str(uuid4()), grid_mode="octree", max_level=2,
                refinement=[dict(level=2, bounds_m=[0, 0, 0, .025, .025, .025])])
    saved = cad._generate(tmp_path, opts)
    assert cad.publication_receipt(tmp_path, opts) == saved
    with pytest.raises(CadError, match="operation|already"):
        cad._generate(tmp_path, dict(opts, max_level=3))
    path = (tmp_path / saved["manifest"]).parent
    cells = np.load(path / "cell_ids.npy")
    volumes = np.load(path / "volumes.npy")
    leaves = np.load(path / "leaf_size.npy")
    assert set(np.load(path / "leaf_level.npy")) == {0, 1, 2}
    np.testing.assert_allclose(volumes, leaves[cells].prod(1) / 8)
    assert volumes.sum() == pytest.approx(.256 * .064 * .064)
    assert saved["validation"]["volume_relative_error"] < 1e-9


def test_sparse_root_bricks_preserve_gaps_and_levels():
    axes = [np.arange(5.)] * 3
    marked = {(0, 0, 0): (2, 4), (1, 0, 0): (2, 3), (3, 0, 0): (2, 2), (0, 1, 0): (1, 20)}
    boxes = cad._root_bricks(marked, axes, 2)
    assert boxes == [dict(level=2, bounds_m=[0, 0, 0, 2, 1, 1]), dict(level=2, bounds_m=[3, 0, 0, 4, 1, 1])]


def test_octree_pitch_and_explicit_disable(tmp_path):
    scene = Scene(workspace=tmp_path)
    scene.add("part", box(970, 100, 80))
    doc = scene.publish(export_step=False)["document"]
    req = dict(action="discretize_model", document_id=doc["id"], expected_revision=1, spacing_mm=60, grid_mode="octree")
    for extra, pitch, level in [({}, .24, 2), (dict(octree_refinement=False, root_spacing_mm=120), .12, 0)]:
        saved = cad._generate(tmp_path, dict(req, operation_id=str(uuid4()), **extra))
        nodes = np.load((tmp_path / saved["manifest"]).parent / "x_nodes.npy")
        np.testing.assert_allclose(np.diff(nodes), pitch)
        assert saved["grid"]["max_level"] == level
        assert bool(saved["grid"]["refinement"]) == bool(level)
