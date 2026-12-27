"""Composable rigid-continuum normal & tangential contact force extraction engine."""
from __future__ import annotations

import csv
import json
import math
import re
from pathlib import Path
from uuid import uuid4

import numpy as np

from .errors import CadError
from .result_preview import _apply_rigid_pose, _find_static_topology

MAX_CONTACT_BINS = 256
_SAFE_SLUG = re.compile(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+")


def _slug(text: str, fallback: str = "query") -> str:
    cleaned = _SAFE_SLUG.sub("_", (text or "").strip()).strip("_")
    return cleaned[:48] if cleaned else fallback


def _resolve_run_and_output_dir(workspace: Path, source_path: str | None) -> tuple[Path, Path]:
    root = workspace.resolve()
    if source_path:
        candidate = Path(source_path)
        target = (root / candidate).resolve() if not candidate.is_absolute() else candidate.resolve()
        if not target.exists():
            raise CadError("file_not_found", f"Result path does not exist: {source_path}")
    else:
        # Auto-discover latest result.json in results/ or latest run in runs/
        candidates: list[Path] = []
        results_dir = root / "results"
        if results_dir.is_dir():
            candidates.extend(results_dir.glob("*/result.json"))
        runs_dir = root / "runs"
        if runs_dir.is_dir():
            candidates.extend(p for p in runs_dir.iterdir() if p.is_dir() and (p / "output").is_dir())
        if not candidates:
            raise CadError("file_not_found", "No simulation results found in workspace.")
        target = max(candidates, key=lambda p: p.stat().st_mtime_ns)

    if target.is_file() and target.name == "result.json":
        meta = json.loads(target.read_text("utf-8"))
        src_run = meta.get("source_run_dir")
        if isinstance(src_run, str) and src_run:
            run_dir = Path(src_run).resolve()
            out_dir = run_dir / "output" if (run_dir / "output").is_dir() else run_dir
            return run_dir, out_dir
        target = target.parent

    if target.is_dir():
        if (target / "result.json").is_file():
            meta = json.loads((target / "result.json").read_text("utf-8"))
            src_run = meta.get("source_run_dir")
            if isinstance(src_run, str) and src_run:
                run_dir = Path(src_run).resolve()
                out_dir = run_dir / "output" if (run_dir / "output").is_dir() else run_dir
                return run_dir, out_dir
        if (target / "output").is_dir():
            return target, target / "output"
        if target.name.startswith(("step_", "step-")) and target.parent.is_dir():
            out_dir = target.parent.parent if target.parent.name == "snapshots" else target.parent
            return out_dir.parent, out_dir
        if target.name == "snapshots" and target.parent.is_dir():
            return target.parent.parent, target.parent
        return target, target

    if target.is_file() and target.suffix.lower() == ".npz":
        step_or_out = target.parent
        if step_or_out.name.startswith(("step_", "step-")):
            out_dir = step_or_out.parent.parent if step_or_out.parent.name == "snapshots" else step_or_out.parent
            return out_dir.parent, out_dir
        return step_or_out.parent, step_or_out

    raise CadError("invalid_parameter", f"Unsupported contact query source: {source_path}")


def _discover_step_dirs(output_dir: Path) -> list[tuple[int, Path]]:
    search_roots = []
    if (output_dir / "snapshots").is_dir():
        search_roots.append(output_dir / "snapshots")
    if output_dir.is_dir():
        search_roots.append(output_dir)
    seen_steps: dict[int, Path] = {}
    for root in search_roots:
        for child in root.iterdir():
            if child.is_dir() and child.name.startswith(("step_", "step-")):
                suffix = child.name[5:]
                if suffix.isdigit() and ((child / "rigid_state.npz").is_file() or (child / "contact_state.npz").is_file()):
                    idx = int(suffix)
                    if idx not in seen_steps:
                        seen_steps[idx] = child
    return sorted(seen_steps.items(), key=lambda item: item[0])


def _load_face_groups_map(
    workspace: Path,
    run_dir: Path,
    request: dict,
    body_names: list[str],
    triangles: np.ndarray,
    triangle_body_index: np.ndarray,
) -> tuple[np.ndarray | None, dict[tuple[int, int], dict]]:
    """Return (global_triangle_face_ids, {(body_idx, face_id): meta_dict})."""
    n_tris = len(triangles)
    meta_map: dict[tuple[int, int], dict] = {}
    explicit_meta = request.get("face_meta_path")

    meta_files: list[Path] = []
    if isinstance(explicit_meta, str) and explicit_meta:
        p = (workspace / explicit_meta).resolve() if not Path(explicit_meta).is_absolute() else Path(explicit_meta).resolve()
        if p.is_file():
            meta_files.append(p)

    def _mtime_desc(p: Path) -> int:
        try:
            return p.stat().st_mtime_ns
        except OSError:
            return 0

    for search_dir in (run_dir, workspace / "inputs"):
        if search_dir.is_dir():
            found = list(search_dir.rglob("rigid_surface.meta.json"))
            found.sort(key=_mtime_desc, reverse=True)
            meta_files.extend(found)

    parsed_metas: list[tuple[Path, dict]] = []
    seen: set[Path] = set()
    for mf in meta_files:
        mf_res = mf.resolve()
        if mf_res in seen:
            continue
        seen.add(mf_res)
        try:
            data = json.loads(mf_res.read_text("utf-8"))
            if isinstance(data, dict) and isinstance(data.get("face_groups"), list):
                parsed_metas.append((mf_res, data))
        except Exception:
            continue

    # Match per-body triangle counts to rigid_surface.npz + rigid_surface.meta.json if global face_ids not in static_topology
    assembled_face_ids = np.full(n_tris, -1, dtype=np.int32)
    matched_any = False
    for b_idx in range(len(body_names)):
        b_mask = triangle_body_index == b_idx
        b_tri_count = int(b_mask.sum())
        if b_tri_count == 0:
            continue
        b_name = str(body_names[b_idx]).strip().lower()
        chosen = None
        for mf_path, mdata in parsed_metas:
            if mdata.get("triangle_count") != b_tri_count:
                continue
            cand_names = {
                str(mdata.get(k) or "").strip().lower()
                for k in ("body_name", "part_name", "label", "name")
            }
            if b_name and b_name in cand_names:
                chosen = (mf_path, mdata)
                break
            if chosen is None:
                chosen = (mf_path, mdata)
        if chosen is None:
            continue
        mf_path, mdata = chosen
        for fg in mdata["face_groups"]:
            if isinstance(fg, dict) and type(fg.get("face_id")) is int:
                meta_map[(b_idx, int(fg["face_id"]))] = fg
        sibling_npz = mf_path.with_name("rigid_surface.npz")
        if sibling_npz.is_file():
            try:
                with np.load(sibling_npz, allow_pickle=False) as zf:
                    if "face_ids" in zf.files and len(zf["face_ids"]) == b_tri_count:
                        assembled_face_ids[b_mask] = np.asarray(zf["face_ids"], dtype=np.int32)
                        matched_any = True
            except Exception:
                pass

    return (assembled_face_ids if matched_any else None), meta_map


def _decode_names(raw) -> list[str]:
    if raw is None:
        return []
    arr = np.asarray(raw)
    if arr.ndim == 0:
        return [str(arr.item())]
    out = []
    for item in arr.tolist():
        if isinstance(item, bytes):
            out.append(item.decode("utf-8", errors="replace"))
        else:
            out.append(str(item))
    return out


def _load_step_contact_snapshot(
    step_idx: int,
    step_dir: Path,
    static_topo: dict[str, np.ndarray],
    phase: str,
) -> dict:
    arrays: dict[str, np.ndarray] = {}
    for fname in ("rigid_state.npz", "contact_state.npz"):
        fpath = step_dir / fname
        if fpath.is_file():
            with np.load(fpath, allow_pickle=False) as zf:
                for key in zf.files:
                    if key not in arrays or fname == "contact_state.npz":
                        arrays[key] = zf[key]

    t_key = "time_s" if "time_s" in arrays else ("time" if "time" in arrays else None)
    time_s = float(np.asarray(arrays[t_key]).reshape(-1)[0]) if t_key and np.asarray(arrays[t_key]).size else float(step_idx)
    actual_step = int(np.asarray(arrays["step"]).reshape(-1)[0]) if "step" in arrays and np.asarray(arrays["step"]).size else step_idx

    triangles = arrays.get("triangles")
    if triangles is None:
        triangles = static_topo.get("rigid_triangles", static_topo.get("triangles"))
    if triangles is None:
        raise CadError("unsupported_result", f"Missing rigid triangles in {step_dir.name} and static_topology.npz.")
    triangles = np.asarray(triangles, dtype=np.int32)
    n_tris = len(triangles)

    coords = None
    for ck in ("coordinates", "positions", "vertices", "points"):
        if ck in arrays:
            coords = np.asarray(arrays[ck], dtype=np.float64)
            break
    verts_local = arrays.get("vertices_local", static_topo.get("rigid_vertices_local", static_topo.get("vertices_local")))
    p_body_idx = arrays.get("point_body_index", arrays.get("body_index", static_topo.get("rigid_point_body_index", static_topo.get("point_body_index", static_topo.get("body_index")))))
    if coords is None:
        if verts_local is None:
            raise CadError("unsupported_result", f"Missing rigid vertex coordinates in {step_dir.name}.")
        coords = _apply_rigid_pose(np.asarray(verts_local, dtype=np.float64), p_body_idx, arrays)

    n_verts = len(coords)
    tri_body = arrays.get("triangle_body_index", static_topo.get("rigid_triangle_body_index", static_topo.get("triangle_body_index")))
    if tri_body is None:
        if p_body_idx is not None and len(p_body_idx) == n_verts:
            tri_body = np.asarray(p_body_idx, dtype=np.int32)[triangles[:, 0]]
        else:
            tri_body = np.zeros(n_tris, dtype=np.int32)
    else:
        tri_body = np.asarray(tri_body, dtype=np.int32)

    raw_names = arrays.get("body_names", static_topo.get("rigid_body_names", static_topo.get("body_names")))
    body_names = _decode_names(raw_names)
    max_body = int(tri_body.max()) + 1 if len(tri_body) else 1
    while len(body_names) < max_body:
        body_names.append(f"rigid_{len(body_names)}")

    face_ids = arrays.get("face_ids", static_topo.get("rigid_face_ids", static_topo.get("face_ids")))
    if face_ids is not None:
        face_ids = np.asarray(face_ids, dtype=np.int32)
        if len(face_ids) != n_tris:
            face_ids = None

    tri_pts = coords[triangles]  # (F, 3, 3)
    cross_vec = np.cross(tri_pts[:, 1] - tri_pts[:, 0], tri_pts[:, 2] - tri_pts[:, 0])
    areas = 0.5 * np.linalg.norm(cross_vec, axis=1)
    normals = cross_vec / np.maximum(2.0 * areas[:, None], 1e-30)
    centroids = tri_pts.mean(axis=1)

    if verts_local is not None and len(verts_local) == n_verts:
        local_centroids = np.asarray(verts_local, dtype=np.float64)[triangles].mean(axis=1)
    else:
        local_centroids = centroids

    # Resolve normal & tangential forces on each triangle (F_r, 3) in Newtons
    if phase == "solid":
        prefix_candidates: list[str] = ["solid_contact_"]
    elif phase == "fluid":
        prefix_candidates = ["fluid_contact_", "water_contact_"]
    elif phase == "rigid":
        prefix_candidates = ["rigid_contact_"]
    else:
        prefix_candidates = ["contact_", ""]

    def _pick(suffixes: tuple[str, ...]) -> np.ndarray | None:
        for pfx in prefix_candidates:
            for sfx in suffixes:
                k = f"{pfx}{sfx}" if pfx else sfx
                if k in arrays:
                    return np.asarray(arrays[k], dtype=np.float64)
        # Fallback for solid/fluid when only unprefixed contact_* exists and user requested total or single-phase
        if phase == "total":
            for sfx in suffixes:
                if sfx in arrays:
                    return np.asarray(arrays[sfx], dtype=np.float64)
        return None

    fn_vec = _pick(("normal_force", "fn"))
    ft_vec = _pick(("tangent_force", "tangential_force", "ft"))
    tn_raw = _pick(("normal_traction_pa", "normal_traction", "normal_pressure_pa"))
    tt_raw = _pick(("tangent_traction_pa", "tangential_traction_pa", "tangent_traction"))
    f_total_raw = _pick(("force", "contact_force"))
    t_total_raw = _pick(("traction_pa", "contact_traction_pa", "traction"))

    def _vertex_to_tri(arr: np.ndarray, is_force: bool) -> np.ndarray:
        if len(arr) == n_tris:
            return arr
        if len(arr) == n_verts:
            if is_force:
                # Conservatively split each vertex nodal force across its incident triangles weighted by triangle area
                v_area = np.zeros(n_verts, dtype=np.float64)
                for c in range(3):
                    np.add.at(v_area, triangles[:, c], areas)
                inv_va = np.where(v_area > 1e-30, 1.0 / np.maximum(v_area, 1e-30), 0.0)
                if arr.ndim == 1:
                    share = arr[triangles].sum(axis=1)
                    w = inv_va[triangles].sum(axis=1) / 3.0
                    return areas * (arr[triangles] * inv_va[triangles]).sum(axis=1)
                return areas[:, None] * (arr[triangles] * inv_va[triangles, None]).sum(axis=1)
            return arr[triangles].mean(axis=1)
        raise CadError("unsupported_result", f"Contact array length {len(arr)} matches neither triangles ({n_tris}) nor vertices ({n_verts}).")

    if fn_vec is not None and ft_vec is not None:
        fn_tri = _vertex_to_tri(fn_vec, is_force=True)
        ft_tri = _vertex_to_tri(ft_vec, is_force=True)
    elif tn_raw is not None and tt_raw is not None:
        tn_tri = _vertex_to_tri(tn_raw, is_force=False)
        tt_tri = _vertex_to_tri(tt_raw, is_force=False)
        if tn_tri.ndim == 2 and tn_tri.shape[1] == 3:
            fn_tri = tn_tri * areas[:, None]
        else:
            # Compressive normal pressure p_n > 0 pushes inward (-normal) on rigid body
            fn_tri = -(tn_tri.reshape(-1)[:, None] * areas[:, None]) * normals
        if tt_tri.ndim == 2 and tt_tri.shape[1] == 3:
            # Remove any tiny normal leakage from tangent traction vector
            tt_clean = tt_tri - np.sum(tt_tri * normals, axis=1, keepdims=True) * normals
            ft_tri = tt_clean * areas[:, None]
        else:
            raise CadError("unsupported_result", "Tangential traction must be a 3-component vector per triangle/vertex to preserve direction.")
    elif f_total_raw is not None:
        ftot = _vertex_to_tri(f_total_raw, is_force=True)
        fn_proj = np.sum(ftot * normals, axis=1, keepdims=True) * normals
        fn_tri = fn_proj
        ft_tri = ftot - fn_proj
    elif t_total_raw is not None:
        ttot = _vertex_to_tri(t_total_raw, is_force=False)
        ftot = ttot * areas[:, None]
        fn_proj = np.sum(ftot * normals, axis=1, keepdims=True) * normals
        fn_tri = fn_proj
        ft_tri = ftot - fn_proj
    else:
        raise CadError(
            "missing_contact_fields",
            f"Step {step_dir.name} does not contain per-triangle/vertex contact force or traction arrays.",
        )

    # Signed compressive normal traction (Pa): positive when continuum pushes inward against outward normal
    fn_dot_n = np.sum(fn_tri * normals, axis=1)
    tn_pa = -fn_dot_n / np.maximum(areas, 1e-30)
    fn_mag = np.linalg.norm(fn_tri, axis=1)
    ft_mag = np.linalg.norm(ft_tri, axis=1)
    tt_pa = ft_mag / np.maximum(areas, 1e-30)

    body_centers: dict[int, np.ndarray] = {}
    if "body_poses" in arrays:
        poses = np.asarray(arrays["body_poses"], dtype=np.float64)
        for bi in range(min(len(poses), len(body_names))):
            body_centers[bi] = poses[bi, :3]
    elif "body_positions" in arrays:
        bpos = np.asarray(arrays["body_positions"], dtype=np.float64)
        for bi in range(min(len(bpos), len(body_names))):
            body_centers[bi] = bpos[bi, :3]
    for bi in range(len(body_names)):
        if bi not in body_centers:
            bmask = tri_body == bi
            if np.any(bmask):
                ba = areas[bmask]
                body_centers[bi] = (centroids[bmask] * ba[:, None]).sum(axis=0) / max(float(ba.sum()), 1e-30)
            else:
                body_centers[bi] = np.zeros(3, dtype=np.float64)

    return {
        "step": actual_step,
        "time_s": time_s,
        "triangles": triangles,
        "coordinates": coords,
        "areas": areas,
        "normals": normals,
        "centroids": centroids,
        "local_centroids": local_centroids,
        "triangle_body_index": tri_body,
        "body_names": body_names,
        "body_centers": body_centers,
        "face_ids": face_ids,
        "fn_vec": fn_tri,
        "ft_vec": ft_tri,
        "fn_mag": fn_mag,
        "ft_mag": ft_mag,
        "tn_pa": tn_pa,
        "tt_pa": tt_pa,
    }


def _build_triangle_mask(
    snap: dict,
    request: dict,
    global_face_ids: np.ndarray | None,
    meta_map: dict[tuple[int, int], dict],
) -> tuple[np.ndarray, np.ndarray | None]:
    n_tris = len(snap["triangles"])
    mask = np.ones(n_tris, dtype=bool)
    tri_body = snap["triangle_body_index"]
    body_names = snap["body_names"]
    face_ids = snap["face_ids"] if snap["face_ids"] is not None else global_face_ids

    bodies_filter = request.get("bodies")
    if bodies_filter is not None:
        if not isinstance(bodies_filter, list) or not bodies_filter:
            raise CadError("invalid_parameter", "bodies filter must be a non-empty list of body names or indices.")
        allowed_b: set[int] = set()
        for item in bodies_filter:
            if type(item) is int:
                allowed_b.add(item)
            elif isinstance(item, str):
                for idx, bname in enumerate(body_names):
                    if bname == item:
                        allowed_b.add(idx)
        if not allowed_b:
            raise CadError("invalid_parameter", f"Requested bodies {bodies_filter} not found in available rigid bodies {body_names}.")
        mask &= np.isin(tri_body, list(allowed_b))

    face_filter = request.get("face_ids")
    if face_filter is not None:
        if not isinstance(face_filter, list) or not face_filter or not all(type(x) is int for x in face_filter):
            raise CadError("invalid_parameter", "face_ids filter must be a non-empty list of integers.")
        if face_ids is None:
            raise CadError("invalid_parameter", "face_ids metadata is not available for this result.")
        mask &= np.isin(face_ids, face_filter)

    part_filter = request.get("part_labels")
    if part_filter is not None:
        if not isinstance(part_filter, list) or not part_filter or not all(isinstance(x, str) and x for x in part_filter):
            raise CadError("invalid_parameter", "part_labels filter must be a non-empty list of CAD part labels or IDs.")
        if face_ids is None or not meta_map:
            raise CadError("invalid_parameter", "CAD sub-part face metadata (rigid_surface.meta.json) is not available for part_labels filtering.")
        wanted = set(part_filter)
        part_mask = np.zeros(n_tris, dtype=bool)
        for (b_idx, fid), m in meta_map.items():
            if m.get("part_label") in wanted or m.get("part_id") in wanted:
                part_mask |= (tri_body == b_idx) & (face_ids == fid)
        mask &= part_mask

    box_m = request.get("box_m")
    if box_m is not None:
        if not isinstance(box_m, list) or len(box_m) != 6 or any(type(v) not in (int, float) for v in box_m):
            raise CadError("invalid_parameter", "box_m must be [xmin, ymin, zmin, xmax, ymax, zmax] in meters.")
        pts = snap["local_centroids"] if request.get("box_frame") == "local" else snap["centroids"]
        bmin = np.asarray(box_m[:3], dtype=np.float64)
        bmax = np.asarray(box_m[3:], dtype=np.float64)
        mask &= np.all((pts >= bmin) & (pts <= bmax), axis=1)

    normal_filter = request.get("normal_filter")
    if normal_filter is not None:
        if not isinstance(normal_filter, dict) or not isinstance(normal_filter.get("direction"), list) or len(normal_filter["direction"]) != 3:
            raise CadError("invalid_parameter", "normal_filter requires {'direction': [nx, ny, nz], 'max_angle_deg'?: number}.")
        d = np.asarray(normal_filter["direction"], dtype=np.float64)
        d_norm = float(np.linalg.norm(d))
        if d_norm <= 1e-12:
            raise CadError("invalid_parameter", "normal_filter.direction must be non-zero.")
        d /= d_norm
        max_angle = float(normal_filter.get("max_angle_deg", 30.0))
        cos_thresh = math.cos(math.radians(max(0.0, min(180.0, max_angle))))
        dots = snap["normals"] @ d
        mask &= dots >= cos_thresh

    return mask, face_ids


def _aggregate_patch(snap: dict, idx: np.ndarray, moment_origin: np.ndarray) -> dict:
    if len(idx) == 0:
        return {
            "triangle_count": 0,
            "surface_area_m2": 0.0,
            "active_contact_area_m2": 0.0,
            "fn_x_n": 0.0, "fn_y_n": 0.0, "fn_z_n": 0.0,
            "fn_resultant_mag_n": 0.0,
            "fn_surface_integral_n": 0.0,
            "ft_x_n": 0.0, "ft_y_n": 0.0, "ft_z_n": 0.0,
            "ft_resultant_mag_n": 0.0,
            "ft_surface_integral_n": 0.0,
            "f_total_x_n": 0.0, "f_total_y_n": 0.0, "f_total_z_n": 0.0,
            "f_total_mag_n": 0.0,
            "moment_n_x_nm": 0.0, "moment_n_y_nm": 0.0, "moment_n_z_nm": 0.0,
            "moment_t_x_nm": 0.0, "moment_t_y_nm": 0.0, "moment_t_z_nm": 0.0,
            "moment_total_x_nm": 0.0, "moment_total_y_nm": 0.0, "moment_total_z_nm": 0.0,
            "mean_normal_traction_pa": 0.0,
            "mean_tangent_traction_pa": 0.0,
            "peak_normal_traction_pa": 0.0,
            "peak_tangent_traction_pa": 0.0,
        }
    areas = snap["areas"][idx]
    fn_v = snap["fn_vec"][idx]
    ft_v = snap["ft_vec"][idx]
    fn_m = snap["fn_mag"][idx]
    ft_m = snap["ft_mag"][idx]
    tn_pa = snap["tn_pa"][idx]
    tt_pa = snap["tt_pa"][idx]
    arms = snap["centroids"][idx] - moment_origin[None, :]

    tot_area = float(areas.sum())
    active = (fn_m + ft_m) > (1e-6 * np.maximum(areas, 1e-30))
    active_area = float(areas[active].sum()) if np.any(active) else 0.0

    fn_sum = fn_v.sum(axis=0)
    ft_sum = ft_v.sum(axis=0)
    ftot_sum = fn_sum + ft_sum
    fn_surf = float(fn_m.sum())
    ft_surf = float(ft_m.sum())

    mn_sum = np.cross(arms, fn_v).sum(axis=0)
    mt_sum = np.cross(arms, ft_v).sum(axis=0)
    mtot_sum = mn_sum + mt_sum

    return {
        "triangle_count": int(len(idx)),
        "surface_area_m2": tot_area,
        "active_contact_area_m2": active_area,
        "fn_x_n": float(fn_sum[0]),
        "fn_y_n": float(fn_sum[1]),
        "fn_z_n": float(fn_sum[2]),
        "fn_resultant_mag_n": float(np.linalg.norm(fn_sum)),
        "fn_surface_integral_n": fn_surf,
        "ft_x_n": float(ft_sum[0]),
        "ft_y_n": float(ft_sum[1]),
        "ft_z_n": float(ft_sum[2]),
        "ft_resultant_mag_n": float(np.linalg.norm(ft_sum)),
        "ft_surface_integral_n": ft_surf,
        "f_total_x_n": float(ftot_sum[0]),
        "f_total_y_n": float(ftot_sum[1]),
        "f_total_z_n": float(ftot_sum[2]),
        "f_total_mag_n": float(np.linalg.norm(ftot_sum)),
        "moment_n_x_nm": float(mn_sum[0]),
        "moment_n_y_nm": float(mn_sum[1]),
        "moment_n_z_nm": float(mn_sum[2]),
        "moment_t_x_nm": float(mt_sum[0]),
        "moment_t_y_nm": float(mt_sum[1]),
        "moment_t_z_nm": float(mt_sum[2]),
        "moment_total_x_nm": float(mtot_sum[0]),
        "moment_total_y_nm": float(mtot_sum[1]),
        "moment_total_z_nm": float(mtot_sum[2]),
        "mean_normal_traction_pa": fn_surf / max(tot_area, 1e-30),
        "mean_tangent_traction_pa": ft_surf / max(tot_area, 1e-30),
        "peak_normal_traction_pa": float(np.max(np.abs(tn_pa))),
        "peak_tangent_traction_pa": float(np.max(tt_pa)),
    }


def _write_csv(workspace: Path, slug_prefix: str, fieldnames: list[str], rows: list[dict]) -> str:
    out_dir = workspace.resolve() / "results" / "contact_queries"
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"{_slug(slug_prefix)}_{uuid4().hex[:8]}.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in fieldnames})
    return csv_path.relative_to(workspace.resolve()).as_posix()


def _select_target_step(
    step_dirs: list[tuple[int, Path]],
    static_topo: dict[str, np.ndarray],
    phase: str,
    target_step: int | None,
    target_time_s: float | None,
) -> dict:
    if target_step is not None:
        for s_idx, s_dir in step_dirs:
            if s_idx == target_step:
                return _load_step_contact_snapshot(s_idx, s_dir, static_topo, phase)
        # Fallback: inspect internal step numbers
        best = None
        best_diff = float("inf")
        for s_idx, s_dir in step_dirs:
            snap = _load_step_contact_snapshot(s_idx, s_dir, static_topo, phase)
            diff = abs(snap["step"] - target_step)
            if diff < best_diff:
                best_diff = diff
                best = snap
        if best is not None:
            return best
    if target_time_s is not None:
        best = None
        best_diff = float("inf")
        for s_idx, s_dir in step_dirs:
            snap = _load_step_contact_snapshot(s_idx, s_dir, static_topo, phase)
            diff = abs(snap["time_s"] - float(target_time_s))
            if diff < best_diff:
                best_diff = diff
                best = snap
        if best is not None:
            return best
    last_idx, last_dir = step_dirs[-1]
    return _load_step_contact_snapshot(last_idx, last_dir, static_topo, phase)


def _try_summary_table_fallback(workspace: Path, run_dir: Path, output_dir: Path, request: dict) -> dict | None:
    """Fallback to rigid_contact_summary.csv when no spatial/face sub-filter is requested and per-triangle files are absent."""
    if any(request.get(k) is not None for k in ("face_ids", "part_labels", "box_m", "normal_filter")):
        return None
    if request.get("mode", "summary_time_series") != "summary_time_series":
        return None
    for candidate in (output_dir / "rigid_contact_summary.csv", run_dir / "rigid_contact_summary.csv"):
        if candidate.is_file():
            with candidate.open("r", encoding="utf-8") as fh:
                reader = list(csv.DictReader(fh))
            if not reader:
                continue
            req_phase = request.get("phase", "total")
            bodies_filter = set(str(x) for x in request["bodies"]) if isinstance(request.get("bodies"), list) else None
            filtered = [
                r for r in reader
                if r.get("phase", "total") == req_phase
                and (bodies_filter is None or r.get("body_name") in bodies_filter or r.get("body_index") in bodies_filter)
            ]
            if not filtered:
                raise CadError("invalid_parameter", f"Requested bodies {request.get('bodies')} not found in rigid_contact_summary.csv.")
            fields = list(filtered[0].keys())
            rel_csv = _write_csv(workspace, request.get("output_name") or "contact_summary", fields, filtered)
            return {
                "mode": "summary_time_series",
                "source": "rigid_contact_summary_csv",
                "row_count": len(filtered),
                "csv_path": rel_csv,
                "preview_rows": filtered[: min(10, len(filtered))],
            }
    return None


def query_contact_forces(workspace: Path | str, request: dict) -> dict:
    root = Path(workspace).resolve()
    mode = request.get("mode", "summary_time_series")
    if mode not in ("summary_time_series", "face_breakdown", "point_probe", "profile"):
        raise CadError(
            "invalid_parameter",
            "mode must be 'summary_time_series', 'face_breakdown', 'point_probe', or 'profile'.",
        )
    phase = request.get("phase", "total")
    if phase not in ("total", "solid", "fluid", "rigid"):
        raise CadError("invalid_parameter", "phase must be 'total', 'solid', 'fluid', or 'rigid'.")
    if request.get("resolution") == "every_step":
        every_step = _try_summary_table_fallback(root, *_resolve_run_and_output_dir(root, request.get("source_path")), request)
        if every_step is not None:
            return every_step

    moment_center_raw = request.get("moment_center_m")
    explicit_moment_center = None
    if moment_center_raw is not None:
        if not isinstance(moment_center_raw, list) or len(moment_center_raw) != 3 or any(type(v) not in (int, float) for v in moment_center_raw):
            raise CadError("invalid_parameter", "moment_center_m must be [mx, my, mz] in meters.")
        explicit_moment_center = np.asarray(moment_center_raw, dtype=np.float64)

    run_dir, output_dir = _resolve_run_and_output_dir(root, request.get("source_path"))
    step_dirs = _discover_step_dirs(output_dir)
    if not step_dirs:
        fallback = _try_summary_table_fallback(root, run_dir, output_dir, request)
        if fallback is not None:
            return fallback
        raise CadError("file_not_found", f"No step_XXXXXX rigid/contact snapshots found in {output_dir.as_posix()}.")

    static_topo = _find_static_topology(step_dirs[0][1])
    try:
        first_snap = _load_step_contact_snapshot(step_dirs[0][0], step_dirs[0][1], static_topo, phase)
    except CadError as err:
        if err.code == "missing_contact_fields":
            fallback = _try_summary_table_fallback(root, run_dir, output_dir, request)
            if fallback is not None:
                return fallback
        raise

    global_face_ids, meta_map = _load_face_groups_map(
        root,
        run_dir,
        request,
        first_snap["body_names"],
        first_snap["triangles"],
        first_snap["triangle_body_index"],
    )

    if mode == "face_breakdown":
        snap = _select_target_step(
            step_dirs, static_topo, phase, request.get("step"), request.get("time_s"),
        )
        mask, face_ids = _build_triangle_mask(snap, request, global_face_ids, meta_map)
        if face_ids is None:
            face_ids = np.zeros(len(snap["triangles"]), dtype=np.int32)
        matched_idx = np.flatnonzero(mask)
        if len(matched_idx) == 0:
            raise CadError("empty_selection", "No rigid surface triangles matched the contact filter.")

        tri_body = snap["triangle_body_index"]
        pairs = sorted({(int(tri_body[i]), int(face_ids[i])) for i in matched_idx})
        rows: list[dict] = []
        for b_idx, fid in pairs:
            g_idx = matched_idx[(tri_body[matched_idx] == b_idx) & (face_ids[matched_idx] == fid)]
            m_origin = explicit_moment_center if explicit_moment_center is not None else snap["body_centers"][b_idx]
            stats = _aggregate_patch(snap, g_idx, m_origin)
            fg_meta = meta_map.get((b_idx, fid), {})
            rows.append({
                "step": snap["step"],
                "time_s": snap["time_s"],
                "body_index": b_idx,
                "body_name": snap["body_names"][b_idx],
                "face_id": fid,
                "part_id": fg_meta.get("part_id", ""),
                "part_label": fg_meta.get("part_label", ""),
                "normal_tag": fg_meta.get("normal_tag", ""),
                **stats,
            })
        rows.sort(key=lambda r: r["fn_surface_integral_n"] + r["ft_surface_integral_n"], reverse=True)
        fieldnames = list(rows[0].keys())
        csv_path = _write_csv(root, request.get("output_name") or "contact_face_breakdown", fieldnames, rows)
        return {
            "mode": "face_breakdown",
            "phase": phase,
            "step": snap["step"],
            "time_s": snap["time_s"],
            "body_names": snap["body_names"],
            "face_count": len(rows),
            "csv_path": csv_path,
            "faces": rows,
        }

    if mode == "profile":
        snap = _select_target_step(
            step_dirs, static_topo, phase, request.get("step"), request.get("time_s"),
        )
        mask, _ = _build_triangle_mask(snap, request, global_face_ids, meta_map)
        matched_idx = np.flatnonzero(mask)
        if len(matched_idx) == 0:
            raise CadError("empty_selection", "No rigid surface triangles matched the contact filter.")

        axis_name = request.get("axis", "z")
        bins = request.get("bins", 20)
        if type(bins) is not int or not 1 <= bins <= MAX_CONTACT_BINS:
            raise CadError("invalid_parameter", f"bins must be an integer between 1 and {MAX_CONTACT_BINS}.")

        pts = snap["centroids"][matched_idx]
        origin_raw = request.get("axis_origin_m")
        ax_origin = np.asarray(origin_raw, dtype=np.float64) if isinstance(origin_raw, list) and len(origin_raw) == 3 else np.zeros(3, dtype=np.float64)

        if axis_name in ("x", "y", "z"):
            ax_idx = {"x": 0, "y": 1, "z": 2}[axis_name]
            coord = pts[:, ax_idx]
        elif axis_name == "radial":
            rel = pts - ax_origin[None, :]
            coord = np.linalg.norm(rel[:, :2], axis=1)
        elif axis_name == "custom":
            vec_raw = request.get("axis_vector")
            if not isinstance(vec_raw, list) or len(vec_raw) != 3:
                raise CadError("invalid_parameter", "axis='custom' requires axis_vector=[ax, ay, az].")
            avec = np.asarray(vec_raw, dtype=np.float64)
            anorm = float(np.linalg.norm(avec))
            if anorm <= 1e-12:
                raise CadError("invalid_parameter", "axis_vector must be non-zero.")
            avec /= anorm
            coord = (pts - ax_origin[None, :]) @ avec
        else:
            raise CadError("invalid_parameter", "axis must be 'x', 'y', 'z', 'radial', or 'custom'.")

        c_min = float(coord.min())
        c_max = float(coord.max())
        if c_max <= c_min + 1e-12:
            c_min -= 0.5e-3
            c_max += 0.5e-3
        edges = np.linspace(c_min, c_max, bins + 1)
        bin_ids = np.clip(np.digitize(coord, edges) - 1, 0, bins - 1)
        m_origin = explicit_moment_center if explicit_moment_center is not None else snap["centroids"][matched_idx].mean(axis=0)

        rows = []
        for b in range(bins):
            sub_idx = matched_idx[bin_ids == b]
            lo, hi = float(edges[b]), float(edges[b + 1])
            ds = max(hi - lo, 1e-30)
            stats = _aggregate_patch(snap, sub_idx, m_origin)
            rows.append({
                "bin_index": b,
                "step": snap["step"],
                "time_s": snap["time_s"],
                "axis": axis_name,
                "coord_min_m": lo,
                "coord_max_m": hi,
                "coord_center_m": 0.5 * (lo + hi),
                "bin_width_m": ds,
                "linear_fn_surface_n_per_m": stats["fn_surface_integral_n"] / ds,
                "linear_ft_surface_n_per_m": stats["ft_surface_integral_n"] / ds,
                "linear_fn_z_n_per_m": stats["fn_z_n"] / ds,
                "linear_ft_z_n_per_m": stats["ft_z_n"] / ds,
                **stats,
            })
        fieldnames = list(rows[0].keys())
        csv_path = _write_csv(root, request.get("output_name") or f"contact_profile_{axis_name}", fieldnames, rows)
        return {
            "mode": "profile",
            "phase": phase,
            "axis": axis_name,
            "step": snap["step"],
            "time_s": snap["time_s"],
            "bins": bins,
            "coord_range_m": [c_min, c_max],
            "csv_path": csv_path,
            "profile": rows,
        }

    if mode == "point_probe":
        point_raw = request.get("point_m")
        if not isinstance(point_raw, list) or len(point_raw) != 3 or any(type(v) not in (int, float) for v in point_raw):
            raise CadError("invalid_parameter", "mode='point_probe' requires point_m=[px, py, pz] in meters.")
        query_pt = np.asarray(point_raw, dtype=np.float64)
        follow_body = bool(request.get("follow_body", True))
        radius_raw = request.get("probe_radius_m")
        probe_radius = float(radius_raw) if isinstance(radius_raw, (int, float)) and radius_raw > 0 else 0.0

        init_mask, _ = _build_triangle_mask(first_snap, request, global_face_ids, meta_map)
        init_candidates = np.flatnonzero(init_mask)
        if len(init_candidates) == 0:
            raise CadError("empty_selection", "No rigid surface triangles matched the filter for point_probe.")

        dists0 = np.linalg.norm(first_snap["centroids"][init_candidates] - query_pt[None, :], axis=1)
        anchor_tri = int(init_candidates[int(np.argmin(dists0))])
        if follow_body and probe_radius > 0:
            anchor_patch = init_candidates[
                np.linalg.norm(first_snap["centroids"][init_candidates] - first_snap["centroids"][anchor_tri][None, :], axis=1)
                <= probe_radius
            ]
        else:
            anchor_patch = np.asarray([anchor_tri], dtype=np.int32)

        rows = []
        for s_idx, s_dir in step_dirs:
            snap = first_snap if s_idx == step_dirs[0][0] else _load_step_contact_snapshot(s_idx, s_dir, static_topo, phase)
            if follow_body:
                probe_tris = anchor_patch
            else:
                step_mask, _ = _build_triangle_mask(snap, request, global_face_ids, meta_map)
                cand = np.flatnonzero(step_mask)
                d = np.linalg.norm(snap["centroids"][cand] - query_pt[None, :], axis=1)
                nearest = int(cand[int(np.argmin(d))])
                if probe_radius > 0:
                    probe_tris = cand[d <= probe_radius]
                    if len(probe_tris) == 0:
                        probe_tris = np.asarray([nearest], dtype=np.int32)
                else:
                    probe_tris = np.asarray([nearest], dtype=np.int32)

            p_areas = snap["areas"][probe_tris]
            tot_a = max(float(p_areas.sum()), 1e-30)
            w = p_areas / tot_a
            pos = (snap["centroids"][probe_tris] * w[:, None]).sum(axis=0)
            nrm = (snap["normals"][probe_tris] * w[:, None]).sum(axis=0)
            nrm_mag = float(np.linalg.norm(nrm))
            if nrm_mag > 1e-12:
                nrm /= nrm_mag
            fn_sum = snap["fn_vec"][probe_tris].sum(axis=0)
            ft_sum = snap["ft_vec"][probe_tris].sum(axis=0)
            tn_signed = float((snap["tn_pa"][probe_tris] * w).sum())
            tt_mag_pa = float((snap["tt_pa"][probe_tris] * w).sum())
            tt_vec_pa = ft_sum / tot_a
            b_idx = int(snap["triangle_body_index"][probe_tris[0]])
            rows.append({
                "step": snap["step"],
                "time_s": snap["time_s"],
                "body_index": b_idx,
                "body_name": snap["body_names"][b_idx],
                "probe_x_m": float(pos[0]),
                "probe_y_m": float(pos[1]),
                "probe_z_m": float(pos[2]),
                "normal_x": float(nrm[0]),
                "normal_y": float(nrm[1]),
                "normal_z": float(nrm[2]),
                "patch_area_m2": float(p_areas.sum()),
                "normal_traction_pa": tn_signed,
                "tangent_traction_mag_pa": tt_mag_pa,
                "tangent_traction_x_pa": float(tt_vec_pa[0]),
                "tangent_traction_y_pa": float(tt_vec_pa[1]),
                "tangent_traction_z_pa": float(tt_vec_pa[2]),
                "local_fn_x_n": float(fn_sum[0]),
                "local_fn_y_n": float(fn_sum[1]),
                "local_fn_z_n": float(fn_sum[2]),
                "local_ft_x_n": float(ft_sum[0]),
                "local_ft_y_n": float(ft_sum[1]),
                "local_ft_z_n": float(ft_sum[2]),
            })

        fieldnames = list(rows[0].keys())
        csv_path = _write_csv(root, request.get("output_name") or "contact_point_probe", fieldnames, rows)
        return {
            "mode": "point_probe",
            "phase": phase,
            "follow_body": follow_body,
            "probe_radius_m": probe_radius,
            "anchor_triangle_count": int(len(anchor_patch)),
            "initial_probe_position_m": [rows[0]["probe_x_m"], rows[0]["probe_y_m"], rows[0]["probe_z_m"]],
            "frame_count": len(rows),
            "peak_normal_traction_pa": float(max(abs(r["normal_traction_pa"]) for r in rows)),
            "peak_tangent_traction_pa": float(max(r["tangent_traction_mag_pa"] for r in rows)),
            "csv_path": csv_path,
            "series": rows,
        }

    # Default mode == "summary_time_series"
    group_by = request.get("group_by", "body")
    if group_by not in ("body", "part_label", "face_id", "selection"):
        raise CadError("invalid_parameter", "group_by must be 'body', 'part_label', 'face_id', or 'selection'.")

    rows = []
    group_summaries: dict[str, dict] = {}
    for s_idx, s_dir in step_dirs:
        snap = first_snap if s_idx == step_dirs[0][0] else _load_step_contact_snapshot(s_idx, s_dir, static_topo, phase)
        mask, face_ids = _build_triangle_mask(snap, request, global_face_ids, meta_map)
        matched_idx = np.flatnonzero(mask)
        if len(matched_idx) == 0:
            raise CadError("empty_selection", "No rigid surface triangles matched the contact filter.")
        tri_body = snap["triangle_body_index"]

        groups_this_step: list[tuple[str, dict, np.ndarray, np.ndarray]] = []
        if group_by == "selection":
            m_orig = explicit_moment_center if explicit_moment_center is not None else snap["centroids"][matched_idx].mean(axis=0)
            groups_this_step.append(("selection", {"group": "selection"}, matched_idx, m_orig))
        elif group_by == "body":
            for b_idx in sorted({int(x) for x in tri_body[matched_idx]}):
                sub = matched_idx[tri_body[matched_idx] == b_idx]
                bname = snap["body_names"][b_idx]
                m_orig = explicit_moment_center if explicit_moment_center is not None else snap["body_centers"][b_idx]
                groups_this_step.append((bname, {"body_index": b_idx, "body_name": bname}, sub, m_orig))
        elif group_by == "face_id":
            if face_ids is None:
                raise CadError("invalid_parameter", "face_ids metadata is not available for group_by='face_id'.")
            for b_idx, fid in sorted({(int(tri_body[i]), int(face_ids[i])) for i in matched_idx}):
                sub = matched_idx[(tri_body[matched_idx] == b_idx) & (face_ids[matched_idx] == fid)]
                bname = snap["body_names"][b_idx]
                fg_meta = meta_map.get((b_idx, fid), {})
                gkey = f"{bname}:face_{fid}"
                m_orig = explicit_moment_center if explicit_moment_center is not None else snap["body_centers"][b_idx]
                groups_this_step.append((
                    gkey,
                    {
                        "body_index": b_idx,
                        "body_name": bname,
                        "face_id": fid,
                        "part_label": fg_meta.get("part_label", ""),
                    },
                    sub,
                    m_orig,
                ))
        elif group_by == "part_label":
            if face_ids is None or not meta_map:
                raise CadError("invalid_parameter", "CAD sub-part metadata (rigid_surface.meta.json) is required for group_by='part_label'.")
            by_part: dict[tuple[int, str], list[int]] = {}
            for i in matched_idx:
                bi = int(tri_body[i])
                fi = int(face_ids[i])
                plabel = str(meta_map.get((bi, fi), {}).get("part_label") or f"face_{fi}")
                by_part.setdefault((bi, plabel), []).append(int(i))
            for (b_idx, plabel), idxs in sorted(by_part.items()):
                bname = snap["body_names"][b_idx]
                gkey = f"{bname}:{plabel}"
                m_orig = explicit_moment_center if explicit_moment_center is not None else snap["body_centers"][b_idx]
                groups_this_step.append((
                    gkey,
                    {"body_index": b_idx, "body_name": bname, "part_label": plabel},
                    np.asarray(idxs, dtype=np.int32),
                    m_orig,
                ))

        for gkey, gmeta, sub_idx, m_orig in groups_this_step:
            stats = _aggregate_patch(snap, sub_idx, m_orig)
            row = {
                "step": snap["step"],
                "time_s": snap["time_s"],
                "group_key": gkey,
                **gmeta,
                **stats,
            }
            rows.append(row)
            gs = group_summaries.get(gkey)
            if gs is None:
                group_summaries[gkey] = {
                    **gmeta,
                    "group_key": gkey,
                    "peak_fn_resultant_mag_n": stats["fn_resultant_mag_n"],
                    "peak_fn_surface_integral_n": stats["fn_surface_integral_n"],
                    "peak_ft_resultant_mag_n": stats["ft_resultant_mag_n"],
                    "peak_ft_surface_integral_n": stats["ft_surface_integral_n"],
                    "peak_f_total_mag_n": stats["f_total_mag_n"],
                    "final_step": snap["step"],
                    "final_time_s": snap["time_s"],
                    "final_fn_vec_n": [stats["fn_x_n"], stats["fn_y_n"], stats["fn_z_n"]],
                    "final_ft_vec_n": [stats["ft_x_n"], stats["ft_y_n"], stats["ft_z_n"]],
                    "final_fn_surface_integral_n": stats["fn_surface_integral_n"],
                    "final_ft_surface_integral_n": stats["ft_surface_integral_n"],
                    "final_moment_total_nm": [
                        stats["moment_total_x_nm"],
                        stats["moment_total_y_nm"],
                        stats["moment_total_z_nm"],
                    ],
                }
            else:
                gs["peak_fn_resultant_mag_n"] = max(gs["peak_fn_resultant_mag_n"], stats["fn_resultant_mag_n"])
                gs["peak_fn_surface_integral_n"] = max(gs["peak_fn_surface_integral_n"], stats["fn_surface_integral_n"])
                gs["peak_ft_resultant_mag_n"] = max(gs["peak_ft_resultant_mag_n"], stats["ft_resultant_mag_n"])
                gs["peak_ft_surface_integral_n"] = max(gs["peak_ft_surface_integral_n"], stats["ft_surface_integral_n"])
                gs["peak_f_total_mag_n"] = max(gs["peak_f_total_mag_n"], stats["f_total_mag_n"])
                gs["final_step"] = snap["step"]
                gs["final_time_s"] = snap["time_s"]
                gs["final_fn_vec_n"] = [stats["fn_x_n"], stats["fn_y_n"], stats["fn_z_n"]]
                gs["final_ft_vec_n"] = [stats["ft_x_n"], stats["ft_y_n"], stats["ft_z_n"]]
                gs["final_fn_surface_integral_n"] = stats["fn_surface_integral_n"]
                gs["final_ft_surface_integral_n"] = stats["ft_surface_integral_n"]
                gs["final_moment_total_nm"] = [
                    stats["moment_total_x_nm"],
                    stats["moment_total_y_nm"],
                    stats["moment_total_z_nm"],
                ]

    fieldnames = list(rows[0].keys())
    csv_path = _write_csv(root, request.get("output_name") or f"contact_series_{group_by}", fieldnames, rows)
    return {
        "mode": "summary_time_series",
        "phase": phase,
        "group_by": group_by,
        "frame_count": len(step_dirs),
        "body_names": first_snap["body_names"],
        "csv_path": csv_path,
        "groups": list(group_summaries.values()),
    }
