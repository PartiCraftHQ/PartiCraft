import math
from uuid import uuid4

import numpy as np
import pytest
from OCP.BRep import BRep_Builder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeSphere
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS_Compound

from particraft_cad import assembly_particles as ap, preprocess as cad, service


def box(x=0, y=0, z=0, size=10):
    return BRepPrimAPI_MakeBox(gp_Pnt(x, y, z), size, size, size).Shape()


def compound(shapes):
    builder = BRep_Builder()
    shape = TopoDS_Compound()
    builder.MakeCompound(shape)
    for item in shapes:
        builder.Add(shape, item)
    return shape


def test_seams_hole_duplicates_and_pose():
    hollow = BRepAlgoAPI_Cut(box(), box(2, 2, 2, 6)).Shape()
    tr = gp_Trsf()
    tr.SetTranslation(gp_Vec(10, 0, 0))
    moved = box().Moved(TopLoc_Location(tr))
    xyz = np.array([[x, y, 5] for y in (0, 1, 5, 10) for x in np.arange(-1, 22, .25)]) / 1000
    for solids in ([hollow, moved], [box(), box(), box(4)], [box(), box(2, 2, 2, 5)]):
        reference = cad._brep_classify_points_m(cad._closed_union(compound(solids)), xyz)
        actual, _ = ap.classify(solids, xyz)
        np.testing.assert_array_equal(actual, reference)


def test_incomplete_line_and_cancellation(monkeypatch):
    xyz = np.array([[x, 5, 5] for x in range(11)]) / 1000
    solid = box()
    monkeypatch.setattr(ap, "_intervals", lambda *args: None)
    np.testing.assert_array_equal(ap.classify([solid], xyz)[0], [False] + [True]*9 + [False])
    error = cad.CadError("cad_cancelled", "cancel")
    def cancel(*args):
        raise error
    monkeypatch.setattr(ap.WorldSelection, "classify", cancel)
    with pytest.raises(cad.CadError) as exc:
        cad._classify_solid_points_m(solid, xyz)
    assert exc.value is error
    monkeypatch.setenv("PARTICRAFT_CAD_DEADLINE", "0")
    for classify, shape in [(ap.classify, [solid]), (cad._brep_classify_points_m, solid)]:
        with pytest.raises(cad.CadError) as exc:
            classify(shape, xyz)
        assert exc.value.code == "cad_cancelled"


def export(tmp_path, monkeypatch, shapes, **options):
    info = {"model_type": service.FEATURE_MODEL_TYPE, "parameters": {"features": []}}
    monkeypatch.setattr(service, "document_snapshot", lambda *args: (info, None, shapes))
    return cad._prepare_solver_assets(tmp_path, dict(
        document_id=str(uuid4()), operation_id=str(uuid4()), expected_revision=1,
        role="deformable", feature_ids=list(shapes), allow_analytic=False, fixed=options.get("fixed", False),
        spacing_mm=4, particles_per_axis=2, assembly=options.get("assembly", []), density_kg_m3=7850,
    ))


def test_small_near_tangent_keeps_exact_volume(tmp_path, monkeypatch):
    cylinder = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, -20), gp_Dir(0, 0, 1)), 10, 40).Shape()
    sphere = BRepPrimAPI_MakeSphere(gp_Pnt(19.999*math.cos(4.92), 19.999*math.sin(4.92), 0), 10).Shape()
    receipt = export(tmp_path, monkeypatch, {"scene": compound([cylinder, sphere])})
    # Original 40 mm height fits exactly ten cells. A Fuse used to inflate
    # both ends by 1e-7 mm and add an eleventh cell before mesh sampling.
    axes = [np.linspace(lo, hi, n, endpoint=False) + (hi-lo)/(2*n)
            for lo, hi, n in [(-10, 19.999*math.cos(4.92)+10, 14),
                              (19.999*math.sin(4.92)-10, 10, 20), (-20, 20, 20)]]
    xyz = np.stack(np.meshgrid(*axes, indexing="ij"), -1).reshape(-1, 3) / 1000
    ref = xyz[cad._brep_classify_points_m(compound([cylinder, sphere]), xyz)]
    with np.load(tmp_path / receipt["asset_path"]) as data:
        np.testing.assert_allclose(data["positions"], ref, atol=1e-16)
    assert receipt["exact_volume_m3"] > 0 and receipt["relative_volume_error"] is not None


def test_multi_feature_distribution(tmp_path, monkeypatch):
    shapes = {"a": compound([box()] * 63), "b": box(15), "tiny": box(12, 0, 0, .01)}
    monkeypatch.setattr(cad, "_closed_union", lambda *args: pytest.fail("global Fuse"))
    with pytest.raises(cad.CadError, match="50.0%"):
        export(tmp_path, monkeypatch, shapes)
    receipt = export(tmp_path, monkeypatch, shapes, fixed=True)
    assert receipt["exact_volume_m3"] is receipt["relative_volume_error"] is None
    assert receipt["exact_volume_unavailable_reason"]
    assert receipt["assembly_solid_count"] == 65 and receipt["unsampled_solid_count"] == 1
    with np.load(tmp_path / receipt["asset_path"]) as z:
        assert z["positions"][:, 0].max() > .015
        assert len(np.unique(z["positions"], axis=0)) == receipt["particle_count"]
        np.testing.assert_array_equal(z["mass"], z["domain_sizes"].prod(1) * 7850)
        np.testing.assert_array_equal(z["particle_id"], np.arange(receipt["particle_count"]))

