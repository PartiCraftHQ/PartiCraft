"""Pure-NumPy 3D fluid boundary port preview builder and octree refinement hints.

Use the public boundary contract to generate host-side previews and CPU octree
refinement hints without loading a solver.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

_PORT_PLANE_AXES: dict[str, tuple[int, int, int, int]] = {
    "x_min": (0, 1, 2, -1),
    "x_max": (0, 1, 2, 1),
    "y_min": (1, 0, 2, -1),
    "y_max": (1, 0, 2, 1),
    "z_min": (2, 0, 1, -1),
    "z_max": (2, 0, 1, 1),
}
_PLANE_ALIASES: dict[str, str] = {
    "xmin": "x_min",
    "xmax": "x_max",
    "ymin": "y_min",
    "ymax": "y_max",
    "zmin": "z_min",
    "zmax": "z_max",
    "x_min": "x_min",
    "x_max": "x_max",
    "y_min": "y_min",
    "y_max": "y_max",
    "z_min": "z_min",
    "z_max": "z_max",
}
_PORT_VOLUME_SHAPES = frozenset({"box", "cylinder", "sphere", "polygon_prism"})
_PORT_SHAPE_ALIASES: dict[str, str] = {
    "disk": "disk",
    "circle": "disk",
    "rect": "rect",
    "rectangle": "rect",
    "box": "box",
    "axis_aligned_box": "box",
    "aabb": "box",
    "cylinder": "cylinder",
    "sphere": "sphere",
    "polygon_prism": "polygon_prism",
}


def _is_real_num(val: Any) -> bool:
    if isinstance(val, bool):
        return False
    if isinstance(val, (int, float, np.integer, np.floating)):
        return math.isfinite(float(val))
    return False


def _normalize_plane_name(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    return _PLANE_ALIASES.get(raw.strip().lower())


def _normalize_shape_name(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    tok = raw.strip().lower()
    if not tok:
        return None
    return _PORT_SHAPE_ALIASES.get(tok, tok)


def _unit_vec3(raw: Any, fallback: tuple[float, float, float]) -> np.ndarray:
    if isinstance(raw, (list, tuple)) and len(raw) == 3:
        try:
            v = np.asarray([float(x) for x in raw], dtype=np.float64)
        except (TypeError, ValueError):
            v = np.asarray(fallback, dtype=np.float64)
        if np.all(np.isfinite(v)):
            nrm = float(np.linalg.norm(v))
            if nrm > 1.0e-12:
                return v / nrm
    fb = np.asarray(fallback, dtype=np.float64)
    nrm_fb = float(np.linalg.norm(fb))
    if nrm_fb > 1.0e-12:
        return fb / nrm_fb
    return np.array([0.0, 0.0, 1.0], dtype=np.float64)


def _basis_from_normal(n: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n_hat = _unit_vec3(n.tolist(), (0.0, 0.0, 1.0))
    if abs(float(n_hat[2])) < 0.9:
        ref = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    else:
        ref = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    u = np.cross(ref, n_hat)
    u = u / max(float(np.linalg.norm(u)), 1.0e-12)
    v = np.cross(n_hat, u)
    v = v / max(float(np.linalg.norm(v)), 1.0e-12)
    return u, v, n_hat


def _port_box_mesh(bounds: list[float]) -> tuple[list[list[float]], list[list[int]], list[list[list[float]]]]:
    x0, y0, z0, x1, y1, z1 = [float(v) for v in bounds]
    verts = [
        [x0, y0, z0],
        [x1, y0, z0],
        [x1, y1, z0],
        [x0, y1, z0],
        [x0, y0, z1],
        [x1, y0, z1],
        [x1, y1, z1],
        [x0, y1, z1],
    ]
    tris = [
        [0, 2, 1], [0, 3, 2],
        [4, 5, 6], [4, 6, 7],
        [0, 1, 5], [0, 5, 4],
        [2, 3, 7], [2, 7, 6],
        [0, 4, 7], [0, 7, 3],
        [1, 2, 6], [1, 6, 5],
    ]
    edge_idx = [
        (0, 1), (1, 2), (2, 3), (3, 0),
        (4, 5), (5, 6), (6, 7), (7, 4),
        (0, 4), (1, 5), (2, 6), (3, 7),
    ]
    outlines = [[verts[a], verts[b]] for a, b in edge_idx]
    return verts, tris, outlines


def _port_quad_mesh(corners: list[list[float]]) -> tuple[list[list[float]], list[list[int]], list[list[list[float]]]]:
    tris = [[0, 1, 2], [0, 2, 3]]
    outlines = [[corners[i], corners[(i + 1) % 4]] for i in range(4)]
    return corners, tris, outlines


def _port_disk_mesh(
    center: np.ndarray,
    u_vec: np.ndarray,
    v_vec: np.ndarray,
    radius: float,
    n_seg: int = 24,
) -> tuple[list[list[float]], list[list[int]], list[list[list[float]]]]:
    verts: list[list[float]] = [[float(center[0]), float(center[1]), float(center[2])]]
    for k in range(n_seg):
        ang = 2.0 * math.pi * k / n_seg
        pt = center + radius * (math.cos(ang) * u_vec + math.sin(ang) * v_vec)
        verts.append([float(pt[0]), float(pt[1]), float(pt[2])])
    tris: list[list[int]] = []
    outlines: list[list[list[float]]] = []
    for k in range(n_seg):
        kn = (k + 1) % n_seg
        tris.append([0, 1 + k, 1 + kn])
        outlines.append([verts[1 + k], verts[1 + kn]])
    return verts, tris, outlines


def _port_polygon_mesh(pts3: list[list[float]]) -> tuple[list[list[float]], list[list[int]], list[list[list[float]]]]:
    n = len(pts3)
    if n < 3:
        return [], [], []
    ctr = [sum(p[k] for p in pts3) / n for k in range(3)]
    verts = [ctr] + pts3
    tris = [[0, 1 + i, 1 + ((i + 1) % n)] for i in range(n)]
    outlines = [[pts3[i], pts3[(i + 1) % n]] for i in range(n)]
    return verts, tris, outlines


def _port_cylinder_mesh(
    ca: np.ndarray,
    cb: np.ndarray,
    radius: float,
    n_seg: int = 20,
) -> tuple[list[list[float]], list[list[int]], list[list[list[float]]]]:
    axis_vec = cb - ca
    u_vec, v_vec, _ = _basis_from_normal(axis_vec)
    verts: list[list[float]] = [
        [float(ca[0]), float(ca[1]), float(ca[2])],
        [float(cb[0]), float(cb[1]), float(cb[2])],
    ]
    for k in range(n_seg):
        ang = 2.0 * math.pi * k / n_seg
        off = radius * (math.cos(ang) * u_vec + math.sin(ang) * v_vec)
        pt = ca + off
        verts.append([float(pt[0]), float(pt[1]), float(pt[2])])
    for k in range(n_seg):
        ang = 2.0 * math.pi * k / n_seg
        off = radius * (math.cos(ang) * u_vec + math.sin(ang) * v_vec)
        pt = cb + off
        verts.append([float(pt[0]), float(pt[1]), float(pt[2])])
    tris: list[list[int]] = []
    outlines: list[list[list[float]]] = []
    bot_off = 2
    top_off = 2 + n_seg
    for k in range(n_seg):
        kn = (k + 1) % n_seg
        b0, b1 = bot_off + k, bot_off + kn
        t0, t1 = top_off + k, top_off + kn
        tris.append([0, b1, b0])
        tris.append([1, t0, t1])
        tris.append([b0, b1, t1])
        tris.append([b0, t1, t0])
        outlines.append([verts[b0], verts[b1]])
        outlines.append([verts[t0], verts[t1]])
    stride = max(1, n_seg // 4)
    for k in range(0, n_seg, stride):
        outlines.append([verts[bot_off + k], verts[top_off + k]])
    return verts, tris, outlines


def _port_sphere_mesh(
    center: np.ndarray,
    radius: float,
    n_lon: int = 16,
    n_lat: int = 8,
) -> tuple[list[list[float]], list[list[int]], list[list[list[float]]]]:
    verts: list[list[float]] = [[float(center[0]), float(center[1]), float(center[2] - radius)]]
    for i in range(1, n_lat):
        phi = -0.5 * math.pi + math.pi * i / n_lat
        cp = math.cos(phi)
        sp = math.sin(phi)
        for j in range(n_lon):
            th = 2.0 * math.pi * j / n_lon
            verts.append([
                float(center[0] + radius * cp * math.cos(th)),
                float(center[1] + radius * cp * math.sin(th)),
                float(center[2] + radius * sp),
            ])
    top_idx = len(verts)
    verts.append([float(center[0]), float(center[1]), float(center[2] + radius)])
    tris: list[list[int]] = []
    for j in range(n_lon):
        jn = (j + 1) % n_lon
        tris.append([0, 1 + jn, 1 + j])
    for i in range(n_lat - 2):
        r0 = 1 + i * n_lon
        r1 = 1 + (i + 1) * n_lon
        for j in range(n_lon):
            jn = (j + 1) % n_lon
            tris.append([r0 + j, r0 + jn, r1 + jn])
            tris.append([r0 + j, r1 + jn, r1 + j])
    last_ring = 1 + (n_lat - 2) * n_lon
    for j in range(n_lon):
        jn = (j + 1) % n_lon
        tris.append([last_ring + j, last_ring + jn, top_idx])
    outlines: list[list[list[float]]] = []
    for ax_pair in ((0, 1), (0, 2), (1, 2)):
        ring_pts: list[list[float]] = []
        for j in range(n_lon):
            th = 2.0 * math.pi * j / n_lon
            pt = [float(center[0]), float(center[1]), float(center[2])]
            pt[ax_pair[0]] += radius * math.cos(th)
            pt[ax_pair[1]] += radius * math.sin(th)
            ring_pts.append(pt)
        for j in range(n_lon):
            outlines.append([ring_pts[j], ring_pts[(j + 1) % n_lon]])
    return verts, tris, outlines


def _port_prism_mesh(
    pts2: list[list[float]],
    r0: float,
    r1: float,
    ax0: int,
    ax1: int,
    ax_ext: int,
) -> tuple[list[list[float]], list[list[int]], list[list[list[float]]]]:
    n = len(pts2)
    bot_pts: list[list[float]] = []
    top_pts: list[list[float]] = []
    for p in pts2:
        pb = [0.0, 0.0, 0.0]
        pt = [0.0, 0.0, 0.0]
        pb[ax0] = float(p[0])
        pb[ax1] = float(p[1])
        pb[ax_ext] = float(r0)
        pt[ax0] = float(p[0])
        pt[ax1] = float(p[1])
        pt[ax_ext] = float(r1)
        bot_pts.append(pb)
        top_pts.append(pt)
    c_bot = [sum(p[k] for p in bot_pts) / n for k in range(3)]
    c_top = [sum(p[k] for p in top_pts) / n for k in range(3)]
    verts = [c_bot, c_top] + bot_pts + top_pts
    bot_off = 2
    top_off = 2 + n
    tris: list[list[int]] = []
    outlines: list[list[list[float]]] = []
    for i in range(n):
        inext = (i + 1) % n
        b0, b1 = bot_off + i, bot_off + inext
        t0, t1 = top_off + i, top_off + inext
        tris.append([0, b1, b0])
        tris.append([1, t0, t1])
        tris.append([b0, b1, t1])
        tris.append([b0, t1, t0])
        outlines.append([verts[b0], verts[b1]])
        outlines.append([verts[t0], verts[t1]])
        outlines.append([verts[b0], verts[t0]])
    return verts, tris, outlines


def _poly2d_shoelace_area(pts2: list[list[float]]) -> float:
    n = len(pts2)
    if n < 3:
        return 0.0
    acc = 0.0
    for i in range(n):
        x0, y0 = float(pts2[i][0]), float(pts2[i][1])
        x1, y1 = float(pts2[(i + 1) % n][0]), float(pts2[(i + 1) % n][1])
        acc += x0 * y1 - x1 * y0
    return 0.5 * abs(acc)


def _format_port_mode_label(role: str, port: dict[str, Any]) -> tuple[str, str, bool | None]:
    if role == "inlet":
        frames = port.get("keyframes")
        if isinstance(frames, list) and frames and isinstance(frames[0], dict):
            if port.get("flow_rate_m3_s") is not None or "flow_rate_m3_s" in frames[0] or "value" in frames[0]:
                return "flow_rate", "Q(t) [m^3/s]", None
            return "velocity", "v(t) [m/s]", None
        if port.get("flow_rate_m3_s") is not None:
            q_val = port["flow_rate_m3_s"]
            if _is_real_num(q_val):
                return "flow_rate", f"Q={float(q_val):.4g} m^3/s", None
            return "flow_rate", "Q(t,x) expr", None
        vel = port.get("velocity_m_s")
        if isinstance(vel, (list, tuple)) and len(vel) == 3 and all(_is_real_num(v) for v in vel):
            spd = math.sqrt(sum(float(v) ** 2 for v in vel))
            return "velocity", f"|v|={spd:.4g} m/s", None
        if vel is not None:
            return "velocity", "v(t,x) expr", None
        return "velocity", "inlet", None

    mode = str(port.get("outlet_mode") or port.get("mode") or "pressure_zero")
    if "unidirectional" in port and isinstance(port["unidirectional"], bool):
        unidir = bool(port["unidirectional"])
    elif "allow_backflow" in port and isinstance(port["allow_backflow"], bool):
        unidir = not bool(port["allow_backflow"])
    else:
        unidir = True
    dir_tag = "1-way" if unidir else "2-way"
    if mode == "pressure_specified":
        p_val = port.get("pressure_pa", 0.0)
        if _is_real_num(p_val):
            return mode, f"p={float(p_val):.4g} Pa ({dir_tag})", unidir
        return mode, f"p(t,x) ({dir_tag})", unidir
    if mode == "flow_rate":
        q_val = port.get("flow_rate_m3_s")
        if _is_real_num(q_val):
            return mode, f"Q_out={float(q_val):.4g} m^3/s", unidir
        return mode, "Q_out(t,x)", unidir
    if mode == "dfg_traction":
        return mode, "dfg_traction", unidir
    return "pressure_zero", f"p=0 Pa ({dir_tag})", unidir


def _infer_domain_and_grid_metrics(
    case_data: dict[str, Any],
    domain_bounds_m: list[float] | None,
    root_cell_size_m: list[float] | None,
    finest_cell_size_m: list[float] | None,
    max_level: int,
) -> tuple[list[float] | None, list[float] | None, list[float] | None, int]:
    dom = list(domain_bounds_m) if isinstance(domain_bounds_m, (list, tuple)) and len(domain_bounds_m) == 6 else None
    root_dx = list(root_cell_size_m) if isinstance(root_cell_size_m, (list, tuple)) and len(root_cell_size_m) == 3 else None
    finest_dx = list(finest_cell_size_m) if isinstance(finest_cell_size_m, (list, tuple)) and len(finest_cell_size_m) == 3 else None
    lvl = int(max_level)

    grid = case_data.get("grid")
    if isinstance(grid, dict):
        if dom is None or root_dx is None:
            if "axes_m" in grid and isinstance(grid["axes_m"], dict):
                ax = grid["axes_m"]
                try:
                    xs = [float(v) for v in ax["x"]]
                    ys = [float(v) for v in ax["y"]]
                    zs = [float(v) for v in ax["z"]]
                    if len(xs) >= 2 and len(ys) >= 2 and len(zs) >= 2:
                        if dom is None:
                            dom = [xs[0], ys[0], zs[0], xs[-1], ys[-1], zs[-1]]
                        if root_dx is None:
                            root_dx = [
                                float(np.mean(np.diff(xs))),
                                float(np.mean(np.diff(ys))),
                                float(np.mean(np.diff(zs))),
                            ]
                except (KeyError, IndexError, TypeError, ValueError):
                    pass
            elif isinstance(grid.get("lengths_m"), (list, tuple)) and len(grid["lengths_m"]) == 3:
                try:
                    raw_orig = grid.get("origin_m", grid.get("origin", [0.0, 0.0, 0.0]))
                    origin = [float(v) for v in raw_orig]
                    lengths = [float(v) for v in grid["lengths_m"]]
                    if dom is None:
                        dom = [
                            origin[0], origin[1], origin[2],
                            origin[0] + lengths[0], origin[1] + lengths[1], origin[2] + lengths[2],
                        ]
                    if root_dx is None and isinstance(grid.get("cells"), (list, tuple)) and len(grid["cells"]) == 3:
                        root_dx = [lengths[i] / max(int(grid["cells"][i]), 1) for i in range(3)]
                except (TypeError, ValueError):
                    pass
        if lvl == 0 and grid.get("kind") == "octree":
            try:
                lvl = max(0, int(grid.get("max_level", 1)))
            except (TypeError, ValueError):
                lvl = 1

    if finest_dx is None and root_dx is not None:
        div = float(1 << max(lvl, 0))
        finest_dx = [d / div for d in root_dx]

    return dom, root_dx, finest_dx, lvl


def _resolve_cylinder_endpoints(port: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, float] | None:
    if not (_is_real_num(port.get("radius_m")) and float(port["radius_m"]) > 0.0):
        return None
    r = float(port["radius_m"])
    ca: np.ndarray | None = None
    cb: np.ndarray | None = None
    if (
        isinstance(port.get("center_a_m"), (list, tuple))
        and len(port["center_a_m"]) == 3
        and isinstance(port.get("center_b_m"), (list, tuple))
        and len(port["center_b_m"]) == 3
    ):
        ca = np.asarray([float(v) for v in port["center_a_m"]], dtype=np.float64)
        cb = np.asarray([float(v) for v in port["center_b_m"]], dtype=np.float64)
    elif (
        isinstance(port.get("center_xy_m"), (list, tuple))
        and len(port["center_xy_m"]) == 2
        and isinstance(port.get("z_range_m"), (list, tuple))
        and len(port["z_range_m"]) == 2
    ):
        cx, cy = float(port["center_xy_m"][0]), float(port["center_xy_m"][1])
        z0, z1 = float(port["z_range_m"][0]), float(port["z_range_m"][1])
        ca = np.array([cx, cy, z0], dtype=np.float64)
        cb = np.array([cx, cy, z1], dtype=np.float64)
    elif isinstance(port.get("center_m"), (list, tuple)) and len(port["center_m"]) == 3:
        raw_len = port.get("length_m") if port.get("length_m") is not None else port.get("height_m")
        if _is_real_num(raw_len) and float(raw_len) > 0.0:
            ctr = np.asarray([float(v) for v in port["center_m"]], dtype=np.float64)
            half_l = 0.5 * float(raw_len)
            raw_ax = port.get("normal") if port.get("normal") is not None else port.get("axis", "z")
            if isinstance(raw_ax, str) and raw_ax.strip().lstrip("+-").lower() in ("x", "y", "z"):
                tok = raw_ax.strip().lower()
                ax_arr = np.zeros(3, dtype=np.float64)
                ax_arr["xyz".index(tok.lstrip("+-"))] = -1.0 if tok.startswith("-") else 1.0
            else:
                ax_arr = _unit_vec3(raw_ax, (0.0, 0.0, 1.0))
            ca = ctr - half_l * ax_arr
            cb = ctr + half_l * ax_arr
    if ca is None or cb is None:
        return None
    if float(np.linalg.norm(cb - ca)) <= 1.0e-12:
        return None
    return ca, cb, r


def build_boundary_ports_preview(
    case_data: dict[str, Any],
    domain_bounds_m: list[float] | None = None,
    *,
    root_cell_size_m: list[float] | None = None,
    finest_cell_size_m: list[float] | None = None,
    max_level: int = 0,
) -> list[dict[str, Any]]:
    """Build structured 3D preview meshes, flow-direction arrows, and octree hints for all fluid ports.

    Read the public inlet and outlet definitions
    across top-level ``boundary.{inlets,outlets}[]`` and ``stages[].boundary.{inlets,outlets}[]``.
    """
    if not isinstance(case_data, dict):
        return []

    dom, root_dx, finest_dx, eff_max_level = _infer_domain_and_grid_metrics(
        case_data, domain_bounds_m, root_cell_size_m, finest_cell_size_m, max_level
    )
    if dom is not None:
        dom_ext = [max(dom[i + 3] - dom[i], 0.0) for i in range(3)]
    else:
        dom_ext = [1.0, 1.0, 1.0]
    dom_diag = math.sqrt(sum(e * e for e in dom_ext))
    max_dom_ext = max(dom_ext)
    h_root = max(root_dx) if root_dx else (0.1 * max(max_dom_ext, 1.0e-6))
    h_min = min(finest_dx) if finest_dx else (h_root / float(1 << max(eff_max_level, 0)))

    containers: list[tuple[dict[str, Any], str, int | None]] = []
    top_bnd = case_data.get("boundary")
    if isinstance(top_bnd, dict):
        containers.append((top_bnd, "boundary", None))
    stages = case_data.get("stages")
    if isinstance(stages, list):
        for s_idx, st in enumerate(stages):
            if isinstance(st, dict) and isinstance(st.get("boundary"), dict):
                containers.append((st["boundary"], "stage", s_idx))

    ports_out: list[dict[str, Any]] = []

    for bnd, scope_name, stage_idx in containers:
        for sec_name, role in (("inlets", "inlet"), ("outlets", "outlet")):
            entries = bnd.get(sec_name)
            if not isinstance(entries, list):
                continue
            for idx, port in enumerate(entries):
                if not isinstance(port, dict):
                    continue
                plane = _normalize_plane_name(port.get("plane"))
                raw_shape = _normalize_shape_name(port.get("shape"))

                prefix = f"stage{stage_idx}_" if stage_idx is not None else ""
                port_id = str(port.get("id") or port.get("name") or f"{prefix}{role}_{idx}")
                mode, mode_label, unidir = _format_port_mode_label(role, port)

                raw_atw = port.get("active_time_s")
                if isinstance(raw_atw, (list, tuple)) and len(raw_atw) == 2:
                    t0 = float(raw_atw[0]) if _is_real_num(raw_atw[0]) else 0.0
                    t1 = float(raw_atw[1]) if _is_real_num(raw_atw[1]) else None
                    active_time: list[float | None] = [t0, t1]
                else:
                    active_time = [0.0, None]

                verts: list[list[float]] = []
                tris: list[list[int]] = []
                outlines: list[list[list[float]]] = []
                center_m: list[float] | None = None
                normal_arr: np.ndarray | None = None
                bounds_m: list[float] | None = None
                char_size = 0.0
                area_m2 = 0.0
                placement = "interior_surface"
                shape_tag = raw_shape if raw_shape is not None else "plane_rect"

                if role == "inlet":
                    plane_default_normal: tuple[float, float, float] = (0.0, 0.0, -1.0)
                else:
                    plane_default_normal = (0.0, 0.0, 1.0)
                if plane is not None:
                    n_ax, _t0_ax, _t1_ax, out_sign = _PORT_PLANE_AXES[plane]
                    flow_sign = -out_sign if role == "inlet" else out_sign
                    nv = [0.0, 0.0, 0.0]
                    nv[n_ax] = float(flow_sign)
                    plane_default_normal = (nv[0], nv[1], nv[2])

                vel_raw = port.get("velocity_m_s")
                vel_dir: tuple[float, float, float] | None = None
                if isinstance(vel_raw, (list, tuple)) and len(vel_raw) == 3 and all(_is_real_num(v) for v in vel_raw):
                    vn = math.sqrt(sum(float(v) ** 2 for v in vel_raw))
                    if vn > 1.0e-12:
                        vel_dir = (float(vel_raw[0]) / vn, float(vel_raw[1]) / vn, float(vel_raw[2]) / vn)

                if plane is not None and raw_shape not in _PORT_VOLUME_SHAPES:
                    n_ax, t0_ax, t1_ax, out_sign = _PORT_PLANE_AXES[plane]
                    if dom is None:
                        continue
                    face_coord = dom[n_ax] if out_sign < 0 else dom[n_ax + 3]
                    if port.get("normal") is not None:
                        normal_arr = _unit_vec3(port["normal"], plane_default_normal)
                    elif role == "inlet" and vel_dir is not None:
                        normal_arr = np.asarray(vel_dir, dtype=np.float64)
                    else:
                        normal_arr = np.asarray(plane_default_normal, dtype=np.float64)

                    if isinstance(port.get("bounds_m"), (list, tuple)) and len(port["bounds_m"]) == 6:
                        b = [float(v) for v in port["bounds_m"]]
                        u0 = max(dom[t0_ax], min(b[t0_ax], b[t0_ax + 3]))
                        u1 = min(dom[t0_ax + 3], max(b[t0_ax], b[t0_ax + 3]))
                        v0 = max(dom[t1_ax], min(b[t1_ax], b[t1_ax + 3]))
                        v1 = min(dom[t1_ax + 3], max(b[t1_ax], b[t1_ax + 3]))
                        if u1 <= u0 or v1 <= v0:
                            u0, u1 = min(b[t0_ax], b[t0_ax + 3]), max(b[t0_ax], b[t0_ax + 3])
                            v0, v1 = min(b[t1_ax], b[t1_ax + 3]), max(b[t1_ax], b[t1_ax + 3])
                        corners = []
                        for uu, vv in ((u0, v0), (u1, v0), (u1, v1), (u0, v1)):
                            pt = [0.0, 0.0, 0.0]
                            pt[n_ax] = face_coord
                            pt[t0_ax] = uu
                            pt[t1_ax] = vv
                            corners.append(pt)
                        verts, tris, outlines = _port_quad_mesh(corners)
                        lo = [min(p[k] for p in corners) for k in range(3)]
                        hi = [max(p[k] for p in corners) for k in range(3)]
                        bounds_m = lo + hi
                        center_m = [0.5 * (lo[k] + hi[k]) for k in range(3)]
                        w_span, h_span = max(u1 - u0, 0.0), max(v1 - v0, 0.0)
                        area_m2 = w_span * h_span
                        char_size = min(w_span, h_span)
                        placement = "exterior_window"
                        shape_tag = "rect"
                    elif (
                        isinstance(port.get("center_m"), (list, tuple))
                        and len(port["center_m"]) == 3
                        and _is_real_num(port.get("radius_m"))
                        and float(port["radius_m"]) > 0.0
                    ):
                        c_raw = [float(v) for v in port["center_m"]]
                        c_raw[n_ax] = face_coord
                        r = float(port["radius_m"])
                        u_vec = np.zeros(3, dtype=np.float64)
                        v_vec = np.zeros(3, dtype=np.float64)
                        u_vec[t0_ax] = 1.0
                        v_vec[t1_ax] = 1.0
                        verts, tris, outlines = _port_disk_mesh(np.asarray(c_raw, dtype=np.float64), u_vec, v_vec, r)
                        lo = list(c_raw)
                        hi = list(c_raw)
                        lo[t0_ax] -= r
                        hi[t0_ax] += r
                        lo[t1_ax] -= r
                        hi[t1_ax] += r
                        bounds_m = lo + hi
                        center_m = c_raw
                        area_m2 = math.pi * r * r
                        char_size = min(2.0 * r, math.sqrt(area_m2))
                        placement = "exterior_window"
                        shape_tag = "disk"
                    elif isinstance(port.get("polygon_2d_m"), (list, tuple)) and len(port["polygon_2d_m"]) >= 3:
                        pts2 = [[float(p[0]), float(p[1])] for p in port["polygon_2d_m"]]
                        pts3 = []
                        for p in pts2:
                            q = [0.0, 0.0, 0.0]
                            q[n_ax] = face_coord
                            q[t0_ax] = p[0]
                            q[t1_ax] = p[1]
                            pts3.append(q)
                        verts, tris, outlines = _port_polygon_mesh(pts3)
                        lo = [min(p[k] for p in pts3) for k in range(3)]
                        hi = [max(p[k] for p in pts3) for k in range(3)]
                        bounds_m = lo + hi
                        center_m = [sum(p[k] for p in pts3) / len(pts3) for k in range(3)]
                        area_m2 = _poly2d_shoelace_area(pts2)
                        span_u = hi[t0_ax] - lo[t0_ax]
                        span_v = hi[t1_ax] - lo[t1_ax]
                        char_size = min(span_u, span_v, math.sqrt(max(area_m2, 0.0)))
                        placement = "exterior_window"
                        shape_tag = "polygon_2d"
                    else:
                        u0, u1 = dom[t0_ax], dom[t0_ax + 3]
                        v0, v1 = dom[t1_ax], dom[t1_ax + 3]
                        corners = []
                        for uu, vv in ((u0, v0), (u1, v0), (u1, v1), (u0, v1)):
                            pt = [0.0, 0.0, 0.0]
                            pt[n_ax] = face_coord
                            pt[t0_ax] = uu
                            pt[t1_ax] = vv
                            corners.append(pt)
                        verts, tris, outlines = _port_quad_mesh(corners)
                        lo = [min(p[k] for p in corners) for k in range(3)]
                        hi = [max(p[k] for p in corners) for k in range(3)]
                        bounds_m = lo + hi
                        center_m = [0.5 * (lo[k] + hi[k]) for k in range(3)]
                        w_span, h_span = max(u1 - u0, 0.0), max(v1 - v0, 0.0)
                        area_m2 = w_span * h_span
                        char_size = min(w_span, h_span)
                        placement = "exterior_full"
                        shape_tag = "plane_rect"
                else:
                    eff_shape = raw_shape
                    if eff_shape is None:
                        if isinstance(port.get("bounds_m"), (list, tuple)) and len(port["bounds_m"]) == 6:
                            eff_shape = "rect" if port.get("normal") is not None else "box"
                        elif port.get("center_a_m") is not None and port.get("center_b_m") is not None:
                            eff_shape = "cylinder"
                        elif port.get("center_xy_m") is not None and port.get("z_range_m") is not None:
                            eff_shape = "cylinder"
                        elif port.get("center_m") is not None and (port.get("length_m") is not None or port.get("height_m") is not None) and port.get("radius_m") is not None:
                            eff_shape = "cylinder"
                        elif any(port.get(k) is not None for k in ("vertices_xy_m", "vertices_xz_m", "vertices_yz_m")):
                            eff_shape = "polygon_prism"
                        elif port.get("center_m") is not None and port.get("span_m") is not None:
                            eff_shape = "rect"
                        elif port.get("center_m") is not None and port.get("radius_m") is not None:
                            eff_shape = "disk" if port.get("normal") is not None else "sphere"
                    if eff_shape is None:
                        continue
                    shape_tag = eff_shape
                    fb_norm = vel_dir if vel_dir is not None else plane_default_normal

                    if eff_shape == "disk":
                        if not (
                            isinstance(port.get("center_m"), (list, tuple))
                            and len(port["center_m"]) == 3
                            and _is_real_num(port.get("radius_m"))
                            and float(port["radius_m"]) > 0.0
                        ):
                            continue
                        ctr = np.asarray([float(v) for v in port["center_m"]], dtype=np.float64)
                        r = float(port["radius_m"])
                        normal_arr = _unit_vec3(port.get("normal"), fb_norm)
                        u_vec, v_vec, normal_arr = _basis_from_normal(normal_arr)
                        verts, tris, outlines = _port_disk_mesh(ctr, u_vec, v_vec, r)
                        v_arr = np.asarray(verts, dtype=np.float64)
                        bounds_m = v_arr.min(axis=0).tolist() + v_arr.max(axis=0).tolist()
                        center_m = ctr.tolist()
                        area_m2 = math.pi * r * r
                        char_size = min(2.0 * r, math.sqrt(area_m2))
                        placement = "interior_surface"

                    elif eff_shape == "rect":
                        normal_arr = _unit_vec3(port.get("normal"), fb_norm)
                        u_vec, v_vec, normal_arr = _basis_from_normal(normal_arr)
                        if (
                            isinstance(port.get("center_m"), (list, tuple))
                            and len(port["center_m"]) == 3
                            and isinstance(port.get("span_m"), (list, tuple))
                            and len(port["span_m"]) == 2
                        ):
                            ctr = np.asarray([float(v) for v in port["center_m"]], dtype=np.float64)
                            w_span, h_span = float(port["span_m"][0]), float(port["span_m"][1])
                            if w_span <= 0.0 or h_span <= 0.0:
                                continue
                            hw, hh = 0.5 * w_span, 0.5 * h_span
                            corners = [
                                (ctr - hw * u_vec - hh * v_vec).tolist(),
                                (ctr + hw * u_vec - hh * v_vec).tolist(),
                                (ctr + hw * u_vec + hh * v_vec).tolist(),
                                (ctr - hw * u_vec + hh * v_vec).tolist(),
                            ]
                            verts, tris, outlines = _port_quad_mesh(corners)
                            v_arr = np.asarray(verts, dtype=np.float64)
                            bounds_m = v_arr.min(axis=0).tolist() + v_arr.max(axis=0).tolist()
                            center_m = ctr.tolist()
                            area_m2 = w_span * h_span
                            char_size = min(w_span, h_span)
                        elif isinstance(port.get("bounds_m"), (list, tuple)) and len(port["bounds_m"]) == 6:
                            b = [float(v) for v in port["bounds_m"]]
                            diffs = [max(b[k + 3] - b[k], 0.0) for k in range(3)]
                            thin_ax = int(np.argmin(diffs))
                            t_axes = [k for k in range(3) if k != thin_ax]
                            mid_n = 0.5 * (b[thin_ax] + b[thin_ax + 3])
                            corners = []
                            for uu, vv in (
                                (b[t_axes[0]], b[t_axes[1]]),
                                (b[t_axes[0] + 3], b[t_axes[1]]),
                                (b[t_axes[0] + 3], b[t_axes[1] + 3]),
                                (b[t_axes[0]], b[t_axes[1] + 3]),
                            ):
                                pt = [0.0, 0.0, 0.0]
                                pt[thin_ax] = mid_n
                                pt[t_axes[0]] = uu
                                pt[t_axes[1]] = vv
                                corners.append(pt)
                            verts, tris, outlines = _port_quad_mesh(corners)
                            bounds_m = b
                            center_m = [0.5 * (b[k] + b[k + 3]) for k in range(3)]
                            w_span, h_span = diffs[t_axes[0]], diffs[t_axes[1]]
                            area_m2 = w_span * h_span
                            char_size = min(w_span, h_span)
                        else:
                            continue
                        placement = "interior_surface"

                    elif eff_shape == "box":
                        if not (isinstance(port.get("bounds_m"), (list, tuple)) and len(port["bounds_m"]) == 6):
                            continue
                        b = [float(v) for v in port["bounds_m"]]
                        if b[3] <= b[0] or b[4] <= b[1] or b[5] <= b[2]:
                            continue
                        verts, tris, outlines = _port_box_mesh(b)
                        bounds_m = b
                        center_m = [0.5 * (b[k] + b[k + 3]) for k in range(3)]
                        dx, dy, dz = b[3] - b[0], b[4] - b[1], b[5] - b[2]
                        area_m2 = 2.0 * (dx * dy + dy * dz + dz * dx)
                        char_size = min(dx, dy, dz)
                        normal_arr = _unit_vec3(port.get("normal"), fb_norm)
                        placement = "interior_volume"

                    elif eff_shape == "sphere":
                        if not (
                            isinstance(port.get("center_m"), (list, tuple))
                            and len(port["center_m"]) == 3
                            and _is_real_num(port.get("radius_m"))
                            and float(port["radius_m"]) > 0.0
                        ):
                            continue
                        ctr = np.asarray([float(v) for v in port["center_m"]], dtype=np.float64)
                        r = float(port["radius_m"])
                        verts, tris, outlines = _port_sphere_mesh(ctr, r)
                        bounds_m = [
                            float(ctr[0] - r), float(ctr[1] - r), float(ctr[2] - r),
                            float(ctr[0] + r), float(ctr[1] + r), float(ctr[2] + r),
                        ]
                        center_m = ctr.tolist()
                        area_m2 = 4.0 * math.pi * r * r
                        char_size = 2.0 * r
                        normal_arr = _unit_vec3(port.get("normal"), fb_norm)
                        placement = "interior_volume"

                    elif eff_shape == "cylinder":
                        resolved_cyl = _resolve_cylinder_endpoints(port)
                        if resolved_cyl is None:
                            continue
                        ca, cb, r = resolved_cyl
                        cyl_len = float(np.linalg.norm(cb - ca))
                        verts, tris, outlines = _port_cylinder_mesh(ca, cb, r)
                        v_arr = np.asarray(verts, dtype=np.float64)
                        bounds_m = v_arr.min(axis=0).tolist() + v_arr.max(axis=0).tolist()
                        center_m = (0.5 * (ca + cb)).tolist()
                        area_m2 = 2.0 * math.pi * r * cyl_len + 2.0 * math.pi * r * r
                        char_size = min(2.0 * r, cyl_len)
                        cyl_dir = ((cb - ca) / cyl_len).tolist()
                        cyl_fb = vel_dir if vel_dir is not None else (cyl_dir[0], cyl_dir[1], cyl_dir[2])
                        normal_arr = _unit_vec3(port.get("normal"), cyl_fb)
                        placement = "interior_volume"

                    elif eff_shape == "polygon_prism":
                        prism_match = None
                        for vkey, rkey, ax0, ax1, ax_ext in (
                            ("vertices_xy_m", "z_range_m", 0, 1, 2),
                            ("vertices_xz_m", "y_range_m", 0, 2, 1),
                            ("vertices_yz_m", "x_range_m", 1, 2, 0),
                        ):
                            if (
                                isinstance(port.get(vkey), (list, tuple))
                                and len(port[vkey]) >= 3
                                and isinstance(port.get(rkey), (list, tuple))
                                and len(port[rkey]) == 2
                            ):
                                prism_match = (port[vkey], port[rkey], ax0, ax1, ax_ext)
                                break
                        if prism_match is None:
                            continue
                        raw_v2, raw_rng, ax0, ax1, ax_ext = prism_match
                        r0, r1 = float(raw_rng[0]), float(raw_rng[1])
                        if r1 <= r0:
                            continue
                        pts2 = [[float(p[0]), float(p[1])] for p in raw_v2]
                        verts, tris, outlines = _port_prism_mesh(pts2, r0, r1, ax0, ax1, ax_ext)
                        v_arr = np.asarray(verts, dtype=np.float64)
                        lo_arr = v_arr.min(axis=0)
                        hi_arr = v_arr.max(axis=0)
                        bounds_m = lo_arr.tolist() + hi_arr.tolist()
                        center_m = (0.5 * (lo_arr + hi_arr)).tolist()
                        base_area = _poly2d_shoelace_area(pts2)
                        perim = sum(
                            math.hypot(pts2[(i + 1) % len(pts2)][0] - pts2[i][0], pts2[(i + 1) % len(pts2)][1] - pts2[i][1])
                            for i in range(len(pts2))
                        )
                        height = r1 - r0
                        area_m2 = 2.0 * base_area + perim * height
                        char_size = min(
                            float(hi_arr[ax0] - lo_arr[ax0]),
                            float(hi_arr[ax1] - lo_arr[ax1]),
                            height,
                            math.sqrt(max(base_area, 0.0)),
                        )
                        normal_arr = _unit_vec3(port.get("normal"), fb_norm)
                        placement = "interior_volume"

                if bounds_m is None or center_m is None or normal_arr is None:
                    continue

                if eff_max_level > 0 and char_size > 1.0e-12:
                    ratio = max(1.0, 4.0 * h_root / char_size)
                    rec_level = min(eff_max_level, int(math.ceil(math.log2(ratio))))
                else:
                    rec_level = 0
                h_target = (h_root / float(1 << rec_level)) if rec_level > 0 else h_min
                pad = 1.5 * h_target
                ref_lo = [bounds_m[k] - pad for k in range(3)]
                ref_hi = [bounds_m[k + 3] + pad for k in range(3)]
                if dom is not None:
                    ref_lo = [max(dom[k], ref_lo[k]) for k in range(3)]
                    ref_hi = [min(dom[k + 3], ref_hi[k]) for k in range(3)]
                ref_bounds = ref_lo + ref_hi

                arrow_len = min(max(0.5 * char_size, 0.08 * dom_diag), 0.25 * dom_diag)
                if arrow_len <= 1.0e-12:
                    arrow_len = 0.1 * max(dom_diag, 1.0)
                label_parts = [port_id]
                if plane is not None:
                    label_parts.append(plane)
                label_parts.append(shape_tag)
                ports_out.append(
                    {
                        "id": port_id,
                        "label": f"{role}({', '.join(label_parts)})",
                        "role": role,
                        "scope": scope_name,
                        "stage_index": stage_idx,
                        "index": idx,
                        "placement": placement,
                        "plane": plane,
                        "shape": shape_tag,
                        "mode": mode,
                        "mode_label": mode_label,
                        "unidirectional": unidir,
                        "active_time_s": active_time,
                        "center_m": [float(v) for v in center_m],
                        "normal": [float(normal_arr[0]), float(normal_arr[1]), float(normal_arr[2])],
                        "bounds_m": [float(v) for v in bounds_m],
                        "characteristic_size_m": float(char_size),
                        "area_m2": float(area_m2),
                        "recommended_octree_level": int(rec_level),
                        "refinement_bounds_m": [float(v) for v in ref_bounds],
                        "arrow": {
                            "origin_m": [float(v) for v in center_m],
                            "direction": [float(normal_arr[0]), float(normal_arr[1]), float(normal_arr[2])],
                            "length_m": float(arrow_len),
                        },
                        "mesh": {
                            "vertices": verts,
                            "triangles": tris,
                            "outline_segments": outlines,
                        },
                    }
                )

    return ports_out


def octree_port_refinement_hints(
    case_data: dict[str, Any],
    domain_bounds_m: list[float] | None = None,
    *,
    root_cell_size_m: list[float] | None = None,
    finest_cell_size_m: list[float] | None = None,
    max_level: int = 0,
) -> list[dict[str, Any]]:
    """Return octree port refinement envelopes matching S2 ``check_case_geometry``."""
    ports = build_boundary_ports_preview(
        case_data,
        domain_bounds_m,
        root_cell_size_m=root_cell_size_m,
        finest_cell_size_m=finest_cell_size_m,
        max_level=max_level,
    )
    hints: list[dict[str, Any]] = []
    for p in ports:
        lvl = int(p.get("recommended_octree_level", 0))
        if lvl > 0:
            hints.append(
                {
                    "port_id": p["id"],
                    "role": p["role"],
                    "placement": p["placement"],
                    "shape": p["shape"],
                    "level": lvl,
                    "bounds_m": p["refinement_bounds_m"],
                    "characteristic_size_m": p["characteristic_size_m"],
                }
            )
    return hints


def classify_boundary_ports(
    case_data: dict[str, Any],
    domain_bounds_m: list[float] | None = None,
) -> dict[str, Any]:
    """Classify exterior full-face vs exterior local window vs interior arbitrary ports.

    Ensures exterior faces with only localized window ports are never misclassified as
    full-face open boundaries, while accurately reporting interior ``shape`` ports.
    """
    dom = domain_bounds_m
    if dom is None:
        dom_inferred, _, _, _ = _infer_domain_and_grid_metrics(case_data, None, None, None, 0)
        dom = dom_inferred if dom_inferred is not None else [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]
    ports = build_boundary_ports_preview(case_data, dom)

    full_outlet_planes: list[str] = []
    window_outlet_planes: list[str] = []
    full_inlet_planes: list[str] = []
    window_inlet_planes: list[str] = []
    interior_inlets: list[dict[str, Any]] = []
    interior_outlets: list[dict[str, Any]] = []

    if isinstance(case_data, dict):
        water_cfg = case_data.get("water")
        if isinstance(water_cfg, dict):
            raw_op = water_cfg.get("outlet_planes")
            if isinstance(raw_op, str):
                raw_op = [raw_op]
            if isinstance(raw_op, list):
                for item in raw_op:
                    pn = _normalize_plane_name(item)
                    if pn is not None and pn not in full_outlet_planes:
                        full_outlet_planes.append(pn)

    for p in ports:
        role = p["role"]
        placement = p["placement"]
        plane = p["plane"]
        if placement == "exterior_full" and plane is not None:
            if role == "outlet":
                if plane not in full_outlet_planes:
                    full_outlet_planes.append(plane)
            else:
                if plane not in full_inlet_planes:
                    full_inlet_planes.append(plane)
        elif placement == "exterior_window" and plane is not None:
            if role == "outlet":
                if plane not in window_outlet_planes:
                    window_outlet_planes.append(plane)
            else:
                if plane not in window_inlet_planes:
                    window_inlet_planes.append(plane)
        else:
            if role == "inlet":
                interior_inlets.append(p)
            else:
                interior_outlets.append(p)

    # If a plane is already full-face open, remove it from window-only lists
    window_outlet_only = [pl for pl in window_outlet_planes if pl not in full_outlet_planes]
    window_inlet_only = [pl for pl in window_inlet_planes if pl not in full_inlet_planes]

    return {
        "ports": ports,
        "full_outlet_planes": full_outlet_planes,
        "window_outlet_planes": window_outlet_only,
        "full_inlet_planes": full_inlet_planes,
        "window_inlet_planes": window_inlet_only,
        "interior_inlets": interior_inlets,
        "interior_outlets": interior_outlets,
    }


_BOX_CORNER_BITS = np.array(
    [[(c >> 0) & 1, (c >> 1) & 1, (c >> 2) & 1] for c in range(8)],
    dtype=np.float64,
)


def _segment_aabb_dist_sq(
    ca: np.ndarray,
    cb: np.ndarray,
    lo: np.ndarray,
    hi: np.ndarray,
) -> np.ndarray:
    """Squared distance from line segment [ca, cb] to vectorized AABBs [lo, hi] (M, 3)."""
    ab = cb - ca
    ab2 = float(np.dot(ab, ab))
    mid = 0.5 * (lo + hi)
    if ab2 <= 1.0e-30:
        clamped = np.clip(ca[None, :], lo, hi)
        return np.sum((ca[None, :] - clamped) ** 2, axis=1)
    # Sample closest parameter from box center + 5 axial checkpoints for exact thin-tube capture
    t_mid = np.clip(((mid - ca[None, :]) @ ab) / ab2, 0.0, 1.0)
    best = np.full(len(lo), np.inf, dtype=np.float64)
    for alpha in (0.0, 0.25, 0.5, 0.75, 1.0):
        pt = ca + alpha * ab
        clamped = np.clip(pt[None, :], lo, hi)
        best = np.minimum(best, np.sum((pt[None, :] - clamped) ** 2, axis=1))
    pts_t = ca[None, :] + t_mid[:, None] * ab[None, :]
    clamped_t = np.clip(pts_t, lo, hi)
    best = np.minimum(best, np.sum((pts_t - clamped_t) ** 2, axis=1))
    # Re-project clamped_t back onto segment for oblique diagonals
    t_re = np.clip(((clamped_t - ca[None, :]) @ ab) / ab2, 0.0, 1.0)
    pts_re = ca[None, :] + t_re[:, None] * ab[None, :]
    clamped_re = np.clip(pts_re, lo, hi)
    best = np.minimum(best, np.sum((pts_re - clamped_re) ** 2, axis=1))
    return best


def mark_octree_port_leaves(
    lower_m: np.ndarray,
    size_m: np.ndarray,
    levels: np.ndarray,
    depth: int,
    max_level: int,
    case_data: dict[str, Any],
    domain_lo: np.ndarray,
    domain_hi: np.ndarray,
    root_cell_size_m: list[float],
) -> np.ndarray:
    """Mark octree leaves at ``level == depth`` requiring refinement for fluid ports."""
    nleaf = len(lower_m)
    out = np.zeros(nleaf, dtype=bool)
    if max_level <= 0 or depth >= max_level:
        return out
    dom = [
        float(domain_lo[0]), float(domain_lo[1]), float(domain_lo[2]),
        float(domain_hi[0]), float(domain_hi[1]), float(domain_hi[2]),
    ]
    finest_dx = [d / float(1 << max_level) for d in root_cell_size_m]
    ports = build_boundary_ports_preview(
        case_data,
        dom,
        root_cell_size_m=root_cell_size_m,
        finest_cell_size_m=finest_dx,
        max_level=max_level,
    )
    if not ports:
        return out

    eligible_idx = np.flatnonzero(levels == depth)
    if not eligible_idx.size:
        return out

    lo_all = lower_m[eligible_idx]
    sz_all = size_m[eligible_idx]
    hi_all = lo_all + sz_all
    h_root = max(root_cell_size_m) if root_cell_size_m else 1.0

    # Locate raw port dicts to evaluate exact geometry for oblique disks / cylinders
    raw_lookup: dict[tuple[str, int | None, str, int], dict[str, Any]] = {}
    top_bnd = case_data.get("boundary")
    if isinstance(top_bnd, dict):
        for sec, rname in (("inlets", "inlet"), ("outlets", "outlet")):
            arr = top_bnd.get(sec)
            if isinstance(arr, list):
                for i_p, raw_p in enumerate(arr):
                    if isinstance(raw_p, dict):
                        raw_lookup[("boundary", None, rname, i_p)] = raw_p
    stages = case_data.get("stages")
    if isinstance(stages, list):
        for s_i, st in enumerate(stages):
            if isinstance(st, dict) and isinstance(st.get("boundary"), dict):
                sb = st["boundary"]
                for sec, rname in (("inlets", "inlet"), ("outlets", "outlet")):
                    arr = sb.get(sec)
                    if isinstance(arr, list):
                        for i_p, raw_p in enumerate(arr):
                            if isinstance(raw_p, dict):
                                raw_lookup[("stage", s_i, rname, i_p)] = raw_p

    sub_mark = np.zeros(len(eligible_idx), dtype=bool)

    for p in ports:
        rec_lvl = int(p["recommended_octree_level"])
        if rec_lvl <= depth:
            continue
        # Only refine full-face exterior planes if explicitly under-resolved (<4 root cells across)
        h_target = h_root / float(1 << rec_lvl)
        pad = 1.5 * h_target
        ref_b = np.asarray(p["refinement_bounds_m"], dtype=np.float64)
        broad = np.all(
            (hi_all >= ref_b[None, :3] - 1.0e-12) & (lo_all <= ref_b[None, 3:] + 1.0e-12),
            axis=1,
        )
        cand = np.flatnonzero(broad)
        if not cand.size:
            continue

        shape_tag = p["shape"]
        placement = p["placement"]
        c_lo = lo_all[cand]
        c_hi = hi_all[cand]
        c_sz = sz_all[cand]
        raw_p = raw_lookup.get((p["scope"], p["stage_index"], p["role"], p["index"]), {})

        if placement in ("exterior_window", "exterior_full") or shape_tag in ("box", "polygon_prism"):
            sub_mark[cand] = True
        elif shape_tag == "sphere":
            ctr = np.asarray(p["center_m"], dtype=np.float64)
            r = 0.5 * float(p["characteristic_size_m"])
            clamped = np.clip(ctr[None, :], c_lo, c_hi)
            hit = np.sum((ctr[None, :] - clamped) ** 2, axis=1) <= (r + pad) ** 2
            sub_mark[cand[hit]] = True
        elif shape_tag == "disk":
            ctr = np.asarray(p["center_m"], dtype=np.float64)
            n_vec = np.asarray(p["normal"], dtype=np.float64)
            r = float(raw_p.get("radius_m", 0.5 * float(p["characteristic_size_m"])))
            corners = c_lo[:, None, :] + c_sz[:, None, :] * _BOX_CORNER_BITS[None, :, :]
            signed_d = np.einsum("mki,i->mk", corners - ctr[None, None, :], n_vec)
            plane_hit = (np.min(signed_d, axis=1) <= pad) & (np.max(signed_d, axis=1) >= -pad)
            clamped = np.clip(ctr[None, :], c_lo, c_hi)
            rad_hit = np.sum((ctr[None, :] - clamped) ** 2, axis=1) <= (r + pad) ** 2
            sub_mark[cand[plane_hit & rad_hit]] = True
        elif shape_tag == "cylinder":
            resolved_cyl = _resolve_cylinder_endpoints(raw_p)
            if resolved_cyl is not None:
                ca, cb, r = resolved_cyl
                d2 = _segment_aabb_dist_sq(ca, cb, c_lo, c_hi)
                sub_mark[cand[d2 <= (r + pad) ** 2]] = True
            else:
                sub_mark[cand] = True
        elif shape_tag == "rect" and placement == "interior_surface":
            if isinstance(raw_p.get("span_m"), (list, tuple)) and len(raw_p["span_m"]) == 2:
                ctr = np.asarray(p["center_m"], dtype=np.float64)
                n_vec = np.asarray(p["normal"], dtype=np.float64)
                u_vec, v_vec, n_hat = _basis_from_normal(n_vec)
                hw = 0.5 * float(raw_p["span_m"][0]) + pad
                hh = 0.5 * float(raw_p["span_m"][1]) + pad
                corners = c_lo[:, None, :] + c_sz[:, None, :] * _BOX_CORNER_BITS[None, :, :]
                rel = corners - ctr[None, None, :]
                pu = np.einsum("mki,i->mk", rel, u_vec)
                pv = np.einsum("mki,i->mk", rel, v_vec)
                pn = np.einsum("mki,i->mk", rel, n_hat)
                hit = (
                    (np.min(pu, axis=1) <= hw) & (np.max(pu, axis=1) >= -hw)
                    & (np.min(pv, axis=1) <= hh) & (np.max(pv, axis=1) >= -hh)
                    & (np.min(pn, axis=1) <= pad) & (np.max(pn, axis=1) >= -pad)
                )
                sub_mark[cand[hit]] = True
            else:
                sub_mark[cand] = True
        else:
            sub_mark[cand] = True

    out[eligible_idx[sub_mark]] = True
    return out
