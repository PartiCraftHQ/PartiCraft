"""Exact shape access, Agent-friendly OCCT geometry builders, and live step-by-step publication."""
import json
import math
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4

from .errors import CadError
from .exchange import _output_stem, export_committed_step, serialize_shape
from .naming import is_generic_placeholder, normalize_explicit_step_alias
from .service import (
    FEATURE_MODEL_TYPE,
    _DEFAULT_SCENE_TITLE,
    _doc_canonical_name,
    _publish_sdk_model,
    _with_imported_data,
    append_live_step,
    document_shape,
    write_live_status,
)
from .storage import locked_state

_VALID_ID = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}\Z")
_SANITIZE_CHARS = re.compile(r"[^a-zA-Z0-9_-]+")
_HEX_COLOR = re.compile(r"#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\Z")

_NAMED_COLORS: dict[str, tuple[float, float, float]] = {
    "red": (0.82, 0.24, 0.20),
    "crimson": (0.74, 0.16, 0.20),
    "maroon": (0.52, 0.15, 0.16),
    "rust": (0.68, 0.27, 0.18),
    "orange": (0.89, 0.48, 0.16),
    "amber": (0.88, 0.62, 0.15),
    "yellow": (0.88, 0.74, 0.18),
    "gold": (0.83, 0.66, 0.22),
    "green": (0.20, 0.62, 0.36),
    "emerald": (0.16, 0.66, 0.46),
    "teal": (0.15, 0.58, 0.60),
    "cyan": (0.16, 0.68, 0.82),
    "sky": (0.28, 0.62, 0.88),
    "blue": (0.18, 0.46, 0.82),
    "navy": (0.14, 0.26, 0.48),
    "ocean": (0.12, 0.45, 0.68),
    "water": (0.14, 0.52, 0.76),
    "indigo": (0.31, 0.28, 0.72),
    "purple": (0.52, 0.28, 0.72),
    "white": (0.93, 0.95, 0.97),
    "ivory": (0.95, 0.94, 0.89),
    "silver": (0.75, 0.79, 0.83),
    "gray": (0.52, 0.57, 0.63),
    "grey": (0.52, 0.57, 0.63),
    "slate": (0.36, 0.42, 0.49),
    "charcoal": (0.22, 0.25, 0.30),
    "dark": (0.18, 0.20, 0.24),
    "black": (0.14, 0.16, 0.19),
    "brown": (0.52, 0.34, 0.20),
    "copper": (0.76, 0.45, 0.26),
}

_PLANES: dict[str, tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]] = {
    "xy": ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    "xz": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0)),
    "yz": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
}


def _workspace(workspace: Path | str | None) -> Path:
    if workspace is None:
        workspace = os.environ.get("PARTICRAFT_PROJECT_ROOT") or Path.cwd()
    return Path(workspace).resolve(strict=True)


def _ascii_id(raw: object, prefix: str, seen: set[str]) -> str:
    candidate = str(raw).strip() if isinstance(raw, str) else ""
    if _VALID_ID.fullmatch(candidate) and candidate not in seen:
        seen.add(candidate)
        return candidate
    cleaned = _SANITIZE_CHARS.sub("_", candidate).strip("_-")
    if cleaned and cleaned[0].isalpha():
        base = cleaned[:56]
    else:
        base = f"{prefix}_{len(seen) + 1}"
    unique = base
    suffix = 2
    while unique in seen or _VALID_ID.fullmatch(unique) is None:
        unique = f"{base[:56]}_{suffix}"
        suffix += 1
    seen.add(unique)
    return unique


def _parse_color_rgb(color: object = None, color_rgb: object = None) -> list[float] | None:
    raw = color_rgb if color_rgb is not None else color
    if raw is None:
        return None
    if isinstance(raw, str):
        token = raw.strip().lower()
        if not token:
            return None
        if token in _NAMED_COLORS:
            return [round(c, 4) for c in _NAMED_COLORS[token]]
        match = _HEX_COLOR.fullmatch(token)
        if match:
            digits = match.group(1)
            if len(digits) == 3:
                digits = "".join(ch * 2 for ch in digits)
            return [
                round(int(digits[0:2], 16) / 255.0, 4),
                round(int(digits[2:4], 16) / 255.0, 4),
                round(int(digits[4:6], 16) / 255.0, 4),
            ]
        for name, rgb in _NAMED_COLORS.items():
            if name in token:
                return [round(c, 4) for c in rgb]
        return None
    if isinstance(raw, (tuple, list)) and len(raw) >= 3:
        try:
            vals = [float(raw[0]), float(raw[1]), float(raw[2])]
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(v) for v in vals):
            return None
        scale = 255.0 if any(v > 1.0 for v in vals) else 1.0
        return [round(min(1.0, max(0.0, v / scale)), 4) for v in vals]
    return None


def _optional_meta(
    target: dict,
    *,
    label: str | None = None,
    material: str | None = None,
    phase: str | None = None,
    role: str | None = None,
    color: object = None,
    color_rgb: object = None,
) -> dict:
    if isinstance(label, str) and label.strip():
        target["label"] = label.strip()
    if isinstance(material, str) and material.strip():
        target["material"] = material.strip()
    if isinstance(phase, str) and phase.strip():
        target["phase"] = phase.strip()
    if isinstance(role, str) and role.strip():
        target["role"] = role.strip()
    parsed_rgb = _parse_color_rgb(color=color, color_rgb=color_rgb)
    if parsed_rgb is not None:
        target["color_rgb"] = parsed_rgb
    return target


_AXIS_VECTORS: dict[str, tuple[float, float, float]] = {
    "x": (1.0, 0.0, 0.0),
    "+x": (1.0, 0.0, 0.0),
    "-x": (-1.0, 0.0, 0.0),
    "y": (0.0, 1.0, 0.0),
    "+y": (0.0, 1.0, 0.0),
    "-y": (0.0, -1.0, 0.0),
    "z": (0.0, 0.0, 1.0),
    "+z": (0.0, 0.0, 1.0),
    "-z": (0.0, 0.0, -1.0),
}


def _vec3(value: object, default: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> tuple[float, float, float]:
    if value is None:
        return default
    if isinstance(value, str):
        axis = _AXIS_VECTORS.get(value.strip().lower())
        if axis is not None:
            return axis
    if hasattr(value, "X") and hasattr(value, "Y") and hasattr(value, "Z"):
        return (float(value.X()), float(value.Y()), float(value.Z()))
    if isinstance(value, (tuple, list)) and len(value) == 3:
        return (float(value[0]), float(value[1]), float(value[2]))
    raise CadError("invalid_parameter", f"Expected a 3D coordinate tuple or axis name ('x'/'y'/'z'), got {value!r}.")


import weakref

_SHAPE_KINDS: dict[int, tuple[weakref.ref | None, str]] = {}
_SHAPE_KIND_FALLBACK: dict[int, tuple[object, str]] = {}
_MAX_SHAPE_KIND_FALLBACK = 256


def _tag_kind(shape, kind: str | None):
    if shape is not None and kind:
        sid = id(shape)
        try:
            ref = weakref.ref(shape, lambda _r, key=sid: _SHAPE_KINDS.pop(key, None))
            if len(_SHAPE_KINDS) > 4096:
                _SHAPE_KINDS.clear()
            _SHAPE_KINDS[sid] = (ref, kind)
        except TypeError:
            if len(_SHAPE_KIND_FALLBACK) >= _MAX_SHAPE_KIND_FALLBACK:
                _SHAPE_KIND_FALLBACK.pop(next(iter(_SHAPE_KIND_FALLBACK)))
            _SHAPE_KIND_FALLBACK[sid] = (shape, kind)
    return shape


def _get_kind(shape) -> str | None:
    sid = id(shape)
    entry = _SHAPE_KINDS.get(sid)
    if entry is not None:
        ref, kind = entry
        if ref is not None and ref() is shape:
            return kind
    fb = _SHAPE_KIND_FALLBACK.get(sid)
    if fb is not None and fb[0] is shape:
        return fb[1]
    return None


def box(
    dx: float | None = None,
    dy: float | None = None,
    dz: float | None = None,
    *,
    origin: tuple[float, float, float] | list[float] | None = None,
    center: tuple[float, float, float] | list[float] | None = None,
    p1: tuple[float, float, float] | list[float] | None = None,
    p2: tuple[float, float, float] | list[float] | None = None,
):
    """Construct an exact OCCT box solid in mm using dimensions, center, or two opposite corners."""
    _install_shape_helpers()
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    if p1 is not None and p2 is not None:
        a = _vec3(p1)
        b = _vec3(p2)
        x0, x1 = sorted((a[0], b[0]))
        y0, y1 = sorted((a[1], b[1]))
        z0, z1 = sorted((a[2], b[2]))
        return _tag_kind(BRepPrimAPI_MakeBox(gp_Pnt(x0, y0, z0), gp_Pnt(x1, y1, z1)).Shape(), "box")

    if dx is None or dy is None or dz is None:
        raise CadError("invalid_parameter", "box() requires (dx, dy, dz) or (p1=..., p2=...).")
    fx, fy, fz = float(dx), float(dy), float(dz)
    w, d, h = abs(fx), abs(fy), abs(fz)
    if center is not None:
        cx, cy, cz = _vec3(center)
        return _tag_kind(
            BRepPrimAPI_MakeBox(
                gp_Pnt(cx - w * 0.5, cy - d * 0.5, cz - h * 0.5),
                gp_Pnt(cx + w * 0.5, cy + d * 0.5, cz + h * 0.5),
            ).Shape(),
            "box",
        )
    ox, oy, oz = _vec3(origin, (0.0, 0.0, 0.0))
    x0, x1 = sorted((ox, ox + fx))
    y0, y1 = sorted((oy, oy + fy))
    z0, z1 = sorted((oz, oz + fz))
    return _tag_kind(BRepPrimAPI_MakeBox(gp_Pnt(x0, y0, z0), gp_Pnt(x1, y1, z1)).Shape(), "box")


def cylinder(
    radius: float,
    height: float,
    *,
    origin: tuple[float, float, float] | list[float] = (0.0, 0.0, 0.0),
    center: tuple[float, float, float] | list[float] | None = None,
    axis: tuple[float, float, float] | list[float] = (0.0, 0.0, 1.0),
):
    """Construct an exact OCCT cylinder solid in mm."""
    _install_shape_helpers()
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    r = abs(float(radius))
    h = abs(float(height))
    ax, ay, az = _vec3(axis, (0.0, 0.0, 1.0))
    norm = math.hypot(ax, ay, az) or 1.0
    ux, uy, uz = ax / norm, ay / norm, az / norm
    if center is not None:
        cx, cy, cz = _vec3(center)
        ox, oy, oz = cx - ux * h * 0.5, cy - uy * h * 0.5, cz - uz * h * 0.5
    else:
        ox, oy, oz = _vec3(origin)
        if float(height) < 0:
            ox, oy, oz = ox + ux * float(height), oy + uy * float(height), oz + uz * float(height)
    return _tag_kind(
        BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(ox, oy, oz), gp_Dir(ux, uy, uz)), r, h).Shape(),
        "cylinder",
    )


