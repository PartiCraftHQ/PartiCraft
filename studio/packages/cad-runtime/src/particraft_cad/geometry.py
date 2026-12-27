import math

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as ShapeMap
from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
from OCP.GProp import GProp_GProps
from OCP.gp import gp_Ax2, gp_Dir, gp_Identity, gp_Pnt, gp_Translation, gp_Vec
from OCP.Precision import Precision
from OCP.Standard import Standard_Failure
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_REVERSED, TopAbs_SOLID
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS

from .errors import CadError
from .plate import FACE_IDS, Plate


def _coordinates(point) -> list[float]:
    values = [point.X(), point.Y(), point.Z()]
    if not all(map(math.isfinite, values)):
        raise CadError("invalid_geometry", "The geometry engine returned an invalid coordinate.")
    return values


def build_plate(plate: Plate):
    base = BRepPrimAPI_MakeBox(plate.width_mm, plate.depth_mm, plate.thickness_mm).Shape()
    axis = gp_Ax2(gp_Pnt(plate.width_mm / 2, plate.depth_mm / 2, -plate.thickness_mm),
                 gp_Dir(0, 0, 1))
    bore = BRepPrimAPI_MakeCylinder(axis, plate.hole_radius_mm, 3 * plate.thickness_mm).Shape()
    cut = BRepAlgoAPI_Cut(base, bore)
    if not cut.IsDone():
        raise CadError("invalid_geometry", "The geometry engine could not form the through hole.")
    shape = cut.Shape()
    solids = TopExp_Explorer(shape, TopAbs_SOLID)
    if not solids.More() or not BRepCheck_Analyzer(shape).IsValid():
        raise CadError("invalid_geometry", "The plate did not form a valid solid.")
    solid = TopoDS.Solid(solids.Current())
    solids.Next()
    if solids.More():
        raise CadError("invalid_geometry", "The plate contains multiple solids.")
    return solid


def _volume_properties(shape, *, only_closed=True):
    # STEP can reparameterize a trimmed spline without changing the solid.
    # Fixed-order quadrature then gives different masses before and after export.
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props, 1e-10, only_closed)
    return props


def _measurements(shape, *, requires_volume: bool) -> dict:
    bounds = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, bounds, False, False)

    volume = _volume_properties(shape)
    area = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, area)
    volume_mm3 = volume.Mass()
    area_mm2 = area.Mass()
    if not all(math.isfinite(value) for value in (volume_mm3, area_mm2)) or area_mm2 <= 0:
        raise CadError("invalid_geometry", "The shape is not measurable.")
    if volume_mm3 < 0 or (requires_volume and volume_mm3 == 0):
        raise CadError("invalid_geometry", "The shape does not enclose a measurable solid.")
    centroid = volume.CentreOfMass() if volume_mm3 else area.CentreOfMass()
    edges = ShapeMap()
    TopExp.MapShapes_s(shape, TopAbs_EDGE, edges)
    return {
        "bounds_mm": {"min": _coordinates(bounds.CornerMin()), "max": _coordinates(bounds.CornerMax())},
        "volume_mm3": volume_mm3,
        "surface_area_mm2": area_mm2,
        "characteristic_thickness_mm": 2 * volume_mm3 / area_mm2 if volume_mm3 else None,
        "centroid_mm": _coordinates(centroid),
        "edge_count": edges.Extent(),
    }


def _face_id(face, plate: Plate) -> str:
    surface = BRepAdaptor_Surface(face)
    if surface.GetType() == GeomAbs_Cylinder:
        return "hole"
    if surface.GetType() != GeomAbs_Plane:
        raise CadError("invalid_geometry", "The plate has an unexpected surface type.")
    plane = surface.Plane()
    direction = plane.Axis().Direction()
    normal_components = [direction.X(), direction.Y(), direction.Z()]
    coordinate_axis = max(range(3), key=lambda axis: abs(normal_components[axis]))
    coordinate = _coordinates(plane.Location())[coordinate_axis]
    limits = [plate.width_mm, plate.depth_mm, plate.thickness_mm]
    role_names = [("left", "right"), ("front", "back"), ("bottom", "top")]
    if abs(coordinate) <= Precision.Confusion_s():
        return role_names[coordinate_axis][0]
    if abs(coordinate - limits[coordinate_axis]) <= Precision.Confusion_s():
        return role_names[coordinate_axis][1]
    raise CadError("invalid_geometry", "The plate has an unexpected plane location.")