def test_missing_intersections_and_ordinary_mesh_failure(monkeypatch):
    solid = box()
    points = np.array([[x, 5, 5] for x in range(11)]) / 1000
    expected = cad._brep_classify_points_m(solid, points)

    class MissedPair:
        def Load(self, *args):
            pass

        def Perform(self, *args):
            pass

        def IsDone(self):
            return True

        def NbPnt(self):
            return 0

    monkeypatch.setattr("OCP.IntCurvesFace.IntCurvesFace_ShapeIntersector", MissedPair)
    np.testing.assert_array_equal(ap.classify([solid], points)[0], expected)

    def fail(*args):
        raise cad.CadError("mesh_failed", "unavailable")

    monkeypatch.setattr(cad, "_tessellate_solid_m", fail)
    result, method = cad._classify_solid_points_m(solid, points)
    assert method == "exact_brep"
    np.testing.assert_array_equal(result, expected)


def test_rigid_filter_preserves_sizes_and_material(tmp_path, monkeypatch):
    shapes = {"left": compound([box()] * 64), "right": box(15)}
    before = export(tmp_path, monkeypatch, shapes, fixed=True)
    monkeypatch.setattr(cad, "_collect_scene_rigid_exclusions", lambda **kwargs: [{
        "bounds_m": [0, 0, 0, .01, .01, .01], "shape": box(), "is_closed": False, "key": "left",
    }])
    after = export(tmp_path, monkeypatch, shapes, assembly=None)
    with np.load(tmp_path / before["asset_path"]) as a, np.load(tmp_path / after["asset_path"]) as b:
        keep = a["positions"][:, 0] > .01
        assert after["excluded_rigid_particles"] == np.count_nonzero(~keep) > 0
        for field in ("positions", "mass", "domain_sizes", "volume"):
            np.testing.assert_array_equal(b[field], a[field][keep])
        np.testing.assert_array_equal(b["particle_id"], np.arange(keep.sum()))


@pytest.mark.parametrize("count", [63, 64, 65])
def test_world_selection_before_union(tmp_path, monkeypatch, count):
    # A successful Boolean can still return a perfectly valid subset.
    source = box()
    tr = gp_Trsf()
    tr.SetRotation(gp_Ax1(gp_Pnt(), gp_Dir(0, 0, 1)), math.pi / 2)
    tr.SetTranslationPart(gp_Vec(30, 0, 0))
    moved = source.Moved(TopLoc_Location(tr))
    scene = compound([source] * (count - 3) + [box(5), moved, box(49, size=.01)])
    info = {"model_type": service.FEATURE_MODEL_TYPE, "parameters": {"features": []}}
    monkeypatch.setattr(service, "document_snapshot", lambda *a: (info, scene, {"original": source}))
    monkeypatch.setattr(cad, "_closed_union", lambda shape: source)
    req = dict(document_id=str(uuid4()), expected_revision=1, role="fluid", assembly=[],
               spacing_mm=5, particles_per_axis=2, action="discretize_model")
    def asset(**opts):
        return cad._prepare_solver_assets(tmp_path, dict(req, operation_id=str(uuid4()), **opts))
    pre = asset(defer_particles=True)
    assert pre["world_bounds_m"][3] == pytest.approx(.04901)
    direct = cad._generate(tmp_path, dict(req, operation_id=str(uuid4())))
    pts = np.load((tmp_path / direct["manifest"]).parent / "positions.npy")
    # Independent Cartesian reference, transformed box spans [20,30] mm.
    ref = np.array([[x, y, z] for x in (np.arange(20)+.5)*49.01/20
                    if x < 15 or 20 < x < 30 for y in (np.arange(4)+.5)*2.5
                    for z in (np.arange(4)+.5)*2.5]) / 1000
    def ordered(a):
        return a[np.lexsort(a.T)]
    np.testing.assert_allclose(ordered(pts), ordered(ref))
    for flag in (True, False):
        receipt = asset(allow_analytic=flag)
        assert receipt["unsampled_solid_count"] == 1
        with np.load(tmp_path / receipt["asset_path"]) as data:
            np.testing.assert_allclose(ordered(data["positions"]), ordered(ref))
    assert asset(feature_ids=["original"], allow_analytic=False)["particle_count"] == 64


