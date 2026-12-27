"""Midpoint ownership is separate from strict BRep queries and rigid contact."""
from uuid import uuid4

import numpy as np
import pytest
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Pnt

from particraft_cad import assembly_particles as ap, preprocess as cad, service


def box(x, y, z, dx, dy, dz):
    return BRepPrimAPI_MakeBox(gp_Pnt(x, y, z), dx, dy, dz).Shape()


def lattice():
    return (np.indices((4, 6, 4)).reshape(3, -1).T + [-1, -1.5, .5]) / 1000


def test_incident_owners_seams_duplicates_and_chunks():
    p = lattice()
    x, y, _ = p.T * 1000
    wall = box(0, 0, 0, 1, 4, 4)
    left = box(-1, 0, 0, 1, 4, 4)
    base = box(-1.5, -2, 0, 4, 2, 4)
    rib = (x == 0) & (y > 0)
    for parts, expected in [
        ([wall], rib), ([wall, wall], rib),
        ([wall, left], rib | ((x == -1) & (y > 0))),
        ([base, wall], rib | (y < 0)),
        ([BRepAlgoAPI_Fuse(base, wall).Shape()], rib | (y < 0)),
    ]:
        for order in (parts, parts[::-1]):
            sel = ap.WorldSelection(order)
            for ix in np.array_split(np.arange(len(p))[::-1], 7):
                np.testing.assert_array_equal(sel.particle_mask(p[ix], .001), expected[ix])
            assert sel.diagnostics()["unsampled_solid_count"] == sel.on_unresolved == 0
    seam = ap.WorldSelection([wall, left])
    assert seam.particle_mask(p[rib], .001).all()
    assert seam.diagnostics()["boundary_only_solid_indices"] == [0, 1]
    assert seam.sampled == {0, 1} and seam.exterior_on == 0
    assert not ap.WorldSelection([wall]).classify(p).any()


def test_coverage_accumulates_actual_owners_across_blocks():
    sel = ap.WorldSelection([box(x, 0, 0, 1, 1, 1) for x in (0, 2, 4, 6)])
    # Lower faces owned, upper face rejected, last solid has no candidate.
    points = np.array([[x, .5, .5] for x in (0, 2, 5)]) / 1000
    np.testing.assert_array_equal(sel.particle_mask(points, .001), [True, True, False])
    assert sel.diagnostics()["boundary_only_solid_indices"] == [0, 1]
    assert sel.particle_mask(np.array([[.0005] * 3]), .001).all()
    d = sel.diagnostics()
    assert d["unsampled_solid_indices"] == [2, 3]
    assert d["no_candidate_solid_indices"] == [3]
    assert d["boundary_only_solid_indices"] == [1]
    assert d["no_strict_interior_solid_indices"] == [1, 2, 3]


def test_shell_and_anisotropic_widths():
    shell = BRepAlgoAPI_Cut(box(-3, -3, -3, 6, 6, 6), box(-2, -2, -2, 4, 4, 4)).Shape()
    p = np.indices((7, 7, 7)).reshape(3, -1).T - 3
    outer, inner = [((p >= -r) & (p < r)).all(1) for r in (3, 2)]
    np.testing.assert_array_equal(ap.WorldSelection([shell]).particle_mask(p / 1000, .001), outer & ~inner)
    w = np.array([2., 1., 1.])
    sel = ap.WorldSelection([box(0, 0, 0, 2, 4, 4)])
    assert sel.particle_mask(lattice() * w, w / 1000).sum() == 16


def test_probe_guard_and_cancellation(monkeypatch):
    sel = ap.WorldSelection([box(0, 0, 0, 1, 4, 4)])
    p = np.array([[0., 0., .001]])
    assert not sel.particle_mask(p, 1e-10)[0]
    assert sel.on_unresolved == 1 and not sel.sampled
    assert sel.sampling_warnings(0)[0]["severity"] == "warning"

    def stop():
        raise ap.CadError("cad_cancelled", "cancel")

    original = ap._boundary_owners

    def cancel_probe(*args):
        monkeypatch.setattr(ap, "check_cad_wait", stop)
        return original(*args)

    monkeypatch.setattr(ap, "_boundary_owners", cancel_probe)
    np.testing.assert_array_equal(sel.particle_mask(p + [.0005, .0005, 0], .001), [True])
    with pytest.raises(ap.CadError, match="cancel"):
        sel.particle_mask(p, .001)


