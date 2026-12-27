from dataclasses import dataclass, field
from io import BytesIO
from functools import lru_cache
from hashlib import sha256
import json
import math
import re

from OCP.BRep import BRep_Builder
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon,
    BRepBuilderAPI_MakeWire, BRepBuilderAPI_RightCorner, BRepBuilderAPI_Transform,
)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer, BRepFilletAPI_MakeFillet
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakePipeShell, BRepOffsetAPI_ThruSections
from OCP.BRepPrimAPI import (
    BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder,
    BRepPrimAPI_MakePrism, BRepPrimAPI_MakeRevol, BRepPrimAPI_MakeSphere,
)
from OCP.BRepTools import BRepTools
from OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as ShapeMap
from OCP.gp import gp_Ax1, gp_Ax2, gp_Circ, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.Standard import Standard_Failure
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Shape

from .constraints import solve_profile
from .errors import CadError
from .geometry import boolean_solid, move_planar_face
from .parameters import bind_parameters, resolve_parameters
from .plate import finite_number

MODEL_TYPE = "feature_model"
PUBLIC_FEATURE_KINDS = (
    "box", "cylinder", "sphere", "cone", "sketch", "extrude", "revolve",
    "loft", "sweep", "boolean", "transform", "fillet", "chamfer", "assembly", "offset_face",
)
MAX_FEATURES = 1024
MAX_EMBEDDED_BREP_BYTES = 16 * 1024 * 1024
_ID = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}\Z")
_ORIGIN = (0, 0, 0)
_Z = (0, 0, 1)
_PRIMITIVE_FIELDS = {
    "box": ("origin_mm", "width_mm", "depth_mm", "height_mm"),
    "cylinder": ("origin_mm", "axis_direction", "radius_mm", "height_mm"),
    "cone": ("origin_mm", "axis_direction", "radius1_mm", "radius2_mm", "height_mm"),
    "sphere": ("center_mm", "radius_mm"),
}
_FEATURE_METADATA = {
    "id", "kind", "label", "material", "phase", "role", "color_rgb", "source_sha256",
}
_PLANES = {
    "xy": ((1, 0, 0), (0, 1, 0), _Z),
    "xz": ((1, 0, 0), _Z, (0, -1, 0)),
    "yz": ((0, 1, 0), _Z, (1, 0, 0)),
}


@dataclass(frozen=True)
class Profile:
    wire: object
    normal: tuple[int, int, int]
    diagnostics: dict | None = None


@dataclass(frozen=True)
class ModelShape:
    shape: TopoDS_Shape
    instances: tuple[tuple[str, TopoDS_Shape], ...]
    sketches: dict = field(default_factory=dict)
    shapes: dict[str, TopoDS_Shape] = field(default_factory=dict)
    leaf_shape_ids: tuple[str, ...] = ()


class FeatureParameterError(CadError, ValueError):
    """Invalid caller input with the same structured error as other CAD requests."""


def validate_feature(feature: object, *, allow_embedded_brep: bool = False, replay: bool = False) -> dict:
    if not isinstance(feature, dict):
        raise CadError("invalid_parameter", "A feature must be a JSON object.")
    feature_id = feature.get("id")
    if not isinstance(feature_id, str) or _ID.fullmatch(feature_id) is None:
        raise CadError("invalid_parameter", "A feature id must be a name of up to 64 ASCII characters.")
    kind = feature.get("kind")
    if kind == "brep" and allow_embedded_brep:
        data = feature.get("data")
        if not isinstance(data, str) or len(data) > MAX_EMBEDDED_BREP_BYTES or not data.isascii():
            raise CadError("invalid_parameter", "Imported BRep data must be bounded ASCII.")
    elif kind not in PUBLIC_FEATURE_KINDS:
        raise CadError("unsupported_feature", "This feature kind is unavailable.")
    elif not replay and kind in _PRIMITIVE_FIELDS:
        fields = _PRIMITIVE_FIELDS[kind]
        unexpected = sorted(feature.keys() - _FEATURE_METADATA - set(fields))
        if unexpected:
            supported = ", ".join(fields)
            if kind in ("cylinder", "cone"):
                supported = supported.replace("origin_mm", "origin_mm (base center)")
            elif kind == "box":
                supported = supported.replace("origin_mm", "origin_mm (minimum corner)")
            raise FeatureParameterError(
                "invalid_parameter",
                f"{feature_id}: {kind} supports {supported}. Unsupported fields: "
                + ", ".join(repr(key) for key in unexpected),
                {"feature_id": feature_id, "kind": kind, "unsupported_fields": unexpected,
                 "supported_fields": list(fields)},
            )
    return feature