def _faces(shape):
    explorer = TopExp_Explorer(shape, TopAbs_FACE)
    while explorer.More():
        yield TopoDS.Face(explorer.Current())
        explorer.Next()


def _single_solid(shape) -> bool:
    solids = TopExp_Explorer(shape, TopAbs_SOLID)
    if not solids.More():
        return False
    solids.Next()
    return not solids.More() and not TopExp_Explorer(shape, TopAbs_FACE, TopAbs_SOLID).More()


def _oriented_plane(face):
    surface = BRepAdaptor_Surface(face)
    orientation = face.Orientation()
    if surface.GetType() != GeomAbs_Plane or orientation not in (TopAbs_FORWARD, TopAbs_REVERSED):
        return None
    plane = surface.Plane()
    normal = plane.Axis().Direction()
    return plane, normal.Reversed() if orientation == TopAbs_REVERSED else normal


def _area(shape):
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, props)
    return props.Mass()


def _volume(shape):
    return _volume_properties(shape).Mass()


def boolean_solid(operation, left, right, *, left_id, right_id, step=1):
    """Check every intermediate solid before it can feed the next operation."""
    constructors = {"fuse": BRepAlgoAPI_Fuse, "cut": BRepAlgoAPI_Cut, "common": BRepAlgoAPI_Common}
    context = f"{operation} step {step} ({left_id}, {right_id})"
    details = {"operation": operation, "step": step, "left": left_id, "right": right_id}
    try:
        builder = constructors[operation](left, right)
        if not builder.IsDone():
            raise CadError("invalid_geometry", f"{context}: Boolean construction failed.", details)
        shape = builder.Shape()
        if shape is None or shape.IsNull() or not TopExp_Explorer(shape, TopAbs_SOLID).More():
            reason = {
                "cut": "工具体已将基体完全切除，差集没有剩余实体。",
                "common": "操作数之间不存在正体积重叠区域。",
                "fuse": "并集没有生成闭合实体。",
            }
            raise CadError("empty_geometry", f"{context}: {reason[operation]}", details)
        if not BRepCheck_Analyzer(shape).IsValid():
            raise CadError("invalid_geometry", f"{context}: BRepCheck_Analyzer found invalid topology.", details)
        if TopExp_Explorer(shape, TopAbs_FACE, TopAbs_SOLID).More():
            raise CadError("invalid_geometry", f"{context}: result contains faces outside a solid.", details)
        solids = TopExp_Explorer(shape, TopAbs_SOLID)
        while solids.More():
            volume = _volume(solids.Current())
            if not math.isfinite(volume) or volume <= 0:
                raise CadError("invalid_geometry", f"{context}: solid has no finite positive volume.", details)
            solids.Next()
        return shape
    except Standard_Failure as error:
        raise CadError("invalid_geometry", f"{context}: {error}", details) from error


def _has_translated_face(shape, translated_face, normal, area):
    target_plane = BRepAdaptor_Surface(translated_face).Plane()
    tolerance = Precision.Confusion_s()
    for candidate in _faces(shape):
        oriented = _oriented_plane(candidate)
        if oriented is None:
            continue
        plane, direction = oriented
        if (not direction.IsEqual(normal, Precision.Angular_s()) or
                plane.Distance(target_plane.Location()) > tolerance or
                not math.isclose(_area(candidate), area, rel_tol=1e-8)):
            continue
        overlap = BRepAlgoAPI_Common(candidate, translated_face)
        if overlap.IsDone() and math.isclose(_area(overlap.Shape()), area, rel_tol=1e-8):
            return True
    return False