def test_rib_publishers_and_replay(tmp_path, monkeypatch):
    shape = BRepAlgoAPI_Fuse(box(-1.5, -2, 0, 4, 2, 4), box(0, 0, 0, 1, 4, 4)).Shape()
    info = dict(model_type=service.FEATURE_MODEL_TYPE, parameters=dict(features=[]))
    monkeypatch.setattr(service, "document_snapshot", lambda *args: (info, shape, {}))
    monkeypatch.setattr(service, "document_shape", lambda *args: ({}, shape))
    req = dict(document_id=str(uuid4()), expected_revision=1, role="deformable", assembly=[],
               spacing_mm=1, particles_per_axis=1, allow_analytic=False, density_kg_m3=1100)
    p = lattice()
    expected = p[(p[:, 1] < 0) | (p[:, 0] == 0)]
    for publish, action in [(cad._generate, "discretize_model"),
                            (cad._prepare_solver_assets, "prepare_solver_assets")]:
        args = dict(req, operation_id=str(uuid4()), action=action)
        out = publish(tmp_path, args.copy())
        assert publish(tmp_path, args.copy()) == out
        if "manifest" in out:
            folder = (tmp_path / out["manifest"]).parent
            points, sizes, volumes = [np.load(folder / (name + ".npy"))
                                      for name in ("positions", "sizes", "volumes")]
            diag = out["validation"]
        else:
            with np.load(tmp_path / out["asset_path"]) as data:
                points, sizes, volumes = data["positions"], data["domain_sizes"], data["volume"]
                np.testing.assert_array_equal(data["mass"], volumes * 1100)
            diag = out
        assert diag["sampling_basis"] == "assigned_before_rigid_exclusion"
        assert diag["boundary_only_solid_count"] == diag["no_strict_interior_solid_count"] == 0
        warnings = diag["warnings"] if "manifest" in out else out["discretization_guide"]["warnings"]
        assert any(w["code"] == "THIN_LAYER_LOW_RESOLUTION" and w["severity"] == "warning" for w in warnings)
        assert (diag["exterior_on_count"], diag["owned_on_count"], diag["unresolved_on_count"]) == (32, 16, 0)
        np.testing.assert_array_equal(volumes, sizes.prod(1))
        np.testing.assert_allclose(sizes, .001, rtol=1e-12)
        np.testing.assert_allclose(points[np.lexsort(points.round(10).T)],
                                   expected[np.lexsort(expected.T)], atol=1e-15, rtol=0)


def test_tangent_tie_and_only_positive_side_sources():
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Ax1, gp_Dir, gp_Trsf

    # Rotate local +Y into the first probe direction. The X flip has -X
    # in local coordinates, hence enters the negative box only.
    tr = gp_Trsf()
    tr.SetRotation(gp_Ax1(gp_Pnt(), gp_Dir(0, 0, 1)), -np.arctan(1 / np.sqrt(2)))
    shape = BRepBuilderAPI_Transform(box(0, -2, 0, 1, 4, 4), tr, True).Shape()
    p = np.array([[0., 0., .002]])
    sel = ap.WorldSelection([shape])
    assert not sel.particle_mask(p, .001)[0] and sel.on_unresolved == 0

    # A common exterior edge is not an interior seam. Only the positive
    # quadrant contributes, even though both solids touch the midpoint.
    for parts, owner in [([box(-1, 0, 0, 1, 4, 4), box(0, 0, 0, 1, 4, 4)], 1),
                         ([box(0, 0, 0, 1, 4, 4), box(-1, 0, 0, 1, 4, 4)], 0)]:
        sel = ap.WorldSelection(parts)
        assert sel.particle_mask(p, .001)[0] and sel.sampled == {owner}
        assert sel.exterior_on == sel.on_owned == 1


def test_local_width_callback_across_chunks(tmp_path):
    from particraft_preprocessing.generate import generate_discretization

    def classify(points, sizes):
        np.testing.assert_allclose(sizes[:, 0], np.where(points[:, 0] < .002, .001, .0005))
        np.testing.assert_allclose(sizes[:, 1:], [[.001, .002]] * len(points))
        return points[:, 0] < .0025

    axes = dict(x=[0., .002, .003], y=[0., .001], z=[0., .002])
    generate_discretization(tmp_path, axes, classify, source={}, particles_per_axis=(2, 1, 1),
                            chunk_size=3, classifier_uses_sizes=True)
    np.testing.assert_array_equal(np.load(tmp_path / "cell_ids.npy"), [0, 0, 1])
    np.testing.assert_allclose(np.load(tmp_path / "volumes.npy"), [2e-9, 2e-9, 1e-9])


@pytest.mark.parametrize("cylinder", [False, True])
def test_smooth_tangent_complements(cylinder):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeSphere

    def make(r):
        return (BRepPrimAPI_MakeCylinder(r, 4.) if cylinder else BRepPrimAPI_MakeSphere(r)).Shape()

    core = make(3.)
    shell = BRepAlgoAPI_Cut(make(5.), core).Shape()
    p = np.array([[np.sqrt(2), -1., 0.], [-np.sqrt(2), 1., 0.]]) * np.sqrt(3)
    if cylinder:
        p[:, 2] = 2.
    for solid, expected in [(core, [True, False]), (shell, [False, True])]:
        sel = ap.WorldSelection([solid])
        np.testing.assert_array_equal(sel.particle_mask(p * .001, [.0001, .002, .003]), expected)
        assert not sel.on_unresolved