def _scalar(feature: dict, key: str, *, positive: bool = True) -> float:
    value = finite_number(feature.get(key), key)
    if positive and value <= 0:
        raise CadError("invalid_parameter", f"{key} must be positive.")
    return value


def _vector(value: object, key: str, length: int = 3) -> tuple[float, ...]:
    if not isinstance(value, (tuple, list)) or len(value) != length:
        raise CadError("invalid_parameter", f"{key} must contain {length} coordinates.")
    return tuple(finite_number(item, key) for item in value)


def _point(feature: dict, key: str = "origin_mm") -> gp_Pnt:
    return gp_Pnt(*_vector(feature.get(key, _ORIGIN), key))


def _direction(feature: dict, key: str = "axis_direction") -> gp_Dir:
    vector = _vector(feature.get(key, _Z), key)
    if math.hypot(*vector) <= 1e-12:
        raise CadError("invalid_parameter", f"{key} must be nonzero.")
    return gp_Dir(*vector)


def _angle(feature: dict) -> float:
    angle = _scalar(feature, "angle_deg", positive=False)
    if not 0 < abs(angle) <= 360:
        raise CadError("invalid_parameter", "angle_deg must have nonzero magnitude from 0 to 360 degrees.")
    return math.radians(angle)


def _wire(points: list[tuple[float, ...]], *, closed: bool):
    polygon = BRepBuilderAPI_MakePolygon()
    for index, coords in enumerate(points):
        polygon.Add(gp_Pnt(*coords))
        if index and not polygon.Added():
            raise CadError("invalid_geometry", "Consecutive wire vertices must be distinct.")
    if closed:
        polygon.Close()
    if not polygon.IsDone():
        raise CadError("invalid_geometry", "The points did not form a wire.")
    return polygon.Wire()


def _sketch(feature: dict) -> Profile:
    plane = feature.get("plane", "xy")
    if not isinstance(plane, str) or plane not in _PLANES:
        raise CadError("invalid_parameter", "A sketch plane must be xy, xz, or yz.")
    u, v, normal = _PLANES[plane]
    origin = _vector(feature.get("origin_mm", _ORIGIN), "origin_mm")
    profile = feature.get("profile")
    diagnostics = None
    offset = (0, 0)
    if profile == "constrained":
        solved, diagnostics = solve_profile(feature)
        offset = solved.get("offset_mm", offset)
        feature = {**feature, **solved}
        profile = solved["profile"]
    if profile == "circle":
        center = [origin[i] + offset[0] * u[i] + offset[1] * v[i] for i in range(3)]
        axis = gp_Ax2(gp_Pnt(*center), gp_Dir(*normal), gp_Dir(*u))
        edge = BRepBuilderAPI_MakeEdge(gp_Circ(axis, _scalar(feature, "radius_mm"))).Edge()
        wire = BRepBuilderAPI_MakeWire(edge).Wire()
    else:
        if profile == "rectangle":
            width = _scalar(feature, "width_mm")
            depth = _scalar(feature, "depth_mm")
            section = [(0, 0), (width, 0), (width, depth), (0, depth)]
        elif profile == "polygon":
            points = feature.get("points_mm")
            if not isinstance(points, list) or not 3 <= len(points) <= 256:
                raise CadError("invalid_parameter", "A polygon needs 3 to 256 points.")
            section = [_vector(point, "points_mm", 2) for point in points]
        else:
            raise CadError(
                "invalid_parameter",
                "A sketch needs a rectangle, circle, polygon, or constrained profile. "
                "Pass 'profile' as a string ('rectangle'|'circle'|'polygon'|'constrained') "
                "with width_mm/depth_mm, radius_mm, or points_mm at the top level of the feature dict.",
            )
        coords = [
            tuple(origin[i] + x * u[i] + y * v[i] for i in range(3))
            for x, y in section
        ]
        wire = _wire(coords, closed=True)
    return Profile(wire, normal, diagnostics)