def move_planar_face(shape, face_index: int, distance: float):
    """Push or pull the entire planar face of one solid and verify the new boundary."""
    if not _single_solid(shape):
        raise CadError("unsupported_face", "Face offset requires one solid.")
    if abs(distance) <= Precision.Confusion_s():
        raise CadError("invalid_parameter", "The face offset is below the modeling tolerance.")
    face = next((face for index, face in enumerate(_faces(shape), 1) if index == face_index), None)
    oriented = None if face is None else _oriented_plane(face)
    if oriented is None:
        raise CadError("unsupported_face", "Choose a planar face of the current solid.")
    _, normal = oriented
    prism = BRepPrimAPI_MakePrism(face, gp_Vec(normal).Multiplied(distance), True)
    if not prism.IsDone():
        raise CadError("invalid_face_offset", "The selected face could not be swept.")
    constructor = BRepAlgoAPI_Fuse if distance > 0 else BRepAlgoAPI_Cut
    boolean = constructor(shape, prism.Shape())
    if not boolean.IsDone():
        raise CadError("invalid_face_offset", "The offset did not form a valid boundary.")
    boolean.SimplifyResult(True, True)
    result = boolean.Shape()
    area = _area(face)
    previous_volume = _volume(shape)
    if (
        not _single_solid(result) or not BRepCheck_Analyzer(result).IsValid()
        or not math.isclose(_volume(result) - previous_volume, area * distance,
                            rel_tol=1e-8, abs_tol=32 * math.ulp(previous_volume))
        or not _has_translated_face(result, TopoDS.Face(prism.LastShape()), normal, area)
    ):
        raise CadError("invalid_face_offset", "The offset crosses or changes the selected face boundary.")
    return result


def _display_mesh(shape, linear_deflection, face_id_for) -> dict:
    mesher = BRepMesh_IncrementalMesh(shape, linear_deflection, False, 0.10, True)
    if not mesher.IsDone():
        raise CadError("invalid_geometry", "The geometry engine could not tessellate the shape.")

    vertices = []
    triangles = []
    triangle_face_ids = []
    seen_faces = set()
    for face in _faces(shape):
        face_id = face_id_for(face, len(seen_faces) + 1)
        if face_id in seen_faces:
            raise CadError("invalid_geometry", "A shape face could not be uniquely identified.")
        seen_faces.add(face_id)

        location = TopLoc_Location()
        mesh = BRep_Tool.Triangulation_s(face, location)
        if mesh is None or mesh.NbTriangles() == 0:
            raise CadError("invalid_geometry", f"The {face_id} face did not tessellate.")
        offset = len(vertices) - 1  # OCCT mesh indices start at one.
        transform = location.Transformation()
        vertices.extend(
            _coordinates(mesh.Node(index).Transformed(transform))
            for index in range(1, mesh.NbNodes() + 1)
        )
        for index in range(1, mesh.NbTriangles() + 1):
            a, b, c = mesh.Triangle(index).Get()
            if face.Orientation() == TopAbs_REVERSED:
                b, c = c, b
            triangles.append([offset + a, offset + b, offset + c])
            triangle_face_ids.append(face_id)

    return {"vertices": vertices, "triangles": triangles, "face_ids": triangle_face_ids}


def inspect_plate(plate: Plate) -> tuple[dict, dict]:
    try:
        solid = build_plate(plate)
        deflection = max(Precision.Confusion_s(), min(0.05, plate.hole_radius_mm * 0.005))
        mesh = _display_mesh(solid, deflection, lambda face, _: _face_id(face, plate))
        if set(mesh["face_ids"]) != FACE_IDS:
            raise CadError("invalid_geometry", "The plate does not contain the expected topology.")
        return _measurements(solid, requires_volume=True), mesh
    except Standard_Failure as failure:
        message = str(failure) or "The geometry engine could not build the plate."
        raise CadError("invalid_geometry", message) from None