def test_axis_wall_keeps_one_connected_layer():
    p = np.indices((2, 5, 4)).reshape(3, -1).T + [0., 0., .5]
    sel = ap.WorldSelection([box(0, 0, 0, 1, 4, 4)])
    np.testing.assert_array_equal(sel.particle_mask(p * .001, .001), (p[:, 0] == 0) & (p[:, 1] < 4))
    assert sel.exterior_on == 40 and sel.on_owned == 16 and not sel.on_unresolved


def test_true_edge_tangency_is_not_a_second_direction_vote():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder

    sector = BRepPrimAPI_MakeCylinder(2., 1., np.arctan(np.sqrt(2))).Shape()
    sel = ap.WorldSelection([sector])
    p = np.array([[0., 0., .0005]])
    assert not sel.particle_mask(p, .001)[0]
    assert sel.on_unresolved == 1 and not sel.sampled


def test_probe_does_not_cross_thin_wall_or_hide_errors(monkeypatch):
    from OCP.Precision import Precision

    p = np.array([[0., 0., .0005]])
    sel = ap.WorldSelection([box(0, 0, 0, 16 * Precision.Confusion_s(), 1, 1)])
    assert not sel.particle_mask(p, .001)[0]
    assert sel.on_unresolved == 1

    def fail(*args):
        raise RuntimeError("unexpected failure")

    monkeypatch.setattr(ap, "_incident_side", fail)
    with pytest.raises(RuntimeError, match="unexpected failure"):
        sel.particle_mask(p, .001)


@pytest.mark.parametrize("width, warn", [(.6, True), (1.2, True), (1.8, False)])
def test_isolated_wall_publishers(tmp_path, monkeypatch, width, warn):
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    # Anchors fix the same lattice for both walls. Only the wider walls also own 12 IN.
    shape = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(shape)
    for part in (box(0, 0, 0, width, 10 / 3, 4), box(-5.5, -5, 0, 1, 1, 1), box(4.5, 4, 3, 1, 1, 1)):
        builder.Add(shape, part)
    info = dict(model_type=service.FEATURE_MODEL_TYPE, parameters=dict(features=[]))
    monkeypatch.setattr(service, "document_snapshot", lambda *args: (info, shape, {}))
    monkeypatch.setattr(service, "document_shape", lambda *args: ({}, shape))
    req = dict(document_id=str(uuid4()), expected_revision=1, role="deformable", assembly=[],
               spacing_mm=1, particles_per_axis=1, allow_analytic=False, density_kg_m3=1100)
    for publish, action in [(cad._generate, "discretize_model"),
                            (cad._prepare_solver_assets, "prepare_solver_assets")]:
        out = publish(tmp_path, dict(req, operation_id=str(uuid4()), action=action))
        diag = out.get("validation", out)
        assert diag["exterior_on_count"] == diag["owned_on_count"] == 12
        assert diag["unsampled_solid_count"] == 0
        assert diag["boundary_only_solid_indices"] == ([0] if width < 1 else [])
        assert diag["no_strict_interior_solid_count"] == int(width < 1)
        warnings = out.get("discretization_guide", diag).get("warnings", [])
        local = [w for w in warnings if "particles_per_axis" in w["message"]]
        assert len(local) == int(warn)
        if warn:
            if width >= 1:
                assert "50%" in local[0]["message"]
            assert local[0]["code"] == "THIN_LAYER_LOW_RESOLUTION" and local[0]["severity"] == "warning"


def test_local_volume_uses_actual_widths_and_only_separated_solids():
    wall = box(0, 0, 0, 1.2, 10 / 3, 4)
    far = box(5, 0, 0, 1, 1, 1)
    points = (np.indices((2, 3, 4)).reshape(3, -1).T + [0, .5, .5]) / 1000
    for parts, warn in [([far, wall], True), ([wall, wall, far], False),
                        ([wall, box(1.1, 0, 0, 1, 1, 1), far], False)]:
        for scaled in (False, True):
            sel = ap.WorldSelection(parts)
            widths = np.full_like(points, .001)
            if scaled:
                widths[points[:, 0] == 0, 0] /= 3  # 12 + 4 mm³
            for ix in np.array_split(np.arange(len(points))[::-1], 5):
                assert sel.particle_mask(points[ix], widths[ix]).all()
            # Include the isolated control solid so this test measures volume error alone.
            assert sel.particle_mask(np.array([[.0055, .0005, .0005]]), np.full(3, .001)).all()
            if len(parts) == 3 and parts[1] is not wall:
                assert sel.particle_mask(np.array([[.0016, .0005, .0005]]), np.full(3, .001)).all()
            count = len(points) + 1 + int(len(parts) == 3 and parts[1] is not wall)
            assert not sel.sampling_warnings(count)
            assert bool(sel.sampling_warnings(count, complete=True)) == (warn and not scaled)