def test_nested_assembly_world_and_source_are_distinct(tmp_path, monkeypatch):
    from particraft_cad.model import compile_model

    features = [
        dict(id="beam", kind="box", width_mm=8, depth_mm=4, height_mm=4),
        dict(id="pair", kind="assembly", instances=[
            dict(id="a", source="beam"), dict(id="b", source="beam", translation_mm=[12, 0, 0])]),
        dict(id="root", kind="assembly", instances=[
            dict(id="rotated", source="pair", translation_mm=[40, -10, 0],
                 rotation=dict(axis_origin_mm=[0, 0, 0], axis_direction=[0, 0, 1], angle_deg=90))]),
    ]
    compiled = compile_model(features)
    info = {"model_type": service.FEATURE_MODEL_TYPE, "parameters": {"features": features}}
    monkeypatch.setattr(service, "document_snapshot", lambda *a: (info, compiled.shape, compiled.shapes))
    req = dict(document_id=str(uuid4()), expected_revision=1, role="deformable",
               spacing_mm=4, particles_per_axis=[1, 2, 1], assembly=[], fixed=True)
    def asset(**opts):
        return cad._prepare_solver_assets(tmp_path, dict(req, operation_id=str(uuid4()), **opts))
    np.testing.assert_allclose(asset(feature_ids=["beam"])["world_bounds_m"], [0, 0, 0, .008, .004, .004])
    np.testing.assert_allclose(asset(feature_ids=["pair"])["source_bounds_m"], [0, 0, 0, .020, .004, .004])
    for opts in ({}, {"feature_ids": ["root"]}):
        result = asset(**opts)
        np.testing.assert_allclose(result["source_bounds_m"], [.036, -.01, 0, .04, .01, .004])
        with np.load(tmp_path / result["asset_path"]) as data:
            np.testing.assert_allclose(data["positions"] * 1000, [[38, y, 2] for y in (-9,-7,-5,-3,3,5,7,9)])


def test_small_void_cannot_be_promoted_to_analytic_box():
    hollow = BRepAlgoAPI_Cut(box(), box(2, 2, 2, .2)).Shape()
    assert not ap.WorldSelection([hollow]).is_axis_box()
    assert ap.WorldSelection([box()]).is_axis_box()


def test_sparse_candidate_budget_is_on_unique_centers():
    axes = [np.arange(200) * .001] * 3
    sizes = [np.full(200, .001)] * 3
    selection = ap.WorldSelection([box(), box(), box(190, 190, 190)])
    xyz, widths = selection.cartesian_candidates(axes, sizes)
    assert len(xyz) == 11**3 + 10**3 == len(np.unique(xyz, axis=0))
    assert np.all(widths == .001)
    with pytest.raises(cad.CadError, match="5,000,000"):
        ap.WorldSelection([box(size=200)]).cartesian_candidates(axes, sizes)


def test_alternating_crossings_can_still_omit_an_interval(monkeypatch):
    from OCP.TopAbs import TopAbs_OUT

    # The ray reports a valid pair farther along the line but misses the
    # occupied start. The end witness must force exact point classification.
    def incomplete(inter, row, *args):
        return [(row[:6], TopAbs_OUT), (row[6:], TopAbs_OUT)]

    monkeypatch.setattr(ap, "_intervals", incomplete)
    xyz = np.array([[x, 5, 5] for x in np.arange(.5, 10)]) * .001
    assert ap.classify([box()], xyz)[0].all()


def test_concave_loft_sections_and_boundary_fallback():
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakePolygon
    from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections

    builder = BRepOffsetAPI_ThruSections(True, False)
    for z, r in [(0, 3), (4, 5), (9, 4)]:
        wire = BRepBuilderAPI_MakePolygon()
        for x, y in [(0, 0), (2, 0), (2, 1), (1, 1), (1, 2), (0, 2)]:
            wire.Add(gp_Pnt(x*r, y*r, z))
        wire.Close()
        builder.AddWire(wire.Wire())
    builder.Build()
    transform = gp_Trsf()
    transform.SetTranslation(gp_Vec(20, 0, 0))
    loft = builder.Shape().Moved(TopLoc_Location(transform))
    xyz = np.array([[x+20, y, z] for z in (0, 2, 4, 7, 9)
                    for y in (0, 1, 5, 7) for x in (0, 1e-8, .1, 3, 5, 6, 9, 10)]) / 1000
    selection = ap.WorldSelection([loft])
    reference = cad._brep_classify_points_m(loft, xyz)
    for block in (slice(None, None, 2), slice(1, None, 2)):
        np.testing.assert_array_equal(selection.classify(xyz[block]), reference[block])
    assert selection.indices[0]["loft"][1].cache_info().hits >= 5


def test_rational_cubic_hull_subdivision_and_nested_loops():
    from particraft_cad.loft_sections import _parity

    # Rational cubic bulge with midpoint (0, 12/7), closed by a chord.
    arc = [[-1, 0], [-1, 2], [1, 2], [1, 0]]
    line = [[1, 0], [1, 0], [-1, 0], [-1, 0]]
    p = np.array([arc, line], float)
    weights = np.array([[1, 2, 2, 1], [1]*4], float)
    pts = np.array([[0, 1.7], [0, 1.72], [0, 12/7], [0, 0], [0, .5]])
    inside, pending = _parity(p, weights, pts, 1e-7)
    np.testing.assert_array_equal(inside, [True, False, False, False, True])
    np.testing.assert_array_equal(pending, [2, 3])
    nested = np.concatenate((p, p*.25 + [0, .25]))
    inside, pending = _parity(nested, np.tile(weights, (2, 1)), pts, 1e-7)
    np.testing.assert_array_equal(inside, [True, False, False, False, False])
    np.testing.assert_array_equal(pending, [2, 3])