def cone(
    radius1: float,
    radius2: float,
    height: float,
    *,
    origin: tuple[float, float, float] | list[float] = (0.0, 0.0, 0.0),
    axis: tuple[float, float, float] | list[float] = (0.0, 0.0, 1.0),
):
    """Construct an exact OCCT cone or frustum solid in mm."""
    _install_shape_helpers()
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCone
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    ox, oy, oz = _vec3(origin)
    ax, ay, az = _vec3(axis, (0.0, 0.0, 1.0))
    return _tag_kind(
        BRepPrimAPI_MakeCone(
            gp_Ax2(gp_Pnt(ox, oy, oz), gp_Dir(ax, ay, az)),
            max(0.0, float(radius1)),
            max(0.0, float(radius2)),
            abs(float(height)),
        ).Shape(),
        "cone",
    )


def sphere(
    radius: float,
    *,
    center: tuple[float, float, float] | list[float] = (0.0, 0.0, 0.0),
):
    """Construct an exact OCCT sphere solid in mm."""
    _install_shape_helpers()
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeSphere
    from OCP.gp import gp_Pnt

    cx, cy, cz = _vec3(center)
    return _tag_kind(BRepPrimAPI_MakeSphere(gp_Pnt(cx, cy, cz), abs(float(radius))).Shape(), "sphere")


def _as_wire(shape):
    from OCP.TopoDS import TopoDS

    fn = getattr(TopoDS, "Wire", None) or TopoDS.Wire_s
    return fn(shape)


def _as_edge(shape):
    from OCP.TopoDS import TopoDS

    fn = getattr(TopoDS, "Edge", None) or TopoDS.Edge_s
    return fn(shape)


def _as_face(shape):
    from OCP.TopoDS import TopoDS

    fn = getattr(TopoDS, "Face", None) or TopoDS.Face_s
    return fn(shape)


def _as_shell(shape):
    from OCP.TopoDS import TopoDS

    fn = getattr(TopoDS, "Shell", None) or TopoDS.Shell_s
    return fn(shape)


def _dedupe_3d_points(points: list[tuple[float, float, float]], closed: bool) -> list[tuple[float, float, float]]:
    cleaned: list[tuple[float, float, float]] = []
    for pt in points:
        coords = (float(pt[0]), float(pt[1]), float(pt[2]))
        if not all(math.isfinite(c) for c in coords):
            raise CadError("invalid_geometry", f"Non-finite coordinate in section points: {pt!r}.")
        if not cleaned or math.dist(cleaned[-1], coords) > 1e-6:
            cleaned.append(coords)
    if closed and len(cleaned) > 1 and math.dist(cleaned[0], cleaned[-1]) <= 1e-6:
        cleaned.pop()
    return cleaned


def _are_points_collinear(points: list[tuple[float, float, float]]) -> bool:
    if len(points) < 3:
        return True
    p0 = points[0]
    ref_vec = (0.0, 0.0, 0.0)
    max_len = 0.0
    for pt in points[1:]:
        dx, dy, dz = pt[0] - p0[0], pt[1] - p0[1], pt[2] - p0[2]
        dist = math.sqrt(dx * dx + dy * dy + dz * dz)
        if dist > max_len:
            max_len = dist
            ref_vec = (dx, dy, dz)
    if max_len <= 1e-6:
        return True
    ux, uy, uz = ref_vec[0] / max_len, ref_vec[1] / max_len, ref_vec[2] / max_len
    for pt in points[1:]:
        vx, vy, vz = pt[0] - p0[0], pt[1] - p0[1], pt[2] - p0[2]
        cx = vy * uz - vz * uy
        cy = vz * ux - vx * uz
        cz = vx * uy - vy * ux
        if math.sqrt(cx * cx + cy * cy + cz * cz) > 1e-5:
            return False
    return True


def _wire_from_3d_points(points: list[tuple[float, float, float]], *, closed: bool = True):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakePolygon
    from OCP.gp import gp_Pnt

    pts = _dedupe_3d_points(points, closed=closed)
    if len(pts) < (3 if closed else 2):
        raise CadError(
            "invalid_geometry",
            f"Polygon section requires at least {3 if closed else 2} distinct points.",
        )
    poly = BRepBuilderAPI_MakePolygon()
    for x, y, z in pts:
        poly.Add(gp_Pnt(x, y, z))
    if closed:
        poly.Close()
    return poly.Wire()


def _harray1_of_pnt(points: list[tuple[float, float, float]]):
    try:
        from OCP.collections import HArray1_gp_Pnt
    except ImportError:
        from OCP.TColgp import TColgp_HArray1OfPnt as HArray1_gp_Pnt
    from OCP.gp import gp_Pnt

    arr = HArray1_gp_Pnt(1, len(points))
    for idx, (x, y, z) in enumerate(points, 1):
        arr.SetValue(idx, gp_Pnt(x, y, z))
    return arr


def _spline_wire_from_3d_points(
    points: list[tuple[float, float, float]],
    *,
    closed: bool = True,
    tolerance: float = 1e-4,
):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
    from OCP.GeomAPI import GeomAPI_Interpolate
    from OCP.Standard import Standard_Failure

    pts = _dedupe_3d_points(points, closed=closed)
    if len(pts) < (3 if closed else 2):
        raise CadError(
            "invalid_geometry",
            f"{'Closed' if closed else 'Open'} spline section requires at least {3 if closed else 2} distinct points.",
        )
    if closed and _are_points_collinear(pts):
        return _wire_from_3d_points(pts, closed=True)
    if not closed and len(pts) == 2:
        return _wire_from_3d_points(pts, closed=False)

    try:
        arr = _harray1_of_pnt(pts)
        interp = GeomAPI_Interpolate(arr, bool(closed), float(tolerance))
        interp.Perform()
        if interp.IsDone():
            mk_edge = BRepBuilderAPI_MakeEdge(interp.Curve())
            if mk_edge.IsDone():
                mk_wire = BRepBuilderAPI_MakeWire(mk_edge.Edge())
                if mk_wire.IsDone():
                    return mk_wire.Wire()
    except Standard_Failure:
        pass

    if closed:
        try:
            arr_np = _harray1_of_pnt([*pts, pts[0]])
            interp_np = GeomAPI_Interpolate(arr_np, False, float(tolerance))
            interp_np.Perform()
            if interp_np.IsDone():
                mk_edge = BRepBuilderAPI_MakeEdge(interp_np.Curve())
                if mk_edge.IsDone():
                    mk_wire = BRepBuilderAPI_MakeWire(mk_edge.Edge())
                    if mk_wire.IsDone():
                        return mk_wire.Wire()
        except Standard_Failure:
            pass

    return _wire_from_3d_points(pts, closed=closed)


def spline_wire(
    points,
    *,
    closed: bool = True,
    plane: str | None = None,
    origin: tuple[float, float, float] | list[float] = (0.0, 0.0, 0.0),
):
    """Construct a single-segment closed or open C2 smooth B-spline TopoDS_Wire (in mm)."""
    _install_shape_helpers()
    raw_pts = list(points)
    if not raw_pts:
        raise CadError("invalid_geometry", "spline_wire() requires non-empty points.")
    ox, oy, oz = _vec3(origin, (0.0, 0.0, 0.0))
    if plane is not None:
        plane_key = str(plane).lower()
        if plane_key not in _PLANES:
            raise CadError("invalid_parameter", "plane must be 'xy', 'xz', or 'yz'.")
        u_axis, v_axis, _ = _PLANES[plane_key]
        pts_3d = []
        for p in raw_pts:
            if not isinstance(p, (tuple, list)) or len(p) != 2:
                raise CadError("invalid_parameter", "spline_wire(..., plane=...) expects 2D (u, v) points.")
            u, v = float(p[0]), float(p[1])
            pts_3d.append((
                ox + u * u_axis[0] + v * v_axis[0],
                oy + u * u_axis[1] + v * v_axis[1],
                oz + u * u_axis[2] + v * v_axis[2],
            ))
    else:
        first = raw_pts[0]
        if isinstance(first, (tuple, list)) and len(first) == 2:
            u_axis, v_axis, _ = _PLANES["xy"]
            pts_3d = [
                (
                    ox + float(p[0]) * u_axis[0] + float(p[1]) * v_axis[0],
                    oy + float(p[0]) * u_axis[1] + float(p[1]) * v_axis[1],
                    oz + float(p[0]) * u_axis[2] + float(p[1]) * v_axis[2],
                )
                for p in raw_pts
            ]
        else:
            pts_3d = []
            for p in raw_pts:
                px, py, pz = _vec3(p)
                pts_3d.append((px + ox, py + oy, pz + oz))
    return _tag_kind(_spline_wire_from_3d_points(pts_3d, closed=bool(closed)), "spline_wire")


def _resample_polyline_3d(
    points: list[tuple[float, float, float]],
    target_count: int,
    *,
    closed: bool = True,
) -> list[tuple[float, float, float]]:
    pts = _dedupe_3d_points(points, closed=closed)
    min_pts = 3 if closed else 2
    if len(pts) < min_pts or target_count < min_pts:
        raise CadError("invalid_geometry", f"Resampling requires at least {min_pts} distinct points.")
    chain = [*pts, pts[0]] if closed else list(pts)
    cum_len = [0.0]
    for idx in range(len(chain) - 1):
        cum_len.append(cum_len[-1] + math.dist(chain[idx], chain[idx + 1]))
    total_len = cum_len[-1]
    if total_len <= 1e-6:
        raise CadError("invalid_geometry", "Section perimeter/arc-length is degenerate (near zero).")

    sampled: list[tuple[float, float, float]] = []
    seg_idx = 0
    denom = float(target_count if closed else (target_count - 1))
    for k in range(target_count):
        target_s = (k / denom) * total_len
        if not closed and k == target_count - 1:
            sampled.append(chain[-1])
            continue
        while seg_idx + 1 < len(cum_len) - 1 and cum_len[seg_idx + 1] < target_s:
            seg_idx += 1
        s0, s1 = cum_len[seg_idx], cum_len[seg_idx + 1]
        ds = s1 - s0
        t = 0.0 if ds <= 1e-12 else max(0.0, min(1.0, (target_s - s0) / ds))
        a, b = chain[seg_idx], chain[seg_idx + 1]
        sampled.append((
            a[0] + t * (b[0] - a[0]),
            a[1] + t * (b[1] - a[1]),
            a[2] + t * (b[2] - a[2]),
        ))
    return sampled


def _loop_area_normal(rel_pts: list[tuple[float, float, float]]) -> tuple[float, float, float]:
    nx = ny = nz = 0.0
    n = len(rel_pts)
    for idx in range(n):
        ax, ay, az = rel_pts[idx]
        bx, by, bz = rel_pts[(idx + 1) % n]
        nx += ay * bz - az * by
        ny += az * bx - ax * bz
        nz += ax * by - ay * bx
    return (nx, ny, nz)


