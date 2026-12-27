import struct
from uuid import uuid4

import numpy as np
import pytest

from particraft_cad import preprocess as cad
from particraft_cad.exchange import exchange
from particraft_cad.errors import CadError
from particraft_cad.surface_import import import_surface


def test_partial_octree_cells_preserve_surface_and_mass():
    grid = dict(kind="octree", cells=[4]*3, lengths_m=[1.]*3, max_level=1, origin_m=[0.]*3,
                refinement=[dict(level=1, bounds_m=[0, 0, 0, .25, .25, .25])])
    pts, sizes, *rest = cad._octree_particle_candidates(grid, [0]*3, [1, 1, .8], [2]*3)
    assert rest[-1] == [0, 1]
    assert np.max(pts[:, 2] + sizes[:, 2]/2) == pytest.approx(.8)
    assert np.prod(sizes, axis=1).sum() == pytest.approx(.8)


def test_slug_collision():
    assert len({cad._sanitize_role_slug("a"*80 + suffix) for suffix in "xy"}) == 2


@pytest.mark.parametrize("fmt", ["obj", "stl", "binary"])
def test_surface_import(tmp_path, fmt):
    path = tmp_path / ("薄层.obj" if fmt == "obj" else "薄层.stl")
    if fmt == "obj":
        path.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf -3 -2 -1")
    elif fmt == "binary":
        path.write_bytes(bytes(80) + struct.pack("<I12fH", 1, 0,0,1, 0,0,0, 1,0,0, 0,1,0, 0))
    else:
        path.write_text("solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid")
    req = dict(action="import_model", source_path=path.name, operation_id=str(uuid4()), unit="m", scale=2)
    reply = exchange(str(tmp_path), req)["result"]
    assert reply["surface_mode"] == "open"
    with np.load(tmp_path / reply["asset_path"]) as data:
        assert data["vertices"].max() == 2
    assert not exchange(str(tmp_path), dict(req, surface_mode="closed"))["ok"]


def test_closed_inconsistent_winding(tmp_path):
    path = tmp_path / "solid.obj"
    path.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 2 3\nf 1 2 4\nf 2 3 4\nf 3 1 4")
    result = exchange(str(tmp_path), dict(action="import_model", source_path=path.name))["result"]
    assert result["surface_mode"] == "closed" and result["volume_mm3"] == pytest.approx(1/6)


@pytest.mark.parametrize("mode", ["auto", "closed"])
def test_uv_sphere_with_collapsed_poles(tmp_path, mode):
    ring = [(1, 0, 0), (0, 1, 0), (-1, 0, 0), (0, -1, 0)]
    triangles = []
    for pole in [(0, 0, 1), (0, 0, -1)]:
        for a, b in zip(ring, ring[1:] + ring[:1]):
            triangles.extend([(pole, a, b), (pole, b, pole)])
    path = tmp_path / "sphere.stl"
    path.write_bytes(bytes(80) + struct.pack("<I", len(triangles)) + b"".join(
        struct.pack("<12fH", 0, 0, 0, *a, *b, *c, 0) for a, b, c in triangles))
    result = import_surface(tmp_path, path, dict(surface_mode=mode))
    assert result["is_closed"] and result["surface_mode"] == "closed"
    assert (result["triangle_count"], result["vertex_count"]) == (8, 6)
    assert result["volume_m3"] == pytest.approx(4e-9 / 3, abs=1e-20)
    assert result["surface_area_mm2"] == pytest.approx(4 * np.sqrt(3))


def test_quad_with_negative_indices(tmp_path):
    path = tmp_path / "quad.obj"
    path.write_text("v 0 0 0\nv 2 0 0\nv 2 1 0\nv 0 1 0\nf -4 -3 -2 -1")
    result = import_surface(tmp_path, path, {})
    assert result["triangle_count"] == 2 and result["surface_area_mm2"] == pytest.approx(2)


@pytest.mark.parametrize("x,error", [("2", "Invalid or degenerate triangles"),
                                     ("nan", "Invalid mesh coordinates"), ("inf", "Invalid mesh coordinates")])
def test_invalid_surface(tmp_path, x, error):
    path = tmp_path / "bad.obj"
    path.write_text(f"v 0 0 0\nv 1 0 0\nv {x} 0 0\nf 1 2 3")
    with pytest.raises(CadError, match=error):
        import_surface(tmp_path, path, {})