def test_open_cubic_panels_keep_brep_path():
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
    from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
    from OCP.Geom import Geom_BezierCurve
    from OCP.collections import Array1_gp_Pnt
    from particraft_cad.loft_sections import loft_index

    builder = BRepOffsetAPI_ThruSections(True, False)
    for z, r in [(0, 2), (3, 4), (7, 3)]:
        wire = BRepBuilderAPI_MakeWire()
        for sign in (1, -1):
            poles = Array1_gp_Pnt(1, 4)
            for i, (x, y) in enumerate([(-1, 0), (-1, 1), (1, 1), (1, 0)], 1):
                poles.SetValue(i, gp_Pnt(sign*x*r, sign*y*r, z))
            wire.Add(BRepBuilderAPI_MakeEdge(Geom_BezierCurve(poles)).Edge())
        builder.AddWire(wire.Wire())
    builder.Build()
    shape = builder.Shape()
    assert loft_index(shape, 1e-7) is None
    xyz = np.array([[0, 0, 3], [3.8, 2.8, 3], [0, 0, 0]]) / 1000
    np.testing.assert_array_equal(ap.classify([shape], xyz)[0], [True, False, False])


def test_near_rational_section_on_both_sides():
    from particraft_cad.loft_sections import resolve_near

    arcs = np.array([[[-1, 0], [-1, 2], [1, 2], [1, 0]],
                     [[1, 0], [1, 0], [-1, 0], [-1, 0]]], float)
    weights = np.array([[1, 2, 2, 1], [1]*4], float)
    index = (0, lambda level: (arcs, weights), 1e-5)
    for delta in [1e-6, 1e-5]:
        for sign in [-1, 1]:
            point = np.array([1., 0., 12/7+sign*delta])
            assert resolve_near(index, point, 1e-7) == (sign < 0)


def test_interlayer_reversals_and_crossed_section():
    from particraft_cad.loft_sections import _audit_sections, _simple, _section

    class Rail:
        def __init__(self, x, y):
            self.x, self.y = x, y

        def Value(self, v):
            return gp_Pnt(self.x, self.y*(v-.22)*(v-.28), v)

        def Pole(self, j):
            return self.Value((j-1)/2)

        def NbPoles(self):
            return 3

    class Panel:
        def VDegree(self): return 2
        def UDegree(self): return 1
        def VKnotSequence(self): return [0]*3+[1]*3
        def NbUKnots(self): return 5
        def NbVPoles(self): return 3
        def NbUPoles(self): return 5
        def Weight(self, i, j): return 1
        def UKnot(self, i): return i-1
        def UIso(self, i): return Rail(*[(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)][i])

    events = _audit_sections(2, [(Panel(), 0, 1)], [1], 1e-7)
    assert sorted(e["level_mm"] for e in events) == pytest.approx([.22, .28])
    with pytest.raises(cad.CadError, match="Degenerate"):
        _section(2, [], [], 1e-6, events, 1e-7, .22)
    p = np.array([[0, 0], [2, 2], [2, 0], [0, 2]])
    assert not _simple(np.stack([p, p, np.roll(p, 1, 0), np.roll(p, 1, 0)], 1), None)


def test_dropped_internal_pairs_both_publishers(tmp_path, monkeypatch):
    from OCP import IntCurvesFace

    original = IntCurvesFace.IntCurvesFace_ShapeIntersector
    drops = []

    class OuterOnly:
        def __init__(self):
            self.real = original()

        def __getattr__(self, name):
            return getattr(self.real, name)

        def Perform(self, *args):
            self.real.Perform(*args)
            self.n = self.real.NbPnt()
            if self.n > 2:
                drops.append(self.n)

        def NbPnt(self): return min(self.n, 2)
        def WParameter(self, i): return self.real.WParameter(1 if i == 1 else self.n)
        def State(self, i): return self.real.State(1 if i == 1 else self.n)
        def Transition(self, i): return self.real.Transition(1 if i == 1 else self.n)

    monkeypatch.setattr(IntCurvesFace, "IntCurvesFace_ShapeIntersector", OuterOnly)
    solid = BRepPrimAPI_MakeBox(40, 10, 10).Shape()
    for x, size in [(4, 4), (26, 6)]:
        solid = BRepAlgoAPI_Cut(solid, box(x, 2, 2, size)).Shape()
    scene = compound([solid, box(40)])
    info = {"model_type": service.FEATURE_MODEL_TYPE, "parameters": {"features": []}}
    monkeypatch.setattr(service, "document_snapshot", lambda *args: (info, scene, {}))
    req = dict(document_id=str(uuid4()), expected_revision=1, role="deformable", assembly=[],
               spacing_mm=2, particles_per_axis=1, action="discretize_model", allow_analytic=False)
    ref = np.array([[x, y, z] for x in range(1, 50, 2) for y in range(1, 10, 2)
                    for z in range(1, 10, 2) if not (4 < x < 8 and 2 < y < 6 and 2 < z < 6)
                    and not (26 < x < 32 and 2 < y < 8 and 2 < z < 8)]) / 1000
    for publish in [cad._generate, cad._prepare_solver_assets]:
        drops.clear()
        out = publish(tmp_path, dict(req, operation_id=str(uuid4())))
        assert set(drops) == {4, 6}
        if "manifest" in out:
            pts = np.load((tmp_path / out["manifest"]).parent / "positions.npy")
        else:
            with np.load(tmp_path / out["asset_path"]) as data:
                pts = data["positions"]
        np.testing.assert_allclose(pts[np.lexsort(pts.T)], ref[np.lexsort(ref.T)])