def _profile_face(profile: Profile) -> TopoDS_Shape:
    face = BRepBuilderAPI_MakeFace(profile.wire, True)
    if not face.IsDone():
        raise CadError("invalid_geometry", "The sketch boundary did not form a planar face.")
    return face.Face()


def _require_shape(builder) -> TopoDS_Shape:
    if not builder.IsDone():
        raise CadError("invalid_geometry", "The geometry engine could not build this feature.")
    return builder.Shape()


def _reference(values: dict, value: object, *, profile: bool = False):
    if not isinstance(value, str) or value not in values:
        raise CadError("invalid_feature_reference", "Feature references must identify earlier features.")
    referenced = values[value]
    if isinstance(referenced, Profile) != profile:
        suffix = "sketch profile" if profile else "shape-producing feature"
        raise CadError("invalid_feature_reference", f"Reference '{value}' must identify a {suffix}.")
    if isinstance(referenced, ModelShape):
        return referenced.shape
    return referenced


def _primitive(feature: dict):
    kind = feature["kind"]
    if kind == "box":
        return BRepPrimAPI_MakeBox(
            _point(feature), _scalar(feature, "width_mm"),
            _scalar(feature, "depth_mm"), _scalar(feature, "height_mm"),
        ).Shape()
    if kind == "sphere":
        return BRepPrimAPI_MakeSphere(_point(feature, "center_mm"), _scalar(feature, "radius_mm")).Shape()
    axis = gp_Ax2(_point(feature), _direction(feature))
    height = _scalar(feature, "height_mm")
    if kind == "cylinder":
        return BRepPrimAPI_MakeCylinder(axis, _scalar(feature, "radius_mm"), height).Shape()
    start = _scalar(feature, "radius1_mm", positive=False)
    end = _scalar(feature, "radius2_mm", positive=False)
    if min(start, end) < 0 or start == end:
        raise CadError("invalid_parameter", "Cone radii must be nonnegative and different.")
    return BRepPrimAPI_MakeCone(axis, start, end, height).Shape()


def _boolean(feature: dict, values: dict) -> TopoDS_Shape:
    operation = feature.get("operation")
    if operation not in ("fuse", "cut", "common"):
        raise CadError("invalid_parameter", "A Boolean operation must be fuse, cut, or common.")
    left = _reference(values, feature.get("left"))
    right = _reference(values, feature.get("right"))
    if not all(TopExp_Explorer(shape, TopAbs_SOLID).More() for shape in (left, right)):
        raise CadError("invalid_feature_reference", "A Boolean operation requires solid operands.")
    return boolean_solid(operation, left, right, left_id=feature["left"], right_id=feature["right"])


def placement_transform(feature: dict) -> gp_Trsf:
    transform = gp_Trsf()
    rotation = feature.get("rotation")
    if rotation is not None:
        if not isinstance(rotation, dict):
            raise CadError("invalid_parameter", "rotation must describe an axis and an angle.")
        axis = gp_Ax1(_point(rotation, "axis_origin_mm"), _direction(rotation))
        transform.SetRotation(axis, _angle(rotation))
    translation = gp_Trsf()
    translation.SetTranslation(gp_Vec(*_vector(feature.get("translation_mm", _ORIGIN), "translation_mm")))
    translation.Multiply(transform)
    return translation


def _transform(feature: dict, source: TopoDS_Shape) -> TopoDS_Shape:
    return _require_shape(BRepBuilderAPI_Transform(source, placement_transform(feature), True))