def _trsf_matrix(trsf):
    return (
        trsf.Value(1, 1), trsf.Value(1, 2), trsf.Value(1, 3), trsf.Value(1, 4),
        trsf.Value(2, 1), trsf.Value(2, 2), trsf.Value(2, 3), trsf.Value(2, 4),
        trsf.Value(3, 1), trsf.Value(3, 2), trsf.Value(3, 3), trsf.Value(3, 4),
    )


def _partner_entry(cache: list, base):
    for entry in cache:
        if entry[0].IsPartner(base):
            return entry[1]
    return None


def _base_profile(base) -> dict:
    bounds = Bnd_Box()
    BRepBndLib.AddOptimal_s(base, bounds, False, False)
    lower = _coordinates(bounds.CornerMin())
    upper = _coordinates(bounds.CornerMax())
    part_size = max(u - l for l, u in zip(lower, upper))
    deflection = max(Precision.Confusion_s(), part_size * 0.001)

    volume = _volume_properties(base)
    area = GProp_GProps()
    BRepGProp.SurfaceProperties_s(base, area)
    vol_val = abs(volume.Mass())
    area_val = area.Mass()
    if not all(math.isfinite(v) for v in (vol_val, area_val)) or area_val <= 0:
        raise CadError("invalid_geometry", "The shape is not measurable.")
    edges = ShapeMap()
    TopExp.MapShapes_s(base, TopAbs_EDGE, edges)

    mesh = _display_mesh(base, deflection, lambda _, index: index)
    return {
        "volume_mm3": vol_val,
        "surface_area_mm2": area_val,
        "bounds": [lower, upper],
        "vol_com": volume.CentreOfMass().Coord(),
        "area_com": area.CentreOfMass().Coord(),
        "edge_count": edges.Extent(),
        "face_count": len(set(mesh["face_ids"])),
        "vertices": mesh["vertices"],
        "triangles": mesh["triangles"],
        "face_ordinals": mesh["face_ids"],
    }


def _placed_bounds(shape, profile):
    box = Bnd_Box()
    trsf = shape.Location().Transformation()
    if trsf.Form() in (gp_Identity, gp_Translation):
        for point in profile["bounds"]:
            box.Add(gp_Pnt(*point).Transformed(trsf))
    else:
        BRepBndLib.AddOptimal_s(shape, box, False, False)
    return box


def _placed_measurements(shape, profiles, requires_volume=False):
    profile = _partner_entry(profiles, shape)
    if profile is None or (requires_volume and not profile["volume_mm3"]):
        if requires_volume:
            from .preprocess import _orient_positive_solid
            shape = _orient_positive_solid(shape)
        return _measurements(shape, requires_volume=requires_volume)
    bounds = _placed_bounds(shape, profile)
    vol, area = profile["volume_mm3"], profile["surface_area_mm2"]
    center = gp_Pnt(*profile["vol_com" if vol else "area_com"]).Transformed(shape.Location().Transformation())
    return dict(bounds_mm=dict(min=_coordinates(bounds.CornerMin()), max=_coordinates(bounds.CornerMax())),
                volume_mm3=vol, surface_area_mm2=area, characteristic_thickness_mm=2 * vol / area if vol else None,
                centroid_mm=_coordinates(center), edge_count=profile["edge_count"])