def _parabolic_band(gap, cut):
    def arc(a, b, offset):
        h = (b-a)/3
        return [[a, a*a/100+offset], [a+h, a*(a+2*h)/100+offset],
                [b-h, b*(b-2*h)/100+offset], [b, b*b/100+offset]]

    return np.array([arc(0, 100, 0), np.linspace([100, 100], [100, 100+gap], 4),
                     arc(100, cut, gap), arc(cut, 0, gap), np.linspace([0, gap], [0, 0], 4)])


@pytest.mark.parametrize("scale, angle, cut", [(1, 0, 50), (.001, .7, 3), (1e4, 2.1, 84)])
def test_curve_contact_certificates(scale, angle, cut):
    from particraft_cad.loft_sections import _simple, section_states

    c, s = math.cos(angle), math.sin(angle)
    transform = scale*np.array([[c, s], [-s, c]])
    band = _parabolic_band(.015, cut) @ transform
    # Geometric weights reparameterize each cubic without changing its locus.
    assert _simple(band, np.tile([1., 2., 4., 8.], (5, 1))) is True
    arch = np.array([[-1, 1], [-1/3, -1/3], [1/3, -1/3], [1, 1]])
    line = np.linspace([-1, 0], [1, 0], 4)
    weights = np.ones((2, 4))
    for dy, expected in [(1e-8, True), (-1e-8, False)]:
        assert _simple(np.array([arch+[0, dy], line]) @ transform, weights) is expected
    pending = []
    tangent = np.array([arch, line]) @ transform
    assert _simple(tangent, weights, pending) is None
    index = (2, lambda level: (tangent, weights, pending), 1e-10*scale)
    points = np.column_stack((np.array([[0., 0.], [.8, .25]]) @ transform, np.zeros(2)))
    groups = list(section_states(index, points, np.arange(2)))
    assert [i for ids, state in groups if state is None for i in ids] == [0]
    loop = np.array([[[0, 0], [2, 2], [-1, 2], [1, 0]]]) @ transform
    assert _simple(loop, weights[:1]) is False


def _cubic_loft(arcs):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
    from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
    from OCP.Geom import Geom_BSplineCurve
    from OCP.collections import Array1_double, Array1_gp_Pnt, Array1_int

    poles = np.vstack((arcs[:, :3].reshape(-1, 2), arcs[-1, -1]))
    builder = BRepOffsetAPI_ThruSections(True, False)
    builder.CheckCompatibility(False)
    n = len(arcs)
    knots, mult = Array1_double(1, n+1), Array1_int(1, n+1)
    for j in range(n+1):
        knots.SetValue(j+1, j)
        mult.SetValue(j+1, 4 if j in (0, n) else 3)
    for z in (0, 5, 10):
        pts = Array1_gp_Pnt(1, len(poles))
        for j, (x, y) in enumerate(poles):
            pts.SetValue(j+1, gp_Pnt(x, y, z))
        curve = Geom_BSplineCurve(pts, knots, mult, 3, False)
        builder.AddWire(BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(curve).Edge()).Wire())
    builder.Build()
    return builder.Shape()


def test_close_parabolic_loft_both_publishers(tmp_path, monkeypatch):
    gap = .015
    parts = [_cubic_loft(_parabolic_band(gap, 50)), box(120), box(140)]
    probes = np.array([[50, 25+gap/2, 5], [50, 25+2*gap, 5]])*.001
    np.testing.assert_array_equal(ap.WorldSelection(parts).particle_mask(probes), [True, False])
    scene = compound(parts)
    info = dict(model_type=service.FEATURE_MODEL_TYPE, parameters=dict(features=[]))
    monkeypatch.setattr(service, "document_snapshot", lambda *args: (info, scene, {}))
    req = dict(document_id=str(uuid4()), expected_revision=1, role="deformable", assembly=[], fixed=True,
               spacing_mm=10, particles_per_axis=1, action="discretize_model", allow_analytic=False)
    direct = cad._generate(tmp_path, dict(req, operation_id=str(uuid4())))
    assets = cad._prepare_solver_assets(tmp_path, dict(req, operation_id=str(uuid4())))
    points = np.load((tmp_path / direct["manifest"]).parent / "positions.npy")
    with np.load(tmp_path / assets["asset_path"]) as data:
        assert len(points) > 0
        np.testing.assert_allclose(points[np.lexsort(points.T)], data["positions"][np.lexsort(data["positions"].T)])


def _cut_cubic(arc, fraction):
    from particraft_cad.loft_sections import _split_arc

    return np.array(_split_arc(np.column_stack((arc, np.ones(4))), fraction))[:, :, :2]