def _assembly(feature: dict, values: dict) -> ModelShape:
    from OCP.TopLoc import TopLoc_Location

    definitions = feature.get("instances")
    if not isinstance(definitions, list) or not 1 <= len(definitions) <= 1024:
        raise CadError("invalid_parameter", "An assembly needs 1 to 1024 instances.")
    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    instances = {}
    for definition in definitions:
        instance_id = definition.get("id") if isinstance(definition, dict) else None
        if not isinstance(instance_id, str) or _ID.fullmatch(instance_id) is None or instance_id in instances:
            raise CadError("invalid_parameter", "Assembly instance ids must be unique ASCII names.")
        source = _reference(values, definition.get("source"))
        instance = source.Moved(TopLoc_Location(placement_transform(definition)))
        instances[instance_id] = instance
        builder.Add(compound, instance)
    return ModelShape(compound, tuple(instances.items()))


def _loft(feature: dict, values: dict) -> TopoDS_Shape:
    sections = feature.get("profiles")
    if not isinstance(sections, list) or not 2 <= len(sections) <= 32:
        raise CadError("invalid_parameter", "A loft needs 2 to 32 sketch profiles.")
    ruled = feature.get("ruled", False)
    if not isinstance(ruled, bool):
        raise CadError("invalid_parameter", "ruled must be Boolean.")
    loft = BRepOffsetAPI_ThruSections(True, ruled)
    for profile_id in sections:
        loft.AddWire(_reference(values, profile_id, profile=True).wire)
    loft.Build()
    return _require_shape(loft)


def _sweep(feature: dict, profile: Profile) -> TopoDS_Shape:
    points = feature.get("path_points_mm")
    if not isinstance(points, list) or not 2 <= len(points) <= 128:
        raise CadError("invalid_parameter", "A sweep path needs 2 to 128 points.")
    path = _wire([_vector(point, "path_points_mm") for point in points], closed=False)
    pipe = BRepOffsetAPI_MakePipeShell(path)
    pipe.SetTransitionMode(BRepBuilderAPI_RightCorner)
    pipe.Add(profile.wire, False, False)
    pipe.Build()
    _require_shape(pipe)
    if not pipe.MakeSolid():
        raise CadError("invalid_geometry", "The sweep could not be closed into a solid.")
    return pipe.Shape()


def _round_edges(feature: dict, values: dict) -> TopoDS_Shape:
    source = _reference(values, feature.get("source"))
    edges = ShapeMap()
    TopExp.MapShapes_s(source, TopAbs_EDGE, edges)
    indices = feature.get("edge_indices")
    if (
        not isinstance(indices, list) or not indices
        or any(type(index) is not int or not 1 <= index <= edges.Extent() for index in indices)
        or len(indices) != len(set(indices))
    ):
        raise CadError("invalid_parameter", "edge_indices must identify distinct edges of the source feature.")
    if feature["kind"] == "fillet":
        builder = BRepFilletAPI_MakeFillet(source)
        amount = _scalar(feature, "radius_mm")
    else:
        builder = BRepFilletAPI_MakeChamfer(source)
        amount = _scalar(feature, "distance_mm")
    for index in indices:
        builder.Add(amount, TopoDS.Edge(edges.FindKey(index)))
    builder.Build()
    return _require_shape(builder)


def _build_feature(feature: dict, values: dict):
    kind = feature["kind"]
    if kind in ("box", "cylinder", "sphere", "cone"):
        return _primitive(feature)
    if kind == "sketch":
        return _sketch(feature)
    if kind == "boolean":
        return _boolean(feature, values)
    if kind == "transform":
        return _transform(feature, _reference(values, feature.get("source")))
    if kind == "offset_face":
        face_index = feature.get("face_index")
        if type(face_index) is not int or face_index < 1:
            raise CadError("invalid_parameter", "face_index must be a positive integer.")
        source_id = feature.get("source")
        source = _reference(values, source_id)
        if isinstance(values[source_id], ModelShape):
            raise CadError("unsupported_face", "Move the face on the part definition, not the assembly instance.")
        return move_planar_face(source, face_index, _scalar(feature, "distance_mm", positive=False))
    if kind == "assembly":
        return _assembly(feature, values)
    if kind == "loft":
        return _loft(feature, values)
    if kind in ("fillet", "chamfer"):
        return _round_edges(feature, values)
    if kind == "brep":
        imported = TopoDS_Shape()
        BRepTools.Read_s(imported, BytesIO(feature["data"].encode("ascii")), BRep_Builder())
        return imported
    profile = _reference(values, feature.get("profile"), profile=True)
    if kind == "sweep":
        return _sweep(feature, profile)
    if kind == "extrude":
        distance = _scalar(feature, "distance_mm", positive=False)
        if distance == 0:
            raise CadError("invalid_parameter", "Extrusion distance must be nonzero.")
        vector = gp_Vec(*(component * distance for component in profile.normal))
        return _require_shape(BRepPrimAPI_MakePrism(_profile_face(profile), vector))
    axis = gp_Ax1(_point(feature, "axis_origin_mm"), _direction(feature))
    return _require_shape(BRepPrimAPI_MakeRevol(_profile_face(profile), axis, _angle(feature)))