def _align_closed_section_3d(
    ref_pts: list[tuple[float, float, float]],
    cur_pts: list[tuple[float, float, float]],
    *,
    align_phase: bool = True,
) -> list[tuple[float, float, float]]:
    n = len(cur_pts)
    if n < 3 or len(ref_pts) != n:
        return cur_pts
    ref_cx = sum(p[0] for p in ref_pts) / n
    ref_cy = sum(p[1] for p in ref_pts) / n
    ref_cz = sum(p[2] for p in ref_pts) / n
    cur_cx = sum(p[0] for p in cur_pts) / n
    cur_cy = sum(p[1] for p in cur_pts) / n
    cur_cz = sum(p[2] for p in cur_pts) / n

    r_ref = [(p[0] - ref_cx, p[1] - ref_cy, p[2] - ref_cz) for p in ref_pts]
    r_cur = [(p[0] - cur_cx, p[1] - cur_cy, p[2] - cur_cz) for p in cur_pts]

    n_ref = _loop_area_normal(r_ref)
    n_cur = _loop_area_normal(r_cur)
    aligned = list(cur_pts)
    if (n_ref[0] * n_cur[0] + n_ref[1] * n_cur[1] + n_ref[2] * n_cur[2]) < -1e-12:
        aligned = [aligned[0], *reversed(aligned[1:])]
        r_cur = [(p[0] - cur_cx, p[1] - cur_cy, p[2] - cur_cz) for p in aligned]

    if not align_phase:
        return aligned

    best_shift = 0
    best_cost = float("inf")
    for shift in range(n):
        cost = 0.0
        for k in range(n):
            a = r_ref[k]
            b = r_cur[(k + shift) % n]
            dx, dy, dz = a[0] - b[0], a[1] - b[1], a[2] - b[2]
            cost += dx * dx + dy * dy + dz * dz
        if cost < best_cost:
            best_cost = cost
            best_shift = shift
    if best_shift:
        aligned = aligned[best_shift:] + aligned[:best_shift]
    return aligned


def extrude_polygon(
    points_2d,
    distance: float,
    *,
    plane: str = "xy",
    origin: tuple[float, float, float] | list[float] = (0.0, 0.0, 0.0),
    direction: tuple[float, float, float] | list[float] | None = None,
    smooth_profile: bool = False,
):
    """Extrude a 2D polygon or smooth B-spline profile (in mm) into a 3D solid."""
    _install_shape_helpers()
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Vec

    plane_key = plane.lower()
    if plane_key not in _PLANES:
        raise CadError("invalid_parameter", "plane must be 'xy', 'xz', or 'yz'.")
    u_axis, v_axis, normal = _PLANES[plane_key]
    ox, oy, oz = _vec3(origin)
    pts_3d = [
        (
            ox + float(u) * u_axis[0] + float(v) * v_axis[0],
            oy + float(u) * u_axis[1] + float(v) * v_axis[1],
            oz + float(u) * u_axis[2] + float(v) * v_axis[2],
        )
        for u, v in points_2d
    ]
    wire = (
        _spline_wire_from_3d_points(pts_3d, closed=True)
        if smooth_profile
        else _wire_from_3d_points(pts_3d, closed=True)
    )
    mk_face = BRepBuilderAPI_MakeFace(wire)
    if not mk_face.IsDone():
        raise CadError("invalid_geometry", "extrude_polygon() could not build a planar face from profile.")
    face = mk_face.Face()
    if direction is not None:
        dx, dy, dz = _vec3(direction)
        norm = math.hypot(dx, dy, dz) or 1.0
        vec = gp_Vec(dx / norm * float(distance), dy / norm * float(distance), dz / norm * float(distance))
    else:
        vec = gp_Vec(normal[0] * float(distance), normal[1] * float(distance), normal[2] * float(distance))
    return _tag_kind(BRepPrimAPI_MakePrism(face, vec).Shape(), "extrude")


def extrude_spline(
    points_2d,
    distance: float,
    *,
    plane: str = "xy",
    origin: tuple[float, float, float] | list[float] = (0.0, 0.0, 0.0),
    direction: tuple[float, float, float] | list[float] | None = None,
    smooth_profile: bool = True,
):
    """Extrude a closed 2D C2 B-spline profile (in mm) into a smooth 3D solid."""
    return extrude_polygon(
        points_2d,
        distance,
        plane=plane,
        origin=origin,
        direction=direction,
        smooth_profile=smooth_profile,
    )


def loft_sections(
    sections,
    *,
    axis: str = "x",
    ruled: bool = True,
    smooth_profile: bool = False,
    solid: bool = True,
    closed: bool = True,
):
    """Loft a solid or shell through 2+ cross-sections.

    Each item in ``sections`` may be:
    - an OCCT ``TopoDS_Wire``;
    - a ``(station_mm, [(u_mm, v_mm), ...])`` 2-tuple placed along ``axis`` ('x', 'y', or 'z');
    - or a sequence of 3D points ``[(x, y, z), ...]``.
    Pass ``ruled=False, smooth_profile=True`` for single-face C2 smooth NURBS hulls, bodies, and wings.
    """
    _install_shape_helpers()
    from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
    from OCP.Standard import Standard_Failure
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopoDS import TopoDS_Shape

    axis_key = axis.lower()
    if axis_key not in ("x", "y", "z"):
        raise CadError("invalid_parameter", "axis must be 'x', 'y', or 'z'.")
    section_list = list(sections)
    if len(section_list) < 2:
        raise CadError("invalid_parameter", "loft_sections() requires at least 2 sections.")

    parsed: list[tuple[str, object]] = []
    min_pts = 3 if closed else 2
    for item in section_list:
        if isinstance(item, TopoDS_Shape):
            if item.ShapeType() != TopAbs_WIRE:
                raise CadError("invalid_parameter", "OCCT shape sections passed to loft_sections() must be TopoDS_Wire.")
            parsed.append(("wire", _as_wire(item)))
            continue
        if (
            isinstance(item, (tuple, list))
            and len(item) == 2
            and isinstance(item[0], (int, float))
            and not isinstance(item[0], bool)
            and isinstance(item[1], (tuple, list))
        ):
            station = float(item[0])
            pts_2d = item[1]
            if axis_key == "x":
                pts_3d = [(station, float(p[0]), float(p[1])) for p in pts_2d]
            elif axis_key == "y":
                pts_3d = [(float(p[0]), station, float(p[1])) for p in pts_2d]
            else:
                pts_3d = [(float(p[0]), float(p[1]), station) for p in pts_2d]
        elif isinstance(item, (tuple, list)):
            pts_3d = [(float(p[0]), float(p[1]), float(p[2])) for p in item]
        else:
            raise CadError("invalid_parameter", f"Unsupported section entry in loft_sections(): {item!r}.")
        deduped = _dedupe_3d_points(pts_3d, closed=bool(closed))
        if len(deduped) < min_pts:
            raise CadError("invalid_geometry", f"Loft section requires at least {min_pts} distinct points.")
        if closed and solid and _are_points_collinear(deduped):
            raise CadError("invalid_geometry", "Closed solid loft section points cannot all be collinear.")
        parsed.append(("points", deduped))

    pt_indices = [idx for idx, (kind, _) in enumerate(parsed) if kind == "points"]
    for pos in range(1, len(pt_indices)):
        a_pts = parsed[pt_indices[pos - 1]][1]
        b_pts = parsed[pt_indices[pos]][1]
        if len(a_pts) == len(b_pts) and all(math.dist(pa, pb) <= 1e-6 for pa, pb in zip(a_pts, b_pts)):
            raise CadError("invalid_geometry", "Consecutive loft sections cannot be coincident in 3D space.")

    def _attempt_build(resample_n: int | None, *, use_smoothing: bool, force_spline: bool):
        point_map: dict[int, list[tuple[float, float, float]]] = {
            idx: list(parsed[idx][1]) for idx in pt_indices
        }
        if not ruled and len(pt_indices) >= 2:
            counts = [len(point_map[idx]) for idx in pt_indices]
            need_resample = (resample_n is not None) or (len(set(counts)) > 1)
            if need_resample:
                target_n = resample_n if resample_n is not None else max(counts)
                for idx in pt_indices:
                    point_map[idx] = _resample_polyline_3d(point_map[idx], target_n, closed=bool(closed))
                if closed:
                    for pos in range(1, len(pt_indices)):
                        prev_idx = pt_indices[pos - 1]
                        curr_idx = pt_indices[pos]
                        point_map[curr_idx] = _align_closed_section_3d(
                            point_map[prev_idx], point_map[curr_idx], align_phase=True
                        )
            elif closed:
                for pos in range(1, len(pt_indices)):
                    prev_idx = pt_indices[pos - 1]
                    curr_idx = pt_indices[pos]
                    point_map[curr_idx] = _align_closed_section_3d(
                        point_map[prev_idx], point_map[curr_idx], align_phase=False
                    )

        loft = BRepOffsetAPI_ThruSections(bool(solid), bool(ruled))
        if not ruled:
            loft.CheckCompatibility(True)
            if use_smoothing:
                loft.SetSmoothing(True)
        use_spline_wire = bool(smooth_profile or force_spline)
        for idx, (kind, payload) in enumerate(parsed):
            if kind == "wire":
                loft.AddWire(payload)
            else:
                pts = point_map[idx]
                wire = (
                    _spline_wire_from_3d_points(pts, closed=bool(closed))
                    if use_spline_wire
                    else _wire_from_3d_points(pts, closed=bool(closed))
                )
                loft.AddWire(wire)
        loft.Build()
        if not loft.IsDone():
            return None
        candidate = loft.Shape()
        if candidate is None or candidate.IsNull() or _count_faces(candidate) == 0:
            return None
        return candidate

    result = None
    try:
        result = _attempt_build(None, use_smoothing=False, force_spline=False)
    except Standard_Failure:
        result = None

    if result is None and not ruled:
        max_pts = max((len(parsed[idx][1]) for idx in pt_indices), default=24)
        fallback_n = max(24, max_pts) if pt_indices else None
        for use_smoothing, force_spline in ((True, False), (True, True)):
            if force_spline and smooth_profile:
                continue
            try:
                result = _attempt_build(fallback_n, use_smoothing=use_smoothing, force_spline=force_spline)
            except Standard_Failure:
                result = None
            if result is not None:
                break

    if result is None:
        raise CadError(
            "invalid_geometry",
            "loft_sections() failed to build a valid loft from the provided cross-sections.",
        )

    _assert_non_empty_shape(result, "loft_sections")
    if solid:
        if _count_solids(result) == 0:
            result = ensure_solid(result)
        if _count_solids(result) == 0:
            raise CadError("invalid_geometry", "loft_sections(solid=True) did not produce a closed solid.")
        vol = result.Volume()
        if math.isfinite(vol) and vol < 0.0:
            result = result.Reversed()
            vol = result.Volume()
        if not math.isfinite(vol) or vol <= 0.0:
            raise CadError("invalid_geometry", "loft_sections(solid=True) produced a non-positive volume solid.")
    return _tag_kind(result, "loft")


def revolve_polygon(
    points_2d,
    *,
    angle_deg: float = 360.0,
    plane: str = "xz",
    origin: tuple[float, float, float] | list[float] = (0.0, 0.0, 0.0),
    axis_origin: tuple[float, float, float] | list[float] = (0.0, 0.0, 0.0),
    axis_dir: tuple[float, float, float] | list[float] = (0.0, 0.0, 1.0),
    smooth_profile: bool = False,
):
    """Revolve a closed 2D polygon or smooth B-spline profile around an axis into a 3D solid."""
    _install_shape_helpers()
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeRevol
    from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt

    plane_key = plane.lower()
    if plane_key not in _PLANES:
        raise CadError("invalid_parameter", "plane must be 'xy', 'xz', or 'yz'.")
    u_axis, v_axis, _ = _PLANES[plane_key]
    ox, oy, oz = _vec3(origin)
    pts_3d = [
        (
            ox + float(u) * u_axis[0] + float(v) * v_axis[0],
            oy + float(u) * u_axis[1] + float(v) * v_axis[1],
            oz + float(u) * u_axis[2] + float(v) * v_axis[2],
        )
        for u, v in points_2d
    ]
    wire = (
        _spline_wire_from_3d_points(pts_3d, closed=True)
        if smooth_profile
        else _wire_from_3d_points(pts_3d, closed=True)
    )
    mk_face = BRepBuilderAPI_MakeFace(wire)
    if not mk_face.IsDone():
        raise CadError("invalid_geometry", "revolve_polygon() could not build a planar face from profile.")
    face = mk_face.Face()
    ax_o = _vec3(axis_origin)
    ax_d = _vec3(axis_dir, (0.0, 0.0, 1.0))
    return _tag_kind(
        BRepPrimAPI_MakeRevol(
            face, gp_Ax1(gp_Pnt(*ax_o), gp_Dir(*ax_d)), math.radians(float(angle_deg)), True,
        ).Shape(),
        "revolve",
    )