@pytest.mark.parametrize("scale, shift, reverse", [(1, 0, False), (.25, 1, True), (2, 3, False)])
@pytest.mark.parametrize("cuts", ["neither", "first", "second", "both", "subdivision", "explicit", "corner"])
def test_crossing_independent_of_knots(tmp_path, monkeypatch, scale, shift, reverse, cuts):
    from particraft_cad.loft_sections import _simple, loft_index

    # The two crossing arcs meet at their midpoints. Keep a genuinely curved
    # return edge so every representation uses the cubic section path.
    vertices = [(0, 0), (100, 0), (100, 40), (0, -40), (0, 0)]
    if cuts == "corner":
        vertices[3:4] = [(50, 0), (0, -20)]
    arcs = [np.linspace(a, b, 4) for a, b in zip(vertices, vertices[1:])]
    if cuts == "corner":
        arcs[2][1, 1] += 3
    else:
        arcs[1][1, 0] += 3
    if cuts in ("second", "both"):
        arcs[2:3] = _cut_cubic(arcs[2], .5)
    if cuts in ("first", "both"):
        arcs[:1] = _cut_cubic(arcs[0], .5)
    if cuts in ("subdivision", "explicit"):
        # Neither coordinate of the control polygon is monotone. The
        # injectivity check splits at t=.5, exactly on the crossing.
        arcs[2][1:3] = [(30, -5), (70, 5)]
        if cuts == "explicit":
            arcs[2:3] = _cut_cubic(arcs[2], .5)
    p = np.roll(arcs, -shift, axis=0)*scale
    if reverse:
        p = p[::-1, ::-1]
    assert _simple(p, np.ones(p.shape[:2])) is False
    solid = _cubic_loft(p)
    with pytest.raises(cad.CadError, match="Self-intersecting loft section"):
        loft_index(solid, 1e-7)[1](2.5)
    scene = compound([solid, box(240), box(260)])
    info = dict(model_type=service.FEATURE_MODEL_TYPE, parameters=dict(features=[]))
    monkeypatch.setattr(service, "document_snapshot", lambda *args: (info, scene, {}))
    req = dict(document_id=str(uuid4()), expected_revision=1, role="deformable", assembly=[],
               spacing_mm=10, particles_per_axis=1, action="discretize_model", allow_analytic=False)
    for publish in (cad._generate, cad._prepare_solver_assets):
        # OCCT can invalidate a self-intersecting solid before slicing.
        reason = "Self-intersecting loft section"
        if (cuts, scale) != ("corner", 1):
            reason += "|Assembly requires valid closed solids"
        with pytest.raises(cad.CadError, match=reason):
            publish(tmp_path, dict(req, operation_id=str(uuid4())))
        assert not any(f.is_file() for f in tmp_path.rglob("*"))


@pytest.mark.parametrize("scale", [.001, 1., 1e4])
def test_joint_tangency_and_clearance(scale):
    from particraft_cad.loft_sections import _simple, resolve_near

    arch = np.array([[1, 1], [1/3, -1/3], [-1/3, -1/3], [-1, 1]])
    line = np.linspace([-1, 0], [1, 0], 4)
    for split_line, split_arch in [(False, False), (False, True), (True, False), (True, True)]:
        base = _cut_cubic(line, .5) if split_line else [line]
        top = _cut_cubic(arch, .5) if split_arch else [arch]
        for gap in (0., .015):
            p = np.array([*base, np.linspace([1, 0], [1, 1+gap], 4),
                          *(np.asarray(top)+[0, gap]), np.linspace([-1, 1+gap], [-1, 0], 4)])
            for arcs in (p, np.roll(p, -1, axis=0)[::-1, ::-1]):
                pending = []
                arcs = arcs*scale
                w = np.ones(arcs.shape[:2])
                assert _simple(arcs, w, pending) is (True if gap else None)
                if not gap:
                    index = (2, lambda level: (arcs, w, pending), scale*1e-10)
                    probes = np.array([[0, 0, 0], [.8, .2, 0], [.8, -.2, 0]])*scale
                    assert [resolve_near(index, q, scale*1e-10) for q in probes] == [None, True, False]


def test_adaptive_pair_split_at_crossing():
    from particraft_cad.loft_sections import _simple

    # The vertical segment lies entirely inside the parabola's initial
    # strip. The first adaptive pair split creates the crossing endpoint.
    x = (3-math.sqrt(5))/2
    parabola = np.array([[0., 0.], [1/3, 0.], [2/3, 1/3], [1., 1.]])
    line = np.linspace([x, x*x-.04], [x, x*x+.04], 4)
    for a in ([parabola], _cut_cubic(parabola, x)):
        for b in ([line], _cut_cubic(line, .5)):
            p = np.array([*a, *b])
            assert _simple(p, np.ones(p.shape[:2])) is False


def _clustered_section(cuts, h=.001, offset=-1):
    # Exact cubic Hermite representation of y/h = (x/h)**2 + offset.
    def arc(a, b):
        d = (b-a)/3
        return h*np.array([[a, a*a+offset], [a+d, a*(a+2*d)+offset],
                           [b-d, b*(b-2*d)+offset], [b, b*b+offset]])

    knots = [2, *cuts, -2]
    arcs = [arc(a, b) for a, b in zip(knots, knots[1:])]
    v = [arcs[-1][-1], (-10000, 10), (-10000, 0), (10000, 0), (10000, 10), arcs[0][0]]
    return np.array(arcs+[np.linspace(a, b, 4) for a, b in zip(v, v[1:])])


@pytest.mark.parametrize("cuts", [(), (1,), (-1,), (1, -1)])
def test_opposite_crossings_both_publishers(tmp_path, monkeypatch, cuts):
    from particraft_cad.loft_sections import loft_index

    solid = _cubic_loft(_clustered_section(cuts))
    with pytest.raises(cad.CadError, match="Self-intersecting loft section"):
        loft_index(solid, 1e-7)[1](2.5)
    scene = compound([solid, box(10100), box(10200)])
    info = dict(model_type=service.FEATURE_MODEL_TYPE, parameters=dict(features=[]))
    monkeypatch.setattr(service, "document_snapshot", lambda *args: (info, scene, {}))
    req = dict(document_id=str(uuid4()), expected_revision=1, role="deformable", assembly=[],
               spacing_mm=10, particles_per_axis=1, action="discretize_model", allow_analytic=False)
    for publish in (cad._generate, cad._prepare_solver_assets):
        with pytest.raises(cad.CadError, match="Self-intersecting loft section"):
            publish(tmp_path, dict(req, operation_id=str(uuid4())))
        assert not any(f.is_file() for f in tmp_path.rglob("*"))


