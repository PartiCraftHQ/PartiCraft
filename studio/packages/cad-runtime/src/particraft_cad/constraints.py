from dataclasses import dataclass
import math
import re

from .errors import CadError
from .plate import finite_number

TYPES = (
    "fixed", "coincident", "horizontal", "vertical", "parallel", "perpendicular", "equal",
    "distance", "horizontal_distance", "vertical_distance", "radius", "center", "equal_radius",
)
_ID = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}\Z")
_TOLERANCE = 1e-8


@dataclass(frozen=True)
class Geometry:
    points: dict[str, tuple[float, float]]
    lines: dict[str, tuple[str, str]]
    circles: dict[str, tuple[str, float]]
    outline: tuple[str, ...]
    circle_outline: str | None


@dataclass(frozen=True)
class Constraint:
    id: str
    type: str
    refs: tuple[str, ...]
    value: float | tuple[float, float] | None = None


def _name(value: object, field: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise CadError("invalid_parameter", f"{field} must be an ASCII name with at most 64 characters.")
    return value


def _coordinates(value: object) -> tuple[float, float]:
    if not isinstance(value, list) or len(value) != 2:
        raise CadError("invalid_parameter", "A sketch point needs two coordinates in millimeters.")
    return tuple(finite_number(item, "Sketch coordinate") for item in value)


def _list(feature: dict, key: str, limit: int) -> list:
    value = feature.get(key, [])
    if (
        not isinstance(value, list) or len(value) > limit
        or any(not isinstance(item, dict) for item in value)
    ):
        raise CadError("invalid_parameter", f"{key} must contain at most {limit} items.")
    return value


def _construction(item: dict) -> bool:
    value = item.get("construction", False)
    if not isinstance(value, bool):
        raise CadError("invalid_parameter", "construction must be Boolean.")
    return value


def _geometry(feature: dict) -> Geometry:
    raw = feature.get("points_mm")
    if not isinstance(raw, dict) or not 1 <= len(raw) <= 48:
        raise CadError("invalid_parameter", "points_mm must contain 1 to 48 named sketch points.")
    points = {_name(name, "Point id"): _coordinates(point) for name, point in raw.items()}
    lines = {}
    outline = []
    for item in _list(feature, "lines", 48):
        name = _name(item.get("id"), "Line id")
        start = _name(item.get("start"), "Line start")
        end = _name(item.get("end"), "Line end")
        if name in lines or start not in points or end not in points or points[start] == points[end]:
            raise CadError("invalid_parameter", f"Line '{name}' needs two distinct points and a unique id.")
        lines[name] = (start, end)
        if not _construction(item):
            outline.append(name)
    circles = {}
    circle_ids = []
    for item in _list(feature, "circles", 16):
        name = _name(item.get("id"), "Circle id")
        center = _name(item.get("center"), "Circle center")
        radius = finite_number(item.get("radius_mm"), "Initial circle radius")
        if name in circles or center not in points or radius <= 0:
            raise CadError("invalid_parameter", f"Circle '{name}' needs a center, positive radius, and a unique id.")
        circles[name] = (center, radius)
        if not _construction(item):
            circle_ids.append(name)
    if (not circle_ids and len(outline) >= 3) or (len(circle_ids) == 1 and not outline):
        return Geometry(points, lines, circles, tuple(outline), next(iter(circle_ids), None))
    raise CadError("invalid_parameter", "The sketch needs one outline of at least three lines or one circle.")


def _reference(value: object, table: dict, field: str) -> str:
    name = _name(value, field)
    if name not in table:
        raise CadError("invalid_feature_reference", f"Unknown {field.lower()} '{name}'.")
    return name


def _pair(item: dict, field: str, table: dict) -> tuple[str, str]:
    values = item.get(field)
    if not isinstance(values, list) or len(values) != 2:
        raise CadError("invalid_parameter", f"{field} must have two references.")
    return tuple(_reference(value, table, field) for value in values)


def _constraints(feature: dict, g: Geometry) -> list[Constraint]:
    constraints = []
    names = set()
    for item in _list(feature, "constraints", 64):
        name = _name(item.get("id"), "Constraint id")
        kind = item.get("type")
        if name in names or kind not in TYPES:
            raise CadError("invalid_parameter", f"Constraint '{name}' needs a unique id and supported type.")
        names.add(name)
        value = None
        if kind == "fixed":
            refs = (_reference(item.get("point"), g.points, "Point"),)
            value = _coordinates(item.get("coordinates_mm"))
        elif kind in ("coincident", "distance", "horizontal_distance", "vertical_distance"):
            refs = _pair(item, "points", g.points)
            if kind != "coincident":
                value = finite_number(item.get("distance_mm"), "distance_mm")
                if kind == "distance" and value <= 0:
                    raise CadError("invalid_parameter", "A point distance must be positive.")
        elif kind in ("horizontal", "vertical"):
            refs = (_reference(item.get("line"), g.lines, "Line"),)
        elif kind in ("parallel", "perpendicular", "equal"):
            refs = _pair(item, "lines", g.lines)
        elif kind == "equal_radius":
            refs = _pair(item, "circles", g.circles)
        else:
            refs = (_reference(item.get("circle"), g.circles, "Circle"),)
            if kind == "radius":
                value = finite_number(item.get("radius_mm"), "radius_mm")
                if value <= 0:
                    raise CadError("invalid_parameter", "A radius must be positive.")
            elif kind == "center":
                refs += (_reference(item.get("point"), g.points, "Point"),)
        constraints.append(Constraint(name, kind, refs, value))
    return constraints


def _residual(c: Constraint, point, line, radius, g: Geometry, scale: float) -> tuple[float, ...]:
    kind, refs, value = c.type, c.refs, c.value
    if kind == "fixed":
        return tuple(actual - target / scale for actual, target in zip(point(refs[0]), value))
    if kind in ("coincident", "distance", "horizontal_distance", "vertical_distance", "center"):
        a = g.circles[refs[0]][0] if kind == "center" else refs[0]
        first, second = point(a), point(refs[1])
        dx, dy = second - first
        if kind in ("coincident", "center"):
            return dx, dy
        if kind == "distance":
            return (math.hypot(dx, dy) - value / scale,)
        return ((dx if kind == "horizontal_distance" else dy) - value / scale,)
    if kind == "radius":
        return (radius(refs[0]) - value / scale,)
    if kind == "equal_radius":
        return (radius(refs[0]) - radius(refs[1]),)
    ax, ay = line(refs[0])
    if kind in ("horizontal", "vertical"):
        return (ay if kind == "horizontal" else ax,)
    bx, by = line(refs[1])
    if kind == "equal":
        return (math.hypot(ax, ay) - math.hypot(bx, by),)
    scale = max(math.hypot(ax, ay) * math.hypot(bx, by), 1e-15)
    directional = ax * by - bx * ay if kind == "parallel" else ax * bx + ay * by
    return (directional / scale,)


def solve_profile(feature: dict) -> tuple[dict, dict]:
    try:
        import numpy as np
        from scipy.optimize import least_squares
    except (ImportError, OSError):
        raise CadError("constraint_solver_unavailable", "The planar constraint solver could not be loaded.") from None
    g = _geometry(feature)
    constraints = _constraints(feature, g)
    point_index = {name: i * 2 for i, name in enumerate(g.points)}
    circle_index = {name: len(g.points) * 2 + i for i, name in enumerate(g.circles)}
    guesses = [coordinate for point in g.points.values() for coordinate in point]
    guesses.extend(radius for _, radius in g.circles.values())
    scale = max(1.0, max(map(abs, guesses)))
    initial = np.array(guesses) / scale

    def groups(vector):
        def point(name):
            start = point_index[name]
            return vector[start:start + 2]

        def line(name):
            start, end = g.lines[name]
            return point(end) - point(start)

        return [_residual(c, point, line, lambda name: vector[circle_index[name]], g, scale) for c in constraints]

    solution = initial
    degrees = len(initial)
    redundant = []
    if constraints:
        lower = np.full(len(initial), -np.inf)
        lower[len(point_index) * 2:] = 0
        try:
            fitted = least_squares(
                lambda vector: [value for group in groups(vector) for value in group],
                initial, bounds=(lower, np.inf), ftol=1e-12, xtol=1e-12, gtol=1e-12, max_nfev=120,
            )
            solution = fitted.x
            evaluated = groups(solution)
            singular = np.linalg.svd(fitted.jac, compute_uv=False)
            threshold = max(1.0, float(singular[0])) * 1e-7
            rank = int(np.count_nonzero(singular > threshold))
        except (ValueError, FloatingPointError, np.linalg.LinAlgError):
            raise CadError("constraint_solver_failed", "The planar solver could not evaluate this sketch.") from None
        degrees -= rank
        diagnostics = {
            "degrees_of_freedom": degrees,
            "unsatisfied_constraints": [
                c.id for c, group in zip(constraints, evaluated, strict=True)
                if max(map(abs, group)) > _TOLERANCE
            ],
        }
        if diagnostics["unsatisfied_constraints"]:
            raise CadError("constraint_conflict", "The planar constraints were not satisfied.", diagnostics)
        offset = 0
        previous_rank = 0
        for c, group in zip(constraints, evaluated, strict=True):
            offset += len(group)
            rank_here = int(np.linalg.matrix_rank(fitted.jac[:offset], tol=threshold))
            if rank_here - previous_rank < len(group):
                redundant.append(c.id)
            previous_rank = rank_here

    solved = solution * scale
    points = {name: solved[index:index + 2].tolist() for name, index in point_index.items()}
    diagnostics = {
        "status": "fully_constrained" if degrees == 0 else "underconstrained",
        "degrees_of_freedom": degrees, "redundant_constraints": redundant, "points_mm": points,
    }
    if any(math.dist(points[start], points[end]) <= 1e-7 for start, end in g.lines.values()):
        raise CadError("invalid_geometry", "The constraint result contains a collapsed line.", diagnostics)
    if g.circle_outline is not None:
        name = g.circle_outline
        center = points[g.circles[name][0]]
        radius = float(solved[circle_index[name]])
        diagnostics["circle_radius_mm"] = radius
        return {"profile": "circle", "radius_mm": radius, "offset_mm": center}, diagnostics

    boundary = [g.lines[name] for name in g.outline]
    for (_, end), (start, _) in zip(boundary, boundary[1:] + boundary[:1], strict=True):
        if math.dist(points[end], points[start]) > 1e-6:
            raise CadError("open_sketch", "Consecutive outline edges must join.", diagnostics)
    return {"profile": "polygon", "points_mm": [points[start] for start, _ in boundary]}, diagnostics