@lru_cache(maxsize=64)
def _read_profile(path, mtime_ns):
    return json.loads(path.read_bytes())


def _replay_brep(shape, feature, cache):
    from OCP.TopLoc import TopLoc_Location
    from .geometry import _base_profile
    from .service import _write_cache
    from .storage import _plain_path

    directory, profiles = cache
    key = sha256(feature["data"].encode("ascii")).hexdigest()
    if key != feature["data_ref"]:
        raise CadError("invalid_workspace_state", "Imported BRep digest mismatch.")
    path = directory / f"brep-profile-v2-{key}.json"
    base = shape.Located(TopLoc_Location())
    try:
        profile = _read_profile(path, path.stat().st_mtime_ns)
    except (OSError, ValueError):
        if not BRepCheck_Analyzer(shape).IsValid():
            raise CadError("invalid_geometry", "The geometry engine found an invalid shape.")
        profile = None
    if profile is None or (profiles is not None and "vertices" not in profile):
        # Read-only snapshots need validity, not a second display tessellation.
        profile = _base_profile(base) if profiles is not None else {"valid": True}
        try:
            directory.mkdir(parents=True, exist_ok=True)
            _plain_path(directory, directory=True)
            _plain_path(path, directory=False, may_be_missing=True)
            _write_cache(path, json.dumps(profile, allow_nan=False, separators=(",", ":")).encode())
        except OSError:
            pass
    if profiles is not None:
        profiles.append((base, profile))


def compile_model(features: list[dict], variables: dict | None = None, *, replay: bool = False,
                  profile_cache=None) -> ModelShape:
    if not isinstance(features, list) or not 1 <= len(features) <= MAX_FEATURES:
        raise CadError("invalid_parameter", f"A model needs 1 to {MAX_FEATURES} features.")
    resolved = resolve_parameters({} if variables is None else variables)
    values = {}
    sketches = {}
    shapes = {}
    terminal = None
    for definition in features:
        feature = validate_feature(definition, allow_embedded_brep=True, replay=replay)
        feature_id = feature["id"]
        if feature_id in values:
            raise CadError("duplicate_feature", f"Duplicate feature id '{feature_id}'.")
        try:
            value = _build_feature(bind_parameters(feature, resolved), values)
            if isinstance(value, Profile):
                terminal = _profile_face(value)
                if value.diagnostics is not None:
                    sketches[feature_id] = value.diagnostics
            else:
                terminal = value.shape if isinstance(value, ModelShape) else value
            if terminal.IsNull() or not TopExp_Explorer(terminal, TopAbs_FACE).More():
                raise CadError("empty_geometry", "The feature contains no faces.")
            if replay and feature["kind"] == "brep" and feature.get("data_ref") and profile_cache:
                _replay_brep(terminal, feature, profile_cache)
            elif feature["kind"] not in ("assembly", "boolean") and not BRepCheck_Analyzer(terminal).IsValid():
                raise CadError("invalid_geometry", "The geometry engine found an invalid shape.")
        except CadError as error:
            details = error.details
            if feature["kind"] == "boolean":
                details = {"feature_id": feature_id, **(details or {})}
            raise CadError(error.code, f"{feature_id}: {error}", details) from None
        except Standard_Failure as failure:
            message = str(failure) or "The geometry engine failed to build the feature."
            raise CadError("invalid_geometry", f"{feature_id}: {message}") from None
        values[feature_id] = value
        shapes[feature_id] = terminal
    referenced_ids: set[str] = set()
    for definition in features:
        referenced_ids |= _dependencies(definition)
    # Keep the top-level definitions as well as the flattened display instances.
    # A final explicit assembly only consumes the sources it actually references.
    leaf_shape_ids = tuple(
        fid for fid in shapes
        if fid not in referenced_ids and not isinstance(values[fid], Profile)
    ) or (features[-1]["id"],)
    if len(leaf_shape_ids) > 1:
        compound = TopoDS_Compound()
        builder = BRep_Builder()
        builder.MakeCompound(compound)
        merged_instances: list[tuple[str, TopoDS_Shape]] = []
        seen_inst_ids: set[str] = set()
        for fid in leaf_shape_ids:
            val = values[fid]
            if isinstance(val, ModelShape) and val.instances:
                for inst_id, inst_shape in val.instances:
                    uid = inst_id if inst_id not in seen_inst_ids else f"{fid}_{inst_id}"
                    seen_inst_ids.add(uid)
                    merged_instances.append((uid, inst_shape))
                    builder.Add(compound, inst_shape)
            else:
                shp = shapes[fid]
                uid = fid if fid not in seen_inst_ids else f"part_{fid}"
                seen_inst_ids.add(uid)
                merged_instances.append((uid, shp))
                builder.Add(compound, shp)
        return ModelShape(compound, tuple(merged_instances), sketches, shapes, leaf_shape_ids)
    leaf_id = leaf_shape_ids[0]
    value = values[leaf_id]
    instances = value.instances if isinstance(value, ModelShape) else ()
    return ModelShape(shapes[leaf_id], instances, sketches, shapes, leaf_shape_ids)