def revolve_spline(
    points_2d,
    *,
    angle_deg: float = 360.0,
    plane: str = "xz",
    origin: tuple[float, float, float] | list[float] = (0.0, 0.0, 0.0),
    axis_origin: tuple[float, float, float] | list[float] = (0.0, 0.0, 0.0),
    axis_dir: tuple[float, float, float] | list[float] = (0.0, 0.0, 1.0),
    smooth_profile: bool = True,
):
    """Revolve a closed 2D C2 B-spline profile around an axis into a smooth 3D solid."""
    return revolve_polygon(
        points_2d,
        angle_deg=angle_deg,
        plane=plane,
        origin=origin,
        axis_origin=axis_origin,
        axis_dir=axis_dir,
        smooth_profile=smooth_profile,
    )


def _count_subshapes(shape, shape_type) -> int:
    if shape is None or (hasattr(shape, "IsNull") and shape.IsNull()):
        return 0
    from OCP.TopExp import TopExp_Explorer

    explorer = TopExp_Explorer(shape, shape_type)
    count = 0
    while explorer.More():
        count += 1
        explorer.Next()
    return count


def _count_faces(shape) -> int:
    from OCP.TopAbs import TopAbs_FACE

    return _count_subshapes(shape, TopAbs_FACE)


def _count_solids(shape) -> int:
    from OCP.TopAbs import TopAbs_SOLID

    return _count_subshapes(shape, TopAbs_SOLID)


def _assert_non_empty_shape(shape, context: str) -> None:
    if shape is None or (hasattr(shape, "IsNull") and shape.IsNull()):
        raise CadError("invalid_geometry", f"{context}: 几何体为空 (Null shape)。")
    if _count_faces(shape) == 0:
        raise CadError(
            "invalid_geometry",
            f"{context}: 几何体不包含有效面（可能由布尔运算退化或扫掠失败导致）。",
        )


def ensure_solid(shape, *, tolerance: float = 1e-4):
    """Ensure a TopoDS_Shape is a closed, measurable solid (sewing faces and capping open planar boundaries)."""
    _install_shape_helpers()
    _assert_non_empty_shape(shape, "ensure_solid")
    if _count_solids(shape) > 0:
        return shape

    from OCP.BRepBuilderAPI import (
        BRepBuilderAPI_MakeFace,
        BRepBuilderAPI_MakeSolid,
        BRepBuilderAPI_Sewing,
    )
    from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
    from OCP.ShapeFix import ShapeFix_Solid
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Compound
    from OCP.BRep import BRep_Builder

    sew = BRepBuilderAPI_Sewing(float(tolerance))
    face_exp = TopExp_Explorer(shape, TopAbs_FACE)
    while face_exp.More():
        sew.Add(face_exp.Current())
        face_exp.Next()
    sew.Perform()
    sewed = sew.SewedShape()

    # Cap any closed free-boundary loops (e.g. open pipe-shell sweep ends) with planar faces.
    try:
        fb = ShapeAnalysis_FreeBounds(sewed, float(tolerance))
        closed_wires = fb.GetClosedWires()
        wire_exp = TopExp_Explorer(closed_wires, TopAbs_WIRE)
        caps = []
        while wire_exp.More():
            wire = _as_wire(wire_exp.Current())
            try:
                mk_face = BRepBuilderAPI_MakeFace(wire, True)
                if mk_face.IsDone():
                    caps.append(mk_face.Face())
            except Exception:
                pass
            wire_exp.Next()
        if caps:
            sew2 = BRepBuilderAPI_Sewing(float(tolerance))
            sew2.Add(sewed)
            for cap in caps:
                sew2.Add(cap)
            sew2.Perform()
            sewed = sew2.SewedShape()
    except Exception:
        pass

    solids = []
    shell_exp = TopExp_Explorer(sewed, TopAbs_SHELL)
    while shell_exp.More():
        shell = _as_shell(shell_exp.Current())
        try:
            mk_solid = BRepBuilderAPI_MakeSolid(shell)
            if mk_solid.IsDone():
                fixed = ShapeFix_Solid(mk_solid.Solid())
                fixed.Perform()
                solids.append(fixed.Solid())
        except Exception:
            pass
        shell_exp.Next()

    if len(solids) == 1:
        return _tag_kind(solids[0], _get_kind(shape))
    if len(solids) > 1:
        comp = TopoDS_Compound()
        builder = BRep_Builder()
        builder.MakeCompound(comp)
        for s in solids:
            builder.Add(comp, s)
        return _tag_kind(comp, _get_kind(shape))
    return _tag_kind(sewed, _get_kind(shape))


def sweep_profile(
    profile,
    spine,
    *,
    solid: bool = True,
    frenet: bool = True,
    smooth_profile: bool = False,
    smooth_spine: bool = False,
    transition: str = "transformed",
):
    """Sweep a wire, face, world XYZ or local UV section normal to the initial tangent."""
    from OCP import BRepBuilderAPI as api
    from OCP.BRepAdaptor import BRepAdaptor_CompCurve
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Vec
    _install_shape_helpers()
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeWire
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakePipeShell
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_WIRE
    from OCP.TopoDS import TopoDS_Shape

    if isinstance(spine, TopoDS_Shape):
        if spine.ShapeType() == TopAbs_WIRE:
            spine_wire = _as_wire(spine)
        elif spine.ShapeType() == TopAbs_EDGE:
            spine_wire = BRepBuilderAPI_MakeWire(_as_edge(spine)).Wire()
        else:
            raise CadError("invalid_parameter", "sweep_profile() spine must be a TopoDS_Wire or TopoDS_Edge.")
    elif isinstance(spine, (list, tuple)):
        make_wire = _spline_wire_from_3d_points if smooth_spine else _wire_from_3d_points
        spine_wire = make_wire([_vec3(p) for p in spine], closed=False)
    else:
        raise CadError("invalid_parameter", "sweep_profile() requires a wire, edge, or 3D point list as spine.")

    if isinstance(profile, TopoDS_Shape):
        if profile.ShapeType() == TopAbs_WIRE:
            profile_wire = _as_wire(profile)
        elif profile.ShapeType() == TopAbs_FACE:
            outer_wire_fn = getattr(BRepTools, "OuterWire_s", None) or BRepTools.OuterWire
            profile_wire = outer_wire_fn(_as_face(profile))
        else:
            raise CadError("invalid_parameter", "sweep_profile() profile must be a TopoDS_Wire, TopoDS_Face, or 3D points.")
    elif isinstance(profile, (list, tuple)):
        if profile and isinstance(profile[0], (tuple, list)) and len(profile[0]) == 2:
            curve, start, tangent = BRepAdaptor_CompCurve(spine_wire), gp_Pnt(), gp_Vec()
            curve.D1(curve.FirstParameter(), start, tangent)
            frame = gp_Ax2(start, gp_Dir(tangent))
            x, y = gp_Vec(frame.XDirection()), gp_Vec(frame.YDirection())
            pts = [start.Translated(x * float(u) + y * float(v)).Coord() for u, v in profile]
        else:
            pts = [_vec3(p) for p in profile]
        profile_wire = (
            _spline_wire_from_3d_points(pts, closed=True)
            if smooth_profile
            else _wire_from_3d_points(pts, closed=True)
        )
    else:
        raise CadError("invalid_parameter", "sweep_profile() requires a wire, face, or 3D point list as profile.")

    modes = {"transformed": api.BRepBuilderAPI_Transformed, "right": api.BRepBuilderAPI_RightCorner,
             "round": api.BRepBuilderAPI_RoundCorner}
    if transition not in modes:
        raise CadError("invalid_parameter", "transition must be transformed, right or round.")
    pipe = BRepOffsetAPI_MakePipeShell(spine_wire)
    pipe.SetTransitionMode(modes[transition])
    pipe.SetMode(bool(frenet))
    pipe.Add(profile_wire, False, False)
    pipe.Build()
    if not pipe.IsDone():
        raise CadError("invalid_geometry", "sweep_profile() failed to sweep profile along spine.")
    if solid:
        try:
            pipe.MakeSolid()
        except Exception:
            pass
    result = pipe.Shape()
    _assert_non_empty_shape(result, "sweep_profile")
    if solid and _count_solids(result) == 0:
        result = ensure_solid(result)
    return _tag_kind(result, "sweep")


sweep = sweep_profile


def project_points_to_shape(points_mm, target_shape, *, direction=None, return_normals=False):
    """Project along a forward ray or to the nearest face. Optionally return (points, outward normals)."""
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    from OCP.Precision import Precision
    from OCP.ShapeAnalysis import ShapeAnalysis_Surface
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS_Compound
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
    from .geometry import _faces

    tol = Precision.Confusion_s()
    probe = IntCurvesFace_ShapeIntersector()
    if direction is not None:
        ray = gp_Dir(*_vec3(direction))
        probe.Load(target_shape, tol)
    faces, points, normals = None, [], []
    for xyz in points_mm:
        point = gp_Pnt(*_vec3(xyz))
        if direction is not None:
            probe.PerformNearest(gp_Lin(point, ray), 0., Precision.Infinite_s())
        if direction is not None and probe.IsDone() and probe.NbPnt():
            hit, face = probe.Pnt(1), probe.Face(1)
            u, v = probe.UParameter(1), probe.VParameter(1)
        else:
            if faces is None:  # A solid would return an interior query point unchanged.
                builder, faces = BRep_Builder(), TopoDS_Compound()
                builder.MakeCompound(faces)
                for face in _faces(target_shape):
                    builder.Add(faces, face)
            dist = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(point).Vertex(), faces)
            if not dist.IsDone() or not dist.NbSolution():
                raise CadError("invalid_geometry", "No surface projection found.")
            hit = dist.PointOnShape2(1)
            if return_normals:
                support = dist.SupportOnShape2(1)
                if support.ShapeType() == TopAbs_FACE:
                    face, (u, v) = _as_face(support), dist.ParOnFaceS2(1)
                else:
                    for face in _faces(faces):
                        it = TopExp_Explorer(face, support.ShapeType())
                        while it.More() and not support.IsSame(it.Current()):
                            it.Next()
                        if it.More():
                            break
                    u, v = ShapeAnalysis_Surface(BRep_Tool.Surface_s(face)).ValueOfUV(hit, tol).Coord()
        points.append(hit.Coord())
        if return_normals:
            normal = BRepLProp_SLProps(BRepAdaptor_Surface(face), u, v, 1, tol).Normal()
            normals.append((normal.Reversed() if face.Orientation() == TopAbs_REVERSED else normal).Coord())
    return (points, normals) if return_normals else points