@pytest.mark.parametrize("h, scale, angle", [(.001, 1, 0), (1e-5, .001, .7), (.015, 1e4, 2.1)])
def test_local_root_isolation(h, scale, angle):
    from particraft_cad.loft_sections import _simple

    c, s = math.cos(angle), math.sin(angle)
    transform = scale*np.array([[c, s], [-s, c]])
    for offset, expected in [(-1, False), (0, None), (.01, True)]:
        for cuts in ((), (1,), (-1,), (1, -1), (1, 0, -1)):
            p = _clustered_section(cuts, h, offset) @ transform
            for q in (p, np.roll(p, 3, axis=0)[::-1, ::-1]):
                for ratio in (1., 1e24, 1e-24):
                    w = np.tile(ratio**np.arange(4), (len(q), 1))
                    assert _simple(q, w) is expected


def test_three_adjacent_roots():
    from particraft_cad.loft_sections import _simple

    # y = x**3 - x has alternating transverse roots at -1, 0 and 1.
    for cuts in ((), (-1,), (-1, 1), (-1, 0, 1)):
        knots = [-2, *cuts, 2]
        arcs = []
        for a, b in zip(knots, knots[1:]):
            d = (b-a)/3
            u, v = a**3-a, b**3-b
            arcs.append([[a, u], [a+d, u+d*(3*a*a-1)], [b-d, v-d*(3*b*b-1)], [b, v]])
        p = np.array([*(np.asarray(arcs)*1e-4), np.linspace([-1e4, 0], [1e4, 0], 4)])
        for q in (p, p[::-1, ::-1]):
            assert _simple(q, np.ones(q.shape[:2])) is False


def test_coincident_arc_stays_local():
    from particraft_cad.loft_sections import _simple

    arc = np.array([[0., 0.], [1., 0.], [2., 1.], [3., 3.]])
    p = np.array([arc, arc[::-1], arc+10])
    pending = []
    assert _simple(p, np.ones(p.shape[:2]), pending) is None
    assert all(np.max(hi) <= 3 for _, hi in pending)


@pytest.mark.parametrize("reverse", [False, True])
def test_partial_overlap_and_remaining_crossings(reverse, monkeypatch):
    from particraft_cad import loft_sections as ls

    def arc(a, b):
        h = (b-a)/3
        return [[a, a*a], [a+h, a*(a+2*h)], [b-h, b*(b-2*h)], [b, b*b]]

    p = np.array([arc(0, .85), arc(.37, .72), arc(.72, 1)])
    if reverse:
        p[1:] = p[1:][::-1, ::-1]
    weights = np.tile([1., 2., 4., 8.], (3, 1))
    pending, overlaps = [], {}
    assert ls._simple(p, weights, pending, overlaps=overlaps) is None
    assert len(overlaps) == 2
    np.testing.assert_allclose(np.min(pending, axis=(0, 1)), [.37, .37**2])
    np.testing.assert_allclose(np.max(pending, axis=(0, 1)), [.85, .85**2])
    # A line crosses the uncovered part twice.
    line = np.linspace([0, -.02], [.35, .085], 4)
    assert ls._simple(np.array([*p, line]), np.ones((4, 4))) is False
    # Same endpoints, opposite interior offsets: one transverse root.
    bowed = p[0].copy()
    bowed[1:3, 1] += [1.5e-4, -1.5e-4]
    assert ls._simple(np.array([p[0], bowed]), weights[:2]) is False
    p[1:, :, 1] += 1.5e-4
    assert ls._simple(p, weights) is True
    monkeypatch.setenv("PARTICRAFT_CAD_DEADLINE", "0")
    with pytest.raises(ls.CadError) as exc:
        ls._simple(p, weights)
    assert exc.value.code == "cad_cancelled"


def test_rational_overlap_inside_both_endpoints():
    from particraft_cad import loft_sections as ls

    q = [[0., 0., 1.], [1., 0., .75], [2., 1., 1.25], [3., 3., 1.]]
    inner = ls._split_arc(ls._split_arc(q, .8)[0], .25)[1]
    arcs = np.array([q, inner[::-1]])
    pending = []
    assert ls._simple(arcs[:, :, :2], arcs[:, :, 2], pending) is None
    np.testing.assert_allclose(pending, [[inner[0][:2], inner[-1][:2]]])