def _inspect_assembly(instances, terminal_id: str, cache) -> tuple[dict, dict]:
    combined_vertices: list[list[float]] = []
    combined_triangles: list[list[int]] = []
    combined_face_ids: list[str] = []
    combined_instance_ids: list[str] = []

    total_bounds = Bnd_Box()
    total_volume = 0.0
    total_area = 0.0
    vol_wx = vol_wy = vol_wz = 0.0
    area_wx = area_wy = area_wz = 0.0
    total_edges = 0

    for instance_id, shape in instances:
        base = shape.Located(TopLoc_Location())
        profile = _partner_entry(cache, base)
        if profile is None:
            profile = _base_profile(base)
            cache.append((base, profile))

        loc_trsf = shape.Location().Transformation()
        r11, r12, r13, tx, r21, r22, r23, ty, r31, r32, r33, tz = _trsf_matrix(loc_trsf)
        offset = len(combined_vertices)
        inst_verts = [
            [
                r11 * x + r12 * y + r13 * z + tx,
                r21 * x + r22 * y + r23 * z + ty,
                r31 * x + r32 * y + r33 * z + tz,
            ]
            for x, y, z in profile["vertices"]
        ]
        combined_vertices.extend(inst_verts)
        if shape.Orientation() == TopAbs_REVERSED:
            combined_triangles.extend([offset + a, offset + c, offset + b] for a, b, c in profile["triangles"])
        else:
            combined_triangles.extend([offset + a, offset + b, offset + c] for a, b, c in profile["triangles"])
        prefix = f"{terminal_id}:{instance_id}:face:"
        combined_face_ids.extend(f"{prefix}{ordinal}" for ordinal in profile["face_ordinals"])
        combined_instance_ids.extend([instance_id] * len(profile["triangles"]))

        total_bounds.Add(_placed_bounds(shape, profile))
        vol = profile["volume_mm3"]
        area = profile["surface_area_mm2"]
        total_volume += vol
        total_area += area
        total_edges += profile["edge_count"]
        if vol > 0:
            vc = gp_Pnt(*profile["vol_com"]).Transformed(loc_trsf)
            vol_wx += vol * vc.X()
            vol_wy += vol * vc.Y()
            vol_wz += vol * vc.Z()
        ac = gp_Pnt(*profile["area_com"]).Transformed(loc_trsf)
        area_wx += area * ac.X()
        area_wy += area * ac.Y()
        area_wz += area * ac.Z()

    if total_area <= 0:
        raise CadError("invalid_geometry", "The shape is not measurable.")
    if total_volume > 0:
        centroid = [vol_wx / total_volume, vol_wy / total_volume, vol_wz / total_volume]
    else:
        centroid = [area_wx / total_area, area_wy / total_area, area_wz / total_area]
    if not all(map(math.isfinite, centroid)):
        raise CadError("invalid_geometry", "The geometry engine returned an invalid coordinate.")

    measurements = {
        "bounds_mm": {
            "min": _coordinates(total_bounds.CornerMin()),
            "max": _coordinates(total_bounds.CornerMax()),
        },
        "volume_mm3": total_volume,
        "surface_area_mm2": total_area,
        "characteristic_thickness_mm": 2 * total_volume / total_area if total_volume else None,
        "centroid_mm": centroid,
        "edge_count": total_edges,
        "instance_count": len(instances),
        "volume_basis": "sum_of_instances",
    }
    mesh = {
        "vertices": combined_vertices,
        "triangles": combined_triangles,
        "face_ids": combined_face_ids,
        "instance_ids": combined_instance_ids,
    }
    return measurements, mesh


def inspect_shape(shape, terminal_id: str, instances=(), *, profiles=None) -> tuple[dict, dict, list[str]]:
    try:
        if instances:
            measurements, mesh = _inspect_assembly(instances, terminal_id, [] if profiles is None else profiles)
            return measurements, mesh, []
        measurements = _measurements(shape, requires_volume=False)
        bounds = measurements["bounds_mm"]
        size = max(upper - lower for lower, upper in zip(bounds["min"], bounds["max"]))
        deflection = max(Precision.Confusion_s(), size * 0.001)
        movable = []
        single_solid = _single_solid(shape)

        def face_id(face, index):
            identifier = f"{terminal_id}:face:{index}"
            if single_solid and _oriented_plane(face) is not None:
                movable.append(identifier)
            return identifier

        mesh = _display_mesh(shape, deflection, face_id)
        return measurements, mesh, movable
    except Standard_Failure as failure:
        message = str(failure) or "The geometry engine could not inspect the shape."
        raise CadError("invalid_geometry", message) from None