def project_point_to_shape(point_mm, target_shape, *, direction=None, return_normals=False):
    result = project_points_to_shape([point_mm], target_shape, direction=direction, return_normals=return_normals)
    return (result[0][0], result[1][0]) if return_normals else result[0]


def helical_blade(
    inner_radius: float,
    outer_radius: float,
    pitch: float,
    turns: float,
    thickness: float,
    *,
    z_start: float = 0.0,
    start_angle_deg: float = 0.0,
    steps_per_turn: int = 24,
    right_handed: bool = True,
    handedness: str | None = None,
    center: tuple[float, float] | list[float] = (0.0, 0.0),
):
    """Construct a fast, watertight OCCT helical blade/flight solid in mm via ruled multi-station loft.

    Avoids slow or twisted BRepOffsetAPI_MakePipeShell calls for helical piles, augers, and screw flights.
    """
    _install_shape_helpers()
    r_in = float(inner_radius)
    r_out = float(outer_radius)
    p_mm = float(pitch)
    n_turns = float(turns)
    t_mm = float(thickness)
    if r_in <= 0.0 or r_out <= r_in:
        raise CadError("invalid_parameter", f"helical_blade() requires 0 < inner_radius < outer_radius (got {r_in}, {r_out}).")
    if p_mm <= 0.0 or n_turns <= 0.0 or t_mm <= 0.0:
        raise CadError("invalid_parameter", "helical_blade() requires positive pitch, turns, and thickness.")
    if handedness is not None:
        h_tok = str(handedness).strip().lower()
        if h_tok in ("right", "rh", "right_handed", "ccw"):
            is_rh = True
        elif h_tok in ("left", "lh", "left_handed", "cw"):
            is_rh = False
        else:
            raise CadError("invalid_parameter", f"helical_blade() handedness must be 'right' or 'left', got {handedness!r}.")
    else:
        is_rh = bool(right_handed)
    cx, cy = float(center[0]), float(center[1])
    sign = 1.0 if is_rh else -1.0
    ang0 = math.radians(float(start_angle_deg))
    n_steps = max(8, int(round(max(12, int(steps_per_turn)) * n_turns)))
    sections = []
    for i in range(n_steps + 1):
        frac = i / n_steps
        theta = ang0 + sign * frac * n_turns * 2.0 * math.pi
        z = float(z_start) + frac * n_turns * p_mm
        ca, sa = math.cos(theta), math.sin(theta)
        sections.append([
            (cx + r_in * ca, cy + r_in * sa, z),
            (cx + r_out * ca, cy + r_out * sa, z),
            (cx + r_out * ca, cy + r_out * sa, z + t_mm),
            (cx + r_in * ca, cy + r_in * sa, z + t_mm),
        ])
    shape = loft_sections(sections, ruled=True, solid=True, closed=True)
    return _tag_kind(shape, "helical_blade")


def _prepare_publishable_shape(shape, name: str):
    """Validate and auto-close open shells into solids before serialization/publication."""
    _assert_non_empty_shape(shape, name)
    if _count_solids(shape) == 0:
        repaired = ensure_solid(shape)
        if _count_faces(repaired) > 0:
            shape = repaired
    return shape


def _boolean_chain(operation, base, operands):
    from .geometry import boolean_solid

    _install_shape_helpers()
    _assert_non_empty_shape(base, f"{operation}(base)")
    result = base
    role = "tool" if operation == "cut" else "other"
    for idx, other in enumerate(operands, 1):
        right_id = f"{role} #{idx}"
        _assert_non_empty_shape(other, f"{operation}({right_id})")
        result = boolean_solid(
            operation, result, other, step=idx, right_id=right_id,
            left_id="base" if idx == 1 else f"result #{idx - 1}",
        )
    return _tag_kind(result, "boolean" if operands else _get_kind(base))


def fuse(base, *others):
    """Boolean union of two or more OCCT shapes."""
    return _boolean_chain("fuse", base, others)


def cut(base, *tools):
    """Boolean subtraction of one or more tool shapes from base."""
    return _boolean_chain("cut", base, tools)


def common(base, *others):
    """Boolean intersection of two or more OCCT shapes."""
    return _boolean_chain("common", base, others)


def _normalize_bounds_filter(
    bounds_mm,
) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    if bounds_mm is None:
        return None
    if isinstance(bounds_mm, dict) and not isinstance(bounds_mm, ShapeBounds):
        if "min" in bounds_mm and "max" in bounds_mm:
            lo = _vec3(bounds_mm["min"])
            hi = _vec3(bounds_mm["max"])
        else:
            raise CadError(
                "invalid_parameter",
                "bounds_mm dict must provide 'min' and 'max' 3D coordinates.",
            )
    elif isinstance(bounds_mm, ShapeBounds):
        lo = (bounds_mm.xmin, bounds_mm.ymin, bounds_mm.zmin)
        hi = (bounds_mm.xmax, bounds_mm.ymax, bounds_mm.zmax)
    elif isinstance(bounds_mm, (tuple, list)):
        if len(bounds_mm) == 2 and isinstance(bounds_mm[0], (tuple, list)) and isinstance(bounds_mm[1], (tuple, list)):
            lo = _vec3(bounds_mm[0])
            hi = _vec3(bounds_mm[1])
        elif len(bounds_mm) == 6 and all(isinstance(v, (int, float)) for v in bounds_mm):
            lo = (float(bounds_mm[0]), float(bounds_mm[1]), float(bounds_mm[2]))
            hi = (float(bounds_mm[3]), float(bounds_mm[4]), float(bounds_mm[5]))
        else:
            raise CadError(
                "invalid_parameter",
                "bounds_mm must be ((xmin, ymin, zmin), (xmax, ymax, zmax)) or a 6-float tuple.",
            )
    else:
        raise CadError(
            "invalid_parameter",
            "bounds_mm must be ((xmin, ymin, zmin), (xmax, ymax, zmax)).",
        )
    if not all(math.isfinite(c) for c in (*lo, *hi)):
        raise CadError("invalid_parameter", "bounds_mm coordinates must be finite.")
    return (
        (min(lo[0], hi[0]), min(lo[1], hi[1]), min(lo[2], hi[2])),
        (max(lo[0], hi[0]), max(lo[1], hi[1]), max(lo[2], hi[2])),
    )


def _select_modifiable_edges(
    shape,
    *,
    axis: str | None,
    bounds_mm,
    context: str,
) -> list:
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GeomAbs import GeomAbs_BezierCurve, GeomAbs_BSplineCurve, GeomAbs_C0, GeomAbs_Line
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    try:
        from OCP.collections import (
            IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher as EdgeFaceMap,
        )
    except ImportError:
        from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape as EdgeFaceMap

    target_dir: tuple[float, float, float] | None = None
    if axis is not None:
        axis_key = str(axis).strip().lower().lstrip("+-")
        if axis_key not in ("x", "y", "z"):
            raise CadError("invalid_parameter", f"{context}() axis must be 'x', 'y', or 'z', got {axis!r}.")
        target_dir = _AXIS_VECTORS[axis_key]

    box_filter = _normalize_bounds_filter(bounds_mm)

    edge_face_map = EdgeFaceMap()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, edge_face_map)
    selected = []
    for idx in range(1, edge_face_map.Extent() + 1):
        edge = _as_edge(edge_face_map.FindKey(idx))
        if BRep_Tool.Degenerated_s(edge):
            continue
        ancestors = edge_face_map.FindFromIndex(idx)
        if ancestors.Extent() < 2:
            continue
        f1 = _as_face(ancestors.First())
        f2 = _as_face(ancestors.Last())
        if f1.IsSame(f2) or BRep_Tool.IsClosed_s(edge, f1):
            continue
        if BRep_Tool.Continuity_s(edge, f1, f2) != GeomAbs_C0:
            continue

        curve = BRepAdaptor_Curve(edge)
        u0, u1 = curve.FirstParameter(), curve.LastParameter()
        if not (math.isfinite(u0) and math.isfinite(u1)) or abs(u1 - u0) <= 1e-9:
            continue

        if target_dir is not None:
            ctype = curve.GetType()
            if ctype == GeomAbs_Line:
                ldir = curve.Line().Direction()
                ux, uy, uz = ldir.X(), ldir.Y(), ldir.Z()
            elif (
                ctype in (GeomAbs_BSplineCurve, GeomAbs_BezierCurve)
                and curve.Degree() == 1
                and curve.NbPoles() == 2
            ):
                p0, p1 = curve.Value(u0), curve.Value(u1)
                dx, dy, dz = p1.X() - p0.X(), p1.Y() - p0.Y(), p1.Z() - p0.Z()
                seg_len = math.sqrt(dx * dx + dy * dy + dz * dz)
                if seg_len <= 1e-9:
                    continue
                ux, uy, uz = dx / seg_len, dy / seg_len, dz / seg_len
            else:
                continue
            dot = abs(ux * target_dir[0] + uy * target_dir[1] + uz * target_dir[2])
            if dot < 1.0 - 1e-4:
                continue

        if box_filter is not None:
            (xmin, ymin, zmin), (xmax, ymax, zmax) = box_filter
            mid = curve.Value(0.5 * (u0 + u1))
            eps = 1e-5
            if not (
                xmin - eps <= mid.X() <= xmax + eps
                and ymin - eps <= mid.Y() <= ymax + eps
                and zmin - eps <= mid.Z() <= zmax + eps
            ):
                continue

        selected.append(edge)

    if not selected:
        raise CadError(
            "invalid_parameter",
            f"{context}() found no valid internal sharp edges matching the given axis/bounds_mm filter.",
        )
    return selected


def _finalize_edge_feature(result, input_shape, *, kind: str, context: str):
    from OCP.BRepCheck import BRepCheck_Analyzer

    _assert_non_empty_shape(result, context)
    if _count_solids(input_shape) > 0:
        if _count_solids(result) == 0:
            result = ensure_solid(result)
        if _count_solids(result) == 0:
            raise CadError("invalid_geometry", f"{context}() did not produce a closed solid.")
        if not BRepCheck_Analyzer(result).IsValid():
            raise CadError("invalid_geometry", f"{context}() produced an invalid BRep solid (radius/distance may exceed face limits).")
        vol = result.Volume()
        if not math.isfinite(vol) or vol <= 0.0:
            raise CadError("invalid_geometry", f"{context}() produced a non-positive volume solid.")
    return _tag_kind(result, kind)


def fillet(
    shape,
    radius: float,
    *,
    axis: str | None = None,
    bounds_mm=None,
):
    """Apply constant-radius fillets (in mm) to internal sharp edges of a solid (optionally filtered by axis/bounds_mm)."""
    _install_shape_helpers()
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.Standard import Standard_Failure

    _assert_non_empty_shape(shape, "fillet")
    r = float(radius)
    if not math.isfinite(r) or r <= 0.0:
        raise CadError("invalid_parameter", f"fillet() radius must be positive, got {radius!r}.")
    edges = _select_modifiable_edges(shape, axis=axis, bounds_mm=bounds_mm, context="fillet")
    mk = BRepFilletAPI_MakeFillet(shape)
    for edge in edges:
        mk.Add(r, edge)
    try:
        mk.Build()
    except Standard_Failure as exc:
        raise CadError("invalid_geometry", f"fillet() failed for radius={r} mm: {exc}") from None
    if not mk.IsDone():
        raise CadError("invalid_geometry", f"fillet() failed to round {len(edges)} edge(s) with radius={r} mm.")
    return _finalize_edge_feature(mk.Shape(), shape, kind="fillet", context="fillet")


