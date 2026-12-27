"""Solver-independent, deterministic parametric feature graphs.

The graph is deliberately separate from Abaqus and MPM.  It is a compact
authoritative description of an AI-created model; a solver adapter may later
map its resulting mesh and named regions to native input files.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import re
from typing import Any


class FeatureGraphError(ValueError):
    """A feature graph cannot be evaluated without guessing user intent."""


_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_UNITS = {"m", "mm", "cm", "in", "model units"}
_PRIMITIVES = {"box", "sphere", "cylinder", "cone", "rectangle", "polygon", "polyline", "disk", "sketch", "datum_plane", "import_cad"}
_OPERATIONS = {"transform", "instance", "extrude", "revolve", "sweep", "loft", "fillet", "chamfer", "thicken", "shell", "mirror", "pattern_linear", "pattern_circular", "compound", "union", "difference", "intersection", "partition"}
_KINDS = _PRIMITIVES | _OPERATIONS
_GEOMETRY_TYPES = {"plane", "cylinder", "sphere", "cone", "torus", "line", "circle", "ellipse", "bezier", "bspline", "point", "surface", "curve", "volume"}

# Models written by an LLM frequently flatten a feature object or use the
# generic names ``type``/``feature_type``/``op``.  The public contract remains
# ``kind`` + ``parameters``; this small compatibility boundary keeps the
# server from rejecting an otherwise unambiguous call before geometry is
# evaluated.  It deliberately rejects conflicting aliases instead of guessing.
_KIND_ALIASES = ("type", "feature_type", "op")
_FEATURE_META_KEYS = {
    "id", "kind", "type", "feature_type", "op", "parameters", "params",
    "inputs", "input",
}


def _canonical_feature_item(item: dict[str, Any]) -> dict[str, Any]:
    """Normalize common Agent spellings into the canonical feature contract."""
    value = dict(item)
    supplied = [(key, value.get(key)) for key in _KIND_ALIASES if value.get(key) is not None]
    kind_value = value.get("kind")
    if kind_value is None and supplied:
        first_key, first_value = supplied[0]
        if any(str(other).lower() != str(first_value).lower() for _, other in supplied[1:]):
            raise FeatureGraphError("feature 类型字段冲突：kind/type/feature_type/op 必须只保留一个一致的值")
        kind_value = first_value
    elif kind_value is not None and any(str(other).lower() != str(kind_value).lower() for _, other in supplied):
        raise FeatureGraphError("feature 类型字段冲突：kind/type/feature_type/op 的值不一致")
    if kind_value is not None:
        value["kind"] = kind_value

    if "parameters" in value and "params" in value and value["parameters"] != value["params"]:
        raise FeatureGraphError("feature 参数字段冲突：parameters 与 params 必须只保留一个")
    parameters = value.get("parameters", value.get("params"))
    if parameters is None:
        # The first schema version exposed primitive parameters directly.  Move
        # only non-structural fields into parameters so ``size``/``radius``
        # calls remain usable while dependencies keep their own meaning.
        parameters = {
            key: raw
            for key, raw in value.items()
            if key not in _FEATURE_META_KEYS
        }
    elif not isinstance(parameters, dict):
        # Let _parameters produce the standard localized diagnostic.
        parameters = parameters
    value["parameters"] = parameters
    return value


@dataclass(frozen=True)
class FeatureNode:
    id: str
    kind: str
    parameters: dict[str, Any]
    inputs: tuple[str, ...]


@dataclass(frozen=True)
class FeatureGraph:
    schema_version: str
    units: str
    frames: tuple[dict[str, Any], ...]
    features: tuple[FeatureNode, ...]
    result: str
    named_regions: tuple[dict[str, Any], ...]
    mesh_controls: tuple[dict[str, Any], ...]
    revision: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "units": self.units,
            "frames": list(self.frames),
            "features": [
                {
                    "id": item.id,
                    "kind": item.kind,
                    "parameters": item.parameters,
                    "inputs": list(item.inputs),
                    **({"input": item.inputs[0]} if item.kind in {"transform", "instance", "extrude", "revolve", "fillet", "chamfer", "thicken", "shell", "mirror", "pattern_linear", "pattern_circular"} else {}),
                }
                for item in self.features
            ],
            "result": self.result,
            "named_regions": list(self.named_regions),
            "mesh_controls": list(self.mesh_controls),
            "revision": self.revision,
        }


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise FeatureGraphError(f"特征 {label} 必须是有限数值")
    return float(value)


def _vector(value: Any, size: int, label: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != size:
        raise FeatureGraphError(f"特征 {label} 必须包含 {size} 个数值")
    return [_finite_number(item, label) for item in value]


def _positive(value: Any, label: str) -> float:
    result = _finite_number(value, label)
    if result <= 0:
        raise FeatureGraphError(f"特征 {label} 必须大于零")
    return result


def _count(value: Any, label: str, maximum: int = 1000) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 2 or value > maximum:
        raise FeatureGraphError(f"特征 {label} 必须是 2 到 {maximum} 之间的整数")
    return value


def _normalize_edge_selectors(raw: Any, node_id: str) -> list[dict[str, Any]]:
    if raw is None:
        raw = []
    if not isinstance(raw, list) or len(raw) > 128:
        raise FeatureGraphError(f"特征 {node_id}.edge_selectors 必须是最多 128 个边筛选器的数组")
    result: list[dict[str, Any]] = []
    for index, raw_selector in enumerate(raw):
        if not isinstance(raw_selector, dict):
            raise FeatureGraphError(f"特征 {node_id}.edge_selectors[{index}] 必须是对象")
        selector = dict(raw_selector)
        geometry_type = selector.get("geometry_type")
        if geometry_type is not None:
            geometry_type = str(geometry_type).strip().lower()
            if geometry_type not in _GEOMETRY_TYPES:
                raise FeatureGraphError(f"特征 {node_id}.edge_selectors[{index}].geometry_type 不是有效几何族")
            selector["geometry_type"] = geometry_type
        if "axis" in selector:
            try:
                axis = int(selector["axis"])
            except (TypeError, ValueError) as exc:
                raise FeatureGraphError(f"特征 {node_id}.edge_selectors[{index}].axis 必须是 0、1 或 2") from exc
            if axis not in (0, 1, 2):
                raise FeatureGraphError(f"特征 {node_id}.edge_selectors[{index}].axis 必须是 0、1 或 2")
            selector["axis"] = axis
        if "side" in selector:
            side = str(selector["side"]).strip().lower()
            if side not in {"min", "max"}:
                raise FeatureGraphError(f"特征 {node_id}.edge_selectors[{index}].side 只能是 min 或 max")
            selector["side"] = side
        if "value" in selector:
            selector["value"] = _finite_number(selector["value"], f"{node_id}.edge_selectors[{index}].value")
        if "tolerance" in selector:
            selector["tolerance"] = _positive(selector["tolerance"], f"{node_id}.edge_selectors[{index}].tolerance")
        adjacent_geometry_type = selector.get("adjacent_geometry_type")
        if adjacent_geometry_type is not None:
            adjacent_geometry_type = str(adjacent_geometry_type).strip().lower()
            if adjacent_geometry_type not in _GEOMETRY_TYPES:
                raise FeatureGraphError(f"特征 {node_id}.edge_selectors[{index}].adjacent_geometry_type 不是有效几何族")
            selector["adjacent_geometry_type"] = adjacent_geometry_type
        adjacent_relation = selector.get("adjacent_relation")
        if adjacent_relation is not None:
            adjacent_relation = str(adjacent_relation).strip().lower()
            if adjacent_relation not in {"upward", "downward"}:
                raise FeatureGraphError(f"特征 {node_id}.edge_selectors[{index}].adjacent_relation 只能是 upward 或 downward")
            selector["adjacent_relation"] = adjacent_relation
        boundary_role = selector.get("boundary_role")
        if boundary_role is not None:
            boundary_role = str(boundary_role).strip().lower()
            if boundary_role not in {"outer", "inner", "mixed", "boundary", "unknown", "solid"}:
                raise FeatureGraphError(f"特征 {node_id}.edge_selectors[{index}].boundary_role 不是有效角色")
            selector["boundary_role"] = boundary_role
        if "axis" in selector and "side" not in selector and "value" not in selector:
            raise FeatureGraphError(f"特征 {node_id}.edge_selectors[{index}] 提供 axis 时还必须提供 side 或 value")
        if "side" in selector and "value" in selector:
            raise FeatureGraphError(f"特征 {node_id}.edge_selectors[{index}] 的 side 与 value 不能同时提供")
        if not any(key in selector for key in ("geometry_type", "axis", "value", "side",
                                               "adjacent_geometry_type", "adjacent_relation", "boundary_role")):
            raise FeatureGraphError(
                f"特征 {node_id}.edge_selectors[{index}] 必须提供 geometry_type、axis/value、axis/side、相邻几何族或 boundary_role"
            )
        result.append(selector)
    return result


def _unit_vector(value: Any, label: str) -> list[float]:
    vector = _vector(value, 3, label)
    length = math.sqrt(sum(item * item for item in vector))
    if length <= 1e-15:
        raise FeatureGraphError(f"{label} 不能是零向量")
    return [item / length for item in vector]


def _cross(left: list[float], right: list[float]) -> list[float]:
    return [left[1] * right[2] - left[2] * right[1],
            left[2] * right[0] - left[0] * right[2],
            left[0] * right[1] - left[1] * right[0]]


def _plane_axes(normal: Any, x_direction: Any | None, label: str) -> tuple[list[float], list[float], list[float]]:
    """Return deterministic in-plane x/y axes and the normalized normal."""
    n_axis = _unit_vector(normal, f"{label}.normal")
    if x_direction is None:
        candidates = ([1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])
        candidate = min(candidates, key=lambda axis: abs(sum(axis[index] * n_axis[index] for index in range(3))))
    else:
        candidate = _vector(x_direction, 3, f"{label}.x_direction")
    projection = [candidate[index] - sum(candidate[item] * n_axis[item] for item in range(3)) * n_axis[index]
                  for index in range(3)]
    x_axis = _unit_vector(projection, f"{label}.x_direction")
    y_axis = _unit_vector(_cross(n_axis, x_axis), f"{label}.y_direction")
    return x_axis, y_axis, n_axis


def _normalize_frames(source: Any) -> tuple[dict[str, Any], ...]:
    if source is None:
        return tuple()
    if not isinstance(source, list) or len(source) > 256:
        raise FeatureGraphError("frames 必须是最多 256 个对象的数组")
    frames: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in source:
        if not isinstance(item, dict):
            raise FeatureGraphError("每个 frame 都必须是对象")
        frame_id = item.get("id")
        if not isinstance(frame_id, str) or not _ID_RE.fullmatch(frame_id):
            raise FeatureGraphError("frame id 必须以字母开头，且只包含字母、数字、下划线或短横线")
        if frame_id in seen:
            raise FeatureGraphError(f"frame id 重复：{frame_id}")
        origin = _vector(item.get("origin", [0, 0, 0]), 3, f"{frame_id}.origin")
        raw_x = item.get("x_axis")
        raw_y = item.get("y_axis")
        raw_normal = item.get("normal")
        if raw_x is None and raw_y is None and raw_normal is None:
            raise FeatureGraphError(f"frame {frame_id} 至少需要 x_axis、y_axis 或 normal 中的方向信息")
        if raw_x is None:
            # A normal-only frame receives a deterministic in-plane x axis.
            x_axis, y_axis, normal = _plane_axes(raw_normal, None, f"frame {frame_id}")
        elif raw_y is not None:
            x_axis = _unit_vector(raw_x, f"{frame_id}.x_axis")
            supplied_y = _unit_vector(raw_y, f"{frame_id}.y_axis")
            if abs(sum(x_axis[index] * supplied_y[index] for index in range(3))) > 1e-7:
                raise FeatureGraphError(f"frame {frame_id} 的 x_axis 必须垂直于 y_axis")
            derived_normal = _unit_vector(_cross(x_axis, supplied_y), f"{frame_id}.normal")
            if raw_normal is not None:
                normal = _unit_vector(raw_normal, f"{frame_id}.normal")
                alignment = sum(normal[index] * derived_normal[index] for index in range(3))
                if alignment < 1.0 - 1e-7:
                    raise FeatureGraphError(f"frame {frame_id} 的 normal 与 x_axis/y_axis 方向不一致")
            else:
                normal = derived_normal
            y_axis = supplied_y
        else:
            x_axis = _unit_vector(raw_x, f"{frame_id}.x_axis")
            normal = _unit_vector(raw_normal, f"{frame_id}.normal")
            dot = sum(x_axis[index] * normal[index] for index in range(3))
            if abs(dot) > 1e-7:
                raise FeatureGraphError(f"frame {frame_id} 的 x_axis 必须垂直于 normal")
            y_axis = _unit_vector(_cross(normal, x_axis), f"{frame_id}.y_axis")
        seen.add(frame_id)
        frames.append({"id": frame_id, "origin": origin, "x_axis": x_axis,
                       "y_axis": y_axis, "normal": normal})
    return tuple(frames)


def _frame_matrix(frame: dict[str, Any]) -> list[list[float]]:
    origin = frame["origin"]
    x_axis = frame["x_axis"]
    y_axis = frame["y_axis"]
    normal = frame["normal"]
    return [[x_axis[0], y_axis[0], normal[0], origin[0]],
            [x_axis[1], y_axis[1], normal[1], origin[1]],
            [x_axis[2], y_axis[2], normal[2], origin[2]],
            [0.0, 0.0, 0.0, 1.0]]


def _matrix_multiply(left: list[list[float]], right: list[list[float]]) -> list[list[float]]:
    return [[sum(left[row][index] * right[index][column] for index in range(4)) for column in range(4)] for row in range(4)]


def _frame_inverse(frame: dict[str, Any]) -> list[list[float]]:
    origin = frame["origin"]
    x_axis = frame["x_axis"]
    y_axis = frame["y_axis"]
    normal = frame["normal"]
    return [[x_axis[0], x_axis[1], x_axis[2], -sum(x_axis[index] * origin[index] for index in range(3))],
            [y_axis[0], y_axis[1], y_axis[2], -sum(y_axis[index] * origin[index] for index in range(3))],
            [normal[0], normal[1], normal[2], -sum(normal[index] * origin[index] for index in range(3))],
            [0.0, 0.0, 0.0, 1.0]]


def resolve_feature_matrix(parameters: dict[str, Any], frames: tuple[dict[str, Any], ...]) -> list[list[float]]:
    matrix = parameters["matrix"]
    frame_id = parameters.get("frame")
    if not frame_id:
        return matrix
    frame = next((item for item in frames if item["id"] == frame_id), None)
    if frame is None:
        raise FeatureGraphError(f"变换引用了不存在的 frame：{frame_id}")
    placement = _frame_matrix(frame)
    return _matrix_multiply(_matrix_multiply(placement, matrix), _frame_inverse(frame))


def _sketch_point(point: list[float], parameters: dict[str, Any], frames: tuple[dict[str, Any], ...]) -> list[float]:
    frame_id = parameters.get("frame")
    if not frame_id:
        return [float(point[0]), float(point[1]), 0.0]
    frame = next((item for item in frames if item["id"] == frame_id), None)
    if frame is None:
        raise FeatureGraphError(f"草图引用了不存在的 frame：{frame_id}")
    return [frame["origin"][index] + frame["x_axis"][index] * float(point[0]) + frame["y_axis"][index] * float(point[1]) for index in range(3)]


def _sketch_constraint_diagnostics(geometry: list[dict[str, Any]], constraints: list[dict[str, Any]]) -> dict[str, Any]:
    """Return conservative Agent-facing sketch degrees-of-freedom feedback.

    The estimate remains useful alongside the explicit solver: it describes
    the nominal degrees of freedom before relation dependencies are resolved,
    while ``constraint_solution`` reports the actual deterministic result.
    """
    # A full ellipse has two centre coordinates, two radii and one in-plane
    # rotation.  Elliptical arcs add two angular endpoints.  These values are
    # intentionally a conservative estimate; the exact solver still reports
    # whether it actually handled a relation.
    dof_by_type = {"line": 4, "circle": 3, "arc": 5, "ellipse": 5, "ellipse_arc": 7}
    initial = sum(dof_by_type.get(str(item.get("type")), 0) for item in geometry)
    reduction_by_type = {
        "horizontal": 1, "vertical": 1, "length": 1, "distance": 1,
        "radius": 1, "coincident": 2, "concentric": 2,
        "parallel": 1, "perpendicular": 1, "equal": 1, "tangent": 1,
    }
    constrained = 0
    contributions: list[dict[str, Any]] = []
    for index, constraint in enumerate(constraints):
        kind = str(constraint.get("type") or "").lower()
        if kind == "fixed":
            geometry_id = constraint.get("geometry", constraint.get("geometry1"))
            item = next((value for value in geometry if value.get("id") == geometry_id), None)
            reduction = dof_by_type.get(str(item.get("type")), 0) if item else 0
        else:
            reduction = reduction_by_type.get(kind, 0)
        constrained += reduction
        contributions.append({"index": index, "type": kind, "estimated_reduction": reduction})
    remaining = initial - constrained
    if remaining < 0:
        status = "overconstrained_estimate"
    elif remaining == 0:
        status = "fully_constrained_estimate"
    else:
        status = "underconstrained_estimate"
    return {
        "method": "conservative_dof_estimate",
        "initial_dof": initial,
        "estimated_constrained_dof": constrained,
        "remaining_dof": remaining,
        "status": status,
        "constraints": contributions,
        "exact_solver": False,
        "combination_diagnostics": _constraint_combination_diagnostics(constraints),
    }


def _constraint_point_ref(constraint: dict[str, Any], side: str) -> str:
    """Return a stable endpoint/center name for a relation constraint.

    ``point1``/``point2`` are the public spelling.  The geometry-specific
    aliases are accepted because they are common in CAD exports.  For a
    default line connection, the first line's end is coincident with the
    second line's start, which makes a polyline natural to describe.
    """
    aliases = {
        "first": ("point1", "geometry1_point", "first_point"),
        "second": ("point2", "geometry2_point", "second_point"),
    }
    for key in aliases[side]:
        value = constraint.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    return "end" if side == "first" else "start"


def _constraint_point(item: dict[str, Any], point: str) -> list[float] | None:
    point = {"begin": "start", "finish": "end", "origin": "center"}.get(point, point)
    if item.get("type") == "line" and point in {"start", "end"}:
        return item[point]
    if item.get("type") in {"circle", "arc", "ellipse", "ellipse_arc"} and point == "center":
        return item["center"]
    if item.get("type") == "arc" and point in {"start", "end"}:
        angle_key = "start_angle_degrees" if point == "start" else "end_angle_degrees"
        angle = math.radians(float(item[angle_key]))
        return [
            float(item["center"][0]) + float(item["radius"]) * math.cos(angle),
            float(item["center"][1]) + float(item["radius"]) * math.sin(angle),
        ]
    if item.get("type") == "ellipse_arc" and point in {"start", "end"}:
        angle_key = "start_angle_degrees" if point == "start" else "end_angle_degrees"
        angle = math.radians(float(item[angle_key]))
        rotation = math.radians(float(item.get("rotation_degrees", 0.0)))
        local_x = float(item["major_radius"]) * math.cos(angle)
        local_y = float(item["minor_radius"]) * math.sin(angle)
        return [
            float(item["center"][0]) + local_x * math.cos(rotation) - local_y * math.sin(rotation),
            float(item["center"][1]) + local_x * math.sin(rotation) + local_y * math.cos(rotation),
        ]
    return None


def _move_constraint_point(item: dict[str, Any], point: str, target: list[float]) -> bool:
    point = {"begin": "start", "finish": "end", "origin": "center"}.get(point, point)
    if item.get("type") == "arc" and point in {"start", "end"}:
        dx = float(target[0]) - float(item["center"][0])
        dy = float(target[1]) - float(item["center"][1])
        target_radius = math.hypot(dx, dy)
        if not math.isclose(target_radius, float(item["radius"]), rel_tol=1e-7, abs_tol=1e-9):
            return False
        angle_key = "start_angle_degrees" if point == "start" else "end_angle_degrees"
        item[angle_key] = math.degrees(math.atan2(dy, dx)) % 360.0
        return True
    # Elliptical arc endpoints are not moved by the deterministic solver yet:
    # changing an angular endpoint requires solving the rotated ellipse
    # parameter rather than treating it as a circle.  Keep the relation
    # explicit so the caller can report it as unsupported instead of silently
    # distorting the curve.
    if item.get("type") == "ellipse_arc" and point in {"start", "end"}:
        return False
    current = _constraint_point(item, point)
    if current is None:
        return False
    current[0], current[1] = float(target[0]), float(target[1])
    return True


def _line_direction(item: dict[str, Any]) -> tuple[float, float, float]:
    dx = float(item["end"][0]) - float(item["start"][0])
    dy = float(item["end"][1]) - float(item["start"][1])
    length = math.hypot(dx, dy)
    if length <= 1e-15:
        raise FeatureGraphError(f"草图 {item.get('id')} 的关系求解遇到零长度线段")
    return dx / length, dy / length, length


def _orient_line(item: dict[str, Any], direction: tuple[float, float], length: float) -> None:
    item["end"][0] = float(item["start"][0]) + direction[0] * length
    item["end"][1] = float(item["start"][1]) + direction[1] * length


def _circle_like(item: dict[str, Any]) -> bool:
    return item.get("type") in {"circle", "arc"}


def _tangent_mode(constraint: dict[str, Any]) -> str:
    value = constraint.get("mode", constraint.get("tangency", constraint.get("side", "external")))
    value = str(value or "external").strip().lower()
    aliases = {"outside": "external", "outer": "external", "inside": "internal", "inner": "internal"}
    return aliases.get(value, value)


def _line_circle_signed_distance(line: dict[str, Any], circle: dict[str, Any]) -> tuple[float, float, float]:
    ux, uy, _ = _line_direction(line)
    dx = float(circle["center"][0]) - float(line["start"][0])
    dy = float(circle["center"][1]) - float(line["start"][1])
    signed = ux * dy - uy * dx
    return signed, ux, uy


def _move_circle_to_line_tangent(line: dict[str, Any], circle: dict[str, Any]) -> bool:
    signed, ux, uy = _line_circle_signed_distance(line, circle)
    projection = ux * (float(circle["center"][0]) - float(line["start"][0])) + uy * (float(circle["center"][1]) - float(line["start"][1]))
    sign = -1.0 if signed < 0 else 1.0
    nx, ny = -uy, ux
    radius = float(circle["radius"])
    circle["center"][0] = float(line["start"][0]) + ux * projection + nx * sign * radius
    circle["center"][1] = float(line["start"][1]) + uy * projection + ny * sign * radius
    return True


def _move_line_to_circle_tangent(line: dict[str, Any], circle: dict[str, Any]) -> bool:
    cx, cy = float(circle["center"][0]), float(circle["center"][1])
    px, py = float(line["start"][0]), float(line["start"][1])
    vx, vy = cx - px, cy - py
    distance = math.hypot(vx, vy)
    radius = float(circle["radius"])
    if distance < radius - 1e-12 or distance <= 1e-15:
        return False
    base_angle = math.atan2(vy, vx)
    offset = math.asin(max(-1.0, min(1.0, radius / distance)))
    current_ux, current_uy, length = _line_direction(line)
    candidates = []
    for angle in (base_angle + offset, base_angle - offset):
        ux, uy = math.cos(angle), math.sin(angle)
        candidates.append((ux, uy, ux * current_ux + uy * current_uy))
    ux, uy, _ = max(candidates, key=lambda item: item[2])
    _orient_line(line, (ux, uy), length)
    return True


def _move_circle_to_circle_tangent(first: dict[str, Any], second: dict[str, Any], mode: str) -> bool:
    if not _circle_like(first) or not _circle_like(second) or mode not in {"external", "internal"}:
        return False
    x1, y1 = float(first["center"][0]), float(first["center"][1])
    x2, y2 = float(second["center"][0]), float(second["center"][1])
    dx, dy = x2 - x1, y2 - y1
    distance = math.hypot(dx, dy)
    if distance <= 1e-15:
        dx, dy, distance = 1.0, 0.0, 1.0
    target = float(first["radius"]) + float(second["radius"]) if mode == "external" else abs(float(first["radius"]) - float(second["radius"]))
    if target <= 1e-15:
        return False
    second["center"][0] = x1 + dx / distance * target
    second["center"][1] = y1 + dy / distance * target
    return True


def _geometry_max_delta(before: dict[str, Any] | None, after: dict[str, Any]) -> float:
    """Return the largest coordinate/size change for a fixed-geometry check."""
    if before is None:
        return float("inf")
    values: list[float] = []
    if before.get("type") == after.get("type") == "line":
        for key in ("start", "end"):
            values.extend(abs(float(after[key][index]) - float(before[key][index])) for index in range(2))
    elif before.get("type") == after.get("type") in {"circle", "arc", "ellipse", "ellipse_arc"}:
        values.extend(abs(float(after["center"][index]) - float(before["center"][index])) for index in range(2))
        if before.get("type") in {"circle", "arc"}:
            values.append(abs(float(after["radius"]) - float(before["radius"])))
        else:
            values.extend(abs(float(after[key]) - float(before[key])) for key in ("major_radius", "minor_radius", "rotation_degrees"))
        if before.get("type") in {"arc", "ellipse_arc"}:
            values.extend(abs(float(after[key]) - float(before[key])) for key in ("start_angle_degrees", "end_angle_degrees"))
    return max(values, default=0.0)


def _arc_contact_is_valid(circle: dict[str, Any], point: tuple[float, float]) -> bool:
    if circle.get("type") != "arc":
        return True
    angle = math.degrees(math.atan2(point[1] - float(circle["center"][1]), point[0] - float(circle["center"][0]))) % 360.0
    start = float(circle.get("start_angle_degrees", 0.0)) % 360.0
    span = (float(circle.get("end_angle_degrees", 360.0)) - float(circle.get("start_angle_degrees", 0.0))) % 360.0
    if math.isclose(span, 0.0, abs_tol=1e-10):
        span = 360.0
    return (angle - start) % 360.0 <= span + 1e-8


def _tangent_residual(first: dict[str, Any], second: dict[str, Any], mode: str) -> float:
    if first.get("type") == "line" and _circle_like(second):
        signed, ux, uy = _line_circle_signed_distance(first, second)
        contact = (float(second["center"][0]) - signed * (-uy), float(second["center"][1]) - signed * ux)
        return abs(abs(signed) - float(second["radius"])) + (0.0 if _arc_contact_is_valid(second, contact) else float(second["radius"]))
    if _circle_like(first) and second.get("type") == "line":
        signed, ux, uy = _line_circle_signed_distance(second, first)
        contact = (float(first["center"][0]) - signed * (-uy), float(first["center"][1]) - signed * ux)
        return abs(abs(signed) - float(first["radius"])) + (0.0 if _arc_contact_is_valid(first, contact) else float(first["radius"]))
    if _circle_like(first) and _circle_like(second):
        distance = math.dist(first["center"], second["center"])
        target = float(first["radius"]) + float(second["radius"]) if mode == "external" else abs(float(first["radius"]) - float(second["radius"]))
        return abs(distance - target)
    return float("inf")


def _constraint_combination_diagnostics(constraints: list[dict[str, Any]]) -> dict[str, Any]:
    """Identify obvious contradictory combinations without guessing intent."""
    conflicts: list[dict[str, Any]] = []
    redundant: list[dict[str, Any]] = []
    seen: dict[tuple[Any, ...], int] = {}
    for first_index, first in enumerate(constraints):
        first_kind = str(first.get("type") or "").lower()
        first_geometry = str(first.get("geometry", first.get("geometry1", "")))
        first_second = str(first.get("geometry2", ""))
        first_points = (
            str(first.get("point1", "")).lower(),
            str(first.get("point2", "")).lower(),
        )
        pair = tuple(sorted((first_geometry, first_second))) if first_second else (first_geometry,)
        raw_value = first.get("value")
        numeric_value: float | str | None
        try:
            numeric_value = float(raw_value) if raw_value is not None else None
        except (TypeError, ValueError):
            numeric_value = str(raw_value) if raw_value is not None else None
        key = (first_kind, pair, first_points, numeric_value)
        if key in seen:
            redundant.append({
                "indices": [seen[key], first_index],
                "reason": "重复约束，未增加新的几何条件",
            })
        else:
            seen[key] = first_index
        if first_kind == "coincident" and first_geometry == first_second:
            conflicts.append({
                "indices": [first_index],
                "reason": "同一几何的两个点不能声明为共点；这通常会把线段压缩为零长度",
            })
        for second_index in range(first_index + 1, len(constraints)):
            second = constraints[second_index]
            second_kind = str(second.get("type") or "").lower()
            second_geometry = str(second.get("geometry", second.get("geometry1", "")))
            second_second = str(second.get("geometry2", ""))
            if first_kind in {"horizontal", "vertical"} and first_kind != second_kind and first_geometry == second_geometry and second_kind in {"horizontal", "vertical"}:
                conflicts.append({"indices": [first_index, second_index], "reason": "同一线段同时声明水平和垂直"})
            if {first_geometry, first_second} == {second_geometry, second_second} and {first_kind, second_kind} == {"parallel", "perpendicular"}:
                conflicts.append({"indices": [first_index, second_index], "reason": "同一对线段同时声明平行和垂直"})
            if first_kind == second_kind == "length" and first_geometry == second_geometry:
                try:
                    different = not math.isclose(float(first.get("value")), float(second.get("value")), rel_tol=1e-12, abs_tol=1e-15)
                except (TypeError, ValueError):
                    different = first.get("value") != second.get("value")
                if different:
                    conflicts.append({"indices": [first_index, second_index], "reason": "同一线段存在不同长度"})
            if first_kind == second_kind == "radius" and first_geometry == second_geometry:
                try:
                    different = not math.isclose(float(first.get("value")), float(second.get("value")), rel_tol=1e-12, abs_tol=1e-15)
                except (TypeError, ValueError):
                    different = first.get("value") != second.get("value")
                if different:
                    conflicts.append({"indices": [first_index, second_index], "reason": "同一圆弧存在不同半径"})
    return {
        "conflicts": conflicts,
        "conflict_count": len(conflicts),
        "has_conflict": bool(conflicts),
        "redundant_constraints": redundant,
        "redundant_count": len(redundant),
        "has_redundant": bool(redundant),
    }


def _solve_simple_sketch_constraints(geometry: list[dict[str, Any]], constraints: list[dict[str, Any]]) -> dict[str, Any]:
    """Solve deterministic 2-D dimensions and common sketch relations.

    The solver intentionally moves only the second geometry in a relation,
    preserving the first geometry as the reference.  Supported relations are
    coincident line endpoints, parallel/perpendicular lines, equal line
    length, concentric circle/arc centers, and line/circle or circle/circle
    tangency. Ambiguous relations remain in ``unsupported_constraints`` and
    are never approximated silently.
    """
    by_id = {str(item["id"]): item for item in geometry}
    original = json.loads(json.dumps(geometry, ensure_ascii=False))
    fixed_ids = {
        str(constraint.get("geometry", constraint.get("geometry1")))
        for constraint in constraints
        if str(constraint.get("type") or "").lower() == "fixed"
    }
    solved_ids: set[str] = set()
    unsupported: list[str] = []
    relation_tolerance = 1e-8

    # Resolve orientations first so a length constraint is independent of
    # the order in which the Agent listed the constraints.
    for constraint in constraints:
        kind = str(constraint.get("type") or "").lower()
        first_id = constraint.get("geometry", constraint.get("geometry1"))
        item = by_id.get(str(first_id))
        if item is None:
            continue
        if kind in {"horizontal", "vertical"} and item.get("type") == "line":
            if str(first_id) not in fixed_ids:
                if kind == "horizontal":
                    item["end"][1] = float(item["start"][1])
                else:
                    item["end"][0] = float(item["start"][0])
            solved_ids.add(str(first_id))
    for constraint in constraints:
        kind = str(constraint.get("type") or "").lower()
        first_id = constraint.get("geometry", constraint.get("geometry1"))
        item = by_id.get(str(first_id))
        if item is None:
            continue
        if kind in {"length", "distance"} and item.get("type") == "line":
            target = float(constraint.get("value"))
            if str(first_id) not in fixed_ids:
                ux, uy, _ = _line_direction(item)
                _orient_line(item, (ux, uy), target)
            solved_ids.add(str(first_id))
        elif kind == "radius" and item.get("type") in {"circle", "arc"}:
            if str(first_id) not in fixed_ids:
                item["radius"] = float(constraint.get("value"))
            solved_ids.add(str(first_id))

    # Apply common two-geometry relations in declaration order.  Explicit
    # point1/point2 values override the polyline-friendly end/start default.
    for constraint in constraints:
        kind = str(constraint.get("type") or "").lower()
        first_id = str(constraint.get("geometry", constraint.get("geometry1", "")))
        second_id = str(constraint.get("geometry2", ""))
        first = by_id.get(first_id)
        second = by_id.get(second_id)
        if kind in {"coincident", "parallel", "perpendicular", "equal", "concentric", "tangent"}:
            if first is None or second is None:
                unsupported.append(kind)
                continue
        if kind == "coincident":
            first_point = _constraint_point(first, _constraint_point_ref(constraint, "first"))
            second_point = _constraint_point(second, _constraint_point_ref(constraint, "second"))
            if first_point is None or second_point is None:
                unsupported.append(kind)
            elif second_id not in fixed_ids and _move_constraint_point(second, _constraint_point_ref(constraint, "second"), first_point):
                solved_ids.update({first_id, second_id})
            elif first_id not in fixed_ids and _move_constraint_point(first, _constraint_point_ref(constraint, "first"), second_point):
                solved_ids.update({first_id, second_id})
            else:
                if math.dist(first_point, second_point) > relation_tolerance:
                    unsupported.append(kind)
                else:
                    solved_ids.update({first_id, second_id})
        elif kind in {"parallel", "perpendicular"}:
            if first.get("type") != "line" or second.get("type") != "line":
                unsupported.append(kind)
                continue
            reference, target = first, second
            reference_id, target_id = first_id, second_id
            if target_id in fixed_ids and reference_id not in fixed_ids:
                reference, target = second, first
                reference_id, target_id = second_id, first_id
            if target_id in fixed_ids:
                first_direction = _line_direction(first)
                second_direction = _line_direction(second)
                dot = abs(first_direction[0] * second_direction[0] + first_direction[1] * second_direction[1])
                satisfied = dot <= relation_tolerance if kind == "perpendicular" else min(abs(dot - 1.0), abs(dot + 1.0)) <= relation_tolerance
                if not satisfied:
                    unsupported.append(kind)
                continue
            ux, uy, _ = _line_direction(reference)
            if kind == "perpendicular":
                ux, uy = -uy, ux
            current_ux, current_uy, current_length = _line_direction(target)
            if ux * current_ux + uy * current_uy < 0:
                ux, uy = -ux, -uy
            _orient_line(target, (ux, uy), current_length)
            solved_ids.update({first_id, second_id})
        elif kind == "equal":
            if first.get("type") != "line" or second.get("type") != "line":
                unsupported.append(kind)
                continue
            reference, target = first, second
            if second_id in fixed_ids and first_id not in fixed_ids:
                reference, target = second, first
            if target is first and first_id in fixed_ids:
                if abs(_line_direction(first)[2] - _line_direction(second)[2]) > relation_tolerance:
                    unsupported.append(kind)
                continue
            _, _, reference_length = _line_direction(reference)
            ux, uy, _ = _line_direction(target)
            _orient_line(target, (ux, uy), reference_length)
            solved_ids.update({first_id, second_id})
        elif kind == "concentric":
            first_center = _constraint_point(first, "center")
            second_center = _constraint_point(second, "center")
            if first_center is None or second_center is None:
                unsupported.append(kind)
                continue
            if second_id not in fixed_ids:
                second_center[0], second_center[1] = float(first_center[0]), float(first_center[1])
            elif first_id not in fixed_ids:
                first_center[0], first_center[1] = float(second_center[0]), float(second_center[1])
            else:
                if math.dist(first_center, second_center) > relation_tolerance:
                    unsupported.append(kind)
            solved_ids.update({first_id, second_id})
        elif kind == "tangent":
            mode = _tangent_mode(constraint)
            solved = False
            if first.get("type") == "line" and _circle_like(second):
                solved = _move_circle_to_line_tangent(first, second) if second_id not in fixed_ids else (
                    _move_line_to_circle_tangent(first, second) if first_id not in fixed_ids else False
                )
            elif _circle_like(first) and second.get("type") == "line":
                solved = _move_line_to_circle_tangent(second, first) if second_id not in fixed_ids else (
                    _move_circle_to_line_tangent(second, first) if first_id not in fixed_ids else False
                )
            elif _circle_like(first) and _circle_like(second):
                solved = _move_circle_to_circle_tangent(first, second, mode) if second_id not in fixed_ids else (
                    _move_circle_to_circle_tangent(second, first, mode) if first_id not in fixed_ids else False
                )
            if not solved:
                if _tangent_residual(first, second, mode) > relation_tolerance:
                    unsupported.append(kind)
            else:
                solved_ids.update({first_id, second_id})
        elif kind not in {"horizontal", "vertical", "length", "distance", "radius", "fixed"}:
            unsupported.append(kind)

    residuals: list[dict[str, Any]] = []
    tolerance = 1e-8
    for index, constraint in enumerate(constraints):
        kind = str(constraint.get("type") or "").lower()
        first_id = str(constraint.get("geometry", constraint.get("geometry1", "")))
        second_id = str(constraint.get("geometry2", ""))
        first, second = by_id.get(first_id), by_id.get(second_id)
        value = 0.0
        if kind == "horizontal" and first is not None and first.get("type") == "line":
            value = abs(float(first["end"][1]) - float(first["start"][1]))
        elif kind == "vertical" and first is not None and first.get("type") == "line":
            value = abs(float(first["end"][0]) - float(first["start"][0]))
        elif kind in {"length", "distance"} and first is not None and first.get("type") == "line":
            value = abs(_line_direction(first)[2] - float(constraint.get("value")))
        elif kind == "radius" and first is not None and first.get("type") in {"circle", "arc"}:
            value = abs(float(first["radius"]) - float(constraint.get("value")))
        elif kind == "fixed" and first is not None:
            original_item = next((item for item in original if str(item.get("id")) == first_id), None)
            value = _geometry_max_delta(original_item, first) if original_item is not None else float("inf")
        elif kind == "coincident" and first is not None and second is not None:
            p1 = _constraint_point(first, _constraint_point_ref(constraint, "first"))
            p2 = _constraint_point(second, _constraint_point_ref(constraint, "second"))
            value = math.dist(p1, p2) if p1 is not None and p2 is not None else float("inf")
        elif kind in {"parallel", "perpendicular"} and first is not None and second is not None and first.get("type") == second.get("type") == "line":
            ux, uy, _ = _line_direction(first)
            vx, vy, _ = _line_direction(second)
            dot = ux * vx + uy * vy
            value = abs(dot) if kind == "perpendicular" else min(abs(dot - 1.0), abs(dot + 1.0))
        elif kind == "equal" and first is not None and second is not None and first.get("type") == second.get("type") == "line":
            value = abs(_line_direction(first)[2] - _line_direction(second)[2])
        elif kind == "concentric" and first is not None and second is not None:
            p1 = _constraint_point(first, "center")
            p2 = _constraint_point(second, "center")
            value = math.dist(p1, p2) if p1 is not None and p2 is not None else float("inf")
        elif kind == "tangent" and first is not None and second is not None:
            value = _tangent_residual(first, second, _tangent_mode(constraint))
        if kind in {"horizontal", "vertical", "length", "distance", "radius", "fixed", "coincident", "parallel", "perpendicular", "equal", "concentric", "tangent"} and kind not in unsupported and value > tolerance:
            residuals.append({"index": index, "type": kind, "value": value})

    moved = [str(after.get("id")) for before, after in zip(original, geometry) if before != after]
    return {
        "method": "deterministic_dimensional_solver",
        "converged": not residuals,
        "exact_solver": not unsupported and not residuals,
        "solved_geometry": sorted(solved_ids),
        "moved_geometry": sorted(set(moved)),
        "unsupported_constraints": sorted(set(unsupported)),
        "residuals": residuals,
        "combination_diagnostics": _constraint_combination_diagnostics(constraints),
    }


def _parameters(item: dict[str, Any]) -> dict[str, Any]:
    value = item.get("parameters", {})
    if not isinstance(value, dict):
        raise FeatureGraphError("特征 parameters 必须是对象")
    return dict(value)


def _validate_parameters(node_id: str, kind: str, params: dict[str, Any]) -> dict[str, Any]:
    result = dict(params)
    if kind == "box":
        try:
            result["size"] = _vector(params.get("size"), 3, f"{node_id}.size")
        except FeatureGraphError as exc:
            raise FeatureGraphError(
                f"{exc}；正确格式：features[].parameters.size=[长,宽,高]，例如 "
                + '{"id":"' + str(node_id) + '","kind":"box","parameters":{"size":[0.1,0.1,0.1]}}}'
            ) from exc
        if any(value <= 0 for value in result["size"]):
            raise FeatureGraphError(f"特征 {node_id}.size 必须全部大于零")
        result["origin"] = _vector(params.get("origin", [0, 0, 0]), 3, f"{node_id}.origin")
    elif kind == "sphere":
        result["radius"] = _positive(params.get("radius"), f"{node_id}.radius")
        result["center"] = _vector(params.get("center", [0, 0, 0]), 3, f"{node_id}.center")
    elif kind == "cylinder":
        result["radius"] = _positive(params.get("radius"), f"{node_id}.radius")
        result["height"] = _positive(params.get("height"), f"{node_id}.height")
        result["center"] = _vector(params.get("center", [0, 0, 0]), 3, f"{node_id}.center")
        direction = _vector(params.get("direction", [0, 0, 1]), 3, f"{node_id}.direction")
        if math.isclose(sum(value * value for value in direction), 0.0):
            raise FeatureGraphError(f"特征 {node_id}.direction 不能是零向量")
        result["direction"] = direction
        try:
            result["resolution"] = max(8, min(256, int(params.get("resolution", 48))))
        except (TypeError, ValueError) as exc:
            raise FeatureGraphError(f"特征 {node_id}.resolution 必须是整数") from exc
    elif kind == "cone":
        result["radius"] = _positive(params.get("radius"), f"{node_id}.radius")
        result["radius2"] = _finite_number(params.get("radius2", 0.0), f"{node_id}.radius2")
        if result["radius2"] < 0:
            raise FeatureGraphError(f"特征 {node_id}.radius2 不能小于零")
        result["height"] = _positive(params.get("height"), f"{node_id}.height")
        result["center"] = _vector(params.get("center", [0, 0, 0]), 3, f"{node_id}.center")
        direction = _vector(params.get("direction", [0, 0, 1]), 3, f"{node_id}.direction")
        if math.isclose(sum(value * value for value in direction), 0.0):
            raise FeatureGraphError(f"特征 {node_id}.direction 不能是零向量")
        result["direction"] = direction
        try:
            result["resolution"] = max(8, min(256, int(params.get("resolution", 48))))
        except (TypeError, ValueError) as exc:
            raise FeatureGraphError(f"特征 {node_id}.resolution 必须是整数") from exc
    elif kind == "import_cad":
        path = params.get("path")
        if not isinstance(path, str) or not path.strip():
            raise FeatureGraphError(f"特征 {node_id}.path 必须是项目内 CAD 文件路径")
        suffix = path.lower().rsplit(".", 1)[-1] if "." in path else ""
        if suffix not in {"step", "stp", "iges", "igs", "brep"}:
            raise FeatureGraphError(f"特征 {node_id}.path 只支持 STEP、IGES 或 BREP 文件")
        if path.startswith(("/", "\\")) or ":" in path:
            raise FeatureGraphError(f"特征 {node_id}.path 必须是当前项目内的相对路径")
        result["path"] = path.replace("\\", "/")
        source_units = params.get("source_units", params.get("source_unit"))
        if source_units is not None:
            source_units = str(source_units).strip().lower()
            if source_units not in _UNITS:
                raise FeatureGraphError(f"特征 {node_id}.source_units 必须是 m、mm、cm、in 或 model units")
            result["source_units"] = source_units
        scale_value = params.get("unit_scale")
        if scale_value is not None:
            result["unit_scale"] = _positive(scale_value, f"{node_id}.unit_scale")
        if source_units == "model units" and scale_value is None:
            result.pop("unit_scale", None)
        raw_repair = params.get("repair", params.get("repair_mode", "none"))
        confirmed = bool(params.get("repair_confirmed", False))
        if isinstance(raw_repair, dict):
            mode = str(raw_repair.get("mode", "none")).strip().lower()
            confirmed = bool(raw_repair.get("confirmed", confirmed))
            tolerance = raw_repair.get("tolerance", params.get("repair_tolerance", 1e-8))
            repair_options = {}
            for option in ("fix_degenerated", "fix_small_edges", "fix_small_faces", "sew_faces", "make_solids"):
                value = raw_repair.get(option, True)
                if not isinstance(value, bool):
                    raise FeatureGraphError(f"特征 {node_id}.repair.{option} 必须是布尔值")
                repair_options[option] = value
        else:
            mode = str(raw_repair or "none").strip().lower()
            tolerance = params.get("repair_tolerance", 1e-8)
            repair_options = {option: True for option in
                              ("fix_degenerated", "fix_small_edges", "fix_small_faces", "sew_faces", "make_solids")}
        if mode in {"remove_duplicates", "remove-duplicates", "dedupe"}:
            mode = "deduplicate"
        if mode not in {"none", "heal", "deduplicate"}:
            raise FeatureGraphError(f"特征 {node_id}.repair.mode 只支持 none、heal 或 deduplicate")
        tolerance = _positive(tolerance, f"{node_id}.repair.tolerance")
        if mode != "none" and not confirmed:
            raise FeatureGraphError(f"特征 {node_id} 请求 CAD 修复时必须显式设置 repair_confirmed=true")
        if mode != "none" or "repair" in params or "repair_mode" in params:
            result["repair"] = {"mode": mode, "confirmed": confirmed, "tolerance": tolerance}
            if mode == "heal":
                result["repair"].update(repair_options)
    elif kind == "rectangle":
        result["size"] = _vector(params.get("size"), 2, f"{node_id}.size")
        if any(value <= 0 for value in result["size"]):
            raise FeatureGraphError(f"特征 {node_id}.size 必须全部大于零")
        result["origin"] = _vector(params.get("origin", [0, 0, 0]), 3, f"{node_id}.origin")
    elif kind == "datum_plane":
        result["origin"] = _vector(params.get("origin", [0, 0, 0]), 3, f"{node_id}.origin")
        result["size"] = _vector(params.get("size", [1, 1]), 2, f"{node_id}.size")
        if any(value <= 0 for value in result["size"]):
            raise FeatureGraphError(f"基准面 {node_id}.size 必须全部大于零")
        x_direction = params.get("x_direction", params.get("x_axis"))
        x_axis, _, n_axis = _plane_axes(params.get("normal", [0, 0, 1]), x_direction, node_id)
        result["normal"] = n_axis
        if x_direction is not None:
            result["x_direction"] = x_axis
    elif kind == "disk":
        result["radius"] = _positive(params.get("radius"), f"{node_id}.radius")
        result["center"] = _vector(params.get("center", [0, 0, 0]), 3, f"{node_id}.center")
    elif kind == "polygon":
        points = params.get("points")
        if not isinstance(points, list) or not 3 <= len(points) <= 256:
            raise FeatureGraphError(f"特征 {node_id}.points 必须包含 3 到 256 个点")
        points = [_vector(point, 3, f"{node_id}.points") for point in points]
        if len({tuple(point) for point in points}) != len(points):
            raise FeatureGraphError(f"特征 {node_id}.points 不能包含重复点")
        base = [points[1][i] - points[0][i] for i in range(3)]
        normal = None
        for point in points[2:]:
            other = [point[i] - points[0][i] for i in range(3)]
            cross = [base[1] * other[2] - base[2] * other[1],
                     base[2] * other[0] - base[0] * other[2],
                     base[0] * other[1] - base[1] * other[0]]
            if sum(value * value for value in cross) > 1e-24:
                normal = cross
                break
        if normal is None:
            raise FeatureGraphError(f"特征 {node_id}.points 不能全部共线")
        for point in points[2:]:
            offset = [point[i] - points[0][i] for i in range(3)]
            if abs(sum(normal[i] * offset[i] for i in range(3))) > 1e-8 * max(1.0, math.sqrt(sum(value * value for value in normal))):
                raise FeatureGraphError(f"特征 {node_id}.points 必须共面")
        # Project the coplanar loop into 2D and reject self-intersections
        # before OpenCASCADE receives an ambiguous wire.  This prevents a
        # malformed AI-generated profile from failing later as an opaque mesh
        # error.
        base_length = math.sqrt(sum(value * value for value in base))
        u_axis = [value / base_length for value in base]
        normal_length = math.sqrt(sum(value * value for value in normal))
        n_axis = [value / normal_length for value in normal]
        v_axis = _unit_vector(_cross(n_axis, u_axis), f"{node_id}.profile_axis")
        origin = points[0]
        projected = [(sum((point[index] - origin[index]) * u_axis[index] for index in range(3)),
                      sum((point[index] - origin[index]) * v_axis[index] for index in range(3))) for point in points]

        def orientation(a, b, c):
            return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

        def on_segment(a, b, c):
            return (min(a[0], c[0]) - 1e-12 <= b[0] <= max(a[0], c[0]) + 1e-12 and
                    min(a[1], c[1]) - 1e-12 <= b[1] <= max(a[1], c[1]) + 1e-12)

        def intersects(a, b, c, d):
            values = (orientation(a, b, c), orientation(a, b, d), orientation(c, d, a), orientation(c, d, b))
            if all(abs(value) <= 1e-12 for value in values):
                return on_segment(a, c, b) or on_segment(a, d, b) or on_segment(c, a, d) or on_segment(c, b, d)
            return ((values[0] > 1e-12) != (values[1] > 1e-12) and
                    (values[2] > 1e-12) != (values[3] > 1e-12))

        edge_count = len(projected)
        for first in range(edge_count):
            first_end = (first + 1) % edge_count
            for second in range(first + 1, edge_count):
                second_end = (second + 1) % edge_count
                if first == second or first_end == second or second_end == first:
                    continue
                if intersects(projected[first], projected[first_end], projected[second], projected[second_end]):
                    raise FeatureGraphError(f"特征 {node_id}.points 不能自相交")
        result["points"] = points
    elif kind == "polyline":
        points = params.get("points")
        if not isinstance(points, list) or not 2 <= len(points) <= 256:
            raise FeatureGraphError(f"特征 {node_id}.points 必须包含 2 到 256 个点")
        points = [_vector(point, 3, f"{node_id}.points") for point in points]
        if any(points[index] == points[index + 1] for index in range(len(points) - 1)):
            raise FeatureGraphError(f"特征 {node_id}.points 不能包含连续重复点")
        result["points"] = points
    elif kind == "sketch":
        geometry = params.get("geometry")
        if not isinstance(geometry, list) or not geometry or len(geometry) > 256:
            raise FeatureGraphError(f"草图 {node_id}.geometry 必须包含 1 到 256 个几何元素")
        normalized_geometry: list[dict[str, Any]] = []
        geometry_ids: set[str] = set()
        for index, item in enumerate(geometry):
            if not isinstance(item, dict):
                raise FeatureGraphError(f"草图 {node_id}.geometry[{index}] 必须是对象")
            geometry_id = str(item.get("id", f"g{index}"))
            if not _ID_RE.fullmatch(geometry_id) or geometry_id in geometry_ids:
                raise FeatureGraphError(f"草图 {node_id} 的几何 id 无效或重复：{geometry_id}")
            geometry_type = str(item.get("type") or "").lower()
            # CAD agents commonly call a straight sketch edge a segment.
            # Normalize that unambiguous alias before constraints are checked.
            if geometry_type in {"line", "segment", "line_segment"}:
                start = _vector(item.get("start"), 2, f"{node_id}.{geometry_id}.start")
                end = _vector(item.get("end"), 2, f"{node_id}.{geometry_id}.end")
                if math.dist(start, end) <= 1e-12:
                    raise FeatureGraphError(f"草图 {node_id}.{geometry_id} 的线段长度必须大于零")
                normalized_geometry.append({"id": geometry_id, "type": "line", "start": start, "end": end})
            elif geometry_type in {"circle", "arc", "ellipse", "ellipse_arc", "elliptical_arc"}:
                if geometry_type == "elliptical_arc":
                    geometry_type = "ellipse_arc"
                center = _vector(item.get("center"), 2, f"{node_id}.{geometry_id}.center")
                if geometry_type in {"circle", "arc"}:
                    radius = _positive(item.get("radius"), f"{node_id}.{geometry_id}.radius")
                    value = {"id": geometry_id, "type": geometry_type, "center": center, "radius": radius}
                else:
                    major_radius = _positive(item.get("major_radius", item.get("radius1", item.get("r1"))),
                                             f"{node_id}.{geometry_id}.major_radius")
                    minor_radius = _positive(item.get("minor_radius", item.get("radius2", item.get("r2"))),
                                             f"{node_id}.{geometry_id}.minor_radius")
                    if major_radius < minor_radius:
                        raise FeatureGraphError(f"草图 {node_id}.{geometry_id} 的 major_radius 必须不小于 minor_radius")
                    rotation = _finite_number(item.get("rotation_degrees", item.get("rotation", 0)),
                                              f"{node_id}.{geometry_id}.rotation_degrees")
                    value = {"id": geometry_id, "type": geometry_type, "center": center,
                             "major_radius": major_radius, "minor_radius": minor_radius,
                             "rotation_degrees": rotation}
                if geometry_type in {"arc", "ellipse_arc"}:
                    start_angle = _finite_number(item.get("start_angle_degrees", item.get("start_angle", 0)), f"{node_id}.{geometry_id}.start_angle_degrees")
                    end_angle = _finite_number(item.get("end_angle_degrees", item.get("end_angle", 360)), f"{node_id}.{geometry_id}.end_angle_degrees")
                    if abs(end_angle - start_angle) <= 1e-12 or abs(end_angle - start_angle) > 360:
                        raise FeatureGraphError(f"草图 {node_id}.{geometry_id} 的椭圆弧角度必须在 0 到 360 度之间")
                    value.update({"start_angle_degrees": start_angle, "end_angle_degrees": end_angle})
                normalized_geometry.append(value)
            else:
                raise FeatureGraphError(f"草图 {node_id}.{geometry_id} 不支持的几何类型：{geometry_type or '<empty>'}")
            geometry_ids.add(geometry_id)
        constraints = params.get("constraints", [])
        if not isinstance(constraints, list) or len(constraints) > 1024:
            raise FeatureGraphError(f"草图 {node_id}.constraints 必须是最多 1024 项的数组")
        solve_constraints = params.get("solve_constraints", False)
        if not isinstance(solve_constraints, bool):
            raise FeatureGraphError(f"草图 {node_id}.solve_constraints 必须是布尔值")
        normalized_constraints: list[dict[str, Any]] = []
        by_id = {item["id"]: item for item in normalized_geometry}
        for index, constraint in enumerate(constraints):
            if not isinstance(constraint, dict):
                raise FeatureGraphError(f"草图 {node_id}.constraints[{index}] 必须是对象")
            constraint_type = str(constraint.get("type") or "").lower()
            first = constraint.get("geometry", constraint.get("geometry1"))
            second = constraint.get("geometry2")
            # CAD exporters and agents use several equivalent names for
            # a two-geometry relation. Normalize them once so the solver
            # never has to guess and the saved graph is auditable.
            if (not isinstance(first, str) or not first) and isinstance(constraint.get("entities"), list):
                first = constraint["entities"][0] if constraint["entities"] else None
                second = constraint["entities"][1] if len(constraint["entities"]) > 1 else second
            for alias in ("ids", "refs", "segments", "lines", "members", "targets"):
                values = constraint.get(alias)
                if (not isinstance(first, str) or not first) and isinstance(values, list):
                    first = values[0] if values else None
                    second = values[1] if len(values) > 1 else second
                    break
            if not isinstance(first, str) or first not in by_id or (second is not None and (not isinstance(second, str) or second not in by_id)):
                raise FeatureGraphError(
                    f"草图 {node_id}.constraints[{index}] 引用了不存在的几何 id；"
                    '请用 geometry/geometry1 和 geometry2 指定几何，'
                    'point1/point2 只填写 start/end/center，例如 '
                    '{"type":"coincident","geometry1":"a","geometry2":"b",'
                    '"point1":"end","point2":"start"}'
                )
            if constraint_type in {"horizontal", "vertical"}:
                if by_id[first]["type"] != "line":
                    raise FeatureGraphError(f"草图 {node_id} 的 {constraint_type} 约束只能用于线段")
                start, end = by_id[first]["start"], by_id[first]["end"]
                delta = abs(end[1] - start[1]) if constraint_type == "horizontal" else abs(end[0] - start[0])
                if delta > 1e-8 and not solve_constraints:
                    raise FeatureGraphError(f"草图 {node_id}.{first} 不满足 {constraint_type} 约束")
            elif constraint_type in {"length", "distance"}:
                if by_id[first]["type"] != "line":
                    raise FeatureGraphError(f"草图 {node_id} 的 length 约束只能用于线段")
                target = _positive(constraint.get("value"), f"{node_id}.constraints[{index}].value")
                actual = math.dist(by_id[first]["start"], by_id[first]["end"])
                if not math.isclose(actual, target, rel_tol=1e-6, abs_tol=1e-9) and not solve_constraints:
                    raise FeatureGraphError(f"草图 {node_id}.{first} 的长度 {actual:g} 不等于约束值 {target:g}")
            elif constraint_type == "radius":
                if by_id[first]["type"] not in {"circle", "arc"}:
                    raise FeatureGraphError(f"草图 {node_id} 的 radius 约束只能用于圆或圆弧")
                target = _positive(constraint.get("value"), f"{node_id}.constraints[{index}].value")
                if not math.isclose(by_id[first]["radius"], target, rel_tol=1e-6, abs_tol=1e-9) and not solve_constraints:
                    raise FeatureGraphError(f"草图 {node_id}.{first} 的半径不满足约束")
            elif constraint_type in {"coincident", "concentric", "parallel", "perpendicular", "fixed", "equal", "tangent", "tangency", "tangent_to"}:
                # Relation references are validated here; when explicit
                # solving is requested the deterministic relation solver
                # below applies the supported two-geometry operations.
                if constraint_type not in {"fixed", "coincident"} and second is None:
                    raise FeatureGraphError(f"草图 {node_id}.constraints[{index}] 需要 geometry2")
                if constraint_type in {"tangent", "tangency", "tangent_to"}:
                    mode = _tangent_mode(constraint)
                    if mode not in {"external", "internal"}:
                        raise FeatureGraphError(f"草图 {node_id}.constraints[{index}].mode 只支持 external 或 internal")
                if constraint_type == "coincident":
                    # A coincident relation is an endpoint/center relation,
                    # never an implicit whole-geometry move. Validate the
                    # selected point before the deterministic solver runs so
                    # malformed combinations get a useful CAD diagnostic.
                    normalized_point1 = _constraint_point_ref(constraint, "first")
                    normalized_point2 = _constraint_point_ref(constraint, "second")
                    if _constraint_point(by_id[first], normalized_point1) is None:
                        raise FeatureGraphError(
                            f"草图 {node_id}.constraints[{index}].point1={normalized_point1} "
                            f"不适用于几何 {first}"
                        )
                    if second is None or _constraint_point(by_id[second], normalized_point2) is None:
                        raise FeatureGraphError(
                            f"草图 {node_id}.constraints[{index}].point2={normalized_point2} "
                            f"不适用于几何 {second or '<empty>'}"
                        )
            else:
                raise FeatureGraphError(f"草图 {node_id} 不支持的约束类型：{constraint_type or '<empty>'}")
            normalized_constraint = {key: value for key, value in constraint.items()}
            if constraint_type in {"tangency", "tangent_to"}:
                constraint_type = "tangent"
                normalized_constraint["type"] = "tangent"
            normalized_constraint["geometry"] = first
            if second is not None:
                normalized_constraint["geometry2"] = second
            points = constraint.get("points")
            if isinstance(points, list) and len(points) >= 2:
                normalized_constraint["point1"] = points[0]
                normalized_constraint["point2"] = points[1]
            normalized_constraints.append(normalized_constraint)
        constraint_solution = None
        if solve_constraints:
            constraint_solution = _solve_simple_sketch_constraints(normalized_geometry, normalized_constraints)
            if not constraint_solution["converged"]:
                raise FeatureGraphError(
                    f"草图 {node_id} 约束求解未收敛：{json.dumps(constraint_solution['residuals'], ensure_ascii=False)}"
                )
            # Re-check dimensions after the deterministic solve.  Relational
            # constraints are preserved as explicit intent and are reported
            # in unsupported_constraints instead of being guessed.
            for constraint in normalized_constraints:
                kind = str(constraint.get("type") or "").lower()
                first = constraint.get("geometry", constraint.get("geometry1"))
                item = by_id.get(first)
                if item is None:
                    continue
                if kind in {"horizontal", "vertical"} and item["type"] == "line":
                    delta = abs(item["end"][1] - item["start"][1]) if kind == "horizontal" else abs(item["end"][0] - item["start"][0])
                    if delta > 1e-8:
                        raise FeatureGraphError(f"草图 {node_id}.{first} 尺寸求解后仍不满足 {kind} 约束")
                elif kind in {"length", "distance"} and item["type"] == "line":
                    target = float(constraint.get("value"))
                    if not math.isclose(math.dist(item["start"], item["end"]), target, rel_tol=1e-6, abs_tol=1e-9):
                        raise FeatureGraphError(f"草图 {node_id}.{first} 尺寸求解后长度仍不满足约束")
                elif kind == "radius" and item["type"] in {"circle", "arc"}:
                    if not math.isclose(float(item["radius"]), float(constraint.get("value")), rel_tol=1e-6, abs_tol=1e-9):
                        raise FeatureGraphError(f"草图 {node_id}.{first} 尺寸求解后半径仍不满足约束")
        result["geometry"] = normalized_geometry
        result["constraints"] = normalized_constraints
        result["constraint_status"] = _sketch_constraint_diagnostics(normalized_geometry, normalized_constraints)
        if constraint_solution is not None:
            result["constraint_status"] = dict(result["constraint_status"], exact_solver=constraint_solution["exact_solver"],
                                                 solved=True, solution=constraint_solution)
            result["constraint_solution"] = constraint_solution
        result["solve_constraints"] = solve_constraints
        closed = params.get("closed", True)
        if not isinstance(closed, bool):
            raise FeatureGraphError(f"草图 {node_id}.closed 必须是布尔值")
        result["closed"] = closed
        raw_loops = params.get("loops")
        if raw_loops is None:
            loops = [[item["id"] for item in normalized_geometry]]
        else:
            if not closed:
                if not isinstance(raw_loops, list) or len(raw_loops) != 1:
                    raise FeatureGraphError(f"开放草图 {node_id} 只能定义一个 loops 轮廓")
            if not isinstance(raw_loops, list) or not raw_loops:
                raise FeatureGraphError(f"草图 {node_id}.loops 必须是至少包含一个轮廓的数组")
            loops = []
            used_loop_ids: set[str] = set()
            for loop_index, raw_loop in enumerate(raw_loops):
                if not isinstance(raw_loop, list) or not raw_loop:
                    raise FeatureGraphError(f"草图 {node_id}.loops[{loop_index}] 必须是非空几何 id 数组")
                normalized_loop = []
                for geometry_id in raw_loop:
                    if not isinstance(geometry_id, str) or geometry_id not in by_id:
                        raise FeatureGraphError(f"草图 {node_id}.loops[{loop_index}] 引用了不存在的几何 id")
                    if geometry_id in used_loop_ids:
                        raise FeatureGraphError(f"草图 {node_id} 的几何 {geometry_id} 不能同时属于多个轮廓")
                    used_loop_ids.add(geometry_id)
                    normalized_loop.append(geometry_id)
                loops.append(normalized_loop)
            missing_loop_ids = sorted(geometry_ids - used_loop_ids)
            if missing_loop_ids:
                raise FeatureGraphError(
                    f"草图 {node_id}.loops 没有包含全部几何：{', '.join(missing_loop_ids)}；"
                    "请把外轮廓和每个内孔分别列出"
                )
        result["loops"] = loops
        # A closed profile must describe one connected wire.  OCC can report
        # a vague wire-construction error much later when the Agent supplies
        # a disconnected or mis-grouped set of segments, so diagnose it while
        # the parameterized source is still available.  Full circles are
        # valid one-curve loops; a circle cannot be mixed with open segments.
        if closed:
            geometry_by_id = {item["id"]: item for item in normalized_geometry}

            def endpoint(item: dict[str, Any], side: str) -> tuple[float, float] | None:
                if item["type"] == "line":
                    point = item[side]
                    return float(point[0]), float(point[1])
                if item["type"] in {"arc", "ellipse_arc"}:
                    angle = item["start_angle_degrees"] if side == "start" else item["end_angle_degrees"]
                    radians = math.radians(float(angle))
                    if item["type"] == "arc":
                        return (
                            float(item["center"][0]) + float(item["radius"]) * math.cos(radians),
                            float(item["center"][1]) + float(item["radius"]) * math.sin(radians),
                        )
                    rotation = math.radians(float(item.get("rotation_degrees", 0.0)))
                    local_x = float(item["major_radius"]) * math.cos(radians)
                    local_y = float(item["minor_radius"]) * math.sin(radians)
                    return (
                        float(item["center"][0]) + local_x * math.cos(rotation) - local_y * math.sin(rotation),
                        float(item["center"][1]) + local_x * math.sin(rotation) + local_y * math.cos(rotation),
                    )
                return None

            def point_key(point: tuple[float, float]) -> tuple[int, int]:
                return (round(point[0] / 1e-8), round(point[1] / 1e-8))

            for loop_index, loop in enumerate(loops):
                items = [geometry_by_id[item_id] for item_id in loop]
                if len(items) == 1 and items[0]["type"] in {"circle", "ellipse"}:
                    continue
                if any(item["type"] in {"circle", "ellipse"} for item in items):
                    raise FeatureGraphError(
                        f"草图 {node_id}.loops[{loop_index}] 不能把完整圆/椭圆与线段/圆弧混在同一闭合轮廓中；"
                        "完整圆或椭圆应单独作为一个内孔或外轮廓"
                    )
                endpoints: dict[tuple[int, int], list[str]] = {}
                for item in items:
                    start = endpoint(item, "start")
                    end = endpoint(item, "end")
                    if start is None or end is None:
                        raise FeatureGraphError(f"草图 {node_id}.loops[{loop_index}] 含有无法形成轮廓的几何")
                    endpoints.setdefault(point_key(start), []).append(str(item["id"]))
                    endpoints.setdefault(point_key(end), []).append(str(item["id"]))
                invalid = [names for names in endpoints.values() if len(names) != 2]
                if invalid:
                    details = "; ".join(",".join(names) for names in invalid[:4])
                    raise FeatureGraphError(
                        f"草图 {node_id}.loops[{loop_index}] 不是闭合连接轮廓："
                        f"每个端点必须恰好连接两条几何，问题几何={details}"
                    )
                # Two disconnected cycles satisfy degree == 2 as well. Each
                # loop must be a single connected component, not two islands.
                neighbours: dict[str, set[str]] = {str(item["id"]): set() for item in items}
                for names in endpoints.values():
                    a, b = names
                    neighbours[a].add(b)
                    neighbours[b].add(a)
                remaining = [str(items[0]["id"])]
                visited: set[str] = set()
                while remaining:
                    current = remaining.pop()
                    if current in visited:
                        continue
                    visited.add(current)
                    remaining.extend(neighbours[current] - visited)
                if len(visited) != len(items):
                    raise FeatureGraphError(
                        f"草图 {node_id}.loops[{loop_index}] 不是闭合连接轮廓："
                        "包含互不连接的闭环，请将外轮廓和各内孔分别放入 loops"
                    )
        if "frame" in params:
            if not isinstance(params["frame"], str) or not params["frame"].strip():
                raise FeatureGraphError(f"草图 {node_id}.frame 必须是坐标系 id")
            result["frame"] = params["frame"].strip()
    elif kind in {"transform", "instance"}:
        matrix = params.get("matrix")
        if not isinstance(matrix, list) or len(matrix) != 4 or any(not isinstance(row, list) or len(row) != 4 for row in matrix):
            raise FeatureGraphError(f"特征 {node_id}.matrix 必须是 4×4 矩阵")
        result["matrix"] = [[_finite_number(value, f"{node_id}.matrix") for value in row] for row in matrix]
        if "frame" in params:
            if not isinstance(params["frame"], str) or not params["frame"].strip():
                raise FeatureGraphError(f"特征 {node_id}.frame 必须是坐标系 id")
            result["frame"] = params["frame"].strip()
        if kind == "instance":
            label = params.get("label", node_id)
            if not isinstance(label, str) or not label.strip() or len(label.strip()) > 120:
                raise FeatureGraphError(f"特征 {node_id}.label 必须是 1 到 120 个字符")
            result["label"] = label.strip()
    elif kind == "extrude":
        direction = _vector(params.get("direction"), 3, f"{node_id}.direction")
        direction_length = math.sqrt(sum(value * value for value in direction))
        if math.isclose(direction_length, 0.0):
            raise FeatureGraphError(f"特征 {node_id}.direction 不能是零向量")
        if params.get("distance") is not None and params.get("length") is not None:
            distance_value = _finite_number(params["distance"], f"{node_id}.distance")
            length_value = _finite_number(params["length"], f"{node_id}.length")
            if not math.isclose(distance_value, length_value, rel_tol=1e-9, abs_tol=1e-12):
                raise FeatureGraphError(f"特征 {node_id}.distance 与 length 不一致；请只保留一个拉伸长度")
        scalar_distance = params.get("distance", params.get("length"))
        if scalar_distance is not None:
            distance = _positive(scalar_distance, f"{node_id}.distance")
            # Accept the common CAD spelling direction + distance/length while
            # retaining the historic displacement-vector form.  The canonical
            # graph always stores the actual extrusion delta so every backend
            # and preview uses exactly the same result.
            direction = [value / direction_length * distance for value in direction]
            result["distance"] = distance
        result["direction"] = direction
    elif kind == "revolve":
        result["axis_origin"] = _vector(params.get("axis_origin", [0, 0, 0]), 3, f"{node_id}.axis_origin")
        axis = _vector(params.get("axis_direction", [0, 0, 1]), 3, f"{node_id}.axis_direction")
        if math.isclose(sum(value * value for value in axis), 0.0):
            raise FeatureGraphError(f"特征 {node_id}.axis_direction 不能是零向量")
        result["axis_direction"] = axis
        angle = _finite_number(params.get("angle_degrees", 360), f"{node_id}.angle_degrees")
        if abs(angle) <= 1e-12 or abs(angle) > 360:
            raise FeatureGraphError(f"特征 {node_id}.angle_degrees 必须在 0 到 360 度之间")
        result["angle_degrees"] = angle
    elif kind == "sweep":
        trihedron = str(params.get("trihedron", "DiscreteTrihedron"))
        if trihedron not in {"DiscreteTrihedron", "CorrectedFrenet", "Fixed", "Frenet", "ConstantNormal", "Darboux", "GuideAC", "GuidePlan", "GuideACWithContact", "GuidePlanWithContact"}:
            raise FeatureGraphError(f"特征 {node_id}.trihedron 不是有效的 OpenCASCADE 扫掠模式")
        result["trihedron"] = trihedron
    elif kind == "loft":
        for key in ("make_solid", "make_ruled", "smoothing"):
            value = params.get(key, key == "make_solid")
            if not isinstance(value, bool):
                raise FeatureGraphError(f"特征 {node_id}.{key} 必须是布尔值")
            result[key] = value
        continuity = str(params.get("continuity", ""))
        if continuity not in {"", "C0", "G1", "C1", "G2", "C2", "C3", "CN"}:
            raise FeatureGraphError(f"特征 {node_id}.continuity 不是有效的放样连续性")
        result["continuity"] = continuity
    elif kind == "fillet":
        result["radius"] = _positive(params.get("radius"), f"{node_id}.radius")
        if "edge_selectors" in params and "edges" in params and params["edge_selectors"] != params["edges"]:
            raise FeatureGraphError(f"特征 {node_id} 的 edge_selectors 与 edges 参数冲突")
        result["edge_selectors"] = _normalize_edge_selectors(
            params.get("edge_selectors", params.get("edges", [])), node_id
        )
    elif kind == "chamfer":
        result["distance"] = _positive(params.get("distance", params.get("size")), f"{node_id}.distance")
        if "edge_selectors" in params and "edges" in params and params["edge_selectors"] != params["edges"]:
            raise FeatureGraphError(f"特征 {node_id} 的 edge_selectors 与 edges 参数冲突")
        result["edge_selectors"] = _normalize_edge_selectors(
            params.get("edge_selectors", params.get("edges", [])), node_id
        )
    elif kind in {"thicken", "shell"}:
        result["thickness"] = _positive(
            params.get("thickness", params.get("wall_thickness")),
            f"{node_id}.thickness",
        )
        if "remove_faces" in params and "open_faces" in params and params["remove_faces"] != params["open_faces"]:
            raise FeatureGraphError(f"特征 {node_id} 的 remove_faces 与 open_faces 参数冲突")
        raw_faces = params.get("remove_faces", params.get("open_faces", []))
        if raw_faces is None:
            raw_faces = []
        if not isinstance(raw_faces, list) or len(raw_faces) > 128:
            raise FeatureGraphError(f"特征 {node_id}.remove_faces 必须是最多 128 个面的筛选器数组")
        normalized_faces: list[dict[str, Any]] = []
        for index, raw_selector in enumerate(raw_faces):
            if not isinstance(raw_selector, dict):
                raise FeatureGraphError(f"特征 {node_id}.remove_faces[{index}] 必须是对象")
            selector = dict(raw_selector)
            geometry_type = selector.get("geometry_type")
            if geometry_type is not None:
                geometry_type = str(geometry_type).strip().lower()
                if geometry_type not in _GEOMETRY_TYPES:
                    raise FeatureGraphError(
                        f"特征 {node_id}.remove_faces[{index}].geometry_type 不是有效的解析几何族"
                    )
                selector["geometry_type"] = geometry_type
            if "axis" in selector:
                try:
                    axis = int(selector["axis"])
                except (TypeError, ValueError) as exc:
                    raise FeatureGraphError(f"特征 {node_id}.remove_faces[{index}].axis 必须是 0、1 或 2") from exc
                if axis not in (0, 1, 2):
                    raise FeatureGraphError(f"特征 {node_id}.remove_faces[{index}].axis 必须是 0、1 或 2")
                selector["axis"] = axis
            if "side" in selector:
                side = str(selector["side"]).strip().lower()
                if side not in {"min", "max"}:
                    raise FeatureGraphError(f"特征 {node_id}.remove_faces[{index}].side 只能是 min 或 max")
                selector["side"] = side
            if "value" in selector:
                selector["value"] = _finite_number(selector["value"], f"{node_id}.remove_faces[{index}].value")
            if "tolerance" in selector:
                selector["tolerance"] = _positive(selector["tolerance"], f"{node_id}.remove_faces[{index}].tolerance")
            if "normal" in selector:
                selector["normal"] = _vector(selector["normal"], 3, f"{node_id}.remove_faces[{index}].normal")
                if math.isclose(sum(value * value for value in selector["normal"]), 0.0):
                    raise FeatureGraphError(f"特征 {node_id}.remove_faces[{index}].normal 不能是零向量")
                normal_tolerance = _finite_number(selector.get("normal_tolerance", 0.02), f"{node_id}.remove_faces[{index}].normal_tolerance")
                if normal_tolerance < 0 or normal_tolerance > 1:
                    raise FeatureGraphError(f"特征 {node_id}.remove_faces[{index}].normal_tolerance 必须在 0 到 1 之间")
                selector["normal_tolerance"] = normal_tolerance
            if "axis" in selector and "side" not in selector and "value" not in selector:
                raise FeatureGraphError(
                    f"特征 {node_id}.remove_faces[{index}] 提供 axis 时还必须提供 side 或 value"
                )
            if "side" in selector and "value" in selector:
                raise FeatureGraphError(
                    f"特征 {node_id}.remove_faces[{index}] 的 side 与 value 不能同时提供"
                )
            role = selector.get("boundary_role")
            if role is not None:
                role = str(role).strip().lower()
                if role not in {"outer", "inner", "mixed", "boundary", "unknown", "solid"}:
                    raise FeatureGraphError(f"特征 {node_id}.remove_faces[{index}].boundary_role 不是有效角色")
                selector["boundary_role"] = role
            if not any(key in selector for key in ("geometry_type", "axis", "value", "side", "normal", "boundary_role")):
                raise FeatureGraphError(
                    f"特征 {node_id}.remove_faces[{index}] 必须提供 geometry_type、axis/value、axis/side、normal 或 boundary_role"
                )
            normalized_faces.append(selector)
        result["remove_faces"] = normalized_faces
    elif kind == "mirror":
        result["point"] = _vector(params.get("point", [0, 0, 0]), 3, f"{node_id}.point")
        normal = _vector(params.get("normal"), 3, f"{node_id}.normal")
        if math.isclose(sum(value * value for value in normal), 0.0):
            raise FeatureGraphError(f"特征 {node_id}.normal 不能是零向量")
        result["normal"] = normal
    elif kind == "pattern_linear":
        direction = _vector(params.get("direction"), 3, f"{node_id}.direction")
        if math.isclose(sum(value * value for value in direction), 0.0):
            raise FeatureGraphError(f"特征 {node_id}.direction 不能是零向量")
        result["direction"] = direction
        result["spacing"] = _positive(params.get("spacing"), f"{node_id}.spacing")
        result["count"] = _count(params.get("count"), f"{node_id}.count")
    elif kind == "pattern_circular":
        result["axis_origin"] = _vector(params.get("axis_origin", [0, 0, 0]), 3, f"{node_id}.axis_origin")
        axis = _vector(params.get("axis_direction", [0, 0, 1]), 3, f"{node_id}.axis_direction")
        if math.isclose(sum(value * value for value in axis), 0.0):
            raise FeatureGraphError(f"特征 {node_id}.axis_direction 不能是零向量")
        result["axis_direction"] = axis
        angle = _finite_number(params.get("angle_degrees", 360), f"{node_id}.angle_degrees")
        if abs(angle) <= 1e-12 or abs(angle) > 360:
            raise FeatureGraphError(f"特征 {node_id}.angle_degrees 必须在 0 到 360 度之间")
        result["angle_degrees"] = angle
        result["count"] = _count(params.get("count"), f"{node_id}.count")
    elif kind == "partition":
        keep_tools = params.get("keep_tools", False)
        if not isinstance(keep_tools, bool):
            raise FeatureGraphError(f"特征 {node_id}.keep_tools 必须是布尔值")
        result["keep_tools"] = keep_tools
    elif kind in {"union", "difference", "intersection"}:
        # Inputs are validated separately so this branch intentionally only
        # preserves optional operation metadata.
        pass
    return result


def normalize_feature_graph(source: dict[str, Any]) -> FeatureGraph:
    if not isinstance(source, dict):
        raise FeatureGraphError("特征模型必须是对象")
    if source.get("schema_version") != "particraft-feature/v1":
        raise FeatureGraphError("特征模型需要 schema_version=particraft-feature/v1")
    units = source.get("units", "m")
    if units not in _UNITS:
        raise FeatureGraphError("特征模型的单位必须是 m、mm、cm、in 或 model units")
    raw_frames = source.get("frames", [])
    if "frames" in source and "coordinate_systems" in source and source["frames"] != source["coordinate_systems"]:
        raise FeatureGraphError("frames 与 coordinate_systems 不能同时提供不同内容")
    if "frames" not in source and "coordinate_systems" in source:
        raw_frames = source.get("coordinate_systems")
    frames = _normalize_frames(raw_frames)
    frame_ids = {frame["id"] for frame in frames}
    raw_features = source.get("features")
    if not isinstance(raw_features, list) or not raw_features:
        raise FeatureGraphError("特征模型至少需要一个 feature")
    if len(raw_features) > 512:
        raise FeatureGraphError("特征数量超过 512，请拆分装配或减少重复特征")
    nodes: list[FeatureNode] = []
    seen: set[str] = set()
    for raw_item in raw_features:
        if not isinstance(raw_item, dict):
            raise FeatureGraphError("features 只能包含对象")
        item = _canonical_feature_item(raw_item)
        node_id = item.get("id")
        kind = str(item.get("kind") or "").lower()
        if not isinstance(node_id, str) or not _ID_RE.fullmatch(node_id):
            raise FeatureGraphError("feature id 必须以字母开头，且只包含字母、数字、下划线或短横线")
        if node_id in seen:
            raise FeatureGraphError(f"feature id 重复：{node_id}")
        if kind not in _KINDS:
            raise FeatureGraphError(
                f"不支持的 feature 类型：{kind or '<empty>'}；请在每个 feature 中使用 kind，"
                "例如 {id:'body', kind:'box', parameters:{size:[0.1,0.1,0.1]}}"
            )
        seen.add(node_id)
        inputs_value = item.get("inputs", [])
        if kind in {"transform", "instance", "extrude", "revolve", "fillet", "chamfer", "thicken", "shell", "mirror", "pattern_linear", "pattern_circular"}:
            transform_input = item.get("input")
            # Files written by FeatureGraph.as_dict() carry the dependency in
            # the canonical inputs array.  Accept both spellings so a saved
            # graph can be opened and edited without losing its transform.
            if not isinstance(transform_input, str) and isinstance(inputs_value, list) and len(inputs_value) == 1:
                transform_input = inputs_value[0]
            if not isinstance(transform_input, str):
                raise FeatureGraphError(f"特征 {node_id} 需要 input")
            inputs_value = [transform_input]
        elif kind == "sweep":
            if not isinstance(inputs_value, list) or len(inputs_value) != 2 or any(not isinstance(value, str) for value in inputs_value):
                raise FeatureGraphError(f"扫掠特征 {node_id} 需要 [轮廓, 路径] 两个 inputs")
        elif kind == "loft":
            if not isinstance(inputs_value, list) or len(inputs_value) < 2 or any(not isinstance(value, str) for value in inputs_value):
                raise FeatureGraphError(f"放样特征 {node_id} 至少需要两个截面 inputs")
        elif kind in {"union", "difference", "intersection", "compound", "partition"}:
            if not isinstance(inputs_value, list) or len(inputs_value) < 2 or any(not isinstance(value, str) for value in inputs_value):
                raise FeatureGraphError(f"组合/布尔/分区特征 {node_id} 至少需要两个 inputs")
        elif inputs_value:
            raise FeatureGraphError(f"基础特征 {node_id} 不应声明 inputs")
        inputs = tuple(inputs_value)
        params = _validate_parameters(node_id, kind, _parameters(item))
        if "frame" in params and params["frame"] not in frame_ids:
            raise FeatureGraphError(f"特征 {node_id} 引用了不存在的 frame：{params['frame']}")
        nodes.append(FeatureNode(node_id, kind, params, inputs))
    known = {node.id for node in nodes}
    for node in nodes:
        missing = [value for value in node.inputs if value not in known]
        if missing:
            raise FeatureGraphError(f"特征 {node.id} 引用了不存在的输入：{', '.join(missing)}")
    # A deterministic Kahn pass gives a useful cycle diagnostic without
    # evaluating any geometry.
    dependencies = {node.id: set(node.inputs) for node in nodes}
    ready = [node.id for node in nodes if not dependencies[node.id]]
    visited: list[str] = []
    while ready:
        current = ready.pop(0)
        visited.append(current)
        for node in nodes:
            if current in dependencies[node.id]:
                dependencies[node.id].remove(current)
                if not dependencies[node.id]:
                    ready.append(node.id)
    if len(visited) != len(nodes):
        remaining = [node.id for node in nodes if node.id not in visited]
        raise FeatureGraphError(f"特征依赖存在循环：{', '.join(remaining)}")
    result = source.get("result") or nodes[-1].id
    if not isinstance(result, str) or result not in known:
        raise FeatureGraphError("result 必须引用已有 feature")
    raw_mesh_controls = source.get("mesh_controls", [])
    if raw_mesh_controls is None:
        raw_mesh_controls = []
    if not isinstance(raw_mesh_controls, list) or len(raw_mesh_controls) > 512:
        raise FeatureGraphError("mesh_controls 必须是最多 512 项的数组")
    mesh_controls: list[dict[str, Any]] = []
    control_keys: set[str] = set()
    for index, control in enumerate(raw_mesh_controls):
        if not isinstance(control, dict):
            raise FeatureGraphError(f"mesh_controls[{index}] 必须是对象")
        feature = control.get("feature")
        if not isinstance(feature, str) or feature not in known:
            raise FeatureGraphError(f"mesh_controls[{index}].feature 必须引用已有 feature")
        size = _positive(control.get("size"), f"mesh_controls[{index}].size")
        entity = control.get("entity")
        if entity is not None:
            entity = str(entity).strip().lower()
            if entity not in {"volume", "surface", "edge", "vertex"}:
                raise FeatureGraphError(f"mesh_controls[{index}].entity 只能是 volume、surface、edge 或 vertex")
        where = control.get("where", {})
        if where is None:
            where = {}
        if not isinstance(where, dict):
            raise FeatureGraphError(f"mesh_controls[{index}].where 必须是对象")
        canonical_where: dict[str, Any] = {}
        if where:
            axis = where.get("axis")
            value = where.get("value")
            side = where.get("side")
            geometry_type = where.get("geometry_type")
            adjacent_geometry_type = where.get("adjacent_geometry_type")
            adjacent_relation = where.get("adjacent_relation")
            boundary_role = where.get("boundary_role")
            normal = where.get("normal")
            if axis is not None and (type(axis) is not int or axis not in (0, 1, 2)):
                raise FeatureGraphError(f"mesh_controls[{index}].where.axis 必须是 0、1 或 2")
            if (value is not None or side is not None) and axis is None:
                raise FeatureGraphError(f"mesh_controls[{index}].where 使用 value 或 side 时必须提供 axis")
            if side is not None and side not in {"min", "max"}:
                raise FeatureGraphError(f"mesh_controls[{index}].where.side 只能是 min 或 max")
            if value is None and side is None and geometry_type is None and adjacent_geometry_type is None and adjacent_relation is None and boundary_role is None and normal is None:
                raise FeatureGraphError(f"mesh_controls[{index}].where 必须提供 axis/value、axis/side、geometry_type、相邻几何族、boundary_role 或 normal")
            if axis is not None:
                canonical_where["axis"] = axis
                canonical_where["tolerance"] = _positive(where.get("tolerance", 1e-8), f"mesh_controls[{index}].where.tolerance")
            elif "tolerance" in where:
                canonical_where["tolerance"] = _positive(where["tolerance"], f"mesh_controls[{index}].where.tolerance")
            if value is not None:
                canonical_where["value"] = _finite_number(value, f"mesh_controls[{index}].where.value")
            if side is not None:
                canonical_where["side"] = side
            if geometry_type is not None:
                if not isinstance(geometry_type, str) or geometry_type.strip().lower() not in _GEOMETRY_TYPES:
                    raise FeatureGraphError(f"mesh_controls[{index}].where.geometry_type 不是有效的解析几何族")
                canonical_where["geometry_type"] = geometry_type.strip().lower()
            if adjacent_geometry_type is not None:
                if not isinstance(adjacent_geometry_type, str) or adjacent_geometry_type.strip().lower() not in _GEOMETRY_TYPES:
                    raise FeatureGraphError(f"mesh_controls[{index}].where.adjacent_geometry_type 不是有效的解析几何族")
                canonical_where["adjacent_geometry_type"] = adjacent_geometry_type.strip().lower()
            if adjacent_relation is not None:
                if not isinstance(adjacent_relation, str) or adjacent_relation.strip().lower() not in {"upward", "downward"}:
                    raise FeatureGraphError(f"mesh_controls[{index}].where.adjacent_relation 只能是 upward 或 downward")
                canonical_where["adjacent_relation"] = adjacent_relation.strip().lower()
            if boundary_role is not None:
                if not isinstance(boundary_role, str) or boundary_role.strip().lower() not in {
                    "outer", "inner", "mixed", "boundary", "unknown", "solid"
                }:
                    raise FeatureGraphError(f"mesh_controls[{index}].where.boundary_role 不是有效角色")
                canonical_where["boundary_role"] = boundary_role.strip().lower()
            if normal is not None:
                if entity not in {None, "surface"}:
                    raise FeatureGraphError(f"mesh_controls[{index}].where.normal 只能用于 surface")
                canonical_where["normal"] = _unit_vector(normal, f"mesh_controls[{index}].where.normal")
                normal_tolerance = _finite_number(where.get("normal_tolerance", 0.02), f"mesh_controls[{index}].where.normal_tolerance")
                if normal_tolerance < 0 or normal_tolerance > 1:
                    raise FeatureGraphError(f"mesh_controls[{index}].where.normal_tolerance 必须在 0 到 1 之间")
                canonical_where["normal_tolerance"] = normal_tolerance
        if canonical_where and entity is None:
            entity = "surface"
        control_key = json.dumps({"feature": feature, "entity": entity, "where": canonical_where}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if control_key in control_keys:
            raise FeatureGraphError(f"mesh_controls 不能重复指定相同的 feature/entity/where：{feature}")
        control_keys.add(control_key)
        normalized = {"feature": feature, "size": size}
        if entity is not None:
            normalized["entity"] = entity
        if canonical_where:
            normalized["where"] = canonical_where
        mesh_controls.append(normalized)
    raw_regions = source.get("named_regions", [])
    if not isinstance(raw_regions, list):
        raise FeatureGraphError("named_regions 必须是数组")
    named_regions: list[dict[str, Any]] = []
    names: set[str] = set()
    for region in raw_regions:
        if not isinstance(region, dict) or not isinstance(region.get("name"), str) or not region["name"].strip():
            raise FeatureGraphError("每个 named_region 都需要非空 name")
        name = region["name"].strip()
        if name in names:
            raise FeatureGraphError(f"named_region 重复：{name}")
        feature = region.get("feature", result)
        if not isinstance(feature, str) or feature not in known:
            raise FeatureGraphError(f"named_region {name} 引用了不存在的 feature")
        entity = str(region.get("entity", "volume")).lower()
        if entity not in {"volume", "surface", "edge", "vertex"}:
            raise FeatureGraphError(f"named_region {name}.entity 只能是 volume、surface、edge 或 vertex")
        where = region.get("where", {})
        if not isinstance(where, dict):
            raise FeatureGraphError(f"named_region {name}.where 必须是对象")
        if where:
            axis = where.get("axis")
            value = where.get("value")
            side = where.get("side")
            geometry_type = where.get("geometry_type")
            adjacent_geometry_type = where.get("adjacent_geometry_type")
            adjacent_relation = where.get("adjacent_relation")
            boundary_role = where.get("boundary_role")
            normal = where.get("normal")
            tolerance = where.get("tolerance", 1e-8)
            if axis is not None and (type(axis) is not int or axis not in (0, 1, 2)):
                raise FeatureGraphError(f"named_region {name}.where.axis 必须是 0、1 或 2")
            if (value is not None or side is not None) and axis is None:
                raise FeatureGraphError(f"named_region {name}.where 使用 value 或 side 时必须提供 axis")
            if side is not None and side not in {"min", "max"}:
                raise FeatureGraphError(f"named_region {name}.where.side 只能是 min 或 max")
            if value is None and side is None and geometry_type is None and adjacent_geometry_type is None and adjacent_relation is None and boundary_role is None and normal is None:
                raise FeatureGraphError(f"named_region {name}.where 必须提供 axis/value、axis/side、geometry_type、adjacent_geometry_type、adjacent_relation、boundary_role 或 normal")
            if value is not None:
                value = _finite_number(value, f"{name}.where.value")
            if axis is not None:
                tolerance = _positive(tolerance, f"{name}.where.tolerance")
            elif "tolerance" in where:
                tolerance = _positive(tolerance, f"{name}.where.tolerance")
            canonical_where: dict[str, Any] = {}
            if axis is not None:
                canonical_where["axis"] = axis
                canonical_where["tolerance"] = tolerance
            if value is not None:
                canonical_where["value"] = float(value)
            if side is not None:
                canonical_where["side"] = side
            if geometry_type is not None:
                if not isinstance(geometry_type, str) or geometry_type.strip().lower() not in _GEOMETRY_TYPES:
                    raise FeatureGraphError(f"named_region {name}.where.geometry_type 必须是 plane、cylinder、sphere、cone、torus、line、circle 等已知几何族")
                canonical_where["geometry_type"] = geometry_type.strip().lower()
            if adjacent_geometry_type is not None:
                if not isinstance(adjacent_geometry_type, str) or adjacent_geometry_type.strip().lower() not in _GEOMETRY_TYPES:
                    raise FeatureGraphError(f"named_region {name}.where.adjacent_geometry_type 必须是 plane、cylinder、sphere、cone、torus、line、circle、point 等已知几何族")
                canonical_where["adjacent_geometry_type"] = adjacent_geometry_type.strip().lower()
            if adjacent_relation is not None:
                if not isinstance(adjacent_relation, str) or adjacent_relation.strip().lower() not in {"upward", "downward"}:
                    raise FeatureGraphError(f"named_region {name}.where.adjacent_relation 只能是 upward 或 downward")
                canonical_where["adjacent_relation"] = adjacent_relation.strip().lower()
            if boundary_role is not None:
                if not isinstance(boundary_role, str) or boundary_role.strip().lower() not in {
                    "outer", "inner", "mixed", "boundary", "unknown", "solid"
                }:
                    raise FeatureGraphError(
                        f"named_region {name}.where.boundary_role 只能是 outer、inner、mixed、boundary、unknown 或 solid"
                    )
                canonical_where["boundary_role"] = boundary_role.strip().lower()
            if normal is not None:
                canonical_where["normal"] = _unit_vector(normal, f"{name}.where.normal")
                normal_tolerance = _finite_number(where.get("normal_tolerance", 0.02), f"{name}.where.normal_tolerance")
                if normal_tolerance < 0 or normal_tolerance > 1:
                    raise FeatureGraphError(f"named_region {name}.where.normal_tolerance 必须在 0 到 1 之间")
                canonical_where["normal_tolerance"] = normal_tolerance
            where = canonical_where
        elif entity in {"surface", "edge", "vertex"}:
            raise FeatureGraphError(
                f"named_region {name} 选择 {entity} 时必须提供 where.axis/value、where.axis/side、geometry_type、adjacent_geometry_type、adjacent_relation、boundary_role 或 normal"
            )
        if entity != "surface" and where.get("normal") is not None:
            raise FeatureGraphError(f"named_region {name}.where.normal 只能用于 surface")
        semantic = {}
        # Keep solver-neutral FE semantics in the feature graph.  ``coupling``
        # identifies a kinematic/distributing coupling candidate and
        # ``coupling_role`` distinguishes its control/reference side from the
        # coupled surface; the final Abaqus keyword block is still authored by
        # the Agent and confirmed before export.
        for key in ("material", "section", "role", "contact", "coupling", "coupling_role"):
            if key not in region or region[key] is None:
                continue
            if not isinstance(region[key], str) or not region[key].strip() or len(region[key].strip()) > 120:
                raise FeatureGraphError(f"named_region {name}.{key} 必须是 1 到 120 个字符")
            semantic[key] = region[key].strip()
        names.add(name)
        named_regions.append({**region, **semantic, "name": name, "feature": feature, "entity": entity, "where": where})
    canonical = {
        "schema_version": "particraft-feature/v1",
        "units": units,
        "frames": list(frames),
        "features": [{"id": node.id, "kind": node.kind, "parameters": node.parameters, "inputs": list(node.inputs)} for node in nodes],
        "result": result,
        "named_regions": named_regions,
        "mesh_controls": mesh_controls,
    }
    revision = hashlib.sha256(json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return FeatureGraph("particraft-feature/v1", units, frames, tuple(nodes), result, tuple(named_regions), tuple(mesh_controls), revision)


def build_feature_mesh(graph: FeatureGraph):
    """Evaluate the graph with PyVista for a bounded display asset."""
    try:
        import pyvista as pv
    except ImportError as exc:  # pragma: no cover - runtime dependency
        raise FeatureGraphError("当前运行环境没有可用的 PyVista 几何内核") from exc
    meshes: dict[str, Any] = {}
    pending = list(graph.features)
    while pending:
        ready = [node for node in pending if all(item in meshes for item in node.inputs)]
        if not ready:
            raise FeatureGraphError("特征依赖无法按顺序生成")
        for node in ready:
            pending.remove(node)
            params = node.parameters
            try:
                if node.kind == "box":
                    origin = params["origin"]
                    size = params["size"]
                    bounds = (origin[0], origin[0] + size[0], origin[1], origin[1] + size[1], origin[2], origin[2] + size[2])
                    mesh = pv.Box(bounds=bounds)
                elif node.kind == "sphere":
                    mesh = pv.Sphere(radius=params["radius"], center=params["center"], theta_resolution=48, phi_resolution=32)
                elif node.kind == "cylinder":
                    mesh = pv.Cylinder(center=params["center"], direction=params["direction"], radius=params["radius"], height=params["height"], resolution=params["resolution"])
                elif node.kind == "cone":
                    mesh = pv.Cone(center=params["center"], direction=params["direction"], radius=params["radius"], height=params["height"], resolution=params["resolution"])
                elif node.kind == "rectangle":
                    origin = params["origin"]
                    size = params["size"]
                    mesh = pv.Plane(center=[origin[0] + size[0] / 2, origin[1] + size[1] / 2, origin[2]],
                                    direction=[0, 0, 1], i_size=size[0], j_size=size[1], i_resolution=1, j_resolution=1)
                elif node.kind == "datum_plane":
                    origin = params["origin"]
                    size = params["size"]
                    x_axis, y_axis, _ = _plane_axes(params["normal"], params.get("x_direction"), node.id)
                    corners = []
                    for sx, sy in ((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)):
                        corners.append([
                            origin[index] + 0.5 * (sx * size[0] * x_axis[index] + sy * size[1] * y_axis[index])
                            for index in range(3)
                        ])
                    mesh = pv.PolyData(corners, [4, 0, 1, 2, 3])
                elif node.kind == "polygon":
                    points = params["points"]
                    mesh = pv.PolyData(points, [len(points), *range(len(points))])
                elif node.kind == "polyline":
                    points = params["points"]
                    mesh = pv.PolyData(points, lines=[len(points), *range(len(points))])
                elif node.kind == "disk":
                    mesh = pv.Disc(center=params["center"], outer=params["radius"], inner=0.0, normal=[0, 0, 1], c_res=48)
                elif node.kind == "sketch":
                    points: list[list[float]] = []
                    sketch_geometry = params["geometry"]
                    if params["closed"] and all(item["type"] == "line" for item in sketch_geometry):
                        points.append(_sketch_point(sketch_geometry[0]["start"], params, graph.frames))
                        points.extend(_sketch_point(item["end"], params, graph.frames) for item in sketch_geometry)
                    else:
                        for item in sketch_geometry:
                            geometry_type = item["type"]
                            if geometry_type == "line":
                                points.extend([_sketch_point(item["start"], params, graph.frames),
                                               _sketch_point(item["end"], params, graph.frames)])
                            else:
                                full_curve = geometry_type in {"circle", "ellipse"}
                                start_angle = 0.0 if full_curve else math.radians(item["start_angle_degrees"])
                                end_angle = 2.0 * math.pi if full_curve else math.radians(item["end_angle_degrees"])
                                samples = 64 if full_curve else max(8, int(abs(end_angle - start_angle) / (2.0 * math.pi) * 64))
                                for sample in range(samples + 1):
                                    angle = start_angle + (end_angle - start_angle) * sample / samples
                                    if geometry_type in {"circle", "arc"}:
                                        local_x = item["radius"] * math.cos(angle)
                                        local_y = item["radius"] * math.sin(angle)
                                    else:
                                        rotation = math.radians(float(item.get("rotation_degrees", 0.0)))
                                        local_x = item["major_radius"] * math.cos(angle) * math.cos(rotation) - item["minor_radius"] * math.sin(angle) * math.sin(rotation)
                                        local_y = item["major_radius"] * math.cos(angle) * math.sin(rotation) + item["minor_radius"] * math.sin(angle) * math.cos(rotation)
                                    points.append(_sketch_point([item["center"][0] + local_x,
                                                                 item["center"][1] + local_y], params, graph.frames))
                    if len(points) < 2:
                        raise FeatureGraphError(f"草图 {node.id} 没有可显示的点")
                    if params["closed"]:
                        mesh = pv.PolyData(points, [len(points), *range(len(points))])
                    else:
                        mesh = pv.PolyData(points, lines=[len(points), *range(len(points))])
                elif node.kind in {"transform", "instance"}:
                    mesh = meshes[node.inputs[0]].copy()
                    mesh.transform(resolve_feature_matrix(params, graph.frames), inplace=True)
                elif node.kind == "extrude":
                    mesh = meshes[node.inputs[0]].copy().extrude(params["direction"], capping=True)
                elif node.kind == "revolve":
                    origin = params["axis_origin"]
                    mesh = meshes[node.inputs[0]].copy()
                    mesh.translate([-value for value in origin], inplace=True)
                    mesh = mesh.extrude_rotate(angle=params["angle_degrees"], rotation_axis=params["axis_direction"], capping=True)
                    mesh.translate(origin, inplace=True)
                elif node.kind in {"sweep", "loft"}:
                    raise FeatureGraphError(f"{node.kind} 需要 Abaqus 的 OpenCASCADE 实体路径，当前曲面预览内核不执行近似操作")
                elif node.kind == "fillet":
                    raise FeatureGraphError("fillet 需要 Abaqus 的 OpenCASCADE 实体路径，当前曲面预览内核不执行近似圆角")
                elif node.kind == "chamfer":
                    raise FeatureGraphError("chamfer 需要 Abaqus 的 OpenCASCADE 实体路径，当前曲面预览内核不执行近似倒角")
                elif node.kind == "mirror":
                    mesh = meshes[node.inputs[0]].copy().reflect(params["normal"], point=params["point"])
                elif node.kind == "pattern_linear":
                    source = meshes[node.inputs[0]].triangulate().clean()
                    copies = []
                    direction = params["direction"]
                    for index in range(params["count"]):
                        copy = source.copy()
                        copy.translate([params["spacing"] * index * value for value in direction], inplace=True)
                        copies.append(copy)
                    mesh = copies[0]
                    for copy in copies[1:]:
                        mesh = mesh.merge(copy, merge_points=False)
                elif node.kind == "pattern_circular":
                    source = meshes[node.inputs[0]].triangulate().clean()
                    copies = []
                    for index in range(params["count"]):
                        copy = source.copy()
                        copy.rotate_vector(params["axis_direction"], params["angle_degrees"] * index / params["count"], point=params["axis_origin"], inplace=True)
                        copies.append(copy)
                    mesh = copies[0]
                    for copy in copies[1:]:
                        mesh = mesh.merge(copy, merge_points=False)
                elif node.kind == "partition":
                    # PyVista has no general-purpose fragment operation.  For
                    # the display derivative, sequential boolean difference /
                    # intersection gives a faithful preview for solid tools;
                    # the authoritative Abaqus path uses OCC.fragment below.
                    pieces = [meshes[node.inputs[0]].triangulate().clean()]
                    for tool_id in node.inputs[1:]:
                        tool = meshes[tool_id].triangulate().clean()
                        next_pieces = []
                        for piece in pieces:
                            for operation in ("boolean_difference", "boolean_intersection"):
                                try:
                                    candidate = getattr(piece, operation)(tool).clean()
                                except Exception as exc:
                                    raise FeatureGraphError(
                                        f"分区特征 {node.id} 的显示预览无法处理工具 {tool_id}；"
                                        "请确认分区工具是封闭实体。原始几何内核信息："
                                        f"{exc}"
                                    ) from exc
                                if candidate.n_points and candidate.n_cells:
                                    next_pieces.append(candidate)
                        if not next_pieces:
                            raise FeatureGraphError(
                                f"分区特征 {node.id} 与工具 {tool_id} 没有形成可显示的分割实体"
                            )
                        pieces = next_pieces
                    mesh = pieces[0]
                    for piece in pieces[1:]:
                        mesh = mesh.merge(piece, merge_points=False)
                    if params.get("keep_tools"):
                        for tool_id in node.inputs[1:]:
                            mesh = mesh.merge(meshes[tool_id].triangulate().clean(), merge_points=False)
                elif node.kind == "compound":
                    meshes_to_merge = [meshes[item].triangulate().clean() for item in node.inputs]
                    mesh = meshes_to_merge[0]
                    for operand in meshes_to_merge[1:]:
                        mesh = mesh.merge(operand, merge_points=False)
                else:
                    operands = [meshes[item].triangulate().clean() for item in node.inputs]
                    mesh = operands[0]
                    for operand in operands[1:]:
                        if node.kind == "union":
                            mesh = mesh.boolean_union(operand)
                        elif node.kind == "difference":
                            mesh = mesh.boolean_difference(operand)
                        else:
                            mesh = mesh.boolean_intersection(operand)
                    mesh = mesh.clean()
                if mesh.n_points == 0 or mesh.n_cells == 0:
                    raise FeatureGraphError(f"特征 {node.id} 生成了空几何")
                meshes[node.id] = mesh
            except FeatureGraphError:
                raise
            except Exception as exc:
                raise FeatureGraphError(f"特征 {node.id} ({node.kind}) 生成失败：{exc}") from exc
    mesh = meshes[graph.result].triangulate().clean()
    bounds = [[float(mesh.bounds[i]), float(mesh.bounds[i + 1])] for i in (0, 2, 4)]
    return mesh, {"result": graph.result, "revision": graph.revision, "points": int(mesh.n_points), "cells": int(mesh.n_cells), "bounds": bounds, "units": graph.units}