@pytest.mark.parametrize("sign", [-1, 1])
@pytest.mark.parametrize("offset", [-1e-12, 0., 1e-12])
def test_isolated_volume_threshold_across_chunks_and_scales(sign, offset):
    points = np.vstack((np.indices((2, 3, 4)).reshape(3, -1).T + [0, .5, .5],
                        [-5, -4.5, .5], [5, 4.5, 3.5]))
    for scale in (.125, 1., 128.):
        parts = [box(*(scale * np.array(dims))) for dims in (
            (0, 0, 0, 1.4400000000000002, 10 / 3, 4),
            (-5.5, -5, 0, 1, 1, 1), (4.5, 4, 3, 1, 1, 1))]
        q = points * (.001 * scale)
        widths = np.full_like(q, .001 * scale)
        widths[:-2, 0] *= (1 + sign * (.25 + offset)) / 1.25
        for chunks in (1, 2, 5, 13, 26):
            sel = ap.WorldSelection(parts)
            for ix in np.array_split(np.arange(len(q)), chunks):
                assert sel.particle_mask(q[ix], widths[ix]).all()
            warnings = sel.sampling_warnings(len(q), complete=True)
            assert bool(warnings) == (offset >= 0)
            if warnings:
                assert "25%" in warnings[0]["message"]


def test_thin_solid_missed_after_refinement(tmp_path, monkeypatch):
    # Both pitches divide the same 680 mm domain exactly.
    parts = [box(0, 0, 0, 120, 160, 160), box(165, 0, 0, 18, 160, 160),
             box(560, 520, 520, 120, 160, 160)]
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    shape = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(shape)
    for part in parts:
        builder.Add(shape, part)
    info = dict(model_type=service.FEATURE_MODEL_TYPE, parameters=dict(features=[]))
    monkeypatch.setattr(service, "document_snapshot", lambda *args: (info, shape, {}))
    for pitch, expected in ((40, 16), (34, 0)):
        sel = ap.WorldSelection(parts)
        points = (np.indices((680 // pitch,) * 3).reshape(3, -1).T + .5) * pitch
        mask = sel.particle_mask(points / 1000, np.full(3, pitch / 1000))
        assert ((points[mask, 0] >= 165) & (points[mask, 0] <= 183)).sum() == expected
        out = cad._prepare_solver_assets(tmp_path, dict(
            document_id=str(uuid4()), expected_revision=1, operation_id=str(uuid4()),
            action="prepare_solver_assets", role="deformable", assembly=[], spacing_mm=pitch,
            particles_per_axis=1, allow_analytic=False, density_kg_m3=1100))
        assert out["particle_count"] == mask.sum()
        if not expected:
            assert any("漏采 1" in w["message"] for w in out["discretization_guide"]["warnings"])
            assert sel.diagnostics()["unsampled_solid_indices"] == [1]
            for complete in (True, False):
                message = sel.sampling_warnings(mask.sum(), complete=complete)[0]["message"]
                assert all(x in message for x in ("漏采 1", "索引 [1]", "460800", "18 mm", "34 mm"))


def test_boundary_only_solid_warns():
    sel = ap.WorldSelection([box(0, 0, 0, 1, 1, 1), box(5, 0, 0, 1, 1, 1)])
    assert sel.particle_mask(np.array([[0, .5, .5], [5.5, .5, .5]]) / 1000, np.full(3, .001)).all()
    assert "仅边界命中 1" in sel.sampling_warnings(2)[0]["message"]


def test_default_deflection_ignores_rigid_placement(monkeypatch):
    from OCP import BRepMesh
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax1, gp_Dir, gp_Trsf
    from OCP.TopLoc import TopLoc_Location

    shape = BRepPrimAPI_MakeCylinder(10, 90).Shape()
    transform = gp_Trsf()
    transform.SetRotation(gp_Ax1(gp_Pnt(), gp_Dir(1, 2, 3)), .73)
    placed = shape.Moved(TopLoc_Location(transform))
    mesh = BRepMesh.BRepMesh_IncrementalMesh
    values = []

    def capture(solid, linear, *args):
        values.append(linear)
        return mesh(solid, linear, *args)

    monkeypatch.setattr(BRepMesh, "BRepMesh_IncrementalMesh", capture)
    for solid in (shape, placed):
        assert cad._tessellate_solid_m(solid)["is_closed"]
    cad._tessellate_solid_m(placed, deflection_mm=.12)
    assert values == pytest.approx([np.linalg.norm([20, 20, 90]) * .004] * 2 + [.12])