def chamfer(
    shape,
    distance: float,
    *,
    axis: str | None = None,
    bounds_mm=None,
):
    """Apply symmetric chamfers (in mm) to internal sharp edges of a solid (optionally filtered by axis/bounds_mm)."""
    _install_shape_helpers()
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer
    from OCP.Standard import Standard_Failure

    _assert_non_empty_shape(shape, "chamfer")
    d = float(distance)
    if not math.isfinite(d) or d <= 0.0:
        raise CadError("invalid_parameter", f"chamfer() distance must be positive, got {distance!r}.")
    edges = _select_modifiable_edges(shape, axis=axis, bounds_mm=bounds_mm, context="chamfer")
    mk = BRepFilletAPI_MakeChamfer(shape)
    for edge in edges:
        mk.Add(d, edge)
    try:
        mk.Build()
    except Standard_Failure as exc:
        raise CadError("invalid_geometry", f"chamfer() failed for distance={d} mm: {exc}") from None
    if not mk.IsDone():
        raise CadError("invalid_geometry", f"chamfer() failed to bevel {len(edges)} edge(s) with distance={d} mm.")
    return _finalize_edge_feature(mk.Shape(), shape, kind="chamfer", context="chamfer")


class ShapeBounds(dict):
    """Axis-aligned bounding box in mm supporting dict keys, attributes, 6-float unpacking, and SI meters.

    - Dict access: ``bb["min"]``, ``bb["max"]``, ``bb["size"]``, ``bb["center"]``, ``bb["bounds_m"]``
    - Attribute access: ``bb.xmin``, ``bb.ymin``, ``bb.zmin``, ``bb.xmax``, ``bb.ymax``, ``bb.zmax``, ``bb.dx``, ``bb.dy``, ``bb.dz``, ``bb.bounds_m``
    - Numeric unpacking / indexing: ``xmin, ymin, zmin, xmax, ymax, zmax = shape.Bounds()`` or ``bb[0]..bb[5]``
      (never yields dict-key strings when iterated or unpacked).
    """

    def __init__(
        self,
        xmin: float = 0.0,
        ymin: float = 0.0,
        zmin: float = 0.0,
        xmax: float = 0.0,
        ymax: float = 0.0,
        zmax: float = 0.0,
    ) -> None:
        x0, y0, z0 = float(xmin), float(ymin), float(zmin)
        x1, y1, z1 = float(xmax), float(ymax), float(zmax)
        dx, dy, dz = x1 - x0, y1 - y0, z1 - z0
        self._coords: tuple[float, float, float, float, float, float] = (x0, y0, z0, x1, y1, z1)
        super().__init__(
            min=[x0, y0, z0],
            max=[x1, y1, z1],
            size=[dx, dy, dz],
        )

    def __iter__(self):
        return iter(self._coords)

    def __getitem__(self, key):
        if isinstance(key, (int, slice)) and not isinstance(key, bool):
            return self._coords[key]
        if key == "center":
            return self.center
        if key == "bounds_mm":
            return self.bounds_mm
        if key == "bounds_m":
            return self.bounds_m
        return super().__getitem__(key)

    @property
    def xmin(self) -> float:
        return self._coords[0]

    @property
    def ymin(self) -> float:
        return self._coords[1]

    @property
    def zmin(self) -> float:
        return self._coords[2]

    @property
    def xmax(self) -> float:
        return self._coords[3]

    @property
    def ymax(self) -> float:
        return self._coords[4]

    @property
    def zmax(self) -> float:
        return self._coords[5]

    @property
    def dx(self) -> float:
        return self._coords[3] - self._coords[0]

    @property
    def dy(self) -> float:
        return self._coords[4] - self._coords[1]

    @property
    def dz(self) -> float:
        return self._coords[5] - self._coords[2]

    xlen = width = dx
    ylen = depth = dy
    zlen = height = dz

    @property
    def min(self) -> list[float]:
        return list(self._coords[:3])

    @property
    def max(self) -> list[float]:
        return list(self._coords[3:])

    @property
    def size(self) -> list[float]:
        return [self.dx, self.dy, self.dz]

    @property
    def center(self) -> list[float]:
        return [
            0.5 * (self._coords[0] + self._coords[3]),
            0.5 * (self._coords[1] + self._coords[4]),
            0.5 * (self._coords[2] + self._coords[5]),
        ]

    @property
    def tuple(self) -> tuple[float, float, float, float, float, float]:
        return self._coords

    @property
    def bounds_mm(self) -> list[float]:
        return list(self._coords)

    @property
    def bounds_m(self) -> list[float]:
        return [round(v * 1e-3, 12) for v in self._coords]


_HELPERS_INSTALLED = False


def _install_shape_helpers() -> None:
    """Attach ergonomic query & transform methods onto TopoDS_Shape (Volume, Area, Bounds, moved, fuse, cut)."""
    global _HELPERS_INSTALLED
    if _HELPERS_INSTALLED:
        return
    try:
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib
        from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
        from OCP.BRepGProp import BRepGProp
        from OCP.GProp import GProp_GProps
        from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
        from OCP.TopoDS import TopoDS_Shape
    except ImportError:
        return

    def _volume(self) -> float:
        from .geometry import _volume_properties

        return float(_volume_properties(self, only_closed=False).Mass())

    def _area(self) -> float:
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(self, props)
        return float(props.Mass())

    def _center_of_mass(self) -> tuple[float, float, float]:
        from .geometry import _volume_properties

        c = _volume_properties(self, only_closed=False).CentreOfMass()
        return (float(c.X()), float(c.Y()), float(c.Z()))

    def _bounds(self) -> ShapeBounds:
        box_bnd = Bnd_Box()
        BRepBndLib.AddOptimal_s(self, box_bnd, False, False)
        if box_bnd.IsVoid():
            return ShapeBounds(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        low = box_bnd.CornerMin()
        high = box_bnd.CornerMax()
        return ShapeBounds(
            float(low.X()),
            float(low.Y()),
            float(low.Z()),
            float(high.X()),
            float(high.Y()),
            float(high.Z()),
        )

    def _bounds_tuple(self) -> tuple[float, float, float, float, float, float]:
        return _bounds(self).tuple

    def _bounds_m(self) -> list[float]:
        return _bounds(self).bounds_m

    def _moved(self, dx=0.0, dy: float | None = None, dz: float | None = None):
        if dy is None and dz is None and not isinstance(dx, (int, float)):
            vx, vy, vz = _vec3(dx)
        else:
            vx, vy, vz = float(dx), float(0.0 if dy is None else dy), float(0.0 if dz is None else dz)
        trsf = gp_Trsf()
        trsf.SetTranslation(gp_Vec(vx, vy, vz))
        return _tag_kind(BRepBuilderAPI_Transform(self, trsf, True).Shape(), _get_kind(self))

    def _rotated(
        self,
        angle_deg: float,
        axis: tuple[float, float, float] | list[float] = (0.0, 0.0, 1.0),
        origin: tuple[float, float, float] | list[float] = (0.0, 0.0, 0.0),
    ):
        ox, oy, oz = _vec3(origin)
        ax, ay, az = _vec3(axis, (0.0, 0.0, 1.0))
        trsf = gp_Trsf()
        trsf.SetRotation(gp_Ax1(gp_Pnt(ox, oy, oz), gp_Dir(ax, ay, az)), math.radians(float(angle_deg)))
        return _tag_kind(BRepBuilderAPI_Transform(self, trsf, True).Shape(), _get_kind(self))

    for attr_name, method in (
        ("Volume", _volume),
        ("Area", _area),
        ("CenterOfMass", _center_of_mass),
        ("Center", _center_of_mass),
        ("BoundingBox", _bounds),
        ("Bounds", _bounds),
        ("BoundsTuple", _bounds_tuple),
        ("BoundsM", _bounds_m),
        ("moved", _moved),
        ("translate", _moved),
        ("rotated", _rotated),
        ("rotate", _rotated),
        ("fuse", fuse),
        ("cut", cut),
        ("common", common),
        ("fillet", fillet),
        ("chamfer", chamfer),
    ):
        if not hasattr(TopoDS_Shape, attr_name):
            setattr(TopoDS_Shape, attr_name, method)
    _HELPERS_INSTALLED = True


_install_shape_helpers()


def _step_alias(preferred_name: str | None) -> str | None:
    return normalize_explicit_step_alias(preferred_name)


def _auto_export_step(
    ws: Path,
    document_id: str,
    revision: int,
    preferred_name: str | None = None,
) -> str:
    return export_committed_step(ws, document_id, revision, _step_alias(preferred_name))


def open_shape(document_id: str, *, expected_revision: int, workspace: Path | str | None = None):
    """Return document metadata and its precise OCCT shape at the expected head."""
    _install_shape_helpers()
    return document_shape(_workspace(workspace), document_id, expected_revision)


class PublishReceipt(dict):
    """Dict receipt from publish_shape / publish_parts with a concise print/repr view.

    Programmatic access (`res["document"]`, `res["instance_ids"]`, `res["face_ids"]`,
    `len(...)`, `isinstance(res, dict)`, `json.dumps(res)`) retains 100% of the full data,
    while `print(res)` summarizes large serialized BRep payloads and long instance/face lists
    so script stdout stays compact and never crowds out user `print(...)` lines.
    """

    def _compact_view(self) -> dict:
        doc = self.get("document")
        if isinstance(doc, dict):
            features = (doc.get("parameters") or {}).get("features")
            doc_summary: dict = {
                "id": doc.get("id"),
                "revision": doc.get("revision"),
                "unit": doc.get("unit", "mm"),
            }
            if doc.get("name"):
                doc_summary["name"] = doc.get("name")
            if doc.get("model_type") is not None:
                doc_summary["model_type"] = doc.get("model_type")
            if isinstance(features, list):
                doc_summary["feature_count"] = len(features)
        else:
            doc_summary = doc

        summary: dict = {"document": doc_summary}
        if "measurements" in self:
            summary["measurements"] = self["measurements"]

        instance_ids = self.get("instance_ids")
        if isinstance(instance_ids, list):
            summary["part_count"] = len(instance_ids)
            if len(instance_ids) <= 16:
                summary["instance_ids"] = instance_ids
            else:
                summary["instance_ids_sample"] = [
                    *instance_ids[:8],
                    f"... (+{len(instance_ids) - 8} more)",
                ]

        face_ids = self.get("face_ids")
        if isinstance(face_ids, list):
            summary["face_count"] = len(face_ids)
            if len(face_ids) <= 24:
                summary["face_ids"] = face_ids
            else:
                summary["face_ids_sample"] = [
                    *face_ids[:8],
                    f"... (+{len(face_ids) - 8} more)",
                ]

        if "export_path" in self:
            summary["export_path"] = self["export_path"]
        return summary

    def __repr__(self) -> str:
        return repr(self._compact_view())

    def __str__(self) -> str:
        return repr(self._compact_view())


_ACTIVE_TURN_REL = Path(".particraft") / "cad" / "active-turn.json"


def _read_active_turn(ws: Path) -> dict | None:
    path = ws / _ACTIVE_TURN_REL
    if not path.is_file():
        return None
    for attempt in range(5):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("turn_id"), str) and data["turn_id"].strip():
                return data
            return None
        except OSError:
            if attempt < 4:
                import time
                time.sleep(0.01 * (attempt + 1))
                continue
            return None
        except Exception:
            return None
    return None