def test_retraced_loft_local_fallback_and_publishers(tmp_path, monkeypatch):
    from particraft_cad import loft_sections as ls

    band = _parabolic_band(0, 65)
    v = [band[2, -1], [65, 110], [0, 110], [0, 0]]
    arcs = np.array([band[0], band[2], *(np.linspace(a, b, 4) for a, b in zip(v, v[1:]))])
    parts = [_cubic_loft(arcs), box(120), box(140)]
    index = ls.loft_index(ap.WorldSelection(parts).parts[0], 1e-7)
    probes = np.array([[80., 64., 2.5], [80., 87., 2.5], [40., 50., 2.5]])
    groups = list(ls.section_states(index, probes, np.arange(3)))
    assert [i for ids, state in groups if state is None for i in ids] == [0]
    assert [i for ids, state in groups if state is True for i in ids] == [2]
    scene = compound(parts)
    info = dict(model_type=service.FEATURE_MODEL_TYPE, parameters=dict(features=[]))
    monkeypatch.setattr(service, "document_snapshot", lambda *args: (info, scene, {}))
    req = dict(document_id=str(uuid4()), expected_revision=1, role="deformable", assembly=[], fixed=True,
               spacing_mm=10, particles_per_axis=1, action="discretize_model", allow_analytic=False)
    direct = cad._generate(tmp_path, dict(req, operation_id=str(uuid4())))
    assets = cad._prepare_solver_assets(tmp_path, dict(req, operation_id=str(uuid4())))
    base = (tmp_path / direct["manifest"]).parent
    axes = [np.load(base / (c+"_nodes.npy")) for c in "xyz"]
    grid = np.stack(np.meshgrid(*[(a[:-1]+a[1:])/2 for a in axes], indexing="ij"), -1).reshape(-1, 3)
    x, y, z = grid.T*1000
    # The retraced part contributes zero net parity away from its locus.
    ref = grid[((x < 65) & (y > x*x/100)) | ((y < 10) & (((120 < x) & (x < 130)) | (140 < x)))]
    with np.load(tmp_path / assets["asset_path"]) as data:
        for points in (np.load(base / "positions.npy"), data["positions"]):
            np.testing.assert_allclose(points[np.lexsort(points.T)], ref[np.lexsort(ref.T)])


def test_single_curved_centers_and_boundary_in_chunks():
    sphere = BRepPrimAPI_MakeSphere(10).Shape()
    points = (np.indices((16, 16, 16)).reshape(3, -1).T + [.73, .33, .81]) * 1.25 - 10
    points = np.vstack([points, [[10, 0, 0], [0, 10, 0], [0, 0, -10]]]) / 1000
    expected = cad._brep_classify_points_m(sphere, points)
    assert not expected[-3:].any()
    selection = ap.WorldSelection([sphere])
    np.testing.assert_array_equal(selection.particle_mask(points), expected)
    assert selection.method == "exact_brep"
    chunks = [selection.particle_mask(block) for block in np.array_split(points, 7)]
    np.testing.assert_array_equal(np.concatenate(chunks), expected)


def test_single_curve_publishers_replay_and_contact_mesh(tmp_path, monkeypatch):
    import json

    sphere = BRepPrimAPI_MakeSphere(10).Shape()
    info = {"model_type": service.FEATURE_MODEL_TYPE, "parameters": {"features": []}}
    monkeypatch.setattr(service, "document_snapshot", lambda *args: (info, sphere, {}))
    req = dict(document_id=str(uuid4()), expected_revision=1, role="deformable", assembly=[],
               spacing_mm=1, particles_per_axis=1, allow_analytic=False, density_kg_m3=1000)
    xyz = (np.indices((20, 20, 20)).reshape(3, -1).T - 9.5) / 1000
    expected = xyz[cad._brep_classify_points_m(sphere, xyz)]
    for publish, action in [(cad._generate, "discretize_model"),
                            (cad._prepare_solver_assets, "prepare_solver_assets")]:
        args = dict(req, operation_id=str(uuid4()), action=action)
        out = publish(tmp_path, args.copy())
        assert publish(tmp_path, args.copy()) == out
        if "manifest" in out:
            manifest = tmp_path / out["manifest"]
            assert json.loads(manifest.read_bytes())["method"]["containment"] == "exact_brep"
            pts = np.load(manifest.parent / "positions.npy")
        else:
            assert out["containment_method"] == "exact_brep"
            with np.load(tmp_path / out["asset_path"]) as data:
                pts = data["positions"]
                np.testing.assert_array_equal(data["mass"], data["domain_sizes"].prod(1) * 1000)
        np.testing.assert_allclose(pts[np.lexsort(pts.T)], expected[np.lexsort(expected.T)])

    # Contact acts on the posed exported triangles, including their chord error.
    rigid = cad._prepare_solver_assets(tmp_path, dict(req, operation_id=str(uuid4()), role="rigid"))
    mesh = cad._rigid_exclusion(tmp_path, rigid)
    reference = cad._fast_contains_watertight(mesh["vertices"], mesh["triangles"], xyz)
    np.testing.assert_array_equal(cad._points_inside_rigid_exclusions(xyz, [mesh]), reference)


def test_under_resolved_part_keeps_distribution(tmp_path, monkeypatch):
    result = export(tmp_path, monkeypatch, {"bulk": box(), "thin": box(x=15, size=.1)})
    counts = result["per_part_particle_counts"]
    assert counts["bulk"] > 0 and sum(counts.values()) == result["particle_count"]
    warning = next(w for w in result["warnings"] if w["part_id"] == "thin")
    assert warning["code"] == "THIN_PART_UNDER_RESOLVED" and warning["severity"] == "warning"
    assert warning["particle_count"] == counts["thin"]
    assert warning["characteristic_thickness_mm"] < warning["particle_spacing_mm"]
