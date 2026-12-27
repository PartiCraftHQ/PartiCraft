"""Exchange exact shapes through OCCT and read geometry from legacy archives."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from hashlib import file_digest, sha256
from io import BytesIO
import math
import os
from pathlib import Path
from shutil import copyfile
import stat
import sys
from threading import Lock
from uuid import UUID, uuid4
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from .errors import CadError, check_cad_wait
from .naming import _is_windows_reserved_name, normalize_explicit_step_alias, sanitize_semantic_stem
from .storage import _plain_path, locked_state, save_state

MAX_INPUT_BYTES = 64 * 1024 * 1024
MAX_BREP_BYTES = 16 * 1024 * 1024
FORMATS = {
    ".brep": "brep", ".brp": "brep", ".step": "step", ".stp": "step",
    ".iges": "iges", ".igs": "iges", ".fcstd": "legacy", ".stl": "stl", ".obj": "obj",
}
WRITABLE = {"brep", "step", "iges"}
EXCHANGE_ACTIONS = {"import_model", "export_model"}
_STEP_WRITER_LOCK = Lock()
_LEGACY_PRIMITIVES = {
    "Part::Box": ("box", {"width_mm": "Length", "depth_mm": "Width", "height_mm": "Height"}),
    "Part::Cylinder": ("cylinder", {"radius_mm": "Radius", "height_mm": "Height"}),
    "Part::Sphere": ("sphere", {"radius_mm": "Radius"}),
}
_LEGACY_BOOLEANS = {"Part::Cut": "cut", "Part::Fuse": "fuse", "Part::Common": "common"}


def _stage_external_file(workspace: Path, raw_path: Path) -> Path:
    from tianix_solver_sdk.workspace import atomic_bytes

    raw_text = str(raw_path)
    if (
        raw_text.startswith(("\\\\.\\", "\\\\?\\"))
        or ".." in raw_path.parts
        or any(_is_windows_reserved_name(part) for part in raw_path.parts if part and part not in ("\\", "/"))
        or _is_windows_reserved_name(raw_path.name)
    ):
        raise CadError("invalid_parameter", "The external geometry path is not allowed.")
    suffix = raw_path.suffix.lower()
    if suffix not in FORMATS:
        raise CadError("unsupported_format", "Choose a STEP, IGES, BRep, STL, OBJ or FCStd geometry file.")
    try:
        st = raw_path.lstat()
    except OSError:
        raise CadError("invalid_parameter", "The external geometry file does not exist or is inaccessible.") from None
    reparse = getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if stat.S_ISLNK(st.st_mode) or reparse or not stat.S_ISREG(st.st_mode):
        raise CadError("invalid_parameter", "External geometry files must be ordinary regular files.")
    if st.st_size <= 0:
        raise CadError("invalid_parameter", "The external geometry file is empty.")
    if st.st_size > MAX_INPUT_BYTES:
        raise CadError("invalid_parameter", "The CAD file exceeds the current 64 MiB import limit.")

    try:
        with raw_path.open("rb") as stream:
            payload = stream.read(MAX_INPUT_BYTES + 1)
    except OSError:
        raise CadError("invalid_parameter", "The external geometry file could not be read.") from None
    if not payload:
        raise CadError("invalid_parameter", "The external geometry file is empty.")
    if len(payload) > MAX_INPUT_BYTES:
        raise CadError("invalid_parameter", "The CAD file exceeds the current 64 MiB import limit.")

    digest = sha256(payload).hexdigest()
    safe_stem = sanitize_semantic_stem(raw_path.stem) or f"imported-{digest[:8]}"
    inputs_dir = workspace / "inputs"
    inputs_dir.mkdir(exist_ok=True)
    _plain_path(inputs_dir, directory=True)
    dest_dir = inputs_dir / "imported"
    dest_dir.mkdir(exist_ok=True)
    _plain_path(dest_dir, directory=True)
    dest_dir_resolved = dest_dir.resolve()
    if not dest_dir_resolved.is_relative_to(workspace):
        raise CadError("invalid_parameter", "The imported geometry directory must stay inside the workspace.")

    dest = dest_dir_resolved / f"{safe_stem}{suffix}"
    if dest.exists():
        _plain_path(dest, directory=False)
        try:
            with dest.open("rb") as existing:
                if file_digest(existing, "sha256").hexdigest() == digest:
                    return dest
        except OSError:
            pass
        dest = dest_dir_resolved / f"{safe_stem}-{digest[:8]}{suffix}"
        if dest.exists():
            _plain_path(dest, directory=False)
            try:
                with dest.open("rb") as existing:
                    if file_digest(existing, "sha256").hexdigest() == digest:
                        return dest
            except OSError:
                pass
            dest = dest_dir_resolved / f"{safe_stem}-{digest[:16]}{suffix}"

    atomic_bytes(dest, payload)
    return dest


def _project_file(workspace: Path, name: object) -> Path:
    if not isinstance(name, str) or not name.strip():
        raise CadError("invalid_parameter", "Choose an existing project geometry file.")
    workspace = workspace.resolve()
    raw_path = Path(name)
    if raw_path.is_absolute():
        if ".." in raw_path.parts:
            raise CadError("invalid_parameter", "The geometry file path must not contain parent traversals.")
        try:
            resolved = raw_path.resolve()
        except OSError:
            resolved = None
        if resolved is not None and resolved.is_relative_to(workspace):
            path = resolved
        else:
            return _stage_external_file(workspace, raw_path)
    else:
        path = (workspace / raw_path).resolve()
        if not path.is_relative_to(workspace) or not path.is_file():
            raise CadError("invalid_parameter", "The geometry file must be inside the current project workspace.")
    if not path.is_file():
        raise CadError("invalid_parameter", "The geometry file must be inside the current project workspace.")
    if path.suffix.lower() not in FORMATS:
        raise CadError("unsupported_format", "Choose a STEP, IGES, BRep, STL, OBJ or FCStd geometry file.")
    if path.stat().st_size > MAX_INPUT_BYTES:
        raise CadError("invalid_parameter", "The CAD file exceeds the current 64 MiB import limit.")
    return path


def serialize_shape(shape) -> str:
    from OCP.BRepTools import BRepTools
    from OCP.TopTools import TopTools_FormatVersion_VERSION_3

    stream = BytesIO()
    BRepTools.Write_s(shape, stream, False, False, TopTools_FormatVersion_VERSION_3)
    data = stream.getvalue()
    if len(data) > MAX_BREP_BYTES:
        raise CadError("geometry_limit", "The imported geometry exceeds the current document size limit.")
    return data.decode("ascii")


def read_brep(data: bytes):
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape

    if not data.startswith((b"DBRep_DrawableShape", b"\nCASCADE Topology", b"CASCADE Topology")):
        raise CadError("invalid_geometry", "The input is not a supported ASCII BRep file.")
    shape = TopoDS_Shape()
    BRepTools.Read_s(shape, BytesIO(data), BRep_Builder())
    if shape.IsNull():
        raise CadError("invalid_geometry", "No shape could be read from the BRep input.")
    return shape


def _properties(obj):
    return {property.get("name"): property for property in obj.findall("./Properties/Property")}


def _legacy_number(properties, name):
    item = properties.get(name)
    value = item.find("Float") if item is not None else None
    try:
        number = float(value.get("value")) if value is not None else math.nan
    except (TypeError, ValueError):
        number = math.nan
    if not math.isfinite(number):
        raise CadError("legacy_unmapped_property", f"Legacy property '{name}' is unavailable.")
    return number


def _legacy_link(properties, name):
    item = properties.get(name)
    link = item.find("Link") if item is not None else None
    return link.get("value") if link is not None else None


def _legacy_shape_file(properties, name):
    item = properties.get(name)
    shape = item.find("Part") if item is not None else None
    return shape.get("file") if shape is not None else None


def _legacy_value(properties, name, tag, default=None):
    item = properties.get(name)
    element = item.find(tag) if item is not None else None
    return default if element is None else element.get("value", default)


def _legacy_placement(properties):
    item = properties.get("Placement")
    if item is None:
        return {}
    placement = item.find("PropertyPlacement")
    try:
        translation = [float(placement.get(f"P{axis}")) for axis in "xyz"]
        x, y, z, w = [float(placement.get(f"Q{i}")) for i in range(4)]
    except (AttributeError, ValueError, TypeError) as error:
        raise CadError("legacy_unmapped_placement", "Legacy placement is incomplete.") from error
    length = math.hypot(x, y, z, w)
    if not all(map(math.isfinite, translation)) or not math.isclose(length, 1, rel_tol=1e-7):
        raise CadError("legacy_unmapped_placement", "Legacy placement is not a finite rigid transform.")
    return _rigid_pose(translation, (x, y, z, w))


def _rigid_pose(translation, quaternion):
    x, y, z, w = quaternion
    if w < 0:
        x, y, z, w = -x, -y, -z, -w
    pose = {"translation_mm": translation} if any(translation) else {}
    vector_length = math.hypot(x, y, z)
    if vector_length > 1e-12:
        pose["rotation"] = {
            "axis_direction": [x / vector_length, y / vector_length, z / vector_length],
            "angle_deg": math.degrees(2 * math.atan2(vector_length, w)),
        }
    return pose


def _shape_bounds(shape):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    return box.CornerMin().Coord(), box.CornerMax().Coord()


def _step_solids_match(expected, rebuilt) -> bool:
    """Prove equality occurrence by occurrence, or defer to the assembly check."""
    from OCP.BinTools import BinTools
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.TopAbs import TopAbs_COMPOUND, TopAbs_COMPSOLID, TopAbs_FORWARD, TopAbs_SOLID
    from OCP.TopoDS import TopoDS_Iterator
    from OCP.collections import List_TopoDS_Shape

    def solids(shape):
        if shape.ShapeType() == TopAbs_SOLID and shape.Orientation() == TopAbs_FORWARD:
            yield shape
            return
        if shape.ShapeType() not in (TopAbs_COMPOUND, TopAbs_COMPSOLID) or not shape.NbChildren():
            raise ValueError("Expected a nonempty solid assembly")
        children = TopoDS_Iterator(shape, True, True)  # accumulate orientation and location
        while children.More():
            yield from solids(children.Value())
            children.Next()

    def binary(shape):
        stream = BytesIO()
        BinTools.Write_s(shape, stream)
        return stream.getvalue()

    def empty_difference(left, right):
        args, tools = List_TopoDS_Shape(), List_TopoDS_Shape()
        args.Append(left)
        tools.Append(right)
        cut = BRepAlgoAPI_Cut()
        cut.SetArguments(args)
        cut.SetTools(tools)
        cut.SetNonDestructive(True)
        cut.Build()
        if not cut.IsDone():
            return False
        result = cut.Shape()
        return not result.IsNull() and result.ShapeType() == TopAbs_COMPOUND and not result.NbChildren()

    try:
        for left, right in zip(solids(expected), solids(rebuilt), strict=True):
            check_cad_wait()
            if not all(BRepCheck_Analyzer(s).IsValid() for s in (left, right)):
                return False
            if binary(left) != binary(right) and not (
                empty_difference(left, right) and empty_difference(right, left)
            ):
                return False
        return True
    except CadError:
        raise
    except Exception:
        return False


def _verified_solid_geometry(expected, rebuilt, *, step=False) -> bool:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from .geometry import _volume

    def properties(shape):
        lower, upper = _shape_bounds(shape)
        return (*lower, *upper), _volume(shape)

    expected_limits, expected_volume = properties(expected)
    rebuilt_limits, rebuilt_volume = properties(rebuilt)
    limit_span = max(b - a for a, b in zip(expected_limits[:3], expected_limits[3:]))
    tolerance = max(1e-6, limit_span * 1e-10)
    volume_tolerance = max(1e-9, expected_volume * 1e-8)
    if (
        expected_volume <= 0
        or abs(expected_volume - rebuilt_volume) > volume_tolerance
        or any(abs(a - b) > tolerance for a, b in zip(expected_limits, rebuilt_limits, strict=True))
    ):
        return False
    if (step and all(map(math.isfinite, (*expected_limits, *rebuilt_limits, expected_volume, rebuilt_volume)))
            and _step_solids_match(expected, rebuilt)):
        return True
    for left, right in ((expected, rebuilt), (rebuilt, expected)):
        difference = BRepAlgoAPI_Cut(left, right)
        if not difference.IsDone() or not abs(_volume(difference.Shape())) <= volume_tolerance:
            return False
    return True


_CARDINAL_PLANES = {
    0: ("yz", (1, 2), 1),
    1: ("xz", (0, 2), -1),
    2: ("xy", (0, 1), 1),
}


def _saved_legacy_sketch(shape):
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    outlines = TopExp_Explorer(shape, TopAbs_WIRE)
    if not outlines.More():
        raise CadError("legacy_unmapped_profile", "The saved sketch has no closed wire.")
    wire = TopoDS.Wire(outlines.Current())
    outlines.Next()
    if outlines.More() or not wire.Closed():
        raise CadError("legacy_unmapped_profile", "Only a single closed sketch profile can be edited.")
    edges = BRepTools_WireExplorer(wire)
    vertices, curves = [], []
    while edges.More():
        vertices.append(BRep_Tool.Pnt_s(edges.CurrentVertex()).Coord())
        curves.append(BRepAdaptor_Curve(edges.Current()))
        edges.Next()
    if not vertices:
        raise CadError("legacy_unmapped_profile", "The saved sketch has no usable vertices.")
    lower, upper = _shape_bounds(wire)
    fixed = [index for index in range(3) if abs(upper[index] - lower[index]) <= 1e-6]
    if len(fixed) != 1:
        raise CadError("legacy_unmapped_profile", "The saved sketch is not on a cardinal plane.")
    axis = fixed[0]
    plane, coordinate_axes, normal_sign = _CARDINAL_PLANES[axis]
    origin = [0, 0, 0]
    origin[axis] = vertices[0][axis]
    if len(curves) == 1 and curves[0].GetType() == GeomAbs_Circle:
        circle = curves[0].Circle()
        if not math.isclose(curves[0].LastParameter() - curves[0].FirstParameter(), math.tau, abs_tol=1e-7):
            raise CadError("legacy_unmapped_profile", "The saved sketch contains a partial circle.")
        spec = {"profile": "circle", "radius_mm": circle.Radius(), "origin_mm": list(circle.Location().Coord())}
    elif len(curves) >= 3 and all(curve.GetType() == GeomAbs_Line for curve in curves):
        u, v = coordinate_axes
        spec = {"profile": "polygon", "points_mm": [[point[u], point[v]] for point in vertices], "origin_mm": origin}
    else:
        raise CadError("legacy_unmapped_profile", "The saved sketch mixes unsupported curves.")
    return {"kind": "sketch", "plane": plane, **spec}, axis, normal_sign


def _legacy_extrusion_spec(kind, properties, plane_origin, axis, normal_sign, tool):
    mode = _legacy_value(properties, "Type", "Integer", "0")
    taper = _legacy_number(properties, "TaperAngle") if "TaperAngle" in properties else 0
    if (
        mode not in ("0", "1") or (mode == "1" and kind != "PartDesign::Pocket")
        or _legacy_value(properties, "SideType", "Integer", "0") != "0"
        or _legacy_value(properties, "Midplane", "Bool", "false") == "true"
        or _legacy_value(properties, "UseCustomVector", "Bool", "false") == "true"
        or abs(taper) > 1e-7
    ):
        raise CadError("legacy_unmapped_extrusion", "The legacy extrusion uses an unsupported length or direction mode.")
    depth = _legacy_number(properties, "Length") if mode == "0" else None
    if tool is not None:
        lower, upper = _shape_bounds(tool)
        start = lower[axis] - plane_origin
        end = upper[axis] - plane_origin
        if abs(start) <= 1e-6 and end > 1e-6:
            signed = end
        elif abs(end) <= 1e-6 and start < -1e-6:
            signed = start
        else:
            raise CadError("legacy_unmapped_extrusion", "The saved extrusion does not start at its sketch plane.")
        if depth is None:
            depth = abs(signed)
        elif not math.isclose(depth, abs(signed), abs_tol=1e-6):
            raise CadError("legacy_geometry_mismatch", "The stored cutter length differs from the legacy parameter.")
        direction = 1 if signed > 0 else -1
    elif depth is not None:
        direction = 1 if kind == "PartDesign::Pad" else -1
        reversed_side = _legacy_value(properties, "Reversed", "Bool", "false") == "true"
        return depth * direction * (-1 if reversed_side else 1), mode
    else:
        raise CadError("legacy_unmapped_extrusion", "The through-all operation has no saved cutting solid.")
    return depth * direction * normal_sign, mode


def _legacy_feature_graph(archive, objects, types, visible, members, shapes):
    from .model import build_model

    features = []
    visiting = set()
    translated = {}
    limited = {}

    def saved(name):
        if name not in members:
            raise CadError("legacy_unmapped_reference", "The legacy dependency has no saved shape.")
        shape = shapes.get(name)
        return shape if shape is not None else read_brep(archive.read(members[name]))

    def append(label, spec):
        feature_id = f"Imported{len(features) + 1}"
        features.append({"id": feature_id, "label": label, **spec})
        return feature_id

    def partdesign(name, kind, properties, label):
        previous = _legacy_link(properties, "BaseFeature")
        if previous:
            base_id = convert(previous)
        elif kind == "PartDesign::Pocket":
            raise CadError("legacy_unmapped_reference", "A legacy pocket is missing its base solid.")
        else:
            base_id = None
        item = properties.get("Profile")
        link = item.find("LinkSub") if item is not None else None
        if link is None or link.get("count", "0") != "0" or types.get(link.get("value")) != "Sketcher::SketchObject":
            raise CadError("legacy_unmapped_profile", "The legacy extrusion has an unsupported profile reference.")
        try:
            sketch, axis, normal_sign = _saved_legacy_sketch(saved(link.get("value")))
        except CadError as error:
            if kind == "PartDesign::Pad" and error.code == "legacy_unmapped_profile":
                limited[name] = {"status": "exact_geometry_only", "reason": error.code}
                return {"kind": "brep", "data": serialize_shape(saved(name))}, {}
            raise

        tool_file = _legacy_shape_file(properties, "AddSubShape")
        cutter = read_brep(archive.read(tool_file)) if tool_file in archive.namelist() else None
        distance, mode = _legacy_extrusion_spec(kind, properties, sketch["origin_mm"][axis], axis, normal_sign, cutter)
        profile_id = append(f"{label} profile", sketch)
        extrusion = {"kind": "extrude", "profile": profile_id, "distance_mm": distance}
        if cutter is not None:
            trial = {**extrusion, "id": f"Imported{len(features) + 1}"}
            if not _verified_solid_geometry(cutter, build_model([*features, trial])):
                raise CadError("legacy_geometry_mismatch", f"Rebuilt cutter did not match saved operation '{name}'.")
        if mode == "1":
            limited[name] = {"status": "editable_fixed_depth", "reason": "legacy_through_all_semantics_unmapped"}
        if base_id is None:
            return extrusion, _legacy_placement(properties)
        generated = append(f"{label} tool", extrusion)
        operation = "cut" if kind == "PartDesign::Pocket" else "fuse"
        return {"kind": "boolean", "operation": operation, "left": base_id, "right": generated}, _legacy_placement(properties)

    def convert(name):
        if name in translated:
            return translated[name]
        if name in visiting or name not in members:
            raise CadError("legacy_unmapped_reference", "The legacy dependency is circular or missing its saved shape.")
        if len(features) + len(visiting) >= 32:
            raise CadError("legacy_unmapped_scope", "The legacy graph exceeds the editable migration scope.")
        visiting.add(name)
        properties = _properties(objects[name])
        expressions = properties.get("ExpressionEngine")
        if expressions is not None and expressions.findall(".//Expression"):
            raise CadError("legacy_unmapped_expression", "The legacy object uses an expression dependency.")
        kind = types.get(name)
        label_prop = properties.get("Label")
        label = label_prop.find("String") if label_prop is not None else None
        object_label = label.get("value", name) if label is not None else name
        pose = _legacy_placement(properties)
        if kind in _LEGACY_PRIMITIVES:
            primitive, dimensions = _LEGACY_PRIMITIVES[kind]
            angles = {"Angle": 360} if primitive == "cylinder" else {}
            if primitive == "sphere":
                angles = {"Angle1": -90, "Angle2": 90, "Angle3": 360}
            if any(not math.isclose(_legacy_number(properties, key), value, abs_tol=1e-7)
                   for key, value in angles.items()):
                raise CadError("legacy_unmapped_angle", "The legacy primitive is a partial cylinder or sphere.")
            spec = {"kind": primitive, **{key: _legacy_number(properties, prop)
                                          for key, prop in dimensions.items()}}
        elif kind in _LEGACY_BOOLEANS:
            spec = {"kind": "boolean", "operation": _LEGACY_BOOLEANS[kind],
                    "left": convert(_legacy_link(properties, "Base")),
                    "right": convert(_legacy_link(properties, "Tool"))}
        elif kind in ("PartDesign::Pad", "PartDesign::Pocket"):
            spec, pose = partdesign(name, kind, properties, object_label)
        elif kind == "PartDesign::Body":
            tip = convert(_legacy_link(properties, "Tip"))
            spec = {"kind": "transform", "source": tip, **pose}
            pose = {}
        else:
            raise CadError("legacy_unmapped_type", f"Legacy object type '{kind}' has no editable mapping.")
        feature_id = append(object_label, spec)
        if pose:
            placed_id = f"{feature_id}-placement"
            features.append({"id": placed_id, "kind": "transform", "source": feature_id, **pose})
            feature_id = placed_id
        if not _verified_solid_geometry(saved(name), build_model(features)):
            raise CadError("legacy_geometry_mismatch", f"Rebuilt geometry did not match stored shape '{name}'.")
        translated[name] = feature_id
        visiting.remove(name)
        return feature_id

    roots = [convert(name) for name in visible]
    if len(roots) > 1:
        features.append({"id": "ImportedAssembly", "kind": "assembly", "instances": [
            {"id": f"Object{index + 1}", "source": feature_id}
            for index, feature_id in enumerate(roots)
        ]})
    if all(feature["kind"] in ("brep", "assembly", "transform") for feature in features):
        raise CadError("legacy_unmapped_profile", "None of the legacy operations have an editable mapping.")
    return features, sorted(translated), limited


def _legacy_shapes(data: bytes):
    from OCP.BRep import BRep_Builder
    from OCP.Standard import Standard_Failure
    from OCP.TopoDS import TopoDS_Compound

    try:
        with ZipFile(BytesIO(data)) as archive:
            members = archive.infolist()
            names = {item.filename for item in members}
            if len(names) != len(members) or sum(item.file_size for item in members) > MAX_INPUT_BYTES:
                raise CadError("invalid_archive", "The legacy archive exceeds supported size or contains duplicate members.")
            doc = ElementTree.fromstring(archive.read("Document.xml"))
            objects = {item.get("name"): item for item in doc.findall("./ObjectData/Object")}
            root_types = {obj.get("name"): obj.get("type") for obj in doc.findall("./Objects/Object")}
            hidden = set()
            if "GuiDocument.xml" in names:
                views = ElementTree.fromstring(archive.read("GuiDocument.xml"))
                for provider in views.findall("./ViewProviderData/ViewProvider"):
                    visibility = provider.find("./Properties/Property[@name='Visibility']/Bool")
                    if visibility is not None and visibility.get("value") == "false":
                        hidden.add(provider.get("name"))
            shapes, sources, references = {}, [], {}
            for name, obj in objects.items():
                ref = obj.find("./Properties/Property[@name='Shape']/Part")
                member = ref.get("file") if ref is not None else None
                if member and member in names:
                    references[name] = member
                    if name not in hidden:
                        shapes[name] = read_brep(archive.read(member))
                        sources.append({"name": name, "type": root_types.get(name)})
            compatibility = {"source_objects": sources, "retained": ["exact_geometry"],
                             "unmapped": ["feature_history", "constraints", "appearance", "external_links"]}
            duplicates = []
            for name, shape in list(shapes.items()):
                if root_types.get(name) != "PartDesign::Body":
                    continue
                tip = _legacy_link(_properties(objects[name]), "Tip")
                if tip == name or tip not in shapes:
                    continue
                try:
                    same_shape = _verified_solid_geometry(shape, shapes[tip])
                except Standard_Failure:
                    same_shape = False
                if same_shape:
                    duplicates.append(tip)
                    del shapes[tip]
            if duplicates:
                compatibility["duplicate_body_tips"] = sorted(duplicates)
            features = None
            if shapes:
                try:
                    features, editable, limited = _legacy_feature_graph(
                        archive, objects, root_types, shapes, references, shapes,
                    )
                except CadError as error:
                    compatibility["editable_migration"] = {"status": "geometry_only", "reason": error.code}
                except Standard_Failure:
                    compatibility["editable_migration"] = {"status": "geometry_only",
                                                           "reason": "legacy_verification_failed"}
                else:
                    compatibility["retained"].extend(["editable_features", "placement"])
                    compatibility["unmapped"].remove("feature_history")
                    compatibility["unmapped"].append("topological_references")
                    migration = {"status": "editable", "objects": editable,
                                 "verification": "bounds_volume_symmetric_difference"}
                    if limited:
                        compatibility["unmapped"].append("part_of_feature_history")
                        migration["status"] = "partially_editable"
                        migration["limited"] = limited
                        migration["objects"] = [
                            name for name in editable
                            if limited.get(name, {}).get("status") != "exact_geometry_only"
                        ]
                    compatibility["editable_migration"] = migration
    except (BadZipFile, KeyError, ElementTree.ParseError) as error:
        raise CadError("invalid_archive", "The legacy geometry archive could not be read.") from error
    if not shapes:
        raise CadError("invalid_geometry", "The legacy document has no supported visible stored BRep shapes.")
    if len(shapes) == 1:
        return next(iter(shapes.values())), compatibility, features
    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    for shape in shapes.values():
        builder.Add(compound, shape)
    return compound, compatibility, features


def _read_step_assembly(data: bytes):
    from OCP.BRep import BRep_Builder
    from OCP.collections import Sequence_TDF_Label
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Quantity import Quantity_Color
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.STEPConstruct import STEPConstruct_ExternRefs
    from OCP.TCollection import TCollection_AsciiString, TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDF import TDF_Label, TDF_Tool
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopoDS import TopoDS_Compound
    from OCP.XCAFDoc import XCAFDoc_ColorGen, XCAFDoc_ColorSurf, XCAFDoc_DocumentTool, XCAFDoc_ShapeTool

    from .model import build_model

    reader = STEPCAFControl_Reader()
    if reader.ReadStream("geometry.step", BytesIO(data)) != IFSelect_RetDone:
        raise CadError("invalid_geometry", "The STEP document could not be parsed.")
    decoder = reader.ChangeReader()
    decoder.SetSystemLengthUnit(1.0)
    references = STEPConstruct_ExternRefs(decoder.WS())
    references.LoadExternRefs()
    if references.NbExternRefs():
        raise CadError("step_external_references", "The STEP input refers to files outside this payload.")
    document = TDocStd_Document(TCollection_ExtendedString("BinXCAF"))
    if not reader.Transfer(document):
        raise CadError("invalid_geometry", "The STEP assembly could not be transferred.")
    root_labels = Sequence_TDF_Label()
    XCAFDoc_DocumentTool.ShapeTool_s(document.Main()).GetFreeShapes(root_labels)
    color_tool = XCAFDoc_DocumentTool.ColorTool_s(document.Main())
    if not root_labels.Length():
        raise CadError("invalid_geometry", "The STEP assembly contains no shapes.")
    if root_labels.Length() > 128:
        raise CadError("geometry_limit", "The STEP assembly contains too many root instances.")

    features, definitions, active = [], {}, set()
    imported_bytes = 0

    def metadata(label):
        result = {}
        name = TDataStd_Name()
        if label.FindAttribute(TDataStd_Name.GetID_s(), name):
            result["label"] = name.Get().ToExtString()
        color = Quantity_Color()
        for color_type in (XCAFDoc_ColorSurf, XCAFDoc_ColorGen):
            if color_tool.GetColor_s(label, color_type, color):
                result["color_rgb"] = [color.Red(), color.Green(), color.Blue()]
                break
        return result

    def component(label, index):
        referred = TDF_Label()
        pose = {}
        if XCAFDoc_ShapeTool.GetReferredShape_s(label, referred):
            transform = XCAFDoc_ShapeTool.GetLocation_s(label).Transformation()
            position = transform.TranslationPart()
            rotation = transform.GetRotation()
            pose = _rigid_pose(
                list(position.Coord()), (rotation.X(), rotation.Y(), rotation.Z(), rotation.W()),
            )
        else:
            referred = label
        return {"id": f"Instance{index}", "source": definition(referred), **metadata(label), **pose}

    def definition(label):
        nonlocal imported_bytes
        entry = TCollection_AsciiString()
        TDF_Tool.Entry_s(label, entry)
        key = entry.ToCString()
        if key in definitions:
            return definitions[key]
        if key in active or len(features) + len(active) >= 96:
            raise CadError("geometry_limit", "The STEP assembly is cyclic or exceeds the editable hierarchy limit.")
        active.add(key)
        shape = XCAFDoc_ShapeTool.GetShape_s(label)
        if shape.IsNull():
            raise CadError("invalid_geometry", "A STEP assembly member has no shape.")
        children = Sequence_TDF_Label()
        XCAFDoc_ShapeTool.GetComponents_s(label, children)
        if children.Length() > 128:
            raise CadError("geometry_limit", "A STEP assembly has too many sibling instances.")
        if children.Length():
            spec = {"kind": "assembly", "instances": [
                component(children.Value(index), index) for index in range(1, children.Length() + 1)
            ]}
        else:
            text = serialize_shape(shape)
            imported_bytes += len(text)
            if imported_bytes > MAX_BREP_BYTES:
                raise CadError("geometry_limit", "The STEP part definitions exceed the document size limit.")
            spec = {"kind": "brep", "data": text}
        feature_id = f"Step{len(features) + 1}"
        features.append({"id": feature_id, **spec, **metadata(label)})
        definitions[key] = feature_id
        active.remove(key)
        return feature_id

    root_instances = [component(root_labels.Value(i), i) for i in range(1, root_labels.Length() + 1)]
    if len(root_instances) > 1 or XCAFDoc_ShapeTool.IsReference_s(root_labels.Value(1)):
        features.append({"id": "StepRoots", "kind": "assembly", "instances": root_instances})
    expected = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(expected)
    for index in range(1, root_labels.Length() + 1):
        builder.Add(expected, XCAFDoc_ShapeTool.GetShape_s(root_labels.Value(index)))
    if not _verified_solid_geometry(expected, build_model(features), step=True):
        raise CadError("exchange_verification_failed", "Rebuilt STEP hierarchy does not match the exact shape.")
    retained = ["exact_geometry", "placement", "object_names"]
    if any(feature["kind"] == "assembly" for feature in features):
        retained.append("assembly_hierarchy")
    if any("color_rgb" in feature or any("color_rgb" in item for item in feature.get("instances", ()))
           for feature in features):
        retained.append("object_colors")
    return expected, {
        "retained": retained,
        "unmapped": ["feature_history", "face_colors", "external_links"],
        "assembly_import": "xcaf_verified",
    }, features


def _read_exchange(format_name: str, data: bytes, filename: str):
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.IGESControl import IGESControl_Reader
    from OCP.STEPControl import STEPControl_Reader
    from OCP.Standard import Standard_Failure

    if format_name == "brep":
        return read_brep(data), {}, None
    if format_name == "legacy":
        return _legacy_shapes(data)
    if format_name == "step":
        try:
            return _read_step_assembly(data)
        except CadError as error:
            if error.code == "cad_cancelled":
                raise
            fallback = error.code
        except (Standard_Failure, ImportError, UnicodeError):
            fallback = "xcaf_unavailable"
        reader = STEPControl_Reader()
        status = reader.ReadStream("geometry.step", BytesIO(data))
        if status == IFSelect_RetDone:
            reader.SetSystemLengthUnit(1.0)
    else:
        reader = IGESControl_Reader()
        # IGESControl inherits ReadStream but OCCT does not transfer roots from it.
        from tempfile import TemporaryDirectory, gettempdir
        base = Path(gettempdir())
        if os.name == "nt" and not str(base).isascii():
            from tianix_solver_sdk.solver_discovery import resolve_ascii_runtime_alias
            base = resolve_ascii_runtime_alias(base)
        with TemporaryDirectory(dir=base, prefix="pc-iges-") as directory:
            local = Path(directory, "geometry.igs")
            local.write_bytes(data)
            status = reader.ReadFile(str(local))
    if status != IFSelect_RetDone or reader.TransferRoots() <= 0:
        raise CadError("invalid_geometry", f"No transferable geometry was found in {filename}.")
    shape = reader.OneShape()
    if shape.IsNull():
        raise CadError("invalid_geometry", "CAD input did not produce a shape.")
    compatibility = {"retained": ["exact_geometry", "placement"], "unmapped": ["feature_history", "appearance"]}
    if format_name == "step":
        compatibility["unmapped"].append("assembly_hierarchy")
        compatibility["assembly_import"] = {"status": "geometry_only", "reason": fallback}
    return shape, compatibility, None


def _write_exchange(shape, format_name: str, temporary: Path) -> None:
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.IGESControl import IGESControl_Writer
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    if format_name == "brep":
        temporary.write_text(serialize_shape(shape), encoding="ascii", newline="\n")
        return
    if format_name == "iges":
        writer = IGESControl_Writer("MM", 1)
        stream = BytesIO()
        if writer.AddShape(shape) and writer.Write(stream):
            temporary.write_bytes(stream.getvalue())
            return
    else:
        writer = STEPControl_Writer()
        previous = Interface_Static.IVal_s("write.step.assembly")
        if not Interface_Static.SetIVal_s("write.step.assembly", 0):
            raise CadError("exchange_failed", "The STEP writer could not enable flattened export.")
        try:
            if writer.Transfer(shape, STEPControl_AsIs) == IFSelect_RetDone:
                stream = BytesIO()
                if writer.WriteStream(stream) == IFSelect_RetDone:
                    temporary.write_bytes(stream.getvalue())
                    return
        finally:
            Interface_Static.SetIVal_s("write.step.assembly", previous)
    raise CadError("exchange_failed", "The geometry could not be written in the requested format.")


def _write_step_assembly(document, terminal, shapes, temporary: Path) -> None:
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Quantity import Quantity_Color, Quantity_TOC_RGB
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopLoc import TopLoc_Location
    from OCP.XCAFDoc import XCAFDoc_ColorSurf, XCAFDoc_DocumentTool

    from .model import placement_transform
    from .parameters import bind_parameters, resolve_parameters

    target = TDocStd_Document(TCollection_ExtendedString("BinXCAF"))
    shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(target.Main())
    color_tool = XCAFDoc_DocumentTool.ColorTool_s(target.Main())
    parameters = document["parameters"]
    variables = resolve_parameters(parameters.get("variables", {}))
    features = {
        feature["id"]: bind_parameters(feature, variables) for feature in parameters.get("features", ())
    }
    labels = {}

    def decorate(label, definition):
        name = definition.get("label", definition["id"])
        if not isinstance(name, str):
            raise CadError("invalid_parameter", "STEP object labels must be strings.")
        if name.strip():
            TDataStd_Name.Set_s(label, TCollection_ExtendedString(name, True))
        rgb = definition.get("color_rgb")
        if rgb is not None:
            if (
                not isinstance(rgb, list) or len(rgb) != 3
                or any(type(channel) not in (int, float) or not 0 <= channel <= 1 for channel in rgb)
            ):
                raise CadError("invalid_parameter", "STEP object RGB values must be numbers from 0 to 1.")
            color_tool.SetColor(label, Quantity_Color(*rgb, Quantity_TOC_RGB), XCAFDoc_ColorSurf)

    def add_component(parent, feature_id, location, metadata):
        # Keep a located BRep's transform on the occurrence. A reference to
        # another reference can lose the prototype's name and color in XCAF.
        definition = add_definition(feature_id)
        location = location.Multiplied(shapes[feature_id].Location())
        decorate(shape_tool.AddComponent(parent, definition, location), metadata)

    def add_definition(feature_id):
        if feature_id in labels:
            return labels[feature_id]
        feature = features[feature_id]
        if feature["kind"] == "assembly":
            label = shape_tool.NewShape()
            for instance in feature["instances"]:
                location = TopLoc_Location(placement_transform(instance))
                add_component(label, instance["source"], location, instance)
        else:
            label = shape_tool.AddShape(shapes[feature_id].Located(TopLoc_Location()), False)
        decorate(label, feature)
        labels[feature_id] = label
        return label

    roots = document.get("leaf_shape_ids", ())
    if len(roots) > 1 or (roots and not shapes[roots[0]].Location().IsIdentity()):
        root = shape_tool.NewShape()
        decorate(root, features[roots[0]] if len(roots) == 1 else {"id": document.get("name") or "PartiCraft model"})
        for feature_id in roots:
            # Only the implicit parent is new. Reuse the original XCAF definition
            # tree, including shared prototypes and the placements below it.
            add_component(root, feature_id, TopLoc_Location(), features[feature_id])
    elif roots:
        add_definition(roots[0])
    else:
        decorate(shape_tool.AddShape(terminal, False), {"id": "PartiCraft model"})
    shape_tool.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    stream = BytesIO()
    if not writer.Transfer(target) or writer.WriteStream(stream) != IFSelect_RetDone:
        raise CadError("exchange_failed", "The STEP assembly could not be written.")
    temporary.write_bytes(stream.getvalue())


def _verify_step_export(expected, path: Path) -> None:
    """Read the staged bytes, counting occurrences even for reused prototypes."""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader

    from .assembly_particles import _solids
    from .geometry import _volume

    check_cad_wait()
    reader = STEPControl_Reader()
    if reader.ReadStream("geometry.step", BytesIO(path.read_bytes())) != IFSelect_RetDone:
        raise CadError("exchange_verification_failed", "The exported STEP could not be read back.")
    reader.SetSystemLengthUnit(1.0)
    if reader.TransferRoots() <= 0:
        raise CadError("exchange_verification_failed", "The exported STEP has no transferable geometry.")
    actual = reader.OneShape()
    if actual.IsNull():
        raise CadError("exchange_verification_failed", "The exported STEP has no shape.")
    expected_count = sum(1 for _ in _solids(expected))
    actual_count = sum(1 for _ in _solids(actual))
    expected_volume, actual_volume = _volume(expected), _volume(actual)
    if (actual_count != expected_count or not math.isfinite(actual_volume)
            or not math.isclose(actual_volume, expected_volume, rel_tol=1e-8)):
        raise CadError(
            "exchange_verification_failed",
            f"STEP read-back mismatch: expected {expected_count} solids, {expected_volume:.12g} mm³, "
            f"got {actual_count} solids, {actual_volume:.12g} mm³.",
        )


def _import_model(workspace: Path, request: dict) -> dict:
    from .service import dispatch

    source = _project_file(workspace, request.get("source_path"))
    if source.suffix.lower() in (".stl", ".obj"):
        from .surface_import import import_surface
        return {"ok": True, "result": import_surface(workspace, source, request)}
    with source.open("rb") as stream:
        data = stream.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise CadError("invalid_parameter", "The CAD file exceeds the current import size limit.")
    kind = FORMATS[source.suffix.lower()]
    shape, compatibility, features = _read_exchange(kind, data, source.name)
    digest = sha256(data).hexdigest()
    if features is None:
        features = [{"id": "imported", "kind": "brep", "data": serialize_shape(shape)}]
    features[-1]["source_sha256"] = digest
    reply = dispatch(workspace, {
        "action": "create_model", "features": features, "operation_id": request.get("operation_id"),
    }, allow_embedded_brep=True)
    if reply["ok"]:
        reply["result"]["import"] = {
            "source_path": source.relative_to(workspace).as_posix(), "source_sha256": digest,
            "format": kind, **compatibility,
        }
        reply["result"].update(
            solver_asset_registered=False,
            solver_asset_pending_reason="Exact CAD saved. Prepare a solver asset before registration.",
        )
    return reply


def _output_stem(filename: object) -> str:
    return sanitize_semantic_stem(filename)


def _models_folder(workspace: Path) -> Path:
    folder = workspace / "models"
    folder.mkdir(exist_ok=True)
    if folder.resolve() != folder:
        raise CadError("invalid_parameter", "The models output directory must belong to the current workspace.")
    return folder


@contextmanager
def _quiet_c_stdout():
    """Redirect native writer diagnostics while the process-wide STEP writer lock is held."""
    try:
        sys.stdout.flush()
        stdout_fd = sys.stdout.fileno()
        saved_fd = os.dup(stdout_fd)
    except (AttributeError, OSError, ValueError):
        yield
        return
    try:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), stdout_fd)
            yield
    finally:
        try:
            os.dup2(saved_fd, stdout_fd)
        finally:
            os.close(saved_fd)


@contextmanager
def _staged_export(folder: Path, snapshot, format_name: str, step_mode: str, *, quiet: bool = False):
    document, shape, feature_shapes = snapshot
    temporary = folder / f".exchange-{uuid4().hex}.tmp"
    try:
        if format_name == "step":
            with _STEP_WRITER_LOCK, (_quiet_c_stdout() if quiet else nullcontext()):
                if step_mode == "assembly":
                    _write_step_assembly(document, shape, feature_shapes, temporary)
                else:
                    _write_exchange(shape, format_name, temporary)
                _verify_step_export(shape, temporary)
        else:
            _write_exchange(shape, format_name, temporary)
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def _publish_step_alias(
    workspace: Path,
    artifact: Path,
    alias: Path,
    document_id: str,
    revision: int,
    *,
    implicit_alias: bool = False,
) -> None:
    # Serialize the eligibility check and replacement with every CAD document commit.
    with locked_state(workspace) as (state_path, state):
        documents = state["documents"]
        if documents.get(document_id, {}).get("head") != revision:
            return
        alias_key = os.path.normcase(alias.name)
        aliases = state.setdefault("step_aliases", {})
        owner = aliases.get(alias_key)
        if owner is None:
            if not implicit_alias and alias.name != artifact.name and next(reversed(documents)) != document_id:
                return
            aliases[alias_key] = [document_id, revision]
            save_state(state_path, state)
        elif implicit_alias:
            if owner[0] != document_id:
                return
            if owner != [document_id, revision]:
                aliases[alias_key] = [document_id, revision]
                save_state(state_path, state)
        elif owner != [document_id, revision]:
            return
        temporary = alias.parent / f".exchange-{uuid4().hex}.tmp"
        try:
            copyfile(artifact, temporary)
            temporary.replace(alias)
        finally:
            temporary.unlink(missing_ok=True)


def _record_task_step(workspace: Path, artifact: Path) -> None:
    # The project Python launcher binds its child and descendants to one task.
    # Only a publication in that task's workspace can enter its delivery list.
    configured = os.environ.get("PARTICRAFT_PYTHON_TASK_DIR")
    if not configured:
        return
    task = Path(configured)
    if task.parent != workspace / ".particraft/python/tasks" or task.resolve() != task:
        return
    receipts = task / "step-deliverables"
    receipts.mkdir(exist_ok=True)
    _plain_path(receipts, directory=True)
    # The name is the receipt. Exclusive creation publishes it atomically,
    # including when two child processes replay the same operation.
    marker = receipts / artifact.name
    try:
        with marker.open("xb"):
            pass
    except FileExistsError:
        _plain_path(marker, directory=False)


def export_committed_step(workspace: Path, document_id: str, revision: int, alias_name: str | None) -> str:
    """Write a revision-addressed STEP and conditionally advance the convenience alias."""
    from OCP.Standard import Standard_Failure
    from .service import _identifier, document_snapshot, ensure_document_export_stem

    try:
        document_id = _identifier(document_id, "document_id")
        folder = _models_folder(workspace)
        versions = folder / ".revisions"
        versions.mkdir(exist_ok=True)
        _plain_path(versions, directory=True)
        explicit_alias = normalize_explicit_step_alias(alias_name)
        export_stem = ensure_document_export_stem(
            workspace, document_id, revision, alias_name=explicit_alias,
        )
        artifact = versions / f"{export_stem}-r{revision}.step"
        _plain_path(artifact, directory=False, may_be_missing=True)
        snapshot = document_snapshot(workspace, document_id, revision=revision)
        reuse = artifact.is_file()
        if reuse:
            # Older writers could cache just the last leaf under the correct revision.
            try:
                with _STEP_WRITER_LOCK, _quiet_c_stdout():
                    _verify_step_export(snapshot[1], artifact)
            except CadError as error:
                if error.code != "exchange_verification_failed":
                    raise
                reuse = False
        if not reuse:
            with _staged_export(versions, snapshot, "step", "assembly", quiet=True) as temporary:
                temporary.replace(artifact)
        convenience_name = explicit_alias or f"{export_stem}.step"
        _publish_step_alias(
            workspace,
            artifact,
            folder / convenience_name,
            document_id,
            revision,
            implicit_alias=explicit_alias is None,
        )
        _record_task_step(workspace, artifact)
        return artifact.relative_to(workspace).as_posix()
    except (OSError, UnicodeError, Standard_Failure) as error:
        raise CadError("exchange_failed", str(error)) from error


def _export_model(workspace: Path, request: dict) -> dict:
    from .service import _check_revision, _find_document, document_snapshot, ensure_document_export_stem

    format_name = request.get("format")
    if not isinstance(format_name, str) or format_name not in WRITABLE:
        raise CadError("unsupported_format", "Choose STEP, IGES or BRep for export.")
    step_mode = request.get("step_mode", "assembly")
    if (format_name != "step" and "step_mode" in request) or step_mode not in ("assembly", "flattened"):
        raise CadError("invalid_parameter", "step_mode must be assembly or flattened on STEP export.")
    revision = request.get("expected_revision")
    if type(revision) is not int or revision < 1:
        raise CadError("invalid_parameter", "A positive expected document revision is required.")
    snapshot = document_snapshot(workspace, request.get("document_id"), revision)
    doc_id = str(UUID(snapshot[0]["id"]))
    folder = _models_folder(workspace)
    suffix = "-flat" if format_name == "step" and step_mode == "flattened" else ""
    stem = _output_stem(request.get("filename"))
    if stem:
        output_stem = stem
    else:
        doc_stem = ensure_document_export_stem(workspace, doc_id, revision)
        output_stem = f"{doc_stem}-r{revision}"
    destination = folder / f"{output_stem}{suffix}.{format_name}"
    with _staged_export(folder, snapshot, format_name, step_mode) as temporary:
        with temporary.open("rb") as handle:
            digest = file_digest(handle, "sha256").hexdigest()
        if format_name == "step":
            with locked_state(workspace) as (_, state):
                if stem:
                    _check_revision(_find_document(state, doc_id), revision)
                owner = state.get("step_aliases", {}).get(os.path.normcase(destination.name))
                if owner is not None and owner[0] != doc_id:
                    raise CadError("export_name_conflict", "This STEP filename belongs to a different CAD document.")
                check_cad_wait()
                temporary.replace(destination)
        else:
            check_cad_wait()
            temporary.replace(destination)
    result = {
        "document_id": doc_id, "revision": revision, "format": format_name,
        "export_path": destination.relative_to(workspace).as_posix(),
        "sha256": digest,
    }
    if format_name == "step":
        result["step_mode"] = step_mode
    return {"ok": True, "result": result}


def exchange(workspace: str, request: dict) -> dict:
    try:
        from OCP.Standard import Standard_Failure
    except ImportError:
        class Standard_Failure(Exception):
            pass

    path = Path(workspace).resolve()
    try:
        if request["action"] == "import_model":
            return _import_model(path, request)
        return _export_model(path, request)
    except CadError as error:
        return {"ok": False, "error": {"code": error.code, "message": str(error)}}
    except (OSError, UnicodeError, Standard_Failure) as error:
        return {"ok": False, "error": {"code": "exchange_failed", "message": str(error)}}