def _resolve_turn_document(
    ws: Path,
    *,
    expected_name: str | None = None,
    unnamed_only: bool = False,
) -> tuple[str | None, int | None]:
    """Return (document_id, head_revision) if the active user turn owns a compatible CAD document."""
    turn = _read_active_turn(ws)
    if not turn:
        return None, None
    doc_id = turn.get("document_id")
    if not isinstance(doc_id, str) or not doc_id.strip():
        return None, None
    try:
        with locked_state(ws) as (_, state):
            doc = (state.get("documents") or {}).get(doc_id)
            if isinstance(doc, dict):
                doc_name = _doc_canonical_name(doc)
                if unnamed_only and doc_name is not None:
                    return None, None
                if expected_name is not None and doc_name != expected_name:
                    return None, None
                head = doc.get("head")
                if type(head) is int and head > 0:
                    return doc_id, head
    except Exception:
        return None, None
    return None, None


def _publish_features(
    ws: Path,
    features: list[dict],
    *,
    operation_id: str | None,
    name: str | None,
    document_id: str | None,
    expected_revision: int | None,
    export_step: bool,
    export_name: str | None,
    live_label: str,
    live_title: str,
    live_running: bool = False,
    append_to_revision: bool = False,
    force_create_new: bool = False,
) -> dict:
    operation_id = operation_id or str(uuid4())
    turn = _read_active_turn(ws) or {}
    alias = _step_alias(export_name)
    result = _publish_sdk_model(
        ws, {
            "operation_id": operation_id, "features": features, "name": name,
            "document_id": document_id, "expected_revision": expected_revision,
        },
        turn_document_id=turn.get("document_id"), append_to_revision=append_to_revision,
        force_create_new=force_create_new,
        step_alias_key=os.path.normcase(alias) if alias else None,
        step_alias_name=alias,
    )
    doc = result["document"]
    doc_id, revision = doc["id"], doc["revision"]
    if export_step:
        try:
            result["export_path"] = _auto_export_step(ws, doc_id, revision, export_name)
        except CadError as error:
            raise CadError(
                error.code, f"CAD revision {revision} was saved, but STEP export failed: {error}",
                {"document_id": doc_id, "revision": revision, "operation_id": operation_id},
            ) from error
    with locked_state(ws) as (_, state):
        documents = state["documents"]
        if next(reversed(documents), None) == doc_id and documents[doc_id]["head"] == revision:
            append_live_step(
                ws, live_label, status="running" if live_running else "completed",
                title=live_title, document_id=doc_id, revision=revision,
            )
            _record_turn_document(
                ws, turn.get("turn_id"), doc_id, revision, doc_name=name, export_path=result.get("export_path"),
            )
    return result


