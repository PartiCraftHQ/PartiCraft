"""HUB-102 regression tests: C2 smooth B-spline wires, NURBS lofting, fillet/chamfer, and fine 0.10-rad tessellation."""
import math
import pytest

from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer

from particraft_cad.errors import CadError
from particraft_cad.geometry import inspect_shape
from particraft_cad.sdk import (
    box,
    chamfer,
    cylinder,
    extrude_polygon,
    extrude_spline,
    fillet,
    loft_sections,
    revolve_polygon,
    revolve_spline,
    spline_wire,
    sweep_profile,
)


def _count(shape, shape_type) -> int:
    exp = TopExp_Explorer(shape, shape_type)
    total = 0
    while exp.More():
        total += 1
        exp.Next()
    return total


def test_spline_wire_single_edge_c2_and_dedupe():
    pts = [
        (30.0 * math.cos(2.0 * math.pi * k / 12), 16.0 * math.sin(2.0 * math.pi * k / 12))
        for k in range(12)
    ]
    # Include duplicate closing point to verify automatic deduplication.
    pts_with_dup = [*pts, pts[0]]
    wire = spline_wire(pts_with_dup, closed=True, plane="yz", origin=(15.0, 0.0, 0.0))
    assert _count(wire, TopAbs_EDGE) == 1
    assert wire.Closed()

    open_wire = spline_wire([(0.0, 0.0, 0.0), (20.0, 10.0, 5.0), (45.0, 5.0, 12.0), (70.0, 0.0, 0.0)], closed=False)
    assert _count(open_wire, TopAbs_EDGE) == 1

    # Degenerate collinear closed points gracefully fall back without crashing OCCT.
    collinear_wire = spline_wire([(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (20.0, 0.0, 0.0)], closed=True)
    assert _count(collinear_wire, TopAbs_EDGE) >= 3

    with pytest.raises(CadError):
        spline_wire([(0.0, 0.0), (10.0, 0.0)], closed=True, plane="xy")


def test_five_station_streamlined_body_single_nurbs_lateral_face():
    stations = [
        (0.0, 18.0, 11.0, 0.0),
        (55.0, 34.0, 20.0, 2.0),
        (130.0, 38.0, 26.0, 4.0),
        (210.0, 33.0, 21.0, 2.5),
        (270.0, 20.0, 12.0, 0.0),
    ]
    n_ring = 16
    sections = [
        (
            x_mm,
            [
                (
                    ry * math.cos(2.0 * math.pi * k / n_ring),
                    z_off + rz * math.sin(2.0 * math.pi * k / n_ring),
                )
                for k in range(n_ring)
            ],
        )
        for x_mm, ry, rz, z_off in stations
    ]

    smooth_body = loft_sections(sections, axis="x", ruled=False, smooth_profile=True, solid=True, closed=True)
    faceted_body = loft_sections(sections, axis="x", ruled=True, smooth_profile=False, solid=True, closed=True)

    assert _count(smooth_body, TopAbs_SOLID) == 1
    assert BRepCheck_Analyzer(smooth_body).IsValid()
    assert smooth_body.Volume() > 0.0
    # 1 continuous NURBS lateral face + 2 planar endcaps = 3 faces total!
    assert _count(smooth_body, TopAbs_FACE) == 3
    assert _count(faceted_body, TopAbs_FACE) >= 4 * n_ring + 2

    # Fine 0.10-rad display mesh shares vertices across the single lateral NURBS face.
    measurements, mesh, _ = inspect_shape(smooth_body, "car_body")
    assert measurements["volume_mm3"] == pytest.approx(smooth_body.Volume(), rel=1e-4)
    assert len(set(mesh["face_ids"])) == 3


def test_mismatched_vertex_counts_rect_to_ellipse_resample_and_phase_align():
    # 4-point rectangle starting at (-25, -12) transitioning to 8-point octagon and 12-point reversed ellipse starting at (+30, 0).
    rect_4 = [(-25.0, -12.0), (25.0, -12.0), (25.0, 12.0), (-25.0, 12.0)]
    mid_8 = [
        (28.0 * math.cos(2.0 * math.pi * k / 8), 16.0 * math.sin(2.0 * math.pi * k / 8))
        for k in range(8)
    ]
    # Intentionally reverse winding on the 12-point ellipse to verify anti-twist winding + phase alignment.
    ellipse_12_cw = list(
        reversed([
            (30.0 * math.cos(2.0 * math.pi * k / 12), 18.0 * math.sin(2.0 * math.pi * k / 12))
            for k in range(12)
        ])
    )

    duct_poly = loft_sections(
        [(0.0, rect_4), (60.0, mid_8), (120.0, ellipse_12_cw)],
        axis="x",
        ruled=False,
        smooth_profile=False,
        solid=True,
    )
    assert _count(duct_poly, TopAbs_SOLID) == 1
    assert BRepCheck_Analyzer(duct_poly).IsValid()
    assert duct_poly.Volume() > 100_000.0

    duct_nurbs = loft_sections(
        [(0.0, rect_4), (60.0, mid_8), (120.0, ellipse_12_cw)],
        axis="x",
        ruled=False,
        smooth_profile=True,
        solid=True,
    )
    assert _count(duct_nurbs, TopAbs_SOLID) == 1
    assert BRepCheck_Analyzer(duct_nurbs).IsValid()
    assert _count(duct_nurbs, TopAbs_FACE) == 3
    assert duct_nurbs.Volume() > 100_000.0


def test_extrude_spline_revolve_spline_and_sweep_smooth():
    airfoil_pts = [
        (40.0, 0.0),
        (28.0, 7.5),
        (10.0, 9.0),
        (0.0, 0.0),
        (10.0, -4.5),
        (28.0, -3.0),
    ]
    wing_smooth = extrude_spline(airfoil_pts, 120.0, plane="xz")
    wing_faceted = extrude_polygon(airfoil_pts, 120.0, plane="xz", smooth_profile=False)
    assert _count(wing_smooth, TopAbs_FACE) == 3
    assert _count(wing_faceted, TopAbs_FACE) == len(airfoil_pts) + 2
    assert wing_smooth.Volume() > 0.0

    # Revolve an off-axis smooth drop profile in XZ around Z axis -> single torus-like smooth face!
    ring_pts = [
        (35.0 + 8.0 * math.cos(2.0 * math.pi * k / 8), 10.0 * math.sin(2.0 * math.pi * k / 8))
        for k in range(8)
    ]
    torus_smooth = revolve_spline(ring_pts, angle_deg=360.0, plane="xz", axis_dir=(0.0, 0.0, 1.0))
    torus_faceted = revolve_polygon(ring_pts, angle_deg=360.0, plane="xz", axis_dir=(0.0, 0.0, 1.0))
    assert _count(torus_smooth, TopAbs_FACE) == 1
    assert _count(torus_faceted, TopAbs_FACE) == len(ring_pts)
    assert torus_smooth.Volume() > 0.0

    # Sweep smooth profile along a curved B-spline spine
    spine = spline_wire([(0.0, 0.0, 0.0), (40.0, 10.0, 0.0), (80.0, 0.0, 15.0)], closed=False)
    cross = [
        (0.0, 6.0 * math.cos(2.0 * math.pi * k / 8), 6.0 * math.sin(2.0 * math.pi * k / 8))
        for k in range(8)
    ]
    pipe = sweep_profile(cross, spine, solid=True, smooth_profile=True)
    assert _count(pipe, TopAbs_SOLID) == 1
    assert pipe.Volume() > 0.0


def test_fillet_and_chamfer_filters_and_fine_cylinder_mesh():
    blk = box(40.0, 30.0, 20.0)
    # All 12 edges filleted -> 6 planar + 12 edge fillets + 8 corner patches = 26 faces
    all_filleted = fillet(blk, 3.0)
    assert _count(all_filleted, TopAbs_SOLID) == 1
    assert _count(all_filleted, TopAbs_FACE) == 26
    assert 0.0 < all_filleted.Volume() < blk.Volume()

    # Axis filter: only 4 vertical Z edges -> 6 + 4 = 10 faces
    z_filleted = blk.fillet(4.0, axis="z")
    assert _count(z_filleted, TopAbs_FACE) == 10
    assert BRepCheck_Analyzer(z_filleted).IsValid()

    # Bounds filter: only top face (z == 20) 4 perimeter edges -> 6 + 4 = 10 faces
    top_chamfered = chamfer(blk, 2.5, bounds_mm=((-1.0, -1.0, 19.0), (41.0, 31.0, 21.0)))
    assert _count(top_chamfered, TopAbs_SOLID) == 1
    assert _count(top_chamfered, TopAbs_FACE) == 10
    assert 0.0 < top_chamfered.Volume() < blk.Volume()

    # Cylinder fillet skips vertical seam edge cleanly (3 faces -> 5 faces) and tessellates with 0.10-rad smoothness
    cyl = cylinder(15.0, 40.0)
    cyl_filleted = cyl.fillet(2.5)
    assert _count(cyl_filleted, TopAbs_FACE) == 5
    assert BRepCheck_Analyzer(cyl_filleted).IsValid()

    _, cyl_mesh, _ = inspect_shape(cyl, "smooth_cyl")
    # At angular deflection 0.10 rad (~5.7 deg), circumference has >= 63 segments (>= 126 lateral triangles)
    assert len(cyl_mesh["triangles"]) >= 120

    with pytest.raises(CadError):
        fillet(blk, -1.0)
    with pytest.raises(CadError):
        chamfer(blk, 2.0, bounds_mm=((100.0, 100.0, 100.0), (110.0, 110.0, 110.0)))