def build_model(features: list[dict], variables: dict | None = None) -> TopoDS_Shape:
    """Recompute a saved feature graph and return the final feature's shape."""
    compiled = compile_model(features, variables, replay=True)
    return compiled.shapes[features[-1]["id"]]


def _dependencies(feature: dict) -> set[str]:
    kind = feature["kind"]
    if kind == "assembly":
        instances = feature.get("instances")
        references = [instance.get("source") for instance in instances if isinstance(instance, dict)] \
            if isinstance(instances, list) else ()
    elif kind == "loft":
        profiles = feature.get("profiles")
        references = profiles if isinstance(profiles, list) else ()
    elif kind in ("extrude", "revolve", "sweep"):
        references = [feature.get("profile")]
    elif kind == "boolean":
        references = [feature.get("left"), feature.get("right")]
    elif kind in ("transform", "fillet", "chamfer", "offset_face"):
        references = [feature.get("source")]
    else:
        references = ()
    return {reference for reference in references if isinstance(reference, str)}


def check_topology_references(previous: dict, current: dict) -> None:
    reference_fields = {"fillet": "edge_indices", "chamfer": "edge_indices", "offset_face": "face_index"}
    old_features = previous["features"]
    if not any(feature["kind"] in reference_fields for feature in old_features):
        return
    old_variables = resolve_parameters(previous.get("variables", {}))
    new_variables = resolve_parameters(current.get("variables", {}))
    previous_by_id = {
        feature["id"]: bind_parameters(feature, old_variables) for feature in old_features
    }
    changed = set()
    for feature in current["features"]:
        evaluated = bind_parameters(feature, new_variables)
        feature_id = feature["id"]
        prior = previous_by_id.get(feature_id)
        dirty_dependencies = bool(_dependencies(evaluated) & changed)
        field = reference_fields.get(evaluated["kind"])
        if (
            field and prior and evaluated["kind"] == prior["kind"]
            and (dirty_dependencies or (field == "face_index" and evaluated.get("source") != prior.get("source")))
            and evaluated.get(field) == prior.get(field)
        ):
            if field == "face_index":
                raise CadError("stale_face_reference", f"{feature_id}: reselect its face after the upstream change.")
            raise CadError("stale_edge_reference", f"{feature_id}: reselect its edges after the upstream change.")
        if dirty_dependencies or evaluated != prior:
            changed.add(feature_id)