def _record_turn_document(
    ws: Path,
    turn_id: str | None,
    doc_id: str,
    revision: int,
    *,
    doc_name: str | None = None,
    export_path: str | None = None,
) -> None:
    """Bind the current turn to the published revision."""
    if turn_id is None:
        return
    turn = _read_active_turn(ws)
    if not turn or turn["turn_id"] != turn_id:
        return
    if turn.get("document_id") != doc_id:
        turn.pop("document_name", None)
        turn.pop("last_export_path", None)
    turn["document_id"] = doc_id
    turn["document_revision"] = revision
    if doc_name:
        turn["document_name"] = doc_name
    if export_path:
        turn["last_export_path"] = export_path
    path = ws / _ACTIVE_TURN_REL
    pending = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".active-turn-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            pending = Path(stream.name)
            json.dump(turn, stream, ensure_ascii=False, indent=2)
            stream.flush()
        for attempt in range(6):
            try:
                os.replace(pending, path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                import time
                time.sleep(0.015 * (attempt + 1))
    except Exception:
        pass
    finally:
        if pending is not None:
            try:
                pending.unlink(missing_ok=True)
            except Exception:
                pass


def publish_shape(
    shape,
    *,
    operation_id: str | None = None,
    feature_id: str = "geometry",
    name: str | None = None,
    label: str | None = None,
    material: str | None = None,
    phase: str | None = None,
    role: str | None = None,
    color: object = None,
    color_rgb: object = None,
    document_id: str | None = None,
    expected_revision: int | None = None,
    workspace: Path | str | None = None,
    export_step: bool = True,
) -> dict:
    """Save an exact shape as a new document, update a same-named document, or append to an existing revision.

    With STEP export enabled, ``export_path`` refers to the saved revision's STEP.
    If export fails after the save, retry with the operation ID in the error details.
    """
    ws = _workspace(workspace)
    effective_name = name.strip() if isinstance(name, str) and name.strip() else (label.strip() if isinstance(label, str) and label.strip() else None)
    shape = _prepare_publishable_shape(shape, effective_name or feature_id)
    base_feat: dict = {"id": feature_id, "kind": "brep", "data": serialize_shape(shape)}
    mk = _get_kind(shape)
    if mk:
        base_feat["modeling_kind"] = mk
    feature = _optional_meta(
        base_feat,
        label=effective_name, material=material, phase=phase, role=role, color=color, color_rgb=color_rgb,
    )
    title = effective_name or feature_id
    explicit_export_name = effective_name or (
        feature_id if not is_generic_placeholder(feature_id) else None
    )
    result = _publish_features(
        ws, [feature], operation_id=operation_id, name=effective_name,
        document_id=document_id, expected_revision=expected_revision, append_to_revision=True,
        export_step=export_step, export_name=explicit_export_name, live_label=f"生成几何体：{title}", live_title=title,
    )
    payload = {
        "document": result["document"],
        "measurements": result["measurements"],
        "face_ids": sorted(set(result["mesh"]["face_ids"])),
    }
    if "export_path" in result:
        payload["export_path"] = result["export_path"]
    return PublishReceipt(payload)


def publish_parts(
    parts,
    *,
    operation_id: str | None = None,
    assembly_id: str = "scene",
    name: str | None = None,
    label: str | None = None,
    document_id: str | None = None,
    expected_revision: int | None = None,
    workspace: Path | str | None = None,
    export_step: bool = True,
    _preexisting_breps: list[dict] | None = None,
    _live_step: str | None = None,
    _live_running: bool = False,
    _live_title: str | None = None,
    _force_create_new: bool = False,
) -> dict:
    """Publish a sequence or mapping of named OCCT shapes as a multi-part assembly in one call.

    - Distinct ``name`` / ``label`` values preserve earlier CAD documents independently in
      ``list_precision_cad_documents`` while making the newly published document active.
    - Passing an existing ``name`` or ``document_id`` updates that document in-place.
    - With STEP export enabled, ``export_path`` refers to the saved revision's STEP.
      If export fails after the save, retry with the operation ID in the error details.
    """
    ws = _workspace(workspace)
    effective_doc_name = (
        name.strip()
        if isinstance(name, str) and name.strip()
        else (label.strip() if isinstance(label, str) and label.strip() else None)
    )
    if isinstance(parts, dict):
        items = [{"id": key, "shape": value} for key, value in parts.items()]
    else:
        items = list(parts)
    if not items:
        raise CadError("invalid_parameter", "publish_parts requires at least one part.")

    seen_ids: set[str] = set()
    brep_features: list[dict] = []
    instances: list[dict] = []
    shape_to_source: dict[int, tuple[object, str]] = {}
    alias_to_source: dict[str, str] = {}

    if _preexisting_breps:
        for feat in _preexisting_breps:
            fid = feat.get("id")
            if isinstance(fid, str) and fid and fid not in seen_ids:
                seen_ids.add(fid)
                alias_to_source[fid] = fid
                brep_features.append(dict(feat))

    for index, entry in enumerate(items, 1):
        if isinstance(entry, (tuple, list)) and len(entry) == 2:
            raw_id, shape = entry
            spec = {"id": raw_id, "shape": shape}
        elif isinstance(entry, dict):
            spec = entry
        else:
            raise CadError("invalid_parameter", f"Part #{index} must be a dict or (id, shape) tuple.")

        raw_id = spec.get("id")
        part_label = spec.get("label") or spec.get("name")
        if not isinstance(part_label, str) or not part_label.strip():
            if isinstance(raw_id, str) and raw_id.strip():
                part_label = raw_id.strip()
        material = spec.get("material")
        phase = spec.get("phase")
        role = spec.get("role")
        color = spec.get("color")
        color_rgb = spec.get("color_rgb")
        source_id = spec.get("source")
        shape = spec.get("shape")

        if shape is not None:
            cached = shape_to_source.get(id(shape))
            if cached is not None and cached[0] is shape:
                source_id = cached[1]
            else:
                base_name = raw_id if isinstance(raw_id, str) else f"part_{index}"
                prepared_shape = _prepare_publishable_shape(shape, part_label or base_name)
                source_id = _ascii_id(base_name, f"part_{index}", seen_ids)
                base_feat = {"id": source_id, "kind": "brep", "data": serialize_shape(prepared_shape)}
                mk = _get_kind(prepared_shape) or _get_kind(shape)
                if mk:
                    base_feat["modeling_kind"] = mk
                feat = _optional_meta(
                    base_feat,
                    label=part_label, material=material, phase=phase, role=role, color=color, color_rgb=color_rgb,
                )
                brep_features.append(feat)
                shape_to_source[id(shape)] = (shape, source_id)
                if isinstance(raw_id, str) and raw_id.strip():
                    alias_to_source[raw_id.strip()] = source_id
        elif isinstance(source_id, str) and source_id.strip():
            source_id = alias_to_source.get(source_id.strip(), source_id.strip())
        else:
            raise CadError("invalid_parameter", f"Part #{index} requires either 'shape' or 'source'.")

        inst_id = _ascii_id(raw_id if raw_id != source_id else f"inst_{source_id}", f"inst_{index}", seen_ids)
        inst: dict = {"id": inst_id, "source": source_id}
        _optional_meta(inst, label=part_label, material=material, phase=phase, role=role, color=color, color_rgb=color_rgb)
        if spec.get("translation_mm") is not None:
            inst["translation_mm"] = [float(v) for v in spec["translation_mm"]]
        if spec.get("rotation") is not None:
            inst["rotation"] = spec["rotation"]
        instances.append(inst)

    asm_id = _ascii_id(assembly_id, "scene", seen_ids)
    assembly_feature = _optional_meta(
        {"id": asm_id, "kind": "assembly", "instances": instances},
        label=effective_doc_name,
    )
    features = [*brep_features, assembly_feature]

    explicit_export_name = (
        _live_title
        if isinstance(_live_title, str) and _live_title.strip() and _live_title.strip() != _DEFAULT_SCENE_TITLE
        else (
            effective_doc_name
            if effective_doc_name and effective_doc_name != _DEFAULT_SCENE_TITLE
            else None
        )
    )
    step_text = _live_step or f"发布三维装配体：{effective_doc_name or f'共 {len(instances)} 个部件'}"
    result = _publish_features(
        ws, features, operation_id=operation_id,
        name=effective_doc_name if effective_doc_name != _DEFAULT_SCENE_TITLE else None,
        document_id=document_id, expected_revision=expected_revision, force_create_new=_force_create_new,
        export_step=export_step and not _live_running, export_name=explicit_export_name,
        live_label=step_text, live_title=_live_title or effective_doc_name or _DEFAULT_SCENE_TITLE,
        live_running=_live_running,
    )
    payload = {
        "document": result["document"],
        "measurements": result["measurements"],
        "face_ids": sorted(set(result["mesh"]["face_ids"])),
        "instance_ids": sorted(set(result["mesh"].get("instance_ids", []))),
    }
    if "export_path" in result:
        payload["export_path"] = result["export_path"]
    return PublishReceipt(payload)


class Scene:
    """Incremental multi-part CAD scene builder that streams live modeling steps & 3D geometry to Studio."""

    def __init__(
        self,
        title: str = _DEFAULT_SCENE_TITLE,
        *,
        name: str | None = None,
        assembly_id: str = "scene",
        workspace: Path | str | None = None,
        document_id: str | None = None,
        expected_revision: int | None = None,
        resume: bool = False,
    ) -> None:
        _install_shape_helpers()
        chosen_title = name if (isinstance(name, str) and name.strip()) else title
        self.title = chosen_title.strip() if isinstance(chosen_title, str) and chosen_title.strip() else _DEFAULT_SCENE_TITLE
        self.assembly_id = assembly_id
        self.workspace = _workspace(workspace)
        self.document_id = document_id
        self.expected_revision = expected_revision
        self._parts: list[dict] = []
        self._preexisting_breps: list[dict] = []
        self._force_new_document_on_first_commit = False
        resumed = False
        explicit_target = document_id is not None and expected_revision is not None
        if resume or explicit_target:
            resumed = self._load_existing_scene()
            # On a brand-new user turn (e.g. Turn 2 follow-up modification), Scene.resume() inherits
            # the previous turn's parts as a starting point, but publishes as a NEW version (V2)
            # instead of overwriting V1! Within the same turn, retries continue updating the same doc.
            if resumed and resume and not explicit_target:
                active_turn = _read_active_turn(self.workspace)
                if active_turn is not None:
                    turn_doc_id, turn_rev = _resolve_turn_document(self.workspace)
                    if turn_doc_id is None:
                        self.document_id = None
                        self.expected_revision = None
                        self._force_new_document_on_first_commit = True
                    else:
                        self.document_id = turn_doc_id
                        self.expected_revision = turn_rev
        elif document_id is None and expected_revision is None:
            if self.title != _DEFAULT_SCENE_TITLE:
                turn_doc_id, turn_rev = _resolve_turn_document(self.workspace, expected_name=self.title)
            else:
                turn_doc_id, turn_rev = _resolve_turn_document(self.workspace, unnamed_only=True)
            if turn_doc_id is not None and turn_rev is not None:
                self.document_id = turn_doc_id
                self.expected_revision = turn_rev
        if resumed:
            append_live_step(
                self.workspace,
                f"继续增量构建：{self.title}",
                status="running",
                title=self.title,
                document_id=self.document_id,
                revision=self.expected_revision,
            )
        else:
            write_live_status(
                self.workspace,
                {
                    "status": "running",
                    "title": self.title,
                    "steps": [{"id": "step-1", "label": f"初始化场景：{self.title}", "status": "running"}],
                },
            )

    @classmethod
    def resume(
        cls,
        title: str = _DEFAULT_SCENE_TITLE,
        *,
        assembly_id: str = "scene",
        workspace: Path | str | None = None,
        document_id: str | None = None,
    ) -> "Scene":
        """Open the latest committed scene in the workspace so a subsequent script stage can add parts incrementally."""
        return cls(
            title,
            assembly_id=assembly_id,
            workspace=workspace,
            document_id=document_id,
            resume=True,
        )

    def _load_existing_scene(self) -> bool:
        try:
            with locked_state(self.workspace) as (_, state):
                docs = state.get("documents") or {}
                if not docs:
                    return False
                target_id = self.document_id
                if target_id is None and self.title != _DEFAULT_SCENE_TITLE:
                    for cand_id, cand_doc in reversed(list(docs.items())):
                        if _doc_canonical_name(cand_doc) == self.title:
                            target_id = cand_id
                            break
                if target_id is None:
                    target_id = next(reversed(docs))
                doc = docs.get(target_id)
                if not isinstance(doc, dict):
                    return False
                rev = self.expected_revision if self.expected_revision is not None else doc.get("head")
                if type(rev) is not int or str(rev) not in doc.get("revisions", {}):
                    return False
                self.document_id = target_id
                self.expected_revision = rev
                if doc.get("model_type") != FEATURE_MODEL_TYPE:
                    return True
                params = doc["revisions"][str(rev)]
                hydrated = _with_imported_data(doc, params.get("features", []))
                breps = [dict(f) for f in hydrated if f.get("kind") == "brep"]
                asm = next((f for f in reversed(hydrated) if f.get("kind") == "assembly"), None)
                if isinstance(asm, dict) and isinstance(asm.get("label"), str) and asm["label"].strip():
                    if self.title == _DEFAULT_SCENE_TITLE:
                        self.title = asm["label"].strip()
                self._preexisting_breps = breps
                if isinstance(asm, dict) and isinstance(asm.get("instances"), list):
                    for inst in asm["instances"]:
                        if isinstance(inst, dict) and inst.get("source"):
                            copied = {
                                k: v
                                for k, v in inst.items()
                                if k in ("id", "source", "label", "material", "phase", "role", "color", "color_rgb", "translation_mm", "rotation")
                            }
                            copied["_inherited"] = True
                            self._parts.append(copied)
                else:
                    for feat in breps:
                        fid = feat.get("id")
                        if isinstance(fid, str) and fid:
                            copied = {
                                k: v
                                for k, v in feat.items()
                                if k in ("label", "material", "phase", "role", "color", "color_rgb")
                            }
                            copied.update(id=f"inst_{fid}", source=fid, _inherited=True)
                            self._parts.append(copied)
                return True
        except Exception:
            return False

    def add(
        self,
        part_id: object,
        shape=None,
        *,
        source: str | None = None,
        label: str | None = None,
        name: str | None = None,
        material: str | None = None,
        phase: str | None = None,
        role: str | None = None,
        color: object = None,
        color_rgb: object = None,
        alpha: float | None = None,
        opacity: float | None = None,
        translation_mm: tuple[float, float, float] | list[float] | None = None,
        rotation: dict | None = None,
        step: str | None = None,
    ) -> str:
        """Add a part or placed instance to the scene; pass ``step='...'`` to immediately update the live 3D view."""
        effective_label = label if label is not None else name
        if shape is None and source is None and not isinstance(part_id, str):
            shape = part_id
            existing_ids = {p.get("id") for p in self._parts}
            idx = len(self._parts) + 1
            while f"part_{idx}" in existing_ids:
                idx += 1
            part_id = f"part_{idx}"
        if not isinstance(part_id, str) or not part_id.strip():
            raise CadError("invalid_parameter", "Scene.add() requires a non-empty string part_id or a CAD shape.")
        part_id_str = part_id.strip()
        if shape is not None:
            shape = _prepare_publishable_shape(shape, effective_label or part_id_str)
        if shape is not None and self._parts:
            clean_id = part_id_str
            if clean_id:
                self._parts = [
                    p for p in self._parts
                    if not (
                        p.get("_inherited")
                        and (p.get("id") == clean_id or (p.get("source") == clean_id and p.get("translation_mm") is None))
                    )
                ]
                self._preexisting_breps = [b for b in self._preexisting_breps if b.get("id") != clean_id]
        entry: dict = {"id": part_id_str}
        if shape is not None:
            entry["shape"] = shape
        if source is not None:
            entry["source"] = source
        if effective_label is not None:
            entry["label"] = effective_label
        if material is not None:
            entry["material"] = material
        if phase is not None:
            entry["phase"] = phase
        if role is not None:
            entry["role"] = role
        if color is not None:
            entry["color"] = color
        if color_rgb is not None:
            entry["color_rgb"] = color_rgb
        effective_opacity = opacity if opacity is not None else alpha
        if effective_opacity is not None:
            entry["opacity"] = float(effective_opacity)
        if translation_mm is not None:
            entry["translation_mm"] = list(translation_mm)
        if rotation is not None:
            entry["rotation"] = rotation
        self._parts.append(entry)
        if isinstance(step, str) and step.strip():
            self.checkpoint(step.strip())
        return part_id_str

    def get_shape(self, part_id: str):
        """Return a placed shape by instance id or the first placement of a source id."""
        from OCP.TopLoc import TopLoc_Location
        from .model import _build_feature, placement_transform

        parts = {entry["id"]: entry for entry in self._parts}
        part = parts.get(part_id) or next((p for p in self._parts if p.get("source") == part_id), {})
        source = part.get("source")
        shape = part.get("shape") or parts.get(source, {}).get("shape")
        if shape is None:
            feature = next((f for f in self._preexisting_breps if f["id"] == source), None)
            if feature is None:
                raise CadError("invalid_parameter", f"Unknown scene part: {part_id}")
            shape = _build_feature(feature, {})
        return shape.Moved(TopLoc_Location(placement_transform(part)))

    def step(self, label: str, *, commit: bool = True) -> dict | None:
        """Record a modeling step and (when parts exist) commit an incremental 3D preview revision."""
        if commit and self._parts:
            force_new = self._force_new_document_on_first_commit and self.document_id is None
            published = publish_parts(
                self._parts,
                assembly_id=self.assembly_id,
                label=self.title,
                document_id=self.document_id,
                expected_revision=self.expected_revision,
                workspace=self.workspace,
                export_step=False,
                _preexisting_breps=self._preexisting_breps,
                _live_step=label,
                _live_running=True,
                _live_title=self.title,
                _force_create_new=force_new,
            )
            self._force_new_document_on_first_commit = False
            self.document_id = published["document"]["id"]
            self.expected_revision = published["document"]["revision"]
            return published
        append_live_step(self.workspace, label, status="running", title=self.title)
        return None

    def checkpoint(self, label: str = "阶段性更新三维模型") -> dict | None:
        """Commit all parts added so far so Studio renders this intermediate stage immediately."""
        return self.step(label, commit=True)

    def publish(self, label: str = "完成三维模型装配", *, export_step: bool = True) -> dict:
        """Finalize and publish the complete multi-part assembly."""
        force_new = self._force_new_document_on_first_commit and self.document_id is None
        published = publish_parts(
            self._parts,
            assembly_id=self.assembly_id,
            label=self.title,
            document_id=self.document_id,
            expected_revision=self.expected_revision,
            workspace=self.workspace,
            export_step=export_step,
            _preexisting_breps=self._preexisting_breps,
            _live_step=label,
            _live_running=False,
            _live_title=self.title,
            _force_create_new=force_new,
        )
        self._force_new_document_on_first_commit = False
        self.document_id = published["document"]["id"]
        self.expected_revision = published["document"]["revision"]
        return published


__all__ = [
    "PublishReceipt",
    "Scene",
    "ShapeBounds",
    "box",
    "chamfer",
    "common",
    "cone",
    "cut",
    "cylinder",
    "ensure_solid",
    "extrude_polygon",
    "extrude_spline",
    "fillet",
    "fuse",
    "helical_blade",
    "loft_sections",
    "open_shape",
    "publish_parts",
    "publish_shape",
    "revolve_polygon",
    "revolve_spline",
    "sphere",
    "spline_wire",
    "sweep",
    "sweep_profile",
    "project_point_to_shape",
    "project_points_to_shape",
]
