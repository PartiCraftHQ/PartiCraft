from OCP.BRep import BRep_Builder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS_Compound
from OCP.gp import gp_Trsf, gp_Vec

from particraft_cad.exchange import _step_solids_match, _verified_solid_geometry


def group(*shapes):
    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    for shape in shapes:
        builder.Add(compound, shape)
    return compound


def move(shape, x):
    transform = gp_Trsf()
    transform.SetTranslation(gp_Vec(x, 0, 0))
    return shape.Moved(TopLoc_Location(transform))


def test_instance_order_location_and_orientation():
    box = BRepPrimAPI_MakeBox(10, 10, 10).Shape()
    nested = move(group(move(box, 5), move(box, 25)), 3)
    first, second = move(box, 8), move(box, 28)
    assert _step_solids_match(nested, group(first, second))
    assert not _step_solids_match(nested, group(second, first))
    assert _verified_solid_geometry(nested, group(second, first), step=True)
    assert not _step_solids_match(nested, group(first, second.Reversed()))
    assert not _step_solids_match(group(box, box), box)
    assert not _verified_solid_geometry(nested, first, step=True)
    assert not _verified_solid_geometry(nested, move(nested, 1), step=True)


def test_equal_volume_different_internal_voids():
    box = BRepPrimAPI_MakeBox(10, 10, 10).Shape()
    transform = gp_Trsf()
    transform.SetTranslation(gp_Vec(2, 2, 2))
    void = BRepPrimAPI_MakeBox(2, 2, 2).Shape().Moved(TopLoc_Location(transform))
    left, right = (BRepAlgoAPI_Cut(box, move(void, x)).Shape() for x in (0, 3))
    assert not _step_solids_match(left, right)
    assert not _verified_solid_geometry(left, right, step=True)


def test_chunked_ray_index_preserves_order():
    import numpy as np
    from particraft_cad.preprocess import _ray_index, _fast_contains_watertight

    vertices = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]])
    triangles = [[0, 1, 2], [0, 1, 3], [0, 2, 3], [1, 2, 3]]
    index = _ray_index(vertices, triangles)
    points = np.array([[.1, .1, .1], [.8, .8, .8], [.1, .1, .95], [.2, .2, .2]])
    masks = [_fast_contains_watertight(vertices, triangles, chunk, index=index)
             for chunk in np.array_split(points, 2)]
    assert np.concatenate(masks).tolist() == [True, False, False, True]
