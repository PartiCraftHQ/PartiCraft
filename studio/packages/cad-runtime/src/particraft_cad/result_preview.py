"""Read bounded point previews from a conversation's imported VTU or unified dual-phase snapshots."""

import ctypes
from functools import lru_cache
from hashlib import sha256
import io
import json
import math
import mmap
import os
from pathlib import Path, PurePosixPath
import sys
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED

from .errors import CadError

MAX_PACKET_BYTES = 256 * 1024 * 1024
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_SOURCE_BYTES = 512 * 1024 * 1024
MAX_POINTS = 5_000_000
MAX_PREVIEW_POINTS = 8_000
MAX_PREVIEW_FIELDS = 48
MAX_ARRAY_VALUES = 64_000_000

# Public job caches before v2 conflated phase-local sample ordinals with steps.
# Unversioned, standalone imports have no job identity or snapshot receipts.
SNAPSHOT_INDEX_VERSION = 2

_FIELD_METADATA = {
    "displacement_magnitude": ("位移", "m"),
    "displacement_x": ("位移 X", "m"),
    "displacement_y": ("位移 Y", "m"),
    "displacement_z": ("位移 Z", "m"),
    "velocity_magnitude": ("速度", "m/s"),
    "velocity_x": ("速度 X", "m/s"),
    "velocity_y": ("速度 Y", "m/s"),
    "velocity_z": ("速度 Z", "m/s"),
    "stress_von_mises": ("Mises 等效应力", "Pa"),
    "stress_mean": ("平均正应力", "Pa"),
    "stress_xx": ("正应力 XX", "Pa"),
    "stress_yy": ("正应力 YY", "Pa"),
    "stress_zz": ("正应力 ZZ", "Pa"),
    "stress_xy": ("剪应力 XY", "Pa"),
    "stress_xz": ("剪应力 XZ", "Pa"),
    "stress_yz": ("剪应力 YZ", "Pa"),
    "strain_equivalent": ("等效应变", ""),
    "strain_volumetric": ("体积应变", ""),
    "strain_xx": ("正应变 XX", ""),
    "strain_yy": ("正应变 YY", ""),
    "strain_zz": ("正应变 ZZ", ""),
    "strain_xy": ("剪应变 XY", ""),
    "strain_xz": ("剪应变 XZ", ""),
    "strain_yz": ("剪应变 YZ", ""),
    "equiv_plastic_strain": ("等效塑性应变", ""),
    "plastic_strain_xx": ("塑性应变 XX", ""),
    "plastic_strain_yy": ("塑性应变 YY", ""),
    "plastic_strain_zz": ("塑性应变 ZZ", ""),
    "plastic_strain_xy": ("塑性剪应变 XY", ""),
    "plastic_strain_xz": ("塑性剪应变 XZ", ""),
    "plastic_strain_yz": ("塑性剪应变 YZ", ""),
    "pressure": ("粒子压力", "Pa"),
    "contact_normal_traction": ("法向接触应力", "Pa"),
    "contact_tangent_traction_magnitude": ("切向接触应力", "Pa"),
    "contact_tangent_traction_x": ("切向接触应力 X", "Pa"),
    "contact_tangent_traction_y": ("切向接触应力 Y", "Pa"),
    "contact_tangent_traction_z": ("切向接触应力 Z", "Pa"),
    "contact_normal_force_magnitude": ("法向接触力", "N"),
    "contact_normal_force_x": ("法向接触力 X", "N"),
    "contact_normal_force_y": ("法向接触力 Y", "N"),
    "contact_normal_force_z": ("法向接触力 Z", "N"),
    "contact_tangent_force_magnitude": ("切向接触力", "N"),
    "contact_tangent_force_x": ("切向接触力 X", "N"),
    "contact_tangent_force_y": ("切向接触力 Y", "N"),
    "contact_tangent_force_z": ("切向接触力 Z", "N"),
    "mass": ("质量", "kg"),
    "volume": ("体积", "m³"),
    "body_id": ("部件编号 (Body ID)", ""),
    "region_id": ("分区编号 (Region ID)", ""),
    "material_id": ("材料编号 (Material ID)", ""),
    "body_index": ("刚体编号 (Body Index)", ""),
}

OCTREE_WIREFRAME_CACHE_SLOTS = 64
OCTREE_WIREFRAME_CACHE_MAX_BYTES = 64 * 1024 * 1024
OCTREE_LEAF_BOXES_CACHE_SLOTS = 64
OCTREE_LEAF_BOXES_CACHE_MAX_BYTES = 64 * 1024 * 1024
LEGACY_RUN_DOMAIN_CACHE_SLOTS = 8
LEGACY_RUN_DOMAIN_CACHE_MAX_BYTES = 16 * 1024 * 1024
_STATIC_TOPOLOGY_CACHE: dict[tuple, dict] = {}
_OCTREE_WIREFRAME_CACHE: dict[tuple[str, int], tuple] = {}
_OCTREE_LEAF_BOXES_CACHE: dict[tuple[str, str], dict] = {}
_LEGACY_RUN_DOMAIN_CACHE: dict[str, tuple[dict | None, object]] = {}
_LEGACY_RUN_DOMAIN_CACHE_BYTES: dict[str, int] = {}
_RUN_PORTS_CACHE: dict[tuple[str, int], tuple[list[dict], list[str]]] = {}


def _contained(parent: Path, relative: str, error_message: str) -> Path:
    if not isinstance(relative, str) or "\\" in relative or ":" in relative:
        raise CadError("invalid_path", error_message)
    parts = PurePosixPath(relative).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise CadError("invalid_path", error_message)
    root = parent.resolve()
    target = root.joinpath(*parts).resolve()
    if target != root.joinpath(*parts) or not target.is_relative_to(root):
        raise CadError("invalid_path", error_message)
    return target


def _source_path(workspace, relative):
    if not isinstance(relative, str) or "\\" in relative or ":" in relative:
        raise CadError("invalid_path", "A project-relative VTU or result frame snapshot is required.")
    path = PurePosixPath(relative)
    is_vtu = (
        len(path.parts) == 3
        and path.parts[0] == "results"
        and path.parts[1].startswith("imported-")
        and path.suffix.lower() == ".vtu"
    )
    is_dual_phase = (
        len(path.parts) == 4
        and path.parts[0] == "results"
        and path.parts[1].startswith("imported-")
        and path.parts[2] == "frames"
        and path.suffix.lower() == ".json"
    )
    if not (is_vtu or is_dual_phase):
        raise CadError("invalid_path", "A project-relative VTU or result frame snapshot is required.")
    root = Path(workspace).resolve()
    source = root.joinpath(*path.parts).resolve()
    if source != root.joinpath(*path.parts) or not source.is_file():
        raise CadError("invalid_path", "The result snapshot is unavailable in this conversation.")
    if source.stat().st_size > MAX_SOURCE_BYTES:
        raise CadError("result_too_large", "Each result snapshot must be at most 128 MB.")
    return source, ("dual_phase" if is_dual_phase else "vtu")


def _reader():
    runtime = os.getenv("PARTICRAFT_RUNTIME_ROOT")
    if not runtime:
        raise CadError("reader_unavailable", "The managed VTU reader is unavailable.")
    directory = Path(runtime).resolve() / "result-reader"
    try:
        sys.path.insert(0, str(directory))
        from mpm_integration.common import IntegrationError
        from mpm_integration.vtu_reader import point_metadata, read_points
    except ImportError as error:
        raise CadError("reader_unavailable", "The managed VTU reader is unavailable.") from error
    finally:
        sys.path.pop(0)
    return point_metadata, read_points, IntegrationError


LARGE_COORD_OFFSET_THRESHOLD_M = 10_000.0
_LARGE_COORD_ORIGIN_MAX_DIST_M = 100_000.0
_INITIAL_RIGID_POSE_CACHE: dict[tuple[str, int], tuple[tuple[str, int, int], dict]] = {}
_SEQUENCE_ORIGIN_OFFSET_CACHE: dict[tuple[str, int, int], list[float]] = {}


def _is_nonzero_offset(offset) -> bool:
    return bool(offset and len(offset) == 3 and any(float(v) != 0.0 for v in offset))


def _resolve_origin_offset_m(bounds, static_topo: dict | None = None, *, preferred_offset=None) -> list[float]:
    import numpy as np

    if not bounds or len(bounds) != 2:
        return [float(v) for v in preferred_offset] if _is_nonzero_offset(preferred_offset) else [0.0, 0.0, 0.0]
    lo = np.asarray(bounds[0], dtype=np.float64).ravel()
    hi = np.asarray(bounds[1], dtype=np.float64).ravel()
    if lo.shape != (3,) or hi.shape != (3,) or not (np.all(np.isfinite(lo)) and np.all(np.isfinite(hi))):
        return [float(v) for v in preferred_offset] if _is_nonzero_offset(preferred_offset) else [0.0, 0.0, 0.0]

    def _accept_candidate(raw) -> list[float] | None:
        try:
            cand = np.asarray(raw, dtype=np.float64).ravel()
        except Exception:
            return None
        if cand.shape != (3,) or not np.all(np.isfinite(cand)):
            return None
        cand_round = np.round(cand)
        dist_vec = np.maximum(0.0, np.maximum(lo - cand_round, cand_round - hi))
        if float(np.linalg.norm(dist_vec)) <= _LARGE_COORD_ORIGIN_MAX_DIST_M:
            return [float(cand_round[0]), float(cand_round[1]), float(cand_round[2])]
        return None

    max_abs = float(max(np.max(np.abs(lo)), np.max(np.abs(hi))))
    if max_abs <= LARGE_COORD_OFFSET_THRESHOLD_M:
        if _is_nonzero_offset(preferred_offset):
            accepted_pref = _accept_candidate(preferred_offset)
            if accepted_pref is not None:
                return accepted_pref
        return [0.0, 0.0, 0.0]

    if isinstance(static_topo, dict) and "grid_origin_m" in static_topo:
        accepted = _accept_candidate(static_topo["grid_origin_m"])
        if accepted is not None:
            return accepted
    if _is_nonzero_offset(preferred_offset):
        accepted = _accept_candidate(preferred_offset)
        if accepted is not None:
            return accepted
    center_round = np.round(0.5 * (lo + hi))
    return [float(center_round[0]), float(center_round[1]), float(center_round[2])]


def _read_initial_rigid_pose_npz(init_path: Path, *, require_zero_stamp: bool) -> dict | None:
    import numpy as np

    try:
        fs_p = _fs_path(init_path)
        if not fs_p.is_file() or fs_p.stat().st_size > MAX_SOURCE_BYTES:
            return None
        with np.load(fs_p, allow_pickle=False) as z:
            ci = {k.lower(): k for k in z.files}
            _check_column_budget(z, [k for name, k in ci.items() if name in {"time", "time_s", "step"}
                                     or name.endswith(("body_poses", "body_positions", "body_rotations"))])
            has_step = "step" in ci and np.asarray(z[ci["step"]]).shape == ()
            step_zero = has_step and int(z[ci["step"]]) == 0
            has_time = False
            time_zero = False
            for tk in ("time_s", "time"):
                if tk in ci and np.asarray(z[ci[tk]]).shape == ():
                    tv = float(z[ci[tk]])
                    if math.isfinite(tv):
                        has_time = True
                        if tv == 0.0:
                            time_zero = True
                        break
            if require_zero_stamp:
                if not (step_zero or time_zero):
                    return None
            else:
                if (has_step or has_time) and not (step_zero or time_zero):
                    return None
            for pk in ("body_poses", "rigid_body_poses", "initial_body_poses", "rigid_initial_body_poses"):
                if pk in ci:
                    arr = np.asarray(z[ci[pk]], dtype=np.float64)
                    if arr.ndim == 2 and arr.shape[1] >= 7 and np.all(np.isfinite(arr)):
                        return {"body_poses": arr}
            for pos_k, rot_k in (
                ("body_positions", "body_rotations"),
                ("rigid_body_positions", "rigid_body_rotations"),
                ("initial_body_positions", "initial_body_rotations"),
                ("rigid_initial_body_positions", "rigid_initial_body_rotations"),
            ):
                if pos_k in ci and rot_k in ci:
                    pos_a = np.asarray(z[ci[pos_k]], dtype=np.float64)
                    rot_a = np.asarray(z[ci[rot_k]], dtype=np.float64)
                    if np.all(np.isfinite(pos_a)) and np.all(np.isfinite(rot_a)):
                        return {"body_positions": pos_a, "body_rotations": rot_a}
    except Exception:
        return None
    return None


def _find_initial_rigid_pose_for_snapshot(snap_path: Path | None) -> dict | None:
    import re

    if snap_path is None:
        return None
    try:
        fs_snap = _fs_path(snap_path)
        snapshots_dir = fs_snap.parent.parent
        if not snapshots_dir.is_dir():
            return None
        dir_mtime = int(snapshots_dir.stat().st_mtime_ns)
    except OSError:
        return None

    dir_key = (str(snapshots_dir), dir_mtime)
    cached_entry = _INITIAL_RIGID_POSE_CACHE.get(dir_key)
    if cached_entry is not None:
        file_sig, cached_pose = cached_entry
        try:
            st = _fs_path(Path(file_sig[0])).stat()
            if (int(st.st_mtime_ns), int(st.st_size)) == (file_sig[1], file_sig[2]):
                return cached_pose
        except OSError:
            pass

    cand_names = ("rigid_state.npz",) if fs_snap.name == "rigid_state.npz" else ("rigid_state.npz", fs_snap.name)
    chosen_file: Path | None = None
    pose_dict: dict | None = None

    step0_dir = snapshots_dir / "step-000000"
    if step0_dir.is_dir():
        for cname in cand_names:
            cand = step0_dir / cname
            pose_dict = _read_initial_rigid_pose_npz(cand, require_zero_stamp=False)
            if pose_dict is not None:
                chosen_file = cand
                break

    if pose_dict is None:
        step_dirs: list[tuple[int, str, Path]] = []
        try:
            for child in snapshots_dir.iterdir():
                if not child.is_dir():
                    continue
                m = re.match(r"^step-(\d+)$", child.name, re.IGNORECASE)
                if m:
                    step_dirs.append((int(m.group(1)), child.name, child))
        except OSError:
            step_dirs = []
        step_dirs.sort(key=lambda item: (item[0], item[1]))
        for _, _, sdir in step_dirs:
            present = [sdir / cname for cname in cand_names if (sdir / cname).is_file()]
            if not present:
                continue
            for cand in present:
                pose_dict = _read_initial_rigid_pose_npz(cand, require_zero_stamp=True)
                if pose_dict is not None:
                    chosen_file = cand
                    break
            break

    if chosen_file is not None and pose_dict is not None:
        if len(_INITIAL_RIGID_POSE_CACHE) >= 64:
            _INITIAL_RIGID_POSE_CACHE.pop(next(iter(_INITIAL_RIGID_POSE_CACHE)), None)
        try:
            st = _fs_path(chosen_file).stat()
            _INITIAL_RIGID_POSE_CACHE[dir_key] = ((str(chosen_file), int(st.st_mtime_ns), int(st.st_size)), pose_dict)
        except OSError:
            pass
    return pose_dict


def _extract_domain_bbox(dom: dict | None) -> list[list[float]] | None:
    import numpy as np

    if not isinstance(dom, dict):
        return None
    bb = dom.get("bounding_box")
    if isinstance(bb, (list, tuple)) and len(bb) == 2:
        try:
            lo = np.asarray(bb[0], dtype=np.float64).ravel()
            hi = np.asarray(bb[1], dtype=np.float64).ravel()
            if lo.shape == (3,) and hi.shape == (3,) and np.all(np.isfinite(lo)) and np.all(np.isfinite(hi)):
                return [lo.tolist(), hi.tolist()]
        except Exception:
            pass
    grid = dom.get("grid")
    if isinstance(grid, dict):
        g_axes = grid.get("axes_m")
        if isinstance(g_axes, dict) and all(isinstance(g_axes.get(a), (list, tuple)) and len(g_axes[a]) >= 2 for a in "xyz"):
            try:
                lo = [float(g_axes[a][0]) for a in "xyz"]
                hi = [float(g_axes[a][-1]) for a in "xyz"]
                if all(math.isfinite(v) for v in (*lo, *hi)):
                    return [lo, hi]
            except Exception:
                pass
    return None


def _quick_snapshot_bounds(snap_path: Path, phase_key: str, static_topo: dict | None) -> list[list[float]] | None:
    import numpy as np

    try:
        fs_p = _fs_path(snap_path)
        if not fs_p.is_file() or fs_p.stat().st_size > MAX_SOURCE_BYTES:
            return None
        if fs_p.suffix.lower() == ".vtu":
            point_metadata, read_points, _ = _reader()
            meta = point_metadata(fs_p)
            n_pts = int(meta["point_count"])
            if n_pts < 1:
                return None
            if not meta.get("compressed"):
                pts = np.asarray(_read_vtu_points_only(fs_p, n_pts), dtype=np.float64).reshape(-1, 3)
            else:
                pts_raw, _ = read_points(fs_p)
                pts = np.asarray(pts_raw, dtype=np.float64).reshape(-1, 3)
            finite_rows = np.all(np.isfinite(pts), axis=1)
            if not np.any(finite_rows):
                return None
            pts = pts[finite_rows]
            return _coordinate_bounds(pts)

        with np.load(fs_p, allow_pickle=False) as z:
            files = set(z.files)
            pos_k = "coordinates" if "coordinates" in files else ("x" if "x" in files else None)
            keys = {pos_k, "active"}
            if pos_k is None and phase_key == "rigid":
                keys.update(("vertices_local", "body_index", "point_body_index", "body_poses",
                             "body_positions", "body_rotations"))
            _check_column_budget(z, keys)
            pts = None
            if pos_k is not None:
                pts = np.asarray(z[pos_k], dtype=np.float64)
            elif phase_key == "rigid":
                st = static_topo or {}
                v_loc = None
                if "vertices_local" in files:
                    v_loc = np.asarray(z["vertices_local"], dtype=np.float64)
                if not {"rigid_vertices_local", "vertices_local"}.intersection(st):
                    st = _find_static_topology(snap_path, (
                        "rigid_vertices_local", "vertices_local", "rigid_point_body_index",
                        "rigid_body_index", "point_body_index", "body_index",
                    ))
                if v_loc is None:
                    v_loc = st.get("rigid_vertices_local", st.get("vertices_local"))
                if v_loc is not None:
                    b_idx = None
                    for bk in ("body_index", "point_body_index"):
                        if bk in files:
                            b_idx = np.asarray(z[bk], dtype=np.int64).ravel()
                            break
                        if f"rigid_{bk}" in st:
                            b_idx = np.asarray(st[f"rigid_{bk}"], dtype=np.int64).ravel()
                            break
                        if bk in st:
                            b_idx = np.asarray(st[bk], dtype=np.int64).ravel()
                            break
                    if b_idx is None:
                        b_idx = np.zeros(len(v_loc), dtype=np.int64)
                    pose_src = {k: z[k] for k in ("body_poses", "body_positions", "body_rotations") if k in files}
                    pts = _apply_rigid_pose(v_loc, b_idx, pose_src)
            if pts is None or pts.ndim != 2 or pts.shape[1] != 3 or len(pts) == 0:
                return None
            if "active" in files:
                act = np.asarray(z["active"])
                if act.shape == (len(pts),):
                    keep = act > 0
                    if not np.any(keep):
                        return None
                    if not np.all(keep):
                        pts = pts[keep]
            if not np.all(np.isfinite(pts)):
                return None
            return _coordinate_bounds(pts)
    except Exception:
        return None


def _resolve_sequence_origin_offset_m(
    import_folder: Path,
    descriptor: dict | None,
    series: dict | None,
    snap_paths: list[Path],
    *,
    static_topo: dict | None = None,
    current_bounds=None,
) -> list[float]:
    import numpy as np

    try:
        folder_fs = _fs_path(import_folder).resolve()
    except OSError:
        folder_fs = import_folder

    frames_dir = folder_fs / "frames"
    first_frame_path: Path | None = None
    f0_mtime = 0
    if frames_dir.is_dir():
        cand0 = frames_dir / "000000.json"
        if cand0.is_file():
            first_frame_path = cand0
        else:
            try:
                json_files = sorted(p for p in frames_dir.iterdir() if p.is_file() and p.suffix.lower() == ".json")
                if json_files:
                    first_frame_path = json_files[0]
            except OSError:
                first_frame_path = None
        if first_frame_path is not None:
            try:
                f0_mtime = int(first_frame_path.stat().st_mtime_ns)
            except OSError:
                f0_mtime = 0

    rev = int(series["manifest_revision"]) if isinstance(series, dict) and isinstance(series.get("manifest_revision"), int) else 0
    cache_key = (str(folder_fs), f0_mtime, rev)
    cached = _SEQUENCE_ORIGIN_OFFSET_CACHE.get(cache_key)
    if cached is not None:
        return list(cached)

    st_topo: dict = dict(static_topo) if isinstance(static_topo, dict) else {}
    if not {"grid_origin_m", "grid_axes_x_m", "octree_leaf_lower_m"}.intersection(st_topo):
        probe_path = snap_paths[0] if snap_paths else (folder_fs / "frames" / "000000.json")
        extra_st = _find_static_topology(
            probe_path,
            (
                "grid_origin_m",
                "grid_axes_x_m",
                "grid_axes_y_m",
                "grid_axes_z_m",
                "octree_leaf_lower_m",
                "octree_leaf_size_m",
            ),
        )
        for k, v in extra_st.items():
            st_topo.setdefault(k, v)

    resolved: list[float] | None = None

    # 1) Static topology domain axes / static octree leaves
    if {"grid_axes_x_m", "grid_axes_y_m", "grid_axes_z_m"}.issubset(st_topo):
        try:
            axes = {a: np.asarray(st_topo[f"grid_axes_{a}_m"], dtype=np.float64).ravel() for a in "xyz"}
            if all(len(axes[a]) >= 2 for a in "xyz"):
                st_bbox = [[float(axes[a][0]) for a in "xyz"], [float(axes[a][-1]) for a in "xyz"]]
                cand_off = _resolve_origin_offset_m(st_bbox, st_topo)
                if _is_nonzero_offset(cand_off):
                    resolved = cand_off
        except Exception:
            pass
    if resolved is None and "octree_leaf_lower_m" in st_topo and "octree_leaf_size_m" in st_topo:
        try:
            lo = np.asarray(st_topo["octree_leaf_lower_m"], dtype=np.float64)
            sz = np.asarray(st_topo["octree_leaf_size_m"], dtype=np.float64)
            if len(lo) > 0 and lo.shape == sz.shape:
                st_bbox = [lo.min(axis=0).tolist(), (lo + sz).max(axis=0).tolist()]
                cand_off = _resolve_origin_offset_m(st_bbox, st_topo)
                if _is_nonzero_offset(cand_off):
                    resolved = cand_off
        except Exception:
            pass

    first_desc: dict | None = None
    if first_frame_path is not None:
        try:
            loaded = json.loads(first_frame_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                first_desc = loaded
        except Exception:
            first_desc = None

    # 2) Computational domain bounding_box / grid.axes_m (descriptor, first frame, or case/YAML fallback)
    if resolved is None:
        dom_bbox = _extract_domain_bbox(descriptor.get("computational_domain") if isinstance(descriptor, dict) else None)
        if dom_bbox is None and isinstance(first_desc, dict):
            dom_bbox = _extract_domain_bbox(first_desc.get("computational_domain"))
        if dom_bbox is None:
            try:
                fb_dom, _ = _legacy_yaml_domain_fallback(import_folder, snap_paths, include_grid=False)
                dom_bbox = _extract_domain_bbox(fb_dom)
            except Exception:
                dom_bbox = None
        if dom_bbox is not None:
            cand_off = _resolve_origin_offset_m(dom_bbox, st_topo)
            if _is_nonzero_offset(cand_off):
                resolved = cand_off

    # 3) First frame (frames/000000.json) union snapshot bounding box
    if resolved is None and isinstance(first_desc, dict):
        f0_bbox = _extract_domain_bbox(first_desc)
        if f0_bbox is None and first_desc == descriptor:
            f0_bbox = current_bounds
        if f0_bbox is None and isinstance(first_desc.get("phases"), dict):
            bmins: list[list[float]] = []
            bmaxs: list[list[float]] = []
            eff_series = series
            if eff_series is None and "snapshot_stamps" in first_desc:
                series_file = folder_fs / "series.json"
                if series_file.is_file():
                    try:
                        eff_series = json.loads(series_file.read_text(encoding="utf-8"))
                    except Exception:
                        eff_series = None
            for pk in ("solid", "rigid", "water"):
                rel_s = first_desc["phases"].get(pk)
                if not rel_s:
                    continue
                try:
                    if "snapshot_stamps" in first_desc and isinstance(eff_series, dict) and "source_run_dir" in eff_series:
                        sp0 = _contained(Path(eff_series["source_run_dir"]).resolve(), str(rel_s), "Invalid cached snapshot path.")
                    else:
                        sp0 = _resolve_phase_snapshot(import_folder, str(rel_s), pk)
                except Exception:
                    continue
                pb = _quick_snapshot_bounds(sp0, pk, st_topo)
                if pb is not None:
                    bmins.append(pb[0])
                    bmaxs.append(pb[1])
            if bmins:
                f0_bbox = [
                    [min(b[i] for b in bmins) for i in range(3)],
                    [max(b[i] for b in bmaxs) for i in range(3)],
                ]
        if f0_bbox is not None:
            resolved = _resolve_origin_offset_m(f0_bbox, st_topo)

    final_offset = resolved if resolved is not None else [0.0, 0.0, 0.0]
    if len(_SEQUENCE_ORIGIN_OFFSET_CACHE) >= 64:
        _SEQUENCE_ORIGIN_OFFSET_CACHE.pop(next(iter(_SEQUENCE_ORIGIN_OFFSET_CACHE)), None)
    _SEQUENCE_ORIGIN_OFFSET_CACHE[cache_key] = list(final_offset)
    return list(final_offset)


def _reconstruct_rigid_reference_coordinates(
    raw_positions,
    v_local,
    b_idx,
    merged: dict,
    static_topo: dict,
    step_val: int | None,
    time_val: float | None,
    snap_path: Path | None = None,
):
    import numpy as np

    ref_raw = merged.get("reference_coordinates")
    is_low_prec_large = False
    if ref_raw is not None:
        ref_arr = np.asarray(ref_raw)
        if (
            np.issubdtype(ref_arr.dtype, np.floating)
            and ref_arr.dtype.itemsize < 8
            and raw_positions.size > 0
            and float(np.max(np.abs(raw_positions))) > LARGE_COORD_OFFSET_THRESHOLD_M
        ):
            is_low_prec_large = True
        elif ref_arr.shape == raw_positions.shape:
            return np.asarray(ref_arr, dtype=np.float64)

    if (is_low_prec_large or ref_raw is None) and v_local is not None:
        pose_sources = [
            (static_topo, ("rigid_initial_body_poses", "initial_body_poses", "rigid_reference_body_poses", "reference_body_poses", "rigid_body_poses", "body_poses")),
            (merged, ("rigid_initial_body_poses", "initial_body_poses", "rigid_reference_body_poses", "reference_body_poses")),
        ]
        for src, keys in pose_sources:
            if not isinstance(src, dict):
                continue
            for pk in keys:
                if pk in src:
                    try:
                        cand = _apply_rigid_pose(v_local, b_idx, {"body_poses": src[pk]})
                        if cand.shape == raw_positions.shape and np.all(np.isfinite(cand)):
                            return cand
                    except Exception:
                        pass
        pair_sources = [
            (static_topo, (
                ("rigid_initial_body_positions", "rigid_initial_body_rotations"),
                ("initial_body_positions", "initial_body_rotations"),
                ("rigid_reference_body_positions", "rigid_reference_body_rotations"),
                ("reference_body_positions", "reference_body_rotations"),
                ("rigid_body_positions", "rigid_body_rotations"),
                ("body_positions", "body_rotations"),
            )),
            (merged, (
                ("rigid_initial_body_positions", "rigid_initial_body_rotations"),
                ("initial_body_positions", "initial_body_rotations"),
                ("rigid_reference_body_positions", "rigid_reference_body_rotations"),
                ("reference_body_positions", "reference_body_rotations"),
            )),
        ]
        for src, pairs in pair_sources:
            if not isinstance(src, dict):
                continue
            for pos_k, rot_k in pairs:
                if pos_k in src and rot_k in src:
                    try:
                        cand = _apply_rigid_pose(
                            v_local, b_idx, {"body_positions": src[pos_k], "body_rotations": src[rot_k]}
                        )
                        if cand.shape == raw_positions.shape and np.all(np.isfinite(cand)):
                            return cand
                    except Exception:
                        pass
        if snap_path is not None:
            init_pose = _find_initial_rigid_pose_for_snapshot(snap_path)
            if init_pose is not None:
                try:
                    cand = _apply_rigid_pose(v_local, b_idx, init_pose)
                    if cand.shape == raw_positions.shape and np.all(np.isfinite(cand)):
                        return cand
                except Exception:
                    pass
        if step_val == 0 or (time_val is not None and float(time_val) == 0.0):
            return raw_positions.copy()

    if ref_raw is not None:
        return np.asarray(ref_raw, dtype=np.float64)
    return v_local


def _finite_list(values) -> list[float]:
    import numpy as np

    array = np.asarray(values, dtype=np.float64)
    if not np.all(np.isfinite(array)):
        array = np.nan_to_num(array, nan=0.0, posinf=0.0, neginf=0.0)
    return array.ravel().tolist()


def _scalar_entry(scalars: dict[str, list], ranges: dict[str, list[float]], fields: list[dict], key: str, values) -> None:
    import numpy as np

    array = np.asarray(values, dtype=np.float64).ravel()
    if array.size == 0:
        return
    finite_mask = np.isfinite(array)
    if np.all(finite_mask):
        scalars[key] = array.tolist()
        ranges[key] = [float(array.min()), float(array.max())]
    else:
        if np.any(finite_mask):
            finite_vals = array[finite_mask]
            ranges[key] = [float(finite_vals.min()), float(finite_vals.max())]
        else:
            ranges[key] = [0.0, 0.0]
        scalars[key] = [float(v) if math.isfinite(v) else None for v in array.tolist()]
    label, unit = _FIELD_METADATA.get(key, (key, ""))
    fields.append({"key": key, "label": label, **({"unit": unit} if unit else {})})


class _ScalarArrays(dict):
    def __init__(self, selected):
        super().__init__()
        self.selected = selected


def _scalar_array_entry(
    scalar_arrays: dict[str, "object"],
    ranges: dict[str, list[float]],
    fields: list[dict],
    key: str,
    values,
) -> None:
    import numpy as np

    if isinstance(scalar_arrays, _ScalarArrays) and scalar_arrays.selected is not None and key not in scalar_arrays.selected:
        return
    array = np.asarray(values, dtype=np.float64).ravel()
    if array.size == 0:
        return
    finite_mask = np.isfinite(array)
    if np.all(finite_mask):
        ranges[key] = [float(array.min()), float(array.max())]
        scalar_arrays[key] = np.ascontiguousarray(array, dtype="<f4")
    else:
        if np.any(finite_mask):
            finite_vals = array[finite_mask]
            ranges[key] = [float(finite_vals.min()), float(finite_vals.max())]
        else:
            ranges[key] = [0.0, 0.0]
        cleaned = np.where(finite_mask, array, np.nan)
        scalar_arrays[key] = np.ascontiguousarray(cleaned, dtype="<f4")
    label, unit = _FIELD_METADATA.get(key, (key, ""))
    fields.append({"key": key, "label": label, **({"unit": unit} if unit else {})})


def _quat_to_rot(q):
    import math
    import numpy as np

    w, x, y, z = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n > 0.0:
        w, x, y, z = w / n, x / n, y / n, z / n
    return np.array(
        [
            [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)],
            [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
            [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def _topology_candidates(snapshot_path):
    base_dir = snapshot_path if snapshot_path.is_dir() else snapshot_path.parent
    candidates = [base_dir / "static_topology.npz"]
    if base_dir.name.startswith(("step_", "step-")):
        candidates.append(base_dir.parent / "static_topology.npz")
        if base_dir.parent.name == "snapshots":
            candidates.append(base_dir.parent.parent / "static_topology.npz")
    return candidates


def _find_static_topology(snapshot_path: Path, prefixes=None) -> dict:
    import numpy as np

    candidates = _topology_candidates(snapshot_path)
    for cand in candidates:
        try:
            if cand.is_file() and cand.stat().st_size <= MAX_SOURCE_BYTES:
                resolved = cand.resolve()
                stat = resolved.stat()
                cache_key = (str(resolved), stat.st_mtime_ns, stat.st_size, stat.st_ino, prefixes)
                cached = _STATIC_TOPOLOGY_CACHE.get(cache_key)
                if cached is not None:
                    # Refresh LRU order.
                    _STATIC_TOPOLOGY_CACHE[cache_key] = _STATIC_TOPOLOGY_CACHE.pop(cache_key)
                    return cached
                with np.load(resolved, allow_pickle=False) as st:
                    keys = [k for k in st.files if prefixes is None or k.startswith(prefixes)]
                    _check_column_budget(st, keys)
                    loaded = {k: st[k] for k in keys}
                if sum(a.nbytes for a in loaded.values()) > 192 * 1024 * 1024:
                    return loaded
                _STATIC_TOPOLOGY_CACHE[cache_key] = loaded
                max_bytes = 192 * 1024 * 1024
                while len(_STATIC_TOPOLOGY_CACHE) > 1:
                    total_bytes = sum(
                        sum(int(getattr(arr, "nbytes", 0)) for arr in entry.values())
                        for entry in _STATIC_TOPOLOGY_CACHE.values()
                    )
                    if len(_STATIC_TOPOLOGY_CACHE) <= 6 and total_bytes <= max_bytes:
                        break
                    oldest = next(iter(_STATIC_TOPOLOGY_CACHE))
                    _STATIC_TOPOLOGY_CACHE.pop(oldest, None)
                return loaded
        except CadError:
            raise
        except Exception:
            continue
    return {}


def _apply_rigid_pose(v_local, point_body_idx, arrays: dict):
    """Transform local rigid vertices to world coordinates using body_poses or body_positions+body_rotations."""
    import numpy as np

    vl = np.asarray(v_local, dtype=np.float64)
    n_verts = len(vl)
    if point_body_idx is not None and len(point_body_idx) == n_verts:
        b_idx = np.asarray(point_body_idx, dtype=np.int64).ravel()
    else:
        b_idx = np.zeros(n_verts, dtype=np.int64)
    n_bodies = int(b_idx.max()) + 1 if b_idx.size else 0
    world_v = np.empty_like(vl)
    for bi in range(n_bodies):
        sel = b_idx == bi
        if not np.any(sel):
            continue
        if "body_poses" in arrays:
            pose = np.asarray(arrays["body_poses"], dtype=np.float64)[bi]
            pos_b = pose[:3]
            rot_b = _quat_to_rot(pose[3:7])
        elif "body_positions" in arrays and "body_rotations" in arrays:
            pos_b = np.asarray(arrays["body_positions"], dtype=np.float64)[bi]
            rot_b = np.asarray(arrays["body_rotations"], dtype=np.float64)[bi]
        else:
            raise CadError("invalid_result", "Missing rigid body_poses or body_positions+body_rotations.")
        world_v[sel] = vl[sel] @ rot_b.T + pos_b
    return world_v


_RIGID_CREASE_COS_THRESHOLD = math.cos(math.radians(35.0))


def _project_cell_to_vertex(raw_tris, cell_vals, n_verts: int, positions):
    """Area-weighted projection of per-triangle scalar/vector values onto mesh vertices."""
    import numpy as np

    tris = np.asarray(raw_tris, dtype=np.int64)
    p0 = positions[tris[:, 0]]
    p1 = positions[tris[:, 1]]
    p2 = positions[tris[:, 2]]
    areas = 0.5 * np.linalg.norm(np.cross(p1 - p0, p2 - p0), axis=1)
    areas = np.maximum(areas, 1e-30)

    vals = np.asarray(cell_vals, dtype=np.float64)
    w_sum = np.zeros(n_verts, dtype=np.float64)
    for corner in range(3):
        np.add.at(w_sum, tris[:, corner], areas)
    w_safe = np.maximum(w_sum, 1e-30)

    if vals.ndim == 1:
        acc = np.zeros(n_verts, dtype=np.float64)
        weighted = vals * areas
        for corner in range(3):
            np.add.at(acc, tris[:, corner], weighted)
        return acc / w_safe
    acc = np.zeros((n_verts, vals.shape[1]), dtype=np.float64)
    weighted = vals * areas[:, None]
    for corner in range(3):
        np.add.at(acc, tris[:, corner], weighted)
    return acc / w_safe[:, None]


def _project_cell_force_to_vertex(raw_tris, cell_force, n_verts: int, positions, tri_areas=None):
    """Conservative smooth-group projection of extensive per-triangle force vectors (N) onto vertices.

    Converts cell force (N) to traction (Pa = N/m^2), projects traction within each smooth face group
    using area weighting, and multiplies back by each vertex's barycentric dual control area
    A_v = sum_{T ni v} (1/3) * A_T, guaranteeing exact force conservation sum_v F_v == sum_T F_T.
    """
    import numpy as np

    tris = np.asarray(raw_tris, dtype=np.int64)
    if tri_areas is None:
        p0 = positions[tris[:, 0]]
        p1 = positions[tris[:, 1]]
        p2 = positions[tris[:, 2]]
        areas = np.maximum(0.5 * np.linalg.norm(np.cross(p1 - p0, p2 - p0), axis=1), 1e-30)
    else:
        areas = np.maximum(np.asarray(tri_areas, dtype=np.float64), 1e-30)

    force = np.asarray(cell_force, dtype=np.float64)
    if force.ndim == 1:
        traction = force / areas
        v_traction = _project_cell_to_vertex(tris, traction, n_verts, positions)
    else:
        traction = force / areas[:, None]
        v_traction = _project_cell_to_vertex(tris, traction, n_verts, positions)

    dual_area = np.zeros(n_verts, dtype=np.float64)
    third_areas = areas / 3.0
    for corner in range(3):
        np.add.at(dual_area, tris[:, corner], third_areas)

    if v_traction.ndim == 1:
        return v_traction * dual_area
    return v_traction * dual_area[:, None]


def _split_mesh_crease_vertices(
    tris_i64,
    positions,
    tri_normals,
    *,
    face_ids=None,
    tri_body_index=None,
    cos_threshold: float = _RIGID_CREASE_COS_THRESHOLD,
):
    """Decouple shared vertices across sharp crease edges or distinct CAD face_ids.

    Returns (split_tris_i64, vertex_source_i64_or_None). When no vertex needs
    splitting, returns (tris_i64, None) without copying vertex arrays.
    """
    import numpy as np

    n_tris = int(len(tris_i64))
    n_verts = int(len(positions))
    if n_tris <= 1 or n_verts <= 0:
        return tris_i64, None

    flat_v = tris_i64.ravel()
    flat_t = np.repeat(np.arange(n_tris, dtype=np.int64), 3)

    # Vectorized star-compatibility precheck: if every triangle touching vertex v is
    # compatible with the first triangle touching v, all incident triangles form a
    # single smooth group and require no splitting.
    first_tri = np.full(n_verts, -1, dtype=np.int64)
    first_tri[flat_v[::-1]] = flat_t[::-1]
    ref_t = first_tri[flat_v]
    dots = np.einsum("ij,ij->i", tri_normals[flat_t], tri_normals[ref_t])
    mismatch = dots < cos_threshold
    if face_ids is not None:
        mismatch |= face_ids[flat_t] != face_ids[ref_t]
    if tri_body_index is not None:
        mismatch |= tri_body_index[flat_t] != tri_body_index[ref_t]

    if not np.any(mismatch):
        return tris_i64, None

    flagged_verts = np.unique(flat_v[mismatch])
    flagged_mask = np.zeros(n_verts, dtype=bool)
    flagged_mask[flagged_verts] = True

    inc_sel = flagged_mask[flat_v]
    inc_v = flat_v[inc_sel]
    inc_pos = np.flatnonzero(inc_sel)

    order = np.argsort(inc_v, kind="stable")
    sorted_v = inc_v[order]
    sorted_pos = inc_pos[order]
    uniq_v, start_idx, counts = np.unique(sorted_v, return_index=True, return_counts=True)

    new_flat_v = flat_v.copy()
    extra_sources: list[int] = []
    next_v = n_verts

    for v_id, start, cnt in zip(uniq_v.tolist(), start_idx.tolist(), counts.tolist()):
        if cnt <= 1:
            continue
        pos_slice = sorted_pos[start : start + cnt]
        tri_slice = pos_slice // 3
        n_slice = tri_normals[tri_slice]
        f_slice = face_ids[tri_slice] if face_ids is not None else None
        b_slice = tri_body_index[tri_slice] if tri_body_index is not None else None

        visited = [False] * cnt
        group_idx = 0
        for i in range(cnt):
            if visited[i]:
                continue
            comp = [i]
            visited[i] = True
            head = 0
            while head < len(comp):
                cur = comp[head]
                head += 1
                nc = n_slice[cur]
                fc = f_slice[cur] if f_slice is not None else None
                bc = b_slice[cur] if b_slice is not None else None
                for j in range(cnt):
                    if visited[j]:
                        continue
                    if fc is not None and f_slice[j] != fc:
                        continue
                    if bc is not None and b_slice[j] != bc:
                        continue
                    if (
                        float(nc[0] * n_slice[j, 0] + nc[1] * n_slice[j, 1] + nc[2] * n_slice[j, 2])
                        >= cos_threshold
                    ):
                        visited[j] = True
                        comp.append(j)
            if group_idx > 0:
                assigned_v = next_v
                next_v += 1
                extra_sources.append(v_id)
                for idx_in_slice in comp:
                    new_flat_v[pos_slice[idx_in_slice]] = assigned_v
            group_idx += 1

    if not extra_sources:
        return tris_i64, None

    vertex_source = np.concatenate(
        (np.arange(n_verts, dtype=np.int64), np.asarray(extra_sources, dtype=np.int64))
    )
    return new_flat_v.reshape(n_tris, 3), vertex_source


def _fs_path(path: Path | str) -> Path:
    raw = os.path.abspath(os.fspath(path))
    if os.name == "nt" and len(raw) >= 235 and not raw.startswith("\\\\?\\"):
        raw = ("\\\\?\\UNC\\" + raw[2:]) if raw.startswith("\\\\") else ("\\\\?\\" + raw)
    return Path(raw)


def _member_header(stream):
    import numpy as np

    version = np.lib.format.read_magic(stream)
    if version not in ((1, 0), (2, 0)):
        raise ValueError("Unsupported NPY version")
    # NumPy checks max_header_size only after reading the declared length.
    prefix = stream.read(2 if version == (1, 0) else 4)
    length = int.from_bytes(prefix, "little")
    if length > 10_000:
        raise ValueError("Oversized NPY header")
    header = io.BytesIO(prefix + stream.read(length))
    if version == (1, 0):
        return np.lib.format.read_array_header_1_0(header)
    return np.lib.format.read_array_header_2_0(header)


def _npz_shapes(path):
    """Read bounded NPY headers only. Validate lengths before numpy allocates."""
    if not path.is_file():
        raise CadError("invalid_path", "The result snapshot is missing.")
    if path.stat().st_size > MAX_SOURCE_BYTES:
        raise CadError("result_too_large", "Snapshot exceeds source limit.")
    shapes = {}
    try:
        with ZipFile(path) as archive:
            names = set()
            for member in archive.infolist():
                key = member.filename.removesuffix(".npy")
                if key in names:
                    raise ValueError("Duplicate snapshot member")
                names.add(key)
                if not member.filename.endswith(".npy"):
                    continue
                with archive.open(member) as stream:
                    shape, _, dtype = _member_header(stream)
                    if (dtype.hasobject or dtype.itemsize <= 0 or len(shape) > 64
                            or any(type(n) is not int or n < 0 for n in shape)
                            or math.prod(max(n, 1) for n in shape) * dtype.itemsize > sys.maxsize):
                        raise ValueError("Invalid member")
                    if key in ("coordinates", "x", "vertices_local", "rigid_vertices_local") and dtype.kind not in "iuf":
                        raise ValueError("Invalid coordinate dtype")
                    size = math.prod(shape) * dtype.itemsize
                    if size != member.file_size - stream.tell():
                        raise ValueError("Inconsistent member size")
                    shapes[key] = shape
    except (BadZipFile, ValueError, EOFError, OverflowError, TypeError) as exc:
        raise CadError("invalid_result", "Invalid NPZ member header or length.") from exc
    return shapes


def _check_column_budget(data, keys):
    """Bound the actual inflation, including the parallel decoder and NumPy fallback."""
    wanted = set(keys)
    total = 0
    for info in data.zip.infolist():
        if info.filename.removesuffix(".npy") in wanted:
            total += info.file_size
    if total > MAX_SOURCE_BYTES:
        raise CadError("result_too_large", "Selected snapshot columns exceed the source limit.",
                       {"required_bytes": total, "budget_bytes": MAX_SOURCE_BYTES})


def snapshot_clock(path):
    """Read only bounded scalar members, never the particle or grid columns."""
    import numpy as np

    values = {}
    try:
        with ZipFile(_fs_path(path)) as archive:
            for entry in archive.infolist():
                if entry.filename not in ("step.npy", "time.npy", "time_s.npy"):
                    continue
                key = entry.filename[:-4]
                if key in values or entry.file_size > 10012 + 8:
                    raise ValueError("Invalid snapshot coordinate")
                with archive.open(entry) as stream:
                    shape, _, dtype = _member_header(stream)
                    if (shape or dtype.kind not in ("iu" if key == "step" else "iuf")
                            or dtype.itemsize > 8 or entry.file_size - stream.tell() != dtype.itemsize):
                        raise ValueError("Invalid snapshot coordinate")
                    value = np.frombuffer(stream.read(), dtype=dtype).item()
                    if value < 0 or not math.isfinite(value):
                        raise ValueError("Invalid snapshot coordinate")
                    values[key] = value
        if "time_s" in values and "time" in values and values["time_s"] != values["time"]:
            raise ValueError("Conflicting snapshot times")
    except (BadZipFile, EOFError, OSError, ValueError, OverflowError) as exc:
        raise ValueError("无法核实快照内的物理步号或时间。") from exc
    return values.get("step"), values.get("time_s", values.get("time"))


def _particle_fields(shapes, count):
    """Canonical field order and source column, without reading point or grid data."""
    sources = {}
    for key in ("displacement", "velocity"):
        src = "v" if key == "velocity" and key not in shapes else key
        if shapes.get(src) == (count, 3):
            for suffix in ("magnitude", "x", "y", "z"):
                sources[key + "_" + suffix] = src
    for key, derived in (("stress", ("von_mises", "mean")), ("strain", ("equivalent", "volumetric")),
                         ("plastic_strain", ())):
        shape = shapes.get(key, ())
        tensor = len(shape) == 2 and shape[0] == count and shape[1] >= 6
        if key == "plastic_strain":
            for alias in ("equiv_plastic_strain", "ep_eq", "accumulated_plastic_strain", key):
                if shapes.get(alias) == (count,) or (alias == key and tensor):
                    sources["equiv_plastic_strain"] = alias
                    break
        if tensor:
            for suffix in (*derived, "xx", "yy", "zz", "xy", "xz", "yz"):
                sources[key + "_" + suffix] = key
    for key in ("pressure", "mass", "volume", "body_id", "region_id", "material_id", "body_index"):
        src = "point_body_index" if key == "body_index" and key not in shapes else key
        if shapes.get(src) == (count,):
            sources[key] = src
    return sources


def _mesh_fields(shapes, count, phase, n_tris):
    """Canonical field order and minimal source column for mesh/rigid phases."""
    sources = {}
    reconstruct_rigid = (
        phase == "rigid"
        and "coordinates" not in shapes
        and "x" not in shapes
        and "vertices_local" in shapes
    )
    if shapes.get("displacement") == (count, 3):
        for suffix in ("magnitude", "x", "y", "z"):
            sources["displacement_" + suffix] = "displacement"
    elif reconstruct_rigid:
        ref_src = "reference_coordinates" if shapes.get("reference_coordinates") == (count, 3) else "vertices_local"
        for suffix in ("magnitude", "x", "y", "z"):
            sources["displacement_" + suffix] = ref_src

    vel_src = "velocity" if "velocity" in shapes else ("v" if "v" in shapes else None)
    if vel_src and shapes.get(vel_src) == (count, 3):
        for suffix in ("magnitude", "x", "y", "z"):
            sources["velocity_" + suffix] = vel_src
    elif reconstruct_rigid and ("body_twists" in shapes or "body_velocities" in shapes):
        twist_src = "body_twists" if "body_twists" in shapes else "body_velocities"
        for suffix in ("magnitude", "x", "y", "z"):
            sources["velocity_" + suffix] = twist_src

    if phase == "rigid":
        return sources

    for key, derived in (
        ("stress", ("von_mises", "mean")),
        ("strain", ("equivalent", "volumetric")),
        ("plastic_strain", ()),
    ):
        shape = shapes.get(key, ())
        tensor = len(shape) == 2 and shape[0] == count and shape[1] >= 6
        if key == "plastic_strain":
            for alias in ("equiv_plastic_strain", "ep_eq", "accumulated_plastic_strain", key):
                if shapes.get(alias) == (count,) or (alias == key and tensor):
                    sources["equiv_plastic_strain"] = alias
                    break
        if tensor:
            for suffix in (*derived, "xx", "yy", "zz", "xy", "xz", "yz"):
                sources[key + "_" + suffix] = key

    if shapes.get("pressure") == (count,):
        sources["pressure"] = "pressure"

    if n_tris > 0:
        def _has_shape(key, ndim, cols=None, allow_vertex=True):
            sh = shapes.get(key)
            if sh is None or len(sh) != ndim:
                return False
            if cols is not None and sh[1] != cols:
                return False
            return sh[0] == n_tris or (allow_vertex and sh[0] == count)

        if _has_shape("contact_normal_traction_pa", 1):
            sources["contact_normal_traction"] = "contact_normal_traction_pa"
        elif _has_shape("contact_normal_force", 2, 3, allow_vertex=False):
            sources["contact_normal_traction"] = "contact_normal_force"

        if _has_shape("contact_tangent_traction_pa", 2, 3):
            for suffix in ("magnitude", "x", "y", "z"):
                sources["contact_tangent_traction_" + suffix] = "contact_tangent_traction_pa"
        elif _has_shape("contact_tangent_traction_pa", 1):
            sources["contact_tangent_traction_magnitude"] = "contact_tangent_traction_pa"
        elif _has_shape("contact_tangent_force", 2, 3, allow_vertex=False):
            for suffix in ("magnitude", "x", "y", "z"):
                sources["contact_tangent_traction_" + suffix] = "contact_tangent_force"

        if _has_shape("contact_normal_force", 2, 3):
            for suffix in ("magnitude", "x", "y", "z"):
                sources["contact_normal_force_" + suffix] = "contact_normal_force"

        if _has_shape("contact_tangent_force", 2, 3):
            for suffix in ("magnitude", "x", "y", "z"):
                sources["contact_tangent_force_" + suffix] = "contact_tangent_force"

    for key in ("mass", "volume", "body_id", "region_id", "material_id", "body_index"):
        src = "point_body_index" if key == "body_index" and key not in shapes else key
        if shapes.get(src) == (count,):
            sources[key] = src
    return sources


def _field_description(key):
    label, unit = _FIELD_METADATA.get(key, (key, ""))
    return {"key": key, "label": label, **({"unit": unit} if unit else {})}


_MOTION_SCALARS = frozenset(
    f"{name}_{axis}" for name in ("displacement", "velocity") for axis in ("magnitude", "x", "y", "z")
)


def _default_scalar(phase, key):
    key = key.lower()
    if phase == "rigid":
        return key in _MOTION_SCALARS or key in {"displacement", "velocity", "displacement_m", "velocity_m_per_s", "velocity_m_s"}
    if key in {"displacement_m_magnitude", "velocity_m_per_s_magnitude", "velocity_m_s_magnitude"}:
        return False  # Legacy VTU aliases remain explicitly selectable.
    if phase in ("solid", "water") and key in {"mass", "mass_kg", "volume", "volume_m3"}:
        return False
    return phase != "solid" or key not in {"stress_mean", "stress_mean_pa"}


def _select_scalars(sources, phase, requested):
    if requested is None:
        return {k: v for k, v in sources.items() if _default_scalar(phase, k)}
    if requested == "position" or (phase == "rigid" and requested and requested not in sources):
        return {}
    # Legacy unindexed views use an empty string for a phase's first field.
    chosen = requested if requested in sources else next((k for k in sources if _default_scalar(phase, k)), None)
    return {chosen: sources[chosen]} if chosen else {}


def _display_count(count, phase, *, mesh, full_resolution, json_output):
    if count <= MAX_POINTS:
        return count
    if full_resolution or mesh:
        raise CadError("point_budget_exceeded", f"{phase} has {count} points, exceeding the display limit of {MAX_POINTS}.",
                       {"phase": phase, "actual_points": count, "max_points": MAX_POINTS})
    return min(MAX_POINTS, MAX_PREVIEW_POINTS) if json_output else MAX_POINTS


def _phase_plan(path, phase, requested, published=None, *, full_resolution=False, json_output=False):
    shapes = _npz_shapes(_fs_path(path))
    for candidate in _topology_candidates(path):
        if candidate.is_file():
            static = _npz_shapes(candidate)
            for key, shape in static.items():
                if key.startswith(phase + "_"):
                    suffix = key[len(phase) + 1:]
                    if phase == "rigid" or suffix == "mass" or (phase == "solid" and suffix in ("body_id", "region_id", "material_id")):
                        shapes.setdefault(suffix, shape)
                elif phase == "rigid":
                    shapes.setdefault(key, shape)
            break
    coord = shapes.get("coordinates", shapes.get("x", shapes.get("vertices_local", ())))
    if len(coord) != 2 or coord[1] != 3 or coord[0] < 1:
        raise CadError("invalid_result", "Invalid particle coordinates.")
    count = coord[0]
    mesh = "triangles" in shapes or phase == "rigid"
    display_count = _display_count(count, phase, mesh=mesh, full_resolution=full_resolution, json_output=json_output)
    triangles_shape = shapes.get("triangles", (0,))
    if not triangles_shape:
        raise CadError("invalid_result", "Invalid mesh connectivity.")
    n_tris = (
        triangles_shape[0]
        if len(triangles_shape) == 2 and triangles_shape[1] == 3 and triangles_shape[0] > 0
        else 0
    )
    if mesh:
        sources = _mesh_fields(shapes, count, phase, n_tris)
    else:
        sources = _particle_fields(shapes, count)

    if requested == "positions":
        requested = "position"
    geometry_only = requested == "position" and (published is None or "position" in published)
    if published is not None:
        sources = {
            key: column
            for key, column in sources.items()
            if (
                key in published
                or column in published
                or (column == "v" and "velocity" in published)
                or (mesh and key.startswith("displacement_") and "displacement" in published)
                or (mesh and key.startswith("velocity_") and "velocity" in published)
            )
        }
        if requested and not geometry_only and requested not in sources:
            raise CadError("field_unavailable", f"当前 {phase} 样本没有粒子场 {requested}，未替换为其他场。")
    selected = _select_scalars(sources, phase, requested)
    needed = set(selected.values()) | {"coordinates", "x", "active", "particle_id", "particle_ids", "time_s", "time", "step"}
    if "body_names" in shapes:
        needed.add("body_names")
    if "body_index" in shapes or "point_body_index" in shapes:
        needed.update(("body_index", "point_body_index"))
    if mesh:
        needed.update((
            "triangles",
            "face_ids",
            "triangle_face_id",
            "triangle_body_index",
            "body_names",
            "body_index",
            "point_body_index",
        ))
        if phase == "rigid" and "coordinates" not in shapes and "x" not in shapes:
            needed.update(("vertices_local", "body_poses", "body_positions", "body_rotations"))
        return count * (4 + len(selected)) + n_tris * 3, (sources, needed, selected)
    return display_count * (4 + len(selected)), (sources, needed, selected)


def _particle_ids(values, count, mask=None):
    import numpy as np

    if values is None:
        return np.arange(count, dtype="<u4") if mask is None else np.ascontiguousarray(mask, dtype="<u4")
    ids = np.asarray(values)
    if ids.shape != (count,) or ids.dtype.kind not in "iu":
        raise CadError("invalid_result", "Invalid particle ID column.")
    if mask is not None:
        ids = ids[mask]
    if ids.dtype == np.dtype("<u4"):
        return np.ascontiguousarray(ids)
    if ids.size and (int(ids.min()) < 0 or int(ids.max()) > 0xffffffff):
        raise CadError("unsupported_particle_id", "Particle IDs exceed the MPB1 unsigned 32-bit range.")
    return np.ascontiguousarray(ids, dtype="<u4")


@lru_cache(maxsize=1)
def _cad_deflate():
    """Use only the CAD runtime's bundled codec, never search the workspace or PATH."""
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        return None
    folder = Path(sys.prefix) / "Lib/site-packages/cadquery_ocp_novtk.libs"
    try:
        paths = list(folder.glob("deflate-*.dll"))
        if len(paths) != 1:
            return None
        lib = ctypes.CDLL(str(paths[0]))
        ptr, size = ctypes.c_void_p, ctypes.c_size_t
        lib.libdeflate_alloc_decompressor.argtypes = []
        lib.libdeflate_alloc_decompressor.restype = ptr
        lib.libdeflate_free_decompressor.argtypes = [ptr]
        lib.libdeflate_free_decompressor.restype = None
        lib.libdeflate_deflate_decompress_ex.argtypes = [ptr, ptr, size, ptr, size, ctypes.POINTER(size), ptr]
        lib.libdeflate_deflate_decompress_ex.restype = ctypes.c_int
        lib.libdeflate_crc32.argtypes = [ctypes.c_uint32, ptr, size]
        lib.libdeflate_crc32.restype = ctypes.c_uint32
        return lib
    except (AttributeError, OSError):
        return None


def _inflate_column(lib, mapping, offset, member):
    """Decode exactly one bounded NPY, keeping its storage as the array backing."""
    import numpy as np

    length = member.file_size
    if (offset < 0 or not 0 < length <= MAX_SOURCE_BYTES
            or not 0 < member.compress_size <= len(mapping) - offset):
        raise CadError("invalid_result", "Invalid compressed column length.")
    raw = np.empty(length, dtype=np.uint8)
    decoder = lib.libdeflate_alloc_decompressor()
    if not decoder:
        raise CadError("result_read_failed", "Cannot allocate snapshot decompressor.")
    try:
        used = ctypes.c_size_t()
        # A null output-length pointer requires exactly file_size output bytes.
        status = lib.libdeflate_deflate_decompress_ex(
            decoder, np.frombuffer(mapping, dtype=np.uint8).ctypes.data + offset, member.compress_size,
            raw.ctypes.data, length, ctypes.byref(used), None)
        if status or used.value != member.compress_size or lib.libdeflate_crc32(0, raw.ctypes.data, length) != member.CRC:
            raise CadError("invalid_result", "Corrupt compressed snapshot column.")
    finally:
        lib.libdeflate_free_decompressor(decoder)
    # NumPy's default header cap is 10,000 bytes plus magic and length.
    stream = io.BytesIO(raw[:10012])
    shape, fortran, dtype = _member_header(stream)
    if dtype.hasobject or any(n < 0 for n in shape) or math.prod(shape) * dtype.itemsize != length - stream.tell():
        raise CadError("invalid_result", "Invalid snapshot column shape.")
    return np.ndarray(shape, dtype=dtype, buffer=raw, offset=stream.tell(), order="F" if fortran else "C")


def _read_snapshot_columns(data, needed):
    keys = [key for key in data.files if needed is None or key in needed]
    _check_column_budget(data, keys)
    large = {}
    if needed is not None:
        large = {info.filename[:-4]: info for info in data.zip.infolist()
                 if info.filename.endswith(".npy") and info.filename[:-4] in needed
                 and info.file_size >= 1024 * 1024}
    if len(large) < 2:
        return {key: data[key] for key in keys}, None

    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack

    with ExitStack() as stack:
        lib = _cad_deflate()
        offsets = {}
        mapping = None
        if lib is not None:
            # ZipFile validates local headers and overlapping entries. Take
            # positions before any concurrent archive reads on this handle.
            fp = data.zip.fp
            for key, info in large.items():
                if info.compress_type == ZIP_DEFLATED and info.file_size <= MAX_SOURCE_BYTES:
                    with data.zip.open(info):
                        offsets[key] = fp.tell()
            if offsets:
                try:
                    mapping = stack.enter_context(mmap.mmap(fp.fileno(), 0, access=mmap.ACCESS_READ))
                except (OSError, ValueError):
                    offsets.clear()

        # Only plain particle plans with no active mask can reduce coordinates
        # and narrow validated IDs independently of the other columns.
        coord = "coordinates" if "coordinates" in keys else "x"
        native_id = "particle_id" if "particle_id" in keys else "particle_ids"

        def read_column(key):
            import numpy as np

            if key in offsets:
                column = _inflate_column(lib, mapping, offsets[key], large[key])
            else:
                column = data[key]
            bounds = None
            if "active" not in keys and "triangles" not in keys:
                if key == coord and column.dtype == np.float32 and column.ndim == 2 and column.shape[1] == 3:
                    bounds = _coordinate_bounds(column)
                elif key == native_id and column.ndim == 1:
                    column = _particle_ids(column, len(column))
            return column, bounds

        with ThreadPoolExecutor(max_workers=3) as pool:
            pending = {key: pool.submit(read_column, key) for key in large}
            columns = {key: pending[key].result()[0] if key in pending else data[key] for key in keys}
            bounds = pending[coord].result()[1] if coord in pending else None
            return columns, bounds


def _vector_magnitude(values):
    import numpy as np

    # Preserve float64 products and x+y+z order without promoting the entire
    # input and allocating another N x 3 matrix for the squared components.
    squared = np.empty(len(values), dtype=np.float64)
    block = 32768  # Limit temporary storage to 256 KiB.
    scratch = np.empty(min(len(values), block), dtype=np.float64)
    for start in range(0, len(values), block):
        xyz = values[start:start + block]
        result = squared[start:start + block]
        tmp = scratch[:len(xyz)]
        np.square(xyz[:, 0], dtype=np.float64, out=result)
        for axis in (1, 2):
            np.square(xyz[:, axis], dtype=np.float64, out=tmp)
            result += tmp
        np.sqrt(result, out=result)
    return squared


def _coordinate_bounds(positions):
    # Reducing three strided columns avoids the expensive short-row reduction.
    return [[float(col.min()) for col in positions.T], [float(col.max()) for col in positions.T]]


def _read_phase_npz_arrays(
    path: Path, phase_key: str, plan=None, origin_offset_m=None, *, defer_positions_f32: bool = False,
    full_resolution: bool = False, json_output: bool = False,
) -> tuple[dict, dict, float | None, int | None]:
    import numpy as np

    fs_p = _fs_path(path)
    if not fs_p.is_file():
        raise CadError("invalid_path", f"The {phase_key} snapshot file is missing.")
    if fs_p.stat().st_size > MAX_SOURCE_BYTES:
        raise CadError("result_too_large", "Each result snapshot must be at most 512 MB.")

    if plan is None:
        _, plan = _phase_plan(path, phase_key, None, full_resolution=full_resolution, json_output=json_output)
    needed = plan[1]
    selected_fields = plan[2]
    if phase_key == "rigid":
        static_topo = _find_static_topology(path, (
            "rigid_", "triangles", "body_names", "body_index", "point_body_index",
            "triangle_body_index", "face_ids", "triangle_face_id", "vertices_local", "reference_coordinates",
            "initial_body_", "reference_body_", "body_poses", "body_positions", "body_rotations",
            "grid_origin_m",
        ))
    else:
        defaults = ("mass", "material_id", "body_id", "region_id")
        keys = tuple(phase_key + "_" + k for k in defaults if needed is None or k in needed) + ("grid_origin_m",)
        static_topo = _find_static_topology(path, keys)

    with np.load(fs_p, allow_pickle=False) as data:
        merged: dict = {}
        # Static topology provides defaults for unchanging arrays when omitted per frame (supporting both unprefixed and rigid_* keys)
        if phase_key == "rigid":
            topo_aliases = (
                ("triangles", ("triangles", "rigid_triangles")),
                ("body_names", ("body_names", "rigid_body_names")),
                ("body_index", ("body_index", "point_body_index", "rigid_point_body_index", "rigid_body_index")),
                ("triangle_body_index", ("triangle_body_index", "rigid_triangle_body_index")),
                ("face_ids", ("face_ids", "triangle_face_id", "rigid_face_ids")),
                ("vertices_local", ("vertices_local", "rigid_vertices_local")),
                ("reference_coordinates", ("reference_coordinates", "rigid_reference_coordinates")),
            )
            for canonical_key, candidates in topo_aliases:
                for ck in candidates:
                    if ck in static_topo:
                        merged[canonical_key] = static_topo[ck]
                        break
        elif phase_key == "solid":
            if "solid_mass" in static_topo and "mass" not in data.files:
                merged["mass"] = static_topo["solid_mass"]
            if "solid_reference_coordinates" in static_topo and "reference_coordinates" not in data.files:
                merged["reference_coordinates"] = static_topo["solid_reference_coordinates"]
            for topo_key, dst_key in (
                ("solid_material_id", "material_id"),
                ("solid_body_id", "body_id"),
                ("solid_region_id", "region_id"),
            ):
                if topo_key in static_topo and dst_key not in data.files:
                    merged[dst_key] = static_topo[topo_key]
        elif phase_key == "water" and "water_mass" in static_topo and "mass" not in data.files:
            merged["mass"] = static_topo["water_mass"]

        columns, bounds = _read_snapshot_columns(data, needed)
        merged.update(columns)
        if "point_body_index" in merged and "body_index" not in merged:
            merged["body_index"] = merged["point_body_index"]

        names = set(merged.keys())
        pos_key = "coordinates" if "coordinates" in names else ("x" if "x" in names else None)

        time_val: float | None = None
        for tk in ("time_s", "time"):
            if tk in names and np.asarray(merged[tk]).shape == ():
                t_float = float(merged[tk])
                if np.isfinite(t_float):
                    time_val = t_float
                break

        step_val: int | None = None
        if "step" in names and np.asarray(merged["step"]).shape == ():
            step_val = int(merged["step"])

        # Reconstruct world rigid vertices from static vertices_local + per-step 6-DOF pose if coordinates omitted
        reconstructed_disp = None
        reconstructed_vel = None
        if not pos_key and phase_key == "rigid" and "vertices_local" in names:
            v_local = np.asarray(merged["vertices_local"], dtype=np.float64)
            b_idx = np.asarray(merged["body_index"], dtype=np.int64).ravel() if "body_index" in names else np.zeros(len(v_local), dtype=np.int64)
            raw_positions = _apply_rigid_pose(v_local, b_idx, merged)
            need_reconstructed_vel = selected_fields is None or any(
                k.startswith("velocity_") for k in selected_fields
            )
            need_reconstructed_disp = selected_fields is None or any(
                k.startswith("displacement_") for k in selected_fields
            )
            if need_reconstructed_vel and ("body_twists" in names or "body_velocities" in names):
                vel_v = np.zeros_like(v_local)
                n_bodies = int(b_idx.max()) + 1 if b_idx.size else 0
                for bi in range(n_bodies):
                    sel = b_idx == bi
                    if not np.any(sel):
                        continue
                    pos_b = (
                        np.asarray(merged["body_poses"], dtype=np.float64)[bi, :3]
                        if "body_poses" in names
                        else np.asarray(merged["body_positions"], dtype=np.float64)[bi]
                    )
                    tw = np.asarray(merged["body_twists" if "body_twists" in names else "body_velocities"], dtype=np.float64)[bi]
                    lin_v, ang_v = tw[:3], tw[3:6]
                    vel_v[sel] = lin_v + np.cross(ang_v, raw_positions[sel] - pos_b)
                reconstructed_vel = vel_v
            if need_reconstructed_disp:
                ref_c = _reconstruct_rigid_reference_coordinates(
                    raw_positions, v_local, b_idx, merged, static_topo, step_val, time_val, snap_path=path
                )
                if ref_c is not None and ref_c.shape == raw_positions.shape:
                    reconstructed_disp = raw_positions - ref_c
        else:
            if not pos_key:
                raise CadError("invalid_result", f"Missing particle coordinates in {path.name}.")
            raw_positions = np.asarray(merged[pos_key])
            if raw_positions.dtype.kind not in "iuf":
                raise CadError("invalid_result", f"Invalid coordinate dtype in {path.name}.")
            if not plan or raw_positions.dtype != np.float32 or "triangles" in names or phase_key == "rigid":
                raw_positions = np.asarray(raw_positions, dtype=np.float64)

        if raw_positions.ndim != 2 or raw_positions.shape[1] != 3:
            raise CadError("invalid_result", f"Invalid coordinate shape in {path.name}.")
        raw_count = int(raw_positions.shape[0])
        if raw_count < 1:
            raise CadError("invalid_result", f"Invalid particle count in {path.name}.")
        display_limit = _display_count(raw_count, phase_key, mesh="triangles" in names or phase_key == "rigid",
                                       full_resolution=full_resolution, json_output=json_output)

        mask = None
        if "active" in names:
            active = np.asarray(merged["active"])
            if active.shape == (raw_count,):
                keep = active > 0
                if not keep.all():
                    mask = np.flatnonzero(keep)

        positions = raw_positions[mask] if mask is not None else raw_positions
        count = int(positions.shape[0])
        if count < 1:
            raise CadError("invalid_result", f"The {phase_key} snapshot has no active particles.")

        if bounds is None or mask is not None:
            bounds = _coordinate_bounds(positions)
        if not np.all(np.isfinite(bounds)):
            raise CadError("invalid_result", f"Non-finite coordinates in {path.name}.")

        # One deterministic draw per disjoint stratum of the active population.
        # Keep the full active bounds, and apply the same source rows to IDs and fields.
        active_count = count
        if count > display_limit:
            edges = np.arange(display_limit + 1, dtype=np.int64) * count // display_limit
            chosen = np.random.default_rng(0x50415254).integers(edges[:-1], edges[1:])
            mask = chosen if mask is None else mask[chosen]
            positions = raw_positions[mask]
            count = display_limit

        scalar_arrays: dict = _ScalarArrays(plan[2] if plan else None)
        ranges: dict[str, list[float]] = {}
        fields: list[dict] = []

        def _read_particle_array(key: str):
            if key not in names:
                return None
            arr = np.asarray(merged[key])
            if arr.ndim < 1 or arr.shape[0] != raw_count:
                return None
            if mask is not None:
                arr = arr[mask]
            if key not in ("velocity", "v", "displacement") or arr.dtype != np.float32:
                arr = np.asarray(arr, dtype=np.float64)
            return arr

        # 1. Displacement (vector -> magnitude + x/y/z)
        disp = _read_particle_array("displacement")
        if disp is None and reconstructed_disp is not None:
            disp = reconstructed_disp[mask] if mask is not None else reconstructed_disp
        if disp is not None and disp.ndim == 2 and disp.shape[1] == 3:
            if not plan or "displacement_magnitude" in plan[2]:
                _scalar_array_entry(scalar_arrays, ranges, fields, "displacement_magnitude", _vector_magnitude(disp))
            for idx, axis in enumerate(("x", "y", "z")):
                _scalar_array_entry(scalar_arrays, ranges, fields, f"displacement_{axis}", disp[:, idx])

        # 2. Velocity (vector -> magnitude + x/y/z)
        vel_key = "velocity" if "velocity" in names else ("v" if "v" in names else None)
        vel = _read_particle_array(vel_key) if vel_key else None
        if vel is None and reconstructed_vel is not None:
            vel = reconstructed_vel[mask] if mask is not None else reconstructed_vel
        if vel is not None and vel.ndim == 2 and vel.shape[1] == 3:
            if not plan or "velocity_magnitude" in plan[2]:
                _scalar_array_entry(scalar_arrays, ranges, fields, "velocity_magnitude", _vector_magnitude(vel))
            for idx, axis in enumerate(("x", "y", "z")):
                _scalar_array_entry(scalar_arrays, ranges, fields, f"velocity_{axis}", vel[:, idx])

        # 3. Stress (6-component symmetric tensor Voigt [xx, yy, zz, xy, xz, yz] -> Von Mises + mean + components)
        stress = _read_particle_array("stress")
        if stress is not None and stress.ndim == 2 and stress.shape[1] >= 6:
            sxx, syy, szz = stress[:, 0], stress[:, 1], stress[:, 2]
            sxy, sxz, syz = stress[:, 3], stress[:, 4], stress[:, 5]
            if not plan or "stress_von_mises" in plan[2]:
                vm = np.sqrt(
                    np.maximum(
                        0.0,
                        0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2 + 6.0 * (sxy ** 2 + sxz ** 2 + syz ** 2)),
                    )
                )
                _scalar_array_entry(scalar_arrays, ranges, fields, "stress_von_mises", vm)
            if not plan or "stress_mean" in plan[2]:
                _scalar_array_entry(scalar_arrays, ranges, fields, "stress_mean", (sxx + syy + szz) / 3.0)
            for idx, comp in enumerate(("xx", "yy", "zz", "xy", "xz", "yz")):
                _scalar_array_entry(scalar_arrays, ranges, fields, f"stress_{comp}", stress[:, idx])

        # 4. Strain (6-component symmetric tensor Voigt [xx, yy, zz, xy, xz, yz] -> equivalent + volumetric + components)
        strain = _read_particle_array("strain")
        if strain is not None and strain.ndim == 2 and strain.shape[1] >= 6:
            exx, eyy, ezz = strain[:, 0], strain[:, 1], strain[:, 2]
            exy, exz, eyz = strain[:, 3], strain[:, 4], strain[:, 5]
            if not plan or "strain_equivalent" in plan[2]:
                eq_strain = np.sqrt(
                    np.maximum(
                        0.0,
                        (2.0 / 9.0) * ((exx - eyy) ** 2 + (eyy - ezz) ** 2 + (ezz - exx) ** 2 + 6.0 * (exy ** 2 + exz ** 2 + eyz ** 2)),
                    )
                )
                _scalar_array_entry(scalar_arrays, ranges, fields, "strain_equivalent", eq_strain)
            if not plan or "strain_volumetric" in plan[2]:
                _scalar_array_entry(scalar_arrays, ranges, fields, "strain_volumetric", exx + eyy + ezz)
            for idx, comp in enumerate(("xx", "yy", "zz", "xy", "xz", "yz")):
                _scalar_array_entry(scalar_arrays, ranges, fields, f"strain_{comp}", strain[:, idx])

        # 5. Plastic strain (scalar equiv_plastic_strain and/or 6-component plastic_strain)
        ep_eq = None
        for ep_key in ("equiv_plastic_strain", "ep_eq", "accumulated_plastic_strain"):
            cand_ep = _read_particle_array(ep_key)
            if cand_ep is not None and cand_ep.ndim == 1:
                ep_eq = cand_ep
                break
        pstrain = _read_particle_array("plastic_strain")
        if pstrain is not None and pstrain.ndim == 1 and ep_eq is None:
            ep_eq = pstrain
            pstrain = None
        if pstrain is not None and pstrain.ndim == 2 and pstrain.shape[1] >= 6:
            if ep_eq is None and (selected_fields is None or "equiv_plastic_strain" in selected_fields):
                pxx, pyy, pzz = pstrain[:, 0], pstrain[:, 1], pstrain[:, 2]
                pxy, pxz, pyz = pstrain[:, 3], pstrain[:, 4], pstrain[:, 5]
                ep_eq = np.sqrt(
                    np.maximum(
                        0.0,
                        (2.0 / 9.0) * ((pxx - pyy) ** 2 + (pyy - pzz) ** 2 + (pzz - pxx) ** 2 + 6.0 * (pxy ** 2 + pxz ** 2 + pyz ** 2)),
                    )
                )
        if ep_eq is not None:
            _scalar_array_entry(scalar_arrays, ranges, fields, "equiv_plastic_strain", ep_eq)
        if pstrain is not None and pstrain.ndim == 2 and pstrain.shape[1] >= 6:
            for idx, comp in enumerate(("xx", "yy", "zz", "xy", "xz", "yz")):
                _scalar_array_entry(scalar_arrays, ranges, fields, f"plastic_strain_{comp}", pstrain[:, idx])

        # 6. Particle pressure (1D per-particle pressure; 3D Eulerian grids have ndim==3 and are ignored by _read_particle_array)
        pressure = _read_particle_array("pressure")
        if pressure is not None and pressure.ndim == 1:
            _scalar_array_entry(scalar_arrays, ranges, fields, "pressure", pressure)

        ids_u32 = _particle_ids(merged.get("particle_id", merged.get("particle_ids")), raw_count, mask)

        tri_u32 = None
        kept_tris_i64 = None
        raw_tris_total_count = 0
        valid_tri_mask = None
        vertex_source = None
        if "triangles" in names:
            raw_tris = np.asarray(merged["triangles"])
            if raw_tris.ndim == 2 and raw_tris.shape[1] == 3 and raw_tris.shape[0] > 0:
                raw_tris_total_count = int(raw_tris.shape[0])
                tris_i64 = raw_tris.astype(np.int64, copy=False)
                if mask is not None:
                    remap = np.full(raw_count, -1, dtype=np.int64)
                    remap[mask] = np.arange(count, dtype=np.int64)
                    in_range = (tris_i64 >= 0) & (tris_i64 < raw_count)
                    valid_rows = np.all(in_range, axis=1)
                    if np.any(valid_rows):
                        mapped = remap[tris_i64[valid_rows]]
                        valid_mapped = np.all(mapped >= 0, axis=1)
                        full_valid = np.zeros(raw_tris_total_count, dtype=bool)
                        full_valid[np.flatnonzero(valid_rows)[valid_mapped]] = True
                        valid_tri_mask = full_valid
                        tris_i64 = mapped[valid_mapped]
                    else:
                        valid_tri_mask = np.zeros(raw_tris_total_count, dtype=bool)
                        tris_i64 = tris_i64[:0]
                if tris_i64.shape[0] > 0 and int(tris_i64.min()) >= 0 and int(tris_i64.max()) < count:
                    kept_tris_i64 = tris_i64
                    tri_u32 = np.ascontiguousarray(tris_i64.ravel(), dtype="<u4")

        # 7. Mesh crease splitting and solid contact fields
        if kept_tris_i64 is not None and len(kept_tris_i64) > 0:
            n_kept_tris = int(len(kept_tris_i64))
            tri_p0 = positions[kept_tris_i64[:, 0]]
            tri_p1 = positions[kept_tris_i64[:, 1]]
            tri_p2 = positions[kept_tris_i64[:, 2]]
            tri_cross = np.cross(tri_p1 - tri_p0, tri_p2 - tri_p0)
            tri_areas = np.maximum(0.5 * np.linalg.norm(tri_cross, axis=1), 1e-30)
            tri_normals = tri_cross / (2.0 * tri_areas[:, None])

            def _read_cell_int_array(key: str):
                if key not in names:
                    return None
                arr = np.asarray(merged[key])
                if arr.ndim != 1 or arr.shape[0] != raw_tris_total_count or arr.dtype.kind not in "iu":
                    return None
                cell_arr = arr[valid_tri_mask] if valid_tri_mask is not None else arr
                return cell_arr.astype(np.int64, copy=False) if len(cell_arr) == n_kept_tris else None

            tri_face_ids = _read_cell_int_array("face_ids")
            if tri_face_ids is None:
                tri_face_ids = _read_cell_int_array("triangle_face_id")
            tri_body_idx = _read_cell_int_array("triangle_body_index")

            kept_tris_i64, vertex_source = _split_mesh_crease_vertices(
                kept_tris_i64,
                positions,
                tri_normals,
                face_ids=tri_face_ids,
                tri_body_index=tri_body_idx,
            )
            if vertex_source is not None:
                positions = np.ascontiguousarray(positions[vertex_source], dtype=np.float64)
                count = int(positions.shape[0])
                ids_u32 = np.ascontiguousarray(ids_u32[vertex_source], dtype="<u4")
                for sk in list(scalar_arrays.keys()):
                    scalar_arrays[sk] = np.ascontiguousarray(scalar_arrays[sk][vertex_source], dtype="<f4")
                tri_u32 = np.ascontiguousarray(kept_tris_i64.ravel(), dtype="<u4")

            def _read_cell_array(key: str):
                if key not in names:
                    return None
                arr = np.asarray(merged[key], dtype=np.float64)
                if arr.ndim < 1 or arr.shape[0] != raw_tris_total_count:
                    return None
                cell_arr = arr[valid_tri_mask] if valid_tri_mask is not None else arr
                return cell_arr if len(cell_arr) == n_kept_tris else None

            def _read_surface_field(key: str):
                cell_arr = _read_cell_array(key)
                if cell_arr is not None:
                    return _project_cell_to_vertex(kept_tris_i64, cell_arr, count, positions)
                if key in names:
                    arr = np.asarray(merged[key], dtype=np.float64)
                    if arr.ndim >= 1 and arr.shape[0] == raw_count:
                        out = arr[mask] if mask is not None else arr
                        return out[vertex_source] if vertex_source is not None else out
                return None

            if selected_fields is None or "contact_normal_traction" in selected_fields:
                pn = _read_surface_field("contact_normal_traction_pa")
                if pn is None:
                    fn_cell = _read_cell_array("contact_normal_force")
                    if fn_cell is not None and fn_cell.ndim == 2 and fn_cell.shape[1] == 3:
                        # Signed compressive normal stress (positive when force opposes outward normal)
                        pn_cell = -np.sum(fn_cell * tri_normals, axis=1) / tri_areas
                        pn = _project_cell_to_vertex(kept_tris_i64, pn_cell, count, positions)
                if pn is not None and pn.ndim == 1:
                    _scalar_array_entry(scalar_arrays, ranges, fields, "contact_normal_traction", pn)

            if selected_fields is None or any(k.startswith("contact_tangent_traction_") for k in selected_fields):
                tt = _read_surface_field("contact_tangent_traction_pa")
                if tt is None:
                    ft_cell = _read_cell_array("contact_tangent_force")
                    if ft_cell is not None and ft_cell.ndim == 2 and ft_cell.shape[1] == 3:
                        tt_cell = ft_cell / tri_areas[:, None]
                        tt = _project_cell_to_vertex(kept_tris_i64, tt_cell, count, positions)
                if tt is not None:
                    if tt.ndim == 2 and tt.shape[1] == 3:
                        if selected_fields is None or "contact_tangent_traction_magnitude" in selected_fields:
                            _scalar_array_entry(scalar_arrays, ranges, fields, "contact_tangent_traction_magnitude", np.linalg.norm(tt, axis=1))
                        for idx, axis in enumerate(("x", "y", "z")):
                            _scalar_array_entry(scalar_arrays, ranges, fields, f"contact_tangent_traction_{axis}", tt[:, idx])
                    elif tt.ndim == 1:
                        _scalar_array_entry(scalar_arrays, ranges, fields, "contact_tangent_traction_magnitude", tt)

            if selected_fields is None or any(k.startswith("contact_normal_force_") for k in selected_fields):
                fn_cell = _read_cell_array("contact_normal_force")
                if fn_cell is not None and fn_cell.ndim == 2 and fn_cell.shape[1] == 3:
                    fn_v = _project_cell_force_to_vertex(kept_tris_i64, fn_cell, count, positions, tri_areas)
                else:
                    fn_v = _read_surface_field("contact_normal_force")
                if fn_v is not None and fn_v.ndim == 2 and fn_v.shape[1] == 3:
                    if selected_fields is None or "contact_normal_force_magnitude" in selected_fields:
                        _scalar_array_entry(scalar_arrays, ranges, fields, "contact_normal_force_magnitude", np.linalg.norm(fn_v, axis=1))
                    for idx, axis in enumerate(("x", "y", "z")):
                        _scalar_array_entry(scalar_arrays, ranges, fields, f"contact_normal_force_{axis}", fn_v[:, idx])

            if selected_fields is None or any(k.startswith("contact_tangent_force_") for k in selected_fields):
                ft_cell = _read_cell_array("contact_tangent_force")
                if ft_cell is not None and ft_cell.ndim == 2 and ft_cell.shape[1] == 3:
                    ft_v = _project_cell_force_to_vertex(kept_tris_i64, ft_cell, count, positions, tri_areas)
                else:
                    ft_v = _read_surface_field("contact_tangent_force")
                if ft_v is not None and ft_v.ndim == 2 and ft_v.shape[1] == 3:
                    if selected_fields is None or "contact_tangent_force_magnitude" in selected_fields:
                        _scalar_array_entry(scalar_arrays, ranges, fields, "contact_tangent_force_magnitude", np.linalg.norm(ft_v, axis=1))
                    for idx, axis in enumerate(("x", "y", "z")):
                        _scalar_array_entry(scalar_arrays, ranges, fields, f"contact_tangent_force_{axis}", ft_v[:, idx])

        # 8. Scalar particle / body metadata properties
        for scalar_key in ("mass", "volume", "body_id", "region_id", "material_id", "body_index"):
            arr = _read_particle_array(scalar_key)
            if arr is not None and arr.ndim == 1:
                if vertex_source is not None:
                    arr = arr[vertex_source]
                _scalar_array_entry(scalar_arrays, ranges, fields, scalar_key, arr)

        body_count: int | None = None
        if "body_names" in names:
            try:
                body_count = int(np.asarray(merged["body_names"]).size)
            except Exception:
                body_count = None
        elif "body_index" in names:
            try:
                b_idx = np.asarray(merged["body_index"])
                if b_idx.size > 0:
                    body_count = int(np.unique(b_idx).size)
            except Exception:
                body_count = None

        if defer_positions_f32:
            resolved_offset_m = [0.0, 0.0, 0.0]
            pos_f32 = None
        else:
            resolved_offset_m = _resolve_origin_offset_m(bounds, static_topo, preferred_offset=origin_offset_m)
            if _is_nonzero_offset(resolved_offset_m):
                offset_arr = np.asarray(resolved_offset_m, dtype=np.float64).reshape(1, 3)
                pos_f32 = np.ascontiguousarray(
                    (np.asarray(positions, dtype=np.float64) - offset_arr).ravel(), dtype="<f4"
                )
            else:
                pos_f32 = np.ascontiguousarray(positions.ravel(), dtype="<f4")
        meta: dict = {
            "phase": phase_key,
            "label": (
                "刚体"
                if (phase_key == "rigid" or tri_u32 is not None)
                else ("固相" if phase_key == "solid" else "液相")
            ),
            "representation": "mesh" if tri_u32 is not None else "particles",
            "total_points": count,
            "bounding_box": bounds,
            "origin_offset_m": resolved_offset_m,
            "ranges": ranges,
            "fields": fields,
        }
        if active_count > display_limit:
            meta.update(sampled=True, original_point_count=raw_count, active_point_count=active_count,
                        displayed_point_count=count)
        if tri_u32 is not None:
            meta["triangle_count"] = int(tri_u32.size // 3)
        if body_count is not None and body_count > 0:
            meta["body_count"] = body_count
        arrays: dict = {
            "positions": pos_f32,
            "particle_ids": ids_u32,
            "scalars": scalar_arrays,
        }
        if defer_positions_f32:
            arrays["_world_positions"] = positions
            arrays["_static_topo"] = static_topo
        if tri_u32 is not None:
            arrays["triangles"] = tri_u32
        if plan:
            plan_keys = [
                key for key in plan[0]
                if tri_u32 is not None or not key.startswith("contact_")
            ]
            meta["fields"] = [_field_description(key) for key in plan_keys]
        return meta, arrays, time_val, step_val


_VTK_DTYPE_MAP = {
    "Float32": "f4",
    "Float64": "f8",
    "Int8": "i1",
    "UInt8": "u1",
    "Int16": "i2",
    "UInt16": "u2",
    "Int32": "i4",
    "UInt32": "u4",
    "Int64": "i8",
    "UInt64": "u8",
}


def _decode_vtu_data_array(
    elem,
    appended_raw: bytes | None,
    appended_encoding: str,
    endian: str,
    header_fmt: str,
    compressed: bool,
):
    import base64
    import struct
    import zlib
    import numpy as np

    vtk_type = elem.attrib.get("type", "")
    code = _VTK_DTYPE_MAP.get(vtk_type)
    if not code:
        raise CadError("invalid_result", f"Unsupported VTU DataArray type: {vtk_type}")
    dt = np.dtype(f"{endian}{code}")
    fmt = (elem.attrib.get("format") or "ascii").strip().lower()
    hsize = struct.calcsize(header_fmt)

    def _unpack_binary_block(buf: bytes, start: int) -> bytes:
        if not compressed:
            if start + hsize > len(buf):
                raise CadError("invalid_result", "Truncated VTU binary header.")
            nbytes = struct.unpack_from(header_fmt, buf, start)[0]
            data_start = start + hsize
            data_end = data_start + nbytes
            if data_end > len(buf):
                raise CadError("invalid_result", "Truncated VTU binary payload.")
            return buf[data_start:data_end]
        # vtkZLibDataCompressor: [num_blocks, block_size, last_block_size, comp_size_0, ...]
        if start + 3 * hsize > len(buf):
            raise CadError("invalid_result", "Truncated compressed VTU header.")
        num_blocks, _block_size, _last_block_size = struct.unpack_from(
            f"{header_fmt[0]}3{header_fmt[1]}", buf, start
        )
        sizes_off = start + 3 * hsize
        if sizes_off + num_blocks * hsize > len(buf):
            raise CadError("invalid_result", "Truncated compressed VTU block table.")
        comp_sizes = struct.unpack_from(
            f"{header_fmt[0]}{num_blocks}{header_fmt[1]}", buf, sizes_off
        )
        cursor = sizes_off + num_blocks * hsize
        out_chunks: list[bytes] = []
        for csize in comp_sizes:
            if cursor + csize > len(buf):
                raise CadError("invalid_result", "Truncated compressed VTU block.")
            out_chunks.append(zlib.decompress(buf[cursor : cursor + csize]))
            cursor += csize
        return b"".join(out_chunks)

    if fmt == "appended":
        if appended_raw is None:
            raise CadError("invalid_result", "VTU DataArray references missing AppendedData.")
        offset = int(elem.attrib.get("offset", "0"))
        if appended_encoding == "base64":
            # Base64 appended data starts at character offset within appended_raw
            decoded = base64.b64decode(appended_raw[offset:])
            payload = _unpack_binary_block(decoded, 0)
        else:
            payload = _unpack_binary_block(appended_raw, offset)
        arr = np.frombuffer(payload, dtype=dt)
    elif fmt == "binary":
        text = "".join(elem.itertext()).strip()
        decoded = base64.b64decode(text)
        payload = _unpack_binary_block(decoded, 0)
        arr = np.frombuffer(payload, dtype=dt)
    elif fmt == "ascii":
        text = "".join(elem.itertext()).strip()
        arr = np.fromstring(text, sep=" ", dtype=dt) if text else np.empty(0, dtype=dt)
    else:
        raise CadError("invalid_result", f"Unsupported VTU DataArray format: {fmt}")

    ncomp = int(elem.attrib.get("NumberOfComponents", "1"))
    if ncomp > 1 and arr.size % ncomp == 0:
        arr = arr.reshape(-1, ncomp)
    return arr


def _vtu_sources(piece):
    # Keep original scalar aliases for old views. SI vector names are emitted
    # by the unified writer, while older exports use the short names.
    sources = {}
    for da in piece.findall("PointData/DataArray"):
        name = (da.get("Name") or "").strip()
        width = int(da.get("NumberOfComponents", "1"))
        key = name.lower()
        if not name:
            continue
        if width == 3 and key in ("displacement", "velocity", "displacement_m", "velocity_m_per_s", "velocity_m_s"):
            base = key.split("_")[0]
            for axis in ("magnitude", "x", "y", "z"):
                sources.setdefault(f"{base}_{axis}", (da, axis))
            if key != base:
                sources[name + "_magnitude"] = (da, "magnitude")
        elif width >= 6 and key in ("stress", "stress_voigt_pa"):
            for component in ("von_mises", "mean", "xx", "yy", "zz", "xy", "xz", "yz"):
                sources.setdefault("stress_" + component, (da, component))
        elif width == 1:
            scalar = key if key in _FIELD_METADATA else name
            sources[scalar] = (da, None)
        elif width == 3:
            sources[name + "_magnitude"] = (da, "magnitude")
    return sources


def _vtu_scalar(arr, component):
    import numpy as np

    if component is None:
        return arr
    if component == "magnitude":
        return np.linalg.norm(arr, axis=1)
    if component == "mean":
        return arr[:, :3].mean(axis=1)
    if component == "von_mises":
        xx, yy, zz, xy, xz, yz = arr[:, :6].T
        return np.sqrt(0.5 * ((xx - yy)**2 + (yy - zz)**2 + (zz - xx)**2 + 6 * (xy**2 + xz**2 + yz**2)))
    axes = ("x", "y", "z") if len(component) == 1 else ("xx", "yy", "zz", "xy", "xz", "yz")
    return arr[:, axes.index(component)]


def _read_phase_vtu_arrays(
    path: Path, phase_key: str, budget=None, requested=None, origin_offset_m=None, *, defer_positions_f32: bool = False
) -> tuple[dict, dict, float | None, int | None]:
    import xml.etree.ElementTree as ET
    import numpy as np

    if not path.is_file():
        raise CadError("invalid_path", f"The {phase_key} snapshot file is missing.")
    if path.stat().st_size > MAX_SOURCE_BYTES:
        raise CadError("result_too_large", "Each result snapshot must be at most 128 MB.")

    raw = path.read_bytes()
    appended_idx = raw.find(b"<AppendedData")
    appended_raw: bytes | None = None
    appended_encoding = "raw"

    if appended_idx >= 0:
        header_xml = raw[:appended_idx].decode("utf-8", errors="replace")
        if "</VTKFile>" not in header_xml:
            header_xml = header_xml + "</VTKFile>"
        tag_end = raw.find(b">", appended_idx)
        if tag_end < 0:
            raise CadError("invalid_result", f"Malformed AppendedData tag in {path.name}.")
        tag_text = raw[appended_idx : tag_end + 1].decode("utf-8", errors="replace")
        if 'encoding="base64"' in tag_text or "encoding='base64'" in tag_text:
            appended_encoding = "base64"
        marker_idx = raw.find(b"_", tag_end + 1)
        end_tag_idx = raw.rfind(b"</AppendedData>")
        if marker_idx < 0:
            raise CadError("invalid_result", f"Missing AppendedData marker in {path.name}.")
        appended_raw = (
            raw[marker_idx + 1 : end_tag_idx]
            if end_tag_idx > marker_idx
            else raw[marker_idx + 1 :]
        )
    else:
        header_xml = raw.decode("utf-8", errors="replace")

    try:
        root = ET.fromstring(header_xml)
    except ET.ParseError as error:
        raise CadError("invalid_result", f"Invalid VTU XML header in {path.name}.") from error

    endian = ">" if root.attrib.get("byte_order") == "BigEndian" else "<"
    header_type = root.attrib.get("header_type", "UInt32")
    header_fmt = f"{endian}{'Q' if header_type == 'UInt64' else 'I'}"
    compressed = "zlib" in (root.attrib.get("compressor") or "").lower()

    grid = root.find("UnstructuredGrid")
    if grid is None:
        raise CadError("invalid_result", f"Unsupported VTU structure in {path.name}.")

    time_val: float | None = None
    field_data = grid.find("FieldData")
    if field_data is not None:
        for da in field_data.findall("DataArray"):
            if (da.attrib.get("Name") or "").lower() in {"timevalue", "time", "time_s"}:
                try:
                    t_arr = _decode_vtu_data_array(
                        da, appended_raw, appended_encoding, endian, header_fmt, compressed
                    )
                    if t_arr.size >= 1:
                        t_float = float(t_arr.ravel()[0])
                        if np.isfinite(t_float):
                            time_val = t_float
                except Exception:
                    pass
                break

    piece = grid.find("Piece")
    if piece is None:
        raise CadError("invalid_result", f"Missing Piece element in {path.name}.")

    sources = _vtu_sources(piece)
    if phase_key == "rigid":
        sources = {key: src for key, src in sources.items() if _default_scalar(phase_key, key)}
    selected = _select_scalars(sources, phase_key, requested)
    if requested is None:
        selected = dict(list(selected.items())[:MAX_PREVIEW_FIELDS])
    if budget is not None:
        _check_budget(int(piece.get("NumberOfPoints", "0")) * (4 + len(selected)), budget)
    points_elem = piece.find("Points")
    points_da = points_elem.find("DataArray") if points_elem is not None else None
    if points_da is None:
        raise CadError("invalid_result", f"Missing Points coordinates in {path.name}.")

    raw_positions = np.asarray(
        _decode_vtu_data_array(
            points_da, appended_raw, appended_encoding, endian, header_fmt, compressed
        ),
        dtype=np.float64,
    )
    if raw_positions.ndim == 1 and raw_positions.size % 3 == 0:
        raw_positions = raw_positions.reshape(-1, 3)
    if raw_positions.ndim != 2 or raw_positions.shape[1] != 3:
        raise CadError("invalid_result", f"Invalid coordinate shape in {path.name}.")
    count = int(raw_positions.shape[0])
    if count < 1 or count > MAX_POINTS:
        raise CadError("invalid_result", f"Invalid point count in {path.name}.")
    if budget is not None:
        _check_budget(count * 4, budget)
    if not np.all(np.isfinite(raw_positions)):
        raise CadError("invalid_result", f"Non-finite coordinates in {path.name}.")

    tri_u32 = None
    cells_elem = piece.find("Cells") if int(piece.get("NumberOfCells", "0")) > 0 else None
    if cells_elem is not None:
        cell_arrays = {
            (da.attrib.get("Name") or ""): da for da in cells_elem.findall("DataArray")
        }
        if {"connectivity", "offsets", "types"}.issubset(cell_arrays.keys()):
            conn = np.asarray(
                _decode_vtu_data_array(
                    cell_arrays["connectivity"],
                    appended_raw,
                    appended_encoding,
                    endian,
                    header_fmt,
                    compressed,
                ),
                dtype=np.int64,
            ).ravel()
            offsets = np.asarray(
                _decode_vtu_data_array(
                    cell_arrays["offsets"],
                    appended_raw,
                    appended_encoding,
                    endian,
                    header_fmt,
                    compressed,
                ),
                dtype=np.int64,
            ).ravel()
            types = np.asarray(
                _decode_vtu_data_array(
                    cell_arrays["types"],
                    appended_raw,
                    appended_encoding,
                    endian,
                    header_fmt,
                    compressed,
                ),
                dtype=np.uint8,
            ).ravel()
            num_cells = int(types.size)
            if num_cells > 0 and offsets.size == num_cells:
                if (
                    np.all(types == 5)
                    and conn.size == num_cells * 3
                    and int(offsets[-1]) == conn.size
                ):
                    tris_i64 = conn.reshape(num_cells, 3)
                else:
                    tri_list: list[tuple[int, int, int]] = []
                    prev_off = 0
                    for cell_idx in range(num_cells):
                        end_off = int(offsets[cell_idx])
                        ctype = int(types[cell_idx])
                        seg = conn[prev_off:end_off]
                        prev_off = end_off
                        if ctype == 5 and seg.size == 3:
                            tri_list.append((int(seg[0]), int(seg[1]), int(seg[2])))
                        elif ctype in (7, 9) and seg.size >= 3:
                            v0 = int(seg[0])
                            for k in range(1, seg.size - 1):
                                tri_list.append((v0, int(seg[k]), int(seg[k + 1])))
                    tris_i64 = (
                        np.asarray(tri_list, dtype=np.int64)
                        if tri_list
                        else np.empty((0, 3), dtype=np.int64)
                    )
                if (
                    tris_i64.shape[0] > 0
                    and int(tris_i64.min()) >= 0
                    and int(tris_i64.max()) < count
                ):
                    tri_u32 = np.ascontiguousarray(tris_i64.ravel(), dtype="<u4")

    scalar_arrays: dict = {}
    ranges: dict[str, list[float]] = {}
    fields: list[dict] = []

    native_ids = None
    for da in piece.findall("PointData/DataArray"):
        name = (da.get("Name") or "").strip()
        wanted = [(key, comp) for key, (src, comp) in selected.items() if src is da]
        is_id = name.lower() in ("particle_id", "particle_ids")
        if not wanted and not is_id:
            continue
        raw_array = _decode_vtu_data_array(da, appended_raw, appended_encoding, endian, header_fmt, compressed)
        if is_id:
            native_ids = raw_array
        if not wanted:
            continue
        arr = np.asarray(raw_array, dtype=np.float64)
        if arr.shape[0] != count:
            raise CadError("invalid_result", f"Invalid VTU field length: {name}")
        for key, component in wanted:
            _scalar_array_entry(scalar_arrays, ranges, fields, key, _vtu_scalar(arr, component))
    fields = [_field_description(key) for key in sources]

    bbox = [raw_positions.min(axis=0).tolist(), raw_positions.max(axis=0).tolist()]
    static_topo = _find_static_topology(path, ("grid_origin_m",))
    if defer_positions_f32:
        resolved_offset_m = [0.0, 0.0, 0.0]
        pos_f32 = None
    else:
        resolved_offset_m = _resolve_origin_offset_m(bbox, static_topo, preferred_offset=origin_offset_m)
        if _is_nonzero_offset(resolved_offset_m):
            offset_arr = np.asarray(resolved_offset_m, dtype=np.float64).reshape(1, 3)
            pos_f32 = np.ascontiguousarray((raw_positions - offset_arr).ravel(), dtype="<f4")
        else:
            pos_f32 = np.ascontiguousarray(raw_positions.ravel(), dtype="<f4")
    ids_u32 = _particle_ids(native_ids, count)
    meta: dict = {
        "phase": phase_key,
        "label": (
            "刚体"
            if (phase_key == "rigid" or tri_u32 is not None)
            else ("固相" if phase_key == "solid" else "液相")
        ),
        "representation": "mesh" if tri_u32 is not None else "particles",
        "total_points": count,
        "bounding_box": bbox,
        "origin_offset_m": resolved_offset_m,
        "ranges": ranges,
        "fields": fields,
    }
    if tri_u32 is not None:
        meta["triangle_count"] = int(tri_u32.size // 3)
    arrays: dict = {
        "positions": pos_f32,
        "particle_ids": ids_u32,
        "scalars": scalar_arrays,
    }
    if defer_positions_f32:
        arrays["_world_positions"] = raw_positions
        arrays["_static_topo"] = static_topo
    if tri_u32 is not None:
        arrays["triangles"] = tri_u32
    return meta, arrays, time_val, None


def _resolve_phase_snapshot(import_folder: Path, rel_snap: str, phase_key: str) -> Path:
    error_message = f"Invalid snapshot path for {phase_key} phase."
    local_path = _contained(import_folder, str(rel_snap), error_message)
    if local_path.is_file():
        return local_path
    series_path = import_folder / "series.json"
    try:
        if not series_path.is_file() or series_path.resolve() != series_path:
            return local_path
        series = json.loads(series_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return local_path
    source_run_dir = series.get("source_run_dir") if isinstance(series, dict) else None
    if not isinstance(source_run_dir, str) or not source_run_dir:
        return local_path
    run_candidate = Path(source_run_dir)
    if not run_candidate.is_absolute():
        return local_path
    run_root = run_candidate.resolve()
    if not run_root.is_dir():
        return local_path
    return _contained(run_root, str(rel_snap), error_message)


def _octree_topology_digest(leaf_lower_m, leaf_size_m) -> str:
    import numpy as np

    lo = np.ascontiguousarray(leaf_lower_m, dtype="<f4")
    sz = np.ascontiguousarray(leaf_size_m, dtype="<f4")
    digest = sha256()
    digest.update(lo.tobytes())
    digest.update(sz.tobytes())
    return digest.hexdigest()[:16]


def _resolve_leaf_grid_kind(raw_kind: object, max_level: int) -> str:
    if raw_kind is None:
        norm = "octree"
    else:
        norm = str(raw_kind).strip().lower()
        if not norm:
            norm = "octree"
    if norm == "rectilinear":
        norm = "orthogonal"
    if int(max_level) == 0 and norm in ("uniform", "orthogonal"):
        return norm
    return "octree"


def _octree_wireframe_cache_bytes() -> int:
    total = 0
    for entry in _OCTREE_WIREFRAME_CACHE.values():
        arr = entry[0]
        total += int(getattr(arr, "nbytes", 0))
    return total


def _cached_octree_wireframe_with_digest(cache_id: str, mtime_ns: int, leaf_lower_m, leaf_size_m):
    import numpy as np
    from particraft_preprocessing.octree_preview import octree_leaf_wireframe

    topo_digest = _octree_topology_digest(leaf_lower_m, leaf_size_m)
    key = (f"{cache_id}:{topo_digest}", int(mtime_ns))
    cached = _OCTREE_WIREFRAME_CACHE.get(key)
    if cached is not None:
        _OCTREE_WIREFRAME_CACHE[key] = _OCTREE_WIREFRAME_CACHE.pop(key)
        if len(cached) == 3:
            return cached
        return (cached[0], cached[1], topo_digest)
    pts_f32, edges_i32, total_edges = octree_leaf_wireframe(
        np.asarray(leaf_lower_m, dtype=np.float64),
        np.asarray(leaf_size_m, dtype=np.float64),
        max_edges=None,
    )
    if len(edges_i32) > 0:
        flat_f32 = np.ascontiguousarray(pts_f32[edges_i32].reshape(-1), dtype=np.float32)
    else:
        flat_f32 = np.empty(0, dtype=np.float32)
    value = (flat_f32, int(total_edges), topo_digest)
    if int(flat_f32.nbytes) <= OCTREE_WIREFRAME_CACHE_MAX_BYTES:
        _OCTREE_WIREFRAME_CACHE[key] = value
        while (
            len(_OCTREE_WIREFRAME_CACHE) > OCTREE_WIREFRAME_CACHE_SLOTS
            or _octree_wireframe_cache_bytes() > OCTREE_WIREFRAME_CACHE_MAX_BYTES
        ):
            oldest = next(iter(_OCTREE_WIREFRAME_CACHE))
            _OCTREE_WIREFRAME_CACHE.pop(oldest, None)
    return value


def _cached_octree_wireframe_flat_f32(cache_id: str, mtime_ns: int, leaf_lower_m, leaf_size_m):
    flat_f32, total_edges, _ = _cached_octree_wireframe_with_digest(
        cache_id, mtime_ns, leaf_lower_m, leaf_size_m
    )
    return (flat_f32, total_edges)


def _find_static_topology_with_key(snapshot_path: Path) -> tuple[dict, tuple[str, int] | None]:
    candidates = _topology_candidates(snapshot_path)
    topo = _find_static_topology(snapshot_path, ("grid_", "octree_", "boundary_ports_json"))
    if not topo:
        return {}, None
    for cand in candidates:
        try:
            if cand.is_file():
                resolved = cand.resolve()
                return topo, (str(resolved), int(resolved.stat().st_mtime_ns))
        except OSError:
            continue
    return topo, None


def _legacy_domain_entry_bytes(value: tuple[dict | None, object]) -> int:
    dom, extra = value
    size = 0
    if dom is not None:
        try:
            size += len(json.dumps(dom, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        except Exception:
            size += 4096
    if extra is not None:
        size += int(getattr(extra, "nbytes", 0))
    return max(size, 64)


def _legacy_domain_cache_get(cache_key: str):
    if cache_key in _LEGACY_RUN_DOMAIN_CACHE:
        val = _LEGACY_RUN_DOMAIN_CACHE.pop(cache_key)
        _LEGACY_RUN_DOMAIN_CACHE[cache_key] = val
        if cache_key in _LEGACY_RUN_DOMAIN_CACHE_BYTES:
            b = _LEGACY_RUN_DOMAIN_CACHE_BYTES.pop(cache_key)
            _LEGACY_RUN_DOMAIN_CACHE_BYTES[cache_key] = b
        return True, val
    return False, (None, None)


def _legacy_domain_cache_set(cache_key: str, value: tuple[dict | None, object]) -> None:
    est_bytes = _legacy_domain_entry_bytes(value)
    if est_bytes > LEGACY_RUN_DOMAIN_CACHE_MAX_BYTES:
        return
    if cache_key in _LEGACY_RUN_DOMAIN_CACHE:
        _LEGACY_RUN_DOMAIN_CACHE.pop(cache_key, None)
        _LEGACY_RUN_DOMAIN_CACHE_BYTES.pop(cache_key, None)
    _LEGACY_RUN_DOMAIN_CACHE[cache_key] = value
    _LEGACY_RUN_DOMAIN_CACHE_BYTES[cache_key] = est_bytes
    while (
        len(_LEGACY_RUN_DOMAIN_CACHE) > LEGACY_RUN_DOMAIN_CACHE_SLOTS
        or sum(_LEGACY_RUN_DOMAIN_CACHE_BYTES.values()) > LEGACY_RUN_DOMAIN_CACHE_MAX_BYTES
    ):
        oldest = next(iter(_LEGACY_RUN_DOMAIN_CACHE))
        _LEGACY_RUN_DOMAIN_CACHE.pop(oldest, None)
        _LEGACY_RUN_DOMAIN_CACHE_BYTES.pop(oldest, None)


def _octree_leaf_boxes_cache_bytes() -> int:
    total = 0
    for item in _OCTREE_LEAF_BOXES_CACHE.values():
        arr = item.get("leaf_boxes_f32")
        total += int(getattr(arr, "nbytes", 0))
    return total


def _octree_leaf_boxes_cache_get(key: tuple[str, str]) -> dict | None:
    cached = _OCTREE_LEAF_BOXES_CACHE.get(key)
    if cached is not None:
        _OCTREE_LEAF_BOXES_CACHE[key] = _OCTREE_LEAF_BOXES_CACHE.pop(key)
    return cached


def _octree_leaf_boxes_cache_put(key: tuple[str, str], entry: dict) -> None:
    arr = entry.get("leaf_boxes_f32")
    nbytes = int(getattr(arr, "nbytes", 0))
    if nbytes > OCTREE_LEAF_BOXES_CACHE_MAX_BYTES:
        return
    _OCTREE_LEAF_BOXES_CACHE.pop(key, None)
    _OCTREE_LEAF_BOXES_CACHE[key] = entry
    while (
        len(_OCTREE_LEAF_BOXES_CACHE) > OCTREE_LEAF_BOXES_CACHE_SLOTS
        or _octree_leaf_boxes_cache_bytes() > OCTREE_LEAF_BOXES_CACHE_MAX_BYTES
    ):
        oldest = next(iter(_OCTREE_LEAF_BOXES_CACHE))
        _OCTREE_LEAF_BOXES_CACHE.pop(oldest, None)


def _legacy_yaml_domain_fallback(import_folder: Path, snap_paths: list[Path], *, include_grid: bool = False):
    import numpy as np

    candidate_dirs: list[Path] = []
    series_path = import_folder / "series.json"
    try:
        if series_path.is_file():
            series = json.loads(series_path.read_text(encoding="utf-8"))
            src_dir = series.get("source_run_dir") if isinstance(series, dict) else None
            if isinstance(src_dir, str) and src_dir:
                p = Path(src_dir)
                if p.is_absolute() and p.is_dir():
                    candidate_dirs.append(p.resolve())
    except Exception:
        pass
    if snap_paths:
        cur = snap_paths[0].parent
        for _ in range(4):
            if cur.is_dir() and cur not in candidate_dirs:
                candidate_dirs.append(cur)
            if cur.parent == cur:
                break
            cur = cur.parent

    if not candidate_dirs:
        return None, None

    cache_key = f"{candidate_dirs[0]}|grid={1 if include_grid else 0}"
    hit, cached_val = _legacy_domain_cache_get(cache_key)
    if hit:
        return cached_val

    try:
        import yaml
    except ImportError:
        _legacy_domain_cache_set(cache_key, (None, None))
        return None, None

    yaml_file: Path | None = None
    doc: dict | None = None
    for d in candidate_dirs:
        preferred = [d / "case.yaml", d / "input.yaml", d / "config.yaml"]
        others = sorted(p for p in d.glob("*.yaml") if p not in preferred)[:4]
        for yf in [*preferred, *others]:
            try:
                if not yf.is_file() or yf.stat().st_size > 2 * 1024 * 1024:
                    continue
                parsed = yaml.safe_load(yf.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("grid"), dict):
                    yaml_file = yf
                    doc = parsed
                    break
            except Exception:
                continue
        if doc is not None:
            break

    if doc is None or yaml_file is None:
        _legacy_domain_cache_set(cache_key, (None, None))
        return None, None

    try:
        grid = doc["grid"]
        raw_kind = str(grid.get("kind") or "uniform").strip().lower()
        g_kind = "orthogonal" if raw_kind == "rectilinear" else raw_kind
        axes_spec = grid.get("axes_m") if isinstance(grid.get("axes_m"), dict) else None
        if axes_spec and all(a in axes_spec for a in "xyz"):
            axes_m = {a: [float(v) for v in axes_spec[a]] for a in "xyz"}
        elif "cells" in grid and "lengths_m" in grid:
            origin = [float(v) for v in grid.get("origin_m", [0.0, 0.0, 0.0])]
            lengths = [float(v) for v in grid["lengths_m"]]
            cells = [int(v) for v in grid["cells"]]
            axes_m = {
                a: np.linspace(origin[i], origin[i] + lengths[i], cells[i] + 1, dtype=np.float64).tolist()
                for i, a in enumerate("xyz")
            }
        else:
            _legacy_domain_cache_set(cache_key, (None, None))
            return None, None

        bbox = [[axes_m[a][0] for a in "xyz"], [axes_m[a][-1] for a in "xyz"]]
        edges_flat_f32 = None
        if g_kind == "octree":
            from particraft_preprocessing.octree_preview import build_octree_from_unified_spec

            live_tree, _ = build_octree_from_unified_spec(
                doc.get("grid") or {},
                doc,
                root_dir=yaml_file.parent,
                input_path=str(yaml_file),
            )
            grid_meta = {
                "kind": "octree",
                "cell_count": int(live_tree.nleaf),
                "leaf_count": int(live_tree.nleaf),
                "max_level": int(live_tree.max_level),
                "axes_m": axes_m,
            }
            if include_grid:
                edges_flat_f32, total_edges, topo_digest = _cached_octree_wireframe_with_digest(
                    str(yaml_file.resolve()),
                    int(yaml_file.stat().st_mtime_ns),
                    live_tree.lower_m,
                    live_tree.size_m,
                )
                grid_meta["total_edges"] = int(total_edges)
                grid_meta["topology_digest"] = topo_digest
            else:
                grid_meta["grid_deferred"] = True
        else:
            cell_count = (len(axes_m["x"]) - 1) * (len(axes_m["y"]) - 1) * (len(axes_m["z"]) - 1)
            grid_meta = {
                "kind": g_kind if g_kind in ("uniform", "orthogonal") else "uniform",
                "cell_count": int(cell_count),
                "leaf_count": int(cell_count),
                "max_level": 0,
                "axes_m": axes_m,
            }

        from particraft_preprocessing.boundary_ports import (
            build_boundary_ports_preview,
            classify_boundary_ports,
        )

        dom_flat = [*bbox[0], *bbox[1]]
        root_dx = [float(np.mean(np.diff(axes_m[a]))) for a in "xyz"]
        oct_lvl = int(grid_meta.get("max_level", 0)) if g_kind == "octree" else 0
        ports_preview = build_boundary_ports_preview(
            doc,
            dom_flat,
            root_cell_size_m=root_dx,
            finest_cell_size_m=[d / float(1 << oct_lvl) for d in root_dx],
            max_level=oct_lvl,
        )
        port_cls = classify_boundary_ports(doc, dom_flat)
        domain_doc = {
            "solver": "mpm",
            "source": "input",
            "units": "m",
            "bounding_box": bbox,
            "fixed_planes": [],
            "outlet_planes": port_cls["full_outlet_planes"],
            "grid": grid_meta,
        }
        if ports_preview:
            domain_doc["boundary_ports"] = ports_preview
        res = (domain_doc, edges_flat_f32)
        _legacy_domain_cache_set(cache_key, res)
        return res
    except Exception:
        _legacy_domain_cache_set(cache_key, (None, None))
        return None, None


def _resolve_run_boundary_ports(
    import_folder: Path,
    snap_paths: list[Path],
    dom_bounds: list[float] | None,
    *,
    root_dx: list[float] | None = None,
    max_level: int = 0,
) -> tuple[list[dict], list[str]]:
    candidate_dirs: list[Path] = []
    series_path = import_folder / "series.json"
    try:
        if series_path.is_file():
            series = json.loads(series_path.read_text(encoding="utf-8"))
            src_dir = series.get("source_run_dir") if isinstance(series, dict) else None
            if isinstance(src_dir, str) and src_dir:
                p = Path(src_dir)
                if p.is_absolute() and p.is_dir():
                    candidate_dirs.append(p.resolve())
    except Exception:
        pass
    if import_folder.is_dir() and import_folder.resolve() not in candidate_dirs:
        candidate_dirs.append(import_folder.resolve())
    if snap_paths:
        cur = snap_paths[0].parent
        for _ in range(4):
            if cur.is_dir() and cur.resolve() not in candidate_dirs:
                candidate_dirs.append(cur.resolve())
            if cur.parent == cur:
                break
            cur = cur.parent

    if not candidate_dirs:
        return [], []

    try:
        import yaml
    except ImportError:
        yaml = None

    found_file: Path | None = None
    doc: dict | None = None
    for d in candidate_dirs:
        json_cands = [d / "resolved_case.json", d / "effective_parameters.json", d / "case.json"]
        for jf in json_cands:
            try:
                if not jf.is_file() or jf.stat().st_size > 2 * 1024 * 1024:
                    continue
                parsed = json.loads(jf.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    inner = parsed.get("parameters") if isinstance(parsed.get("parameters"), dict) else parsed
                    if isinstance(inner, dict) and ("boundary" in inner or "stages" in inner or "grid" in inner):
                        found_file = jf
                        doc = inner
                        break
            except Exception:
                continue
        if doc is not None:
            break
        if yaml is not None:
            preferred = [d / "case.yaml", d / "input.yaml", d / "config.yaml"]
            others = sorted(p for p in d.glob("*.yaml") if p not in preferred)[:4]
            for yf in [*preferred, *others]:
                try:
                    if not yf.is_file() or yf.stat().st_size > 2 * 1024 * 1024:
                        continue
                    parsed = yaml.safe_load(yf.read_text(encoding="utf-8"))
                    if isinstance(parsed, dict) and ("boundary" in parsed or "stages" in parsed or "grid" in parsed):
                        found_file = yf
                        doc = parsed
                        break
                except Exception:
                    continue
            if doc is not None:
                break

    if doc is None or found_file is None:
        return [], []

    try:
        resolved_f = found_file.resolve()
        ck = (str(resolved_f), int(resolved_f.stat().st_mtime_ns))
        cached = _RUN_PORTS_CACHE.get(ck)
        if cached is not None:
            return cached
        from particraft_preprocessing.boundary_ports import (
            build_boundary_ports_preview,
            classify_boundary_ports,
        )

        finest_dx = [d / float(1 << max(max_level, 0)) for d in root_dx] if root_dx else None
        ports = build_boundary_ports_preview(
            doc,
            dom_bounds,
            root_cell_size_m=root_dx,
            finest_cell_size_m=finest_dx,
            max_level=max_level,
        )
        cls_info = classify_boundary_ports(doc, dom_bounds)
        val = (ports, cls_info["full_outlet_planes"])
        _RUN_PORTS_CACHE[ck] = val
        while len(_RUN_PORTS_CACHE) > 16:
            oldest = next(iter(_RUN_PORTS_CACHE))
            _RUN_PORTS_CACHE.pop(oldest, None)
        return val
    except Exception:
        return [], []


def _enrich_domain_with_ports(
    domain_doc: dict,
    import_folder: Path,
    snap_paths: list[Path],
    descriptor: dict,
    static_topo: dict,
) -> dict:
    import numpy as np

    desc_dom = descriptor.get("computational_domain") if isinstance(descriptor.get("computational_domain"), dict) else {}
    existing_ports = domain_doc.get("boundary_ports")
    if not isinstance(existing_ports, list) or not existing_ports:
        if isinstance(descriptor.get("boundary_ports"), list) and descriptor["boundary_ports"]:
            existing_ports = descriptor["boundary_ports"]
        elif isinstance(desc_dom.get("boundary_ports"), list) and desc_dom["boundary_ports"]:
            existing_ports = desc_dom["boundary_ports"]
        elif "boundary_ports_json" in static_topo:
            try:
                raw_json = str(np.asarray(static_topo["boundary_ports_json"]).item())
                parsed_p = json.loads(raw_json)
                if isinstance(parsed_p, list) and parsed_p:
                    existing_ports = parsed_p
            except Exception:
                existing_ports = None

    if isinstance(desc_dom.get("outlet_planes"), list) and desc_dom["outlet_planes"] and not domain_doc.get("outlet_planes"):
        domain_doc["outlet_planes"] = list(desc_dom["outlet_planes"])

    if isinstance(existing_ports, list) and existing_ports:
        domain_doc["boundary_ports"] = existing_ports
        return domain_doc

    bbox = domain_doc.get("bounding_box")
    dom_bounds: list[float] | None = None
    if (
        isinstance(bbox, list)
        and len(bbox) == 2
        and isinstance(bbox[0], list)
        and len(bbox[0]) == 3
        and isinstance(bbox[1], list)
        and len(bbox[1]) == 3
    ):
        dom_bounds = [float(v) for v in (*bbox[0], *bbox[1])]
    grid_sub = domain_doc.get("grid") if isinstance(domain_doc.get("grid"), dict) else {}
    axes_sub = grid_sub.get("axes_m") if isinstance(grid_sub.get("axes_m"), dict) else None
    root_dx = None
    if axes_sub and all(isinstance(axes_sub.get(a), list) and len(axes_sub[a]) >= 2 for a in "xyz"):
        root_dx = [float(np.mean(np.diff(axes_sub[a]))) for a in "xyz"]
    max_lvl = int(grid_sub.get("max_level", 0)) if grid_sub.get("kind") == "octree" else 0

    ports, full_outlets = _resolve_run_boundary_ports(
        import_folder, snap_paths, dom_bounds, root_dx=root_dx, max_level=max_lvl
    )
    if ports:
        domain_doc["boundary_ports"] = ports
    if full_outlets and not domain_doc.get("outlet_planes"):
        domain_doc["outlet_planes"] = full_outlets
    return domain_doc


def _resolve_computational_domain_for_frame(
    import_folder: Path,
    snap_paths: list[Path],
    descriptor: dict,
    *,
    include_grid: bool = False,
    origin_offset_m=None,
    exact_origin_offset: bool = False,
) -> tuple[dict | None, object]:
    import numpy as np

    def _grid_offset(dom_bbox, st_topo):
        if exact_origin_offset and origin_offset_m is not None and len(origin_offset_m) == 3:
            return [float(origin_offset_m[0]), float(origin_offset_m[1]), float(origin_offset_m[2])]
        return _resolve_origin_offset_m(dom_bbox, st_topo, preferred_offset=origin_offset_m)

    step_octree: tuple[object, object, int | None, str | None, str, int] | None = None
    if include_grid:
        for sp in snap_paths:
            if sp.suffix.lower() != ".npz" or not sp.is_file():
                continue
            try:
                with np.load(sp, allow_pickle=False) as z:
                    if "octree_leaf_lower_m" in z.files and "octree_leaf_size_m" in z.files:
                        _check_column_budget(z, ("octree_leaf_lower_m", "octree_leaf_size_m", "octree_max_level", "grid_kind"))
                        lo = z["octree_leaf_lower_m"]
                        sz = z["octree_leaf_size_m"]
                        ml = int(z["octree_max_level"]) if "octree_max_level" in z.files else None
                        step_rk = (
                            str(np.asarray(z["grid_kind"]).item()).strip().lower()
                            if "grid_kind" in z.files
                            else None
                        )
                        resolved_sp = sp.resolve()
                        step_octree = (lo, sz, ml, step_rk, str(resolved_sp), int(resolved_sp.stat().st_mtime_ns))
                        break
            except Exception:
                continue

    static_topo, topo_key = _find_static_topology_with_key(snap_paths[0]) if snap_paths else ({}, None)
    if (
        "grid_axes_x_m" in static_topo
        and "grid_axes_y_m" in static_topo
        and "grid_axes_z_m" in static_topo
    ):
        axes_m = {
            "x": np.asarray(static_topo["grid_axes_x_m"], dtype=np.float64).tolist(),
            "y": np.asarray(static_topo["grid_axes_y_m"], dtype=np.float64).tolist(),
            "z": np.asarray(static_topo["grid_axes_z_m"], dtype=np.float64).tolist(),
        }
        if all(len(axes_m[a]) >= 2 for a in "xyz"):
            bbox = [[axes_m[a][0] for a in "xyz"], [axes_m[a][-1] for a in "xyz"]]
            has_static_leaves = (
                "octree_leaf_lower_m" in static_topo
                and "octree_leaf_size_m" in static_topo
            )
            static_raw_kind: str | None = None
            if "grid_kind" in static_topo:
                static_raw_kind = str(np.asarray(static_topo["grid_kind"]).item()).strip().lower()
            if static_raw_kind is None:
                g_kind = "octree" if has_static_leaves else "uniform"
            elif static_raw_kind == "rectilinear":
                g_kind = "orthogonal"
            else:
                g_kind = static_raw_kind
            st_max_lvl = 0
            if has_static_leaves:
                if "octree_max_level" in static_topo:
                    st_max_lvl = int(np.asarray(static_topo["octree_max_level"]).item())
                elif g_kind in ("uniform", "orthogonal"):
                    st_max_lvl = 0
                else:
                    st_max_lvl = 1
                g_kind = _resolve_leaf_grid_kind(static_raw_kind, st_max_lvl)
            edges_flat_f32 = None
            if step_octree is not None:
                lo, sz, ml, step_rk, cid, mtime = step_octree
                grid_offset_m = _grid_offset(bbox, static_topo)
                lo_wire = (
                    np.asarray(lo, dtype=np.float64) - np.asarray(grid_offset_m, dtype=np.float64).reshape(1, 3)
                    if _is_nonzero_offset(grid_offset_m)
                    else lo
                )
                wire_cid = f"{cid}:{grid_offset_m[0]}:{grid_offset_m[1]}:{grid_offset_m[2]}"
                edges_flat_f32, total_edges, topo_digest = _cached_octree_wireframe_with_digest(
                    wire_cid, mtime, lo_wire, sz
                )
                if ml is not None:
                    max_lvl = ml
                elif "octree_max_level" in static_topo:
                    max_lvl = int(np.asarray(static_topo["octree_max_level"]).item())
                else:
                    max_lvl = 1
                eff_rk = step_rk if step_rk is not None else static_raw_kind
                step_kind = _resolve_leaf_grid_kind(eff_rk, max_lvl)
                grid_meta = {
                    "kind": step_kind,
                    "cell_count": int(len(lo)),
                    "leaf_count": int(len(lo)),
                    "max_level": max_lvl,
                    "axes_m": axes_m,
                    "origin_offset_m": grid_offset_m,
                    "total_edges": int(total_edges),
                    "topology_digest": topo_digest,
                }
            elif g_kind == "octree" and has_static_leaves:
                lo = static_topo["octree_leaf_lower_m"]
                sz = static_topo["octree_leaf_size_m"]
                max_lvl = st_max_lvl
                grid_offset_m = _grid_offset(bbox, static_topo)
                if include_grid:
                    cid, mtime = topo_key if topo_key is not None else ("static_topo", 0)
                    lo_wire = (
                        np.asarray(lo, dtype=np.float64) - np.asarray(grid_offset_m, dtype=np.float64).reshape(1, 3)
                        if _is_nonzero_offset(grid_offset_m)
                        else lo
                    )
                    wire_cid = f"{cid}:{grid_offset_m[0]}:{grid_offset_m[1]}:{grid_offset_m[2]}"
                    edges_flat_f32, total_edges, topo_digest = _cached_octree_wireframe_with_digest(
                        wire_cid, mtime, lo_wire, sz
                    )
                    grid_meta = {
                        "kind": "octree",
                        "cell_count": int(len(lo)),
                        "leaf_count": int(len(lo)),
                        "max_level": max_lvl,
                        "axes_m": axes_m,
                        "origin_offset_m": grid_offset_m,
                        "total_edges": int(total_edges),
                        "topology_digest": topo_digest,
                    }
                else:
                    grid_meta = {
                        "kind": "octree",
                        "cell_count": int(len(lo)),
                        "leaf_count": int(len(lo)),
                        "max_level": max_lvl,
                        "axes_m": axes_m,
                        "origin_offset_m": grid_offset_m,
                        "grid_deferred": True,
                    }
            else:
                if g_kind not in ("uniform", "orthogonal"):
                    non_uniform = any(
                        len(axes_m[a]) >= 3
                        and not np.allclose(np.diff(axes_m[a]), axes_m[a][1] - axes_m[a][0], rtol=1e-4, atol=1e-9)
                        for a in "xyz"
                    )
                    g_kind = "orthogonal" if non_uniform else "uniform"
                if has_static_leaves:
                    cell_count = int(len(static_topo["octree_leaf_lower_m"]))
                else:
                    cell_count = (len(axes_m["x"]) - 1) * (len(axes_m["y"]) - 1) * (len(axes_m["z"]) - 1)
                grid_meta = {
                    "kind": g_kind,
                    "cell_count": int(cell_count),
                    "leaf_count": int(cell_count),
                    "max_level": 0,
                    "axes_m": axes_m,
                    "origin_offset_m": _grid_offset(bbox, static_topo),
                }
            dom_out = _enrich_domain_with_ports(
                {
                    "solver": "mpm",
                    "source": "input",
                    "units": "m",
                    "bounding_box": bbox,
                    "fixed_planes": [],
                    "outlet_planes": [],
                    "grid": grid_meta,
                },
                import_folder,
                snap_paths,
                descriptor,
                static_topo,
            )
            return (dom_out, edges_flat_f32 if include_grid else None)

    if isinstance(descriptor.get("computational_domain"), dict):
        import copy

        dom = copy.deepcopy(descriptor["computational_domain"])
        if isinstance(dom.get("grid"), dict):
            dom["grid"].pop("edges_m", None)
            if not include_grid and dom["grid"].get("kind") == "octree":
                dom["grid"].pop("topology_digest", None)
                dom["grid"]["grid_deferred"] = True
        if include_grid and step_octree is not None:
            lo, sz, ml, step_rk, cid, mtime = step_octree
            lo_f64 = np.asarray(lo, dtype=np.float64)
            sz_f64 = np.asarray(sz, dtype=np.float64)
            dom_bbox = dom.get("bounding_box") or (
                [lo_f64.min(axis=0).tolist(), (lo_f64 + sz_f64).max(axis=0).tolist()] if len(lo_f64) else None
            )
            grid_offset_m = _grid_offset(dom_bbox, static_topo)
            lo_wire = (
                lo_f64 - np.asarray(grid_offset_m, dtype=np.float64).reshape(1, 3)
                if _is_nonzero_offset(grid_offset_m)
                else lo
            )
            wire_cid = f"{cid}:{grid_offset_m[0]}:{grid_offset_m[1]}:{grid_offset_m[2]}"
            edges_flat_f32, total_edges, topo_digest = _cached_octree_wireframe_with_digest(
                wire_cid, mtime, lo_wire, sz
            )
            grid_sub = dict(dom.get("grid") or {})
            grid_sub.pop("edges_m", None)
            eff_lvl = ml if ml is not None else int(grid_sub.get("max_level", 1))
            grid_sub["kind"] = _resolve_leaf_grid_kind(step_rk or grid_sub.get("kind"), eff_lvl)
            grid_sub["cell_count"] = int(len(lo))
            grid_sub["leaf_count"] = int(len(lo))
            if ml is not None:
                grid_sub["max_level"] = ml
            grid_sub["origin_offset_m"] = grid_offset_m
            grid_sub["total_edges"] = int(total_edges)
            grid_sub["topology_digest"] = topo_digest
            dom["grid"] = grid_sub
            dom = _enrich_domain_with_ports(dom, import_folder, snap_paths, descriptor, static_topo)
            return dom, edges_flat_f32
        if isinstance(dom.get("grid"), dict):
            dom["grid"]["origin_offset_m"] = _grid_offset(_extract_domain_bbox(dom), static_topo)
        dom = _enrich_domain_with_ports(dom, import_folder, snap_paths, descriptor, static_topo)
        return dom, None

    fallback_dom, fallback_edges = _legacy_yaml_domain_fallback(
        import_folder, snap_paths, include_grid=include_grid
    )
    if fallback_dom is not None:
        import copy

        return copy.deepcopy(fallback_dom), (fallback_edges if include_grid else None)

    return None, None


def _check_budget(size, limit):
    if size > limit:
        raise CadError("result_too_large", "Frame exceeds the display budget. Request one field per phase.",
                       {"required_bytes": size, "budget_bytes": limit})


_UNSPECIFIED = object()


def _identity_error():
    return CadError("frame_identity_mismatch", "Frame path, job or revision does not match the result index.")


def _requested_identity(job_id, manifest_revision):
    if job_id is _UNSPECIFIED and manifest_revision is _UNSPECIFIED:
        return None
    if not all(isinstance(value, str) and value.strip() for value in (job_id, manifest_revision)):
        raise _identity_error()
    return job_id, manifest_revision


def read_frame_index(source, relative, expected):
    """Bind a frame to its unique index entry before checking local availability."""
    _check_budget(source.stat().st_size, MAX_JSON_BYTES)
    try:
        descriptor = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CadError("invalid_result", "Invalid dual-phase frame descriptor.") from error
    if not isinstance(descriptor, dict):
        raise CadError("invalid_result", "Invalid dual-phase frame descriptor.")
    if expected is None and not {"job_id", "manifest_revision", "snapshot_stamps"}.intersection(descriptor):
        return descriptor, None  # Unversioned legacy imports.
    actual = (descriptor.get("job_id"), descriptor.get("manifest_revision"))
    if (not all(isinstance(value, str) and value.strip() for value in actual)
            or (expected is not None and actual != expected)):
        raise _identity_error()
    index = source.parent.parent / "series.json"
    try:
        if index.resolve() != index or index.stat().st_size > MAX_SOURCE_BYTES:
            raise _identity_error()
        series = json.loads(index.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise _identity_error() from error
    if (not isinstance(series, dict) or (series.get("job_id"), series.get("manifest_revision")) != actual
            or series.get("snapshot_index_version") != SNAPSHOT_INDEX_VERSION
            or descriptor.get("snapshot_index_version") != SNAPSHOT_INDEX_VERSION
            or not isinstance(descriptor.get("snapshot_stamps"), dict)
            or not isinstance(series.get("frames"), list)
            or relative != "/".join(source.parts[-4:])):
        raise _identity_error()
    matches = [row for row in series["frames"] if isinstance(row, dict) and row.get("path") == relative]
    if len(matches) != 1:
        raise _identity_error()
    row = matches[0]
    if any(key in row and row[key] != descriptor.get(key) for key in ("step", "time", "job_id", "manifest_revision")):
        raise _identity_error()
    return descriptor, series


def _check_snapshot_stamps(descriptor, series):
    stamps = descriptor["snapshot_stamps"]
    if not isinstance(stamps, dict) or not set(descriptor["phases"].values()).issubset(stamps):
        raise CadError("frame_not_materialized", "The indexed frame is not cached yet.")
    for rel, stamp in stamps.items():
        try:
            path = _contained(Path(series["source_run_dir"]).resolve(), rel, "Invalid cached snapshot path.")
            stat = path.stat()
            if stamp["stat"] != [stat.st_size, stat.st_mtime_ns, stat.st_ino]:
                raise CadError("frame_not_materialized", "The cached frame has changed.")
        except (OSError, KeyError, TypeError) as error:
            raise CadError("frame_not_materialized", "The cached frame needs verification.") from error


def _read_vtu_points_only(source: Path, expected_count: int):
    """Decode only VTU Piece/Points coordinates without reading or decompressing any PointData/CellData scalar columns."""
    import xml.etree.ElementTree as ET
    import numpy as np

    raw = source.read_bytes()
    appended_idx = raw.find(b"<AppendedData")
    appended_raw: bytes | None = None
    appended_encoding = "raw"
    if appended_idx >= 0:
        header_xml = raw[:appended_idx].decode("utf-8", errors="replace")
        if "</VTKFile>" not in header_xml:
            header_xml = header_xml + "</VTKFile>"
        tag_end = raw.find(b">", appended_idx)
        if tag_end < 0:
            raise CadError("invalid_result", f"Malformed AppendedData tag in {source.name}.")
        tag_text = raw[appended_idx : tag_end + 1].decode("utf-8", errors="replace")
        if 'encoding="base64"' in tag_text or "encoding='base64'" in tag_text:
            appended_encoding = "base64"
        marker_idx = raw.find(b"_", tag_end + 1)
        end_tag_idx = raw.rfind(b"</AppendedData>")
        if marker_idx < 0:
            raise CadError("invalid_result", f"Missing AppendedData marker in {source.name}.")
        appended_raw = (
            raw[marker_idx + 1 : end_tag_idx]
            if end_tag_idx > marker_idx
            else raw[marker_idx + 1 :]
        )
    else:
        header_xml = raw.decode("utf-8", errors="replace")

    try:
        root = ET.fromstring(header_xml)
    except ET.ParseError as error:
        raise CadError("invalid_result", f"Invalid VTU XML header in {source.name}.") from error

    endian = ">" if root.attrib.get("byte_order") == "BigEndian" else "<"
    header_type = root.attrib.get("header_type", "UInt32")
    header_fmt = f"{endian}{'Q' if header_type == 'UInt64' else 'I'}"
    compressed = "zlib" in (root.attrib.get("compressor") or "").lower()
    points_da = root.find("UnstructuredGrid/Piece/Points/DataArray")
    if points_da is None:
        raise CadError("invalid_result", f"Missing Points coordinates in {source.name}.")
    pts = np.asarray(
        _decode_vtu_data_array(points_da, appended_raw, appended_encoding, endian, header_fmt, compressed),
        dtype=np.float64,
    )
    if pts.ndim == 1 and pts.size % 3 == 0:
        pts = pts.reshape(-1, 3)
    if pts.shape != (expected_count, 3) or not np.all(np.isfinite(pts)):
        raise CadError("invalid_result", f"Invalid or non-finite VTU coordinates in {source.name}.")
    return pts


def _standalone_phase(source):
    # Standalone files have no phase descriptor. Only use writer conventions.
    stem = source.stem.lower()
    if stem == "rigid_state" or "_rigid_" in stem:
        return "rigid"
    if stem == "water_state" or stem.endswith("_water_particles"):
        return "water"
    return "solid"


def _standalone_fields(arrays, phase):
    for name, value in sorted(arrays.items()):
        if phase != "rigid" or _default_scalar(phase, name):
            yield name, value


def _standalone_columns(header, phase, requested):
    if requested is not None:
        return 0 if requested == "position" else 1
    remaining = MAX_PREVIEW_FIELDS
    count = 0
    for name, spec in _standalone_fields(header["point_arrays"], phase):
        width = min(remaining, spec["components"])
        if _default_scalar(phase, name):
            count += width
        remaining -= width
    return count


def _vtu_frame_parts(source: Path, relative: str, *, phase_fields=None, limit: int, contiguous: bool = False):
    """Load 100% full-fidelity standalone VTU snapshot into MPB1 <f4/<u4 buffers without 8,000-point truncation."""
    import numpy as np

    metadata, read_points, reader_error = _reader()
    try:
        header = metadata(source)
        point_count = int(header["count"])
        selected_field = None
        if isinstance(phase_fields, dict) and phase_fields:
            selected_field = phase_fields.get("solid") or next(iter(phase_fields.values()), None)
        geometry_only = selected_field == "position"
        array_values = (
            3 * point_count
            if geometry_only
            else (
                3 * point_count
                + header["cell_count"]
                + point_count * sum(array["components"] for array in header["point_arrays"].values())
                + header["cell_count"] * sum(array["components"] for array in header["cell_arrays"].values())
            )
        )
        if point_count < 1:
            raise CadError("invalid_result", "The VTU snapshot has no points to display.")
        if point_count > MAX_POINTS or array_values > MAX_ARRAY_VALUES:
            raise CadError(
                "result_too_large",
                "The VTU snapshot exceeds the preview reader limits.",
                {"required_bytes": int(array_values * 4), "budget_bytes": int(limit)},
            )
        phase = _standalone_phase(source)
        columns = _standalone_columns(header, phase, selected_field)
        est_bytes = 12 + point_count * (12 + 4 + 4 * max(0, columns))
        _check_budget(est_bytes, limit)
        if geometry_only:
            arrays = {}
            if getattr(read_points, "__module__", "") == "mpm_integration.vtu_reader":
                positions_raw = _read_vtu_points_only(source, point_count)
            else:
                positions_raw, _ = read_points(source)
        else:
            positions_raw, arrays = read_points(source)
    except reader_error as error:
        raise CadError("invalid_result", str(error)) from error

    positions_f64 = np.asarray(positions_raw, dtype=np.float64).reshape(-1, 3)
    if not np.all(np.isfinite(positions_f64)):
        positions_f64 = np.nan_to_num(positions_f64, nan=0.0, posinf=0.0, neginf=0.0)
    bbox = [positions_f64.min(axis=0).tolist(), positions_f64.max(axis=0).tolist()]
    static_topo = _find_static_topology(source, ("grid_origin_m",))
    origin_offset_m = _resolve_origin_offset_m(bbox, static_topo)
    if _is_nonzero_offset(origin_offset_m):
        offset_arr = np.asarray(origin_offset_m, dtype=np.float64).reshape(1, 3)
        positions_f32 = np.ascontiguousarray(positions_f64 - offset_arr, dtype="<f4")
    else:
        positions_f32 = np.ascontiguousarray(positions_raw, dtype="<f4").reshape(-1, 3)
        if not np.all(np.isfinite(positions_f32)):
            positions_f32 = np.nan_to_num(positions_f32, nan=0.0, posinf=0.0, neginf=0.0).astype("<f4", copy=False)
    particle_ids_u32 = np.ascontiguousarray(np.arange(point_count, dtype="<u4"))

    chunks: list[memoryview] = []
    byte_offset = 0

    def _pack(arr):
        nonlocal byte_offset
        raw = memoryview(arr).cast("B")
        off = byte_offset
        byte_offset += len(raw)
        _check_budget(12 + byte_offset, limit)
        chunks.append(raw)
        return off, int(arr.size)

    pos_off, pos_len = _pack(positions_f32.ravel())
    ids_off, ids_len = _pack(particle_ids_u32)

    fields: list[dict] = []
    ranges: dict[str, list[float]] = {}
    scalar_views: dict[str, list[int]] = {}
    # Keep the original hashed component IDs and order, including for geometry.
    columns = {}
    for name, spec in _standalone_fields(header["point_arrays"], phase):
        width = spec["components"]
        labels = spec.get("component_names", [])
        for component in range(min(width, MAX_PREVIEW_FIELDS - len(fields))):
            key = "vtu." + sha256(f"{name}\0{component}".encode()).hexdigest()[:16]
            suffix = labels[component] if labels else str(component + 1)
            label = name if width == 1 else f"{name} [{suffix}]"
            fields.append({"key": key, "label": label[:160]})
            columns[key] = (name, component)
    if not geometry_only:
        if selected_field is None:
            chosen = [key for key, (name, _) in columns.items() if _default_scalar(phase, name)]
        elif phase == "rigid" and selected_field not in columns:
            chosen = []
        else:
            chosen = [selected_field] if selected_field in columns else list(columns)[:1]
        for key in chosen:
            name, component = columns[key]
            array = arrays[name]
            values_f64 = np.asarray(array if array.ndim == 1 else array[:, component], dtype=np.float64).ravel()
            finite_mask = np.isfinite(values_f64)
            if np.all(finite_mask):
                ranges[key] = [float(values_f64.min()), float(values_f64.max())]
                values = np.ascontiguousarray(values_f64, dtype="<f4")
            else:
                if np.any(finite_mask):
                    finite_vals = values_f64[finite_mask]
                    ranges[key] = [float(finite_vals.min()), float(finite_vals.max())]
                else:
                    ranges[key] = [0.0, 0.0]
                values = np.ascontiguousarray(np.where(finite_mask, values_f64, np.nan), dtype="<f4")
            s_off, s_len = _pack(values)
            scalar_views[key] = [s_off, s_len]

    binary_views = {
        "positions": [pos_off, pos_len],
        "particle_ids": [ids_off, ids_len],
        "scalars": scalar_views,
    }
    solid_meta = {
        "total_points": point_count,
        "bounding_box": bbox,
        "origin_offset_m": origin_offset_m,
        "ranges": ranges,
        "fields": fields,
        "binary_views": binary_views,
    }
    result = {
        "source_path": relative,
        "points": [],
        "total_points": point_count,
        "bounding_box": bbox,
        "origin_offset_m": origin_offset_m,
        "ranges": ranges,
        "fields": fields,
        "binary_views": binary_views,
        "phases": {"solid": solid_meta},
    }
    meta_size = len(
        json.dumps(
            {"ok": True, "result": {"result_frame": result}},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    _check_budget(meta_size, MAX_JSON_BYTES)
    _check_budget(12 + meta_size + byte_offset, limit)
    payload = b"".join(chunks) if contiguous else chunks
    return result, payload


def _frame_parts(workspace, relative, *, phase_fields=None, rigid_only_field=None,
                 max_packet_bytes=None, json_output=False, contiguous=False,
                 include_grid=False, job_id=_UNSPECIFIED, manifest_revision=_UNSPECIFIED, full_resolution=False):
    """Load result frame emitting raw little-endian Float32/Uint32 buffers for dual-phase or VTU snapshots."""
    expected = _requested_identity(job_id, manifest_revision)
    source, kind = _source_path(workspace, relative)
    if phase_fields is not None and (not isinstance(phase_fields, dict)
                                     or not all(isinstance(v, str) for v in phase_fields.values())):
        raise CadError("invalid_request", "Expected a field name for each selected phase.")
    if rigid_only_field is not None and not isinstance(rigid_only_field, str):
        raise CadError("invalid_request", "Expected a rigid field name.")
    limit = MAX_JSON_BYTES if json_output else MAX_PACKET_BYTES
    if max_packet_bytes is not None:
        if type(max_packet_bytes) is not int or max_packet_bytes < 1:
            raise CadError("invalid_request", "Invalid frame byte budget.")
        limit = min(limit, max_packet_bytes)
    if kind != "dual_phase":
        if expected is not None:
            raise _identity_error()
        if not json_output:
            return _vtu_frame_parts(
                source, relative, phase_fields=phase_fields, limit=limit, contiguous=contiguous
            )
        return load_result_frame(workspace, relative, max_packet_bytes=limit - 12), b"" if contiguous else []
    descriptor, series = read_frame_index(source, relative, expected)
    import_folder = source.parent.parent
    declared_phases = descriptor.get("phases") if isinstance(descriptor, dict) else None
    if not isinstance(declared_phases, dict) or not declared_phases:
        raise CadError("invalid_result", "Dual-phase frame descriptor declares no phase snapshots.")

    phases_meta: dict[str, dict] = {}
    snap_paths: list[Path] = []
    chunks: list[memoryview] = []
    byte_offset = 0
    detected_time: float | None = descriptor.get("time") if isinstance(descriptor.get("time"), (int, float)) else None
    detected_step: int | None = descriptor.get("step") if isinstance(descriptor.get("step"), int) else None

    # A compact JSON number from float32/int32 plus its separator fits in 26 bytes.
    # Bound list expansion before tolist(), and verify the exact packet before writing.
    value_bytes = 26 if json_output else 4
    overhead = 0 if json_output else 12

    def _pack(arr):
        nonlocal byte_offset
        raw = memoryview(arr).cast("B")
        offset = byte_offset
        byte_offset += len(raw)
        _check_budget(overhead + byte_offset // 4 * value_bytes, limit)
        chunks.append(raw)
        return offset, int(arr.size)

    if "snapshot_stamps" in descriptor:
        try:
            _check_snapshot_stamps(descriptor, series)
        except CadError:
            # Only a miss for a still-current binding may initiate a download.
            if read_frame_index(source, relative, expected) != (descriptor, series):
                raise _identity_error()
            raise

    plans = {}
    total_values = 0
    for phase_key in ("solid", "rigid", "water"):
        rel_snap = declared_phases.get(phase_key)
        if not rel_snap:
            continue
        if "snapshot_stamps" in descriptor:
            snap_path = _contained(Path(series["source_run_dir"]).resolve(), str(rel_snap), "Invalid cached snapshot path.")
        else:
            snap_path = _resolve_phase_snapshot(import_folder, str(rel_snap), phase_key)
        snap_paths.append(snap_path)
        requested = None
        if phase_fields is not None:
            requested = phase_fields.get(phase_key, "")
            if phase_key == "rigid" and not declared_phases.get("solid") and rigid_only_field:
                requested = rigid_only_field
        plan = None
        if snap_path.suffix.lower() != ".vtu":
            published = descriptor.get("phase_fields", {}).get(phase_key, []) if series is not None else None
            values, plan = _phase_plan(snap_path, phase_key, requested, published,
                                       full_resolution=full_resolution, json_output=json_output)
            total_values += values
            _check_budget(overhead + total_values * value_bytes, limit)
        plans[phase_key] = (snap_path, requested, plan)

    import numpy as np

    loaded_phases: dict[str, tuple[dict, dict]] = {}
    frame_static_topo: dict = {}
    estimated_floats_so_far = 0
    for phase_key, (snap_path, requested, plan) in plans.items():
        if snap_path.suffix.lower() == ".vtu":
            vtu_budget = (limit - overhead) // value_bytes - estimated_floats_so_far
            meta, arrays, snap_time, snap_step = _read_phase_vtu_arrays(
                snap_path,
                phase_key,
                vtu_budget,
                requested,
                defer_positions_f32=True,
            )
        else:
            meta, arrays, snap_time, snap_step = _read_phase_npz_arrays(
                snap_path,
                phase_key,
                plan,
                defer_positions_f32=True,
                full_resolution=full_resolution,
                json_output=json_output,
            )
        st = arrays.pop("_static_topo", None)
        if isinstance(st, dict):
            for k, v in st.items():
                frame_static_topo.setdefault(k, v)
        if series is not None and (
                (snap_time is not None and detected_time is not None and snap_time != detected_time)
                or (snap_step is not None and snap_step != detected_step)):
            raise _identity_error()
        if requested == "position":
            arrays["scalars"] = {}
            meta["ranges"] = {}
        elif requested is not None and arrays["scalars"]:
            scalars = arrays["scalars"]
            selected = requested if requested in scalars else next(iter(scalars))
            arrays["scalars"] = {selected: scalars[selected]}
            meta["ranges"] = {selected: meta["ranges"][selected]}
        estimated_floats_so_far += (
            int(meta["total_points"]) * (3 + 1 + len(arrays["scalars"]))
            + (int(arrays["triangles"].size) if "triangles" in arrays else 0)
        )
        loaded_phases[phase_key] = (meta, arrays)
        if detected_time is None and snap_time is not None:
            detected_time = snap_time
        if detected_step is None and snap_step is not None:
            detected_step = snap_step

    if not loaded_phases:
        raise CadError("invalid_result", "No valid phase snapshots found in frame descriptor.")

    total_points = sum(m["total_points"] for m, _ in loaded_phases.values())
    bmins = [m["bounding_box"][0] for m, _ in loaded_phases.values()]
    bmaxs = [m["bounding_box"][1] for m, _ in loaded_phases.values()]
    bounding_box = [
        [min(b[i] for b in bmins) for i in range(3)],
        [max(b[i] for b in bmaxs) for i in range(3)],
    ]
    seq_preferred_offset = _resolve_sequence_origin_offset_m(
        import_folder, descriptor, series, snap_paths, static_topo=frame_static_topo, current_bounds=bounding_box
    )
    resolved_frame_offset_m = _resolve_origin_offset_m(
        bounding_box, frame_static_topo, preferred_offset=seq_preferred_offset
    )
    has_frame_offset = _is_nonzero_offset(resolved_frame_offset_m)
    frame_offset_arr = (
        np.asarray(resolved_frame_offset_m, dtype=np.float64).reshape(1, 3) if has_frame_offset else None
    )

    for phase_key, (meta, arrays) in loaded_phases.items():
        world_positions = arrays.pop("_world_positions")
        if has_frame_offset:
            pos_f32 = np.ascontiguousarray(
                (np.asarray(world_positions, dtype=np.float64) - frame_offset_arr).ravel(), dtype="<f4"
            )
        else:
            pos_f32 = np.ascontiguousarray(world_positions.ravel(), dtype="<f4")
        meta["origin_offset_m"] = list(resolved_frame_offset_m)
        pos_off, pos_len = _pack(pos_f32)
        ids_off, ids_len = _pack(arrays["particle_ids"])
        scalar_views: dict[str, list[int]] = {}
        for key, arr in arrays["scalars"].items():
            s_off, s_len = _pack(arr)
            scalar_views[key] = [s_off, s_len]
        binary_views: dict = {
            "positions": [pos_off, pos_len],
            "particle_ids": [ids_off, ids_len],
            "scalars": scalar_views,
        }
        if "triangles" in arrays:
            tri_off, tri_len = _pack(arrays["triangles"])
            binary_views["triangles"] = [tri_off, tri_len]
        phases_meta[phase_key] = {
            **meta,
            "binary_views": binary_views,
        }

    primary_phase = phases_meta.get("solid") or phases_meta.get("rigid") or next(iter(phases_meta.values()))

    result = {
        "source_path": "/".join(source.parts[-4:]),
        "points": [],
        "total_points": total_points,
        "bounding_box": bounding_box,
        "origin_offset_m": list(resolved_frame_offset_m),
        "ranges": primary_phase["ranges"],
        "fields": primary_phase["fields"],
        "phases": phases_meta,
    }
    if any(meta.get("sampled") for meta in phases_meta.values()):
        result.update(sampled=True, displayed_point_count=total_points,
                      original_point_count=sum(m.get("original_point_count", m["total_points"]) for m in phases_meta.values()))
    if detected_time is not None:
        result["time"] = float(detected_time)
        result["time_unit"] = str(descriptor.get("time_unit") or "s")
    if detected_step is not None:
        result["step"] = int(detected_step)

    comp_domain, octree_edges_f32 = _resolve_computational_domain_for_frame(
        import_folder,
        snap_paths,
        descriptor,
        include_grid=bool(include_grid),
        origin_offset_m=resolved_frame_offset_m,
        exact_origin_offset=True,
    )
    if comp_domain is not None:
        if (
            include_grid
            and octree_edges_f32 is not None
            and len(octree_edges_f32) > 0
            and isinstance(comp_domain.get("grid"), dict)
        ):
            e_off, e_len = _pack(octree_edges_f32)
            comp_domain["grid"]["edges_binary_view"] = [e_off, e_len]
        result["computational_domain"] = comp_domain
        if isinstance(comp_domain.get("boundary_ports"), list) and comp_domain["boundary_ports"]:
            result["boundary_ports"] = comp_domain["boundary_ports"]
    if series is not None:
        result.update(job_id=descriptor["job_id"], manifest_revision=descriptor["manifest_revision"])
    meta_size = len(json.dumps({"ok": True, "result": {"result_frame": result}},
                               ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
    _check_budget(meta_size, MAX_JSON_BYTES)
    _check_budget(overhead + meta_size + byte_offset // 4 * value_bytes, limit)
    if json_output:
        result = _expand_frame(result, chunks)
    payload = b"".join(chunks) if contiguous else chunks
    if series is not None:
        # Recheck after decoding and compatibility copies, just before handing
        # the packet off to the caller. A replacement invalidates the whole frame.
        if read_frame_index(source, relative, expected) != (descriptor, series):
            raise _identity_error()
        if "snapshot_stamps" in descriptor:
            _check_snapshot_stamps(descriptor, series)
    return result, payload


def load_result_frame_binary(workspace, relative, **options) -> tuple[dict, bytes]:
    """Contiguous compatibility API. The resident worker writes the views directly."""
    return _frame_parts(workspace, relative, contiguous=True, **options)


def _resolve_octree_grid_target(workspace, source_path: str | None, frame_index: int | None, step: int | None):
    if not isinstance(source_path, str) or "\\" in source_path or ":" in source_path:
        raise CadError("invalid_path", "A project-relative result frame or imported result folder is required.")
    path = PurePosixPath(source_path)
    root = Path(workspace).resolve()
    if (
        len(path.parts) == 4
        and path.parts[0] == "results"
        and path.parts[1].startswith("imported-")
        and path.parts[2] == "frames"
        and path.suffix.lower() == ".json"
    ):
        source = root.joinpath(*path.parts).resolve()
        if source != root.joinpath(*path.parts) or not source.is_file():
            raise CadError("invalid_path", "The result snapshot is unavailable in this conversation.")
        return source, "/".join(source.parts[-4:]), (frame_index if isinstance(frame_index, int) else None)

    import_folder: Path | None = None
    if len(path.parts) == 2 and path.parts[0] == "results" and path.parts[1].startswith("imported-"):
        import_folder = root.joinpath(*path.parts).resolve()
    elif (
        len(path.parts) == 3
        and path.parts[0] == "results"
        and path.parts[1].startswith("imported-")
        and path.parts[2] == "series.json"
    ):
        import_folder = root.joinpath(*path.parts[:2]).resolve()
    if import_folder is None or not import_folder.is_dir() or not import_folder.is_relative_to(root):
        raise CadError("invalid_path", "A project-relative result frame or imported result folder is required.")
    if frame_index is not None and type(frame_index) is not int:
        raise CadError("invalid_request", "帧索引必须是整数。")

    series_path = import_folder / "series.json"
    selected_rel: str | None = None
    resolved_idx = 0
    if series_path.is_file():
        series_doc = json.loads(series_path.read_text(encoding="utf-8"))
        rows = series_doc.get("frames") if isinstance(series_doc, dict) else None
        if isinstance(rows, list) and rows:
            if step is not None:
                matches = [(idx, row["path"]) for idx, row in enumerate(rows)
                           if isinstance(row, dict) and row.get("step") == step and isinstance(row.get("path"), str)]
                if type(step) is not int or len(matches) != 1:
                    raise CadError("invalid_request", "没有唯一匹配的物理步。")
                resolved_idx, selected_rel = matches[0]
            if selected_rel is None:
                idx = int(frame_index) if isinstance(frame_index, int) else 0
                if idx < 0 or idx >= len(rows):
                    raise CadError("invalid_request", "Requested frame_index is out of range.")
                row = rows[idx]
                if isinstance(row, dict) and isinstance(row.get("path"), str):
                    selected_rel = row["path"]
                    resolved_idx = idx
    if selected_rel is None:
        frame_files = sorted((import_folder / "frames").glob("*.json"))
        if not frame_files:
            raise CadError("invalid_path", "No frame descriptors found in the imported result folder.")
        idx = int(frame_index) if isinstance(frame_index, int) else 0
        if idx < 0 or idx >= len(frame_files):
            raise CadError("invalid_request", "Requested frame_index is out of range.")
        selected = frame_files[idx]
        selected_rel = "/".join(selected.parts[-4:])
        resolved_idx = idx
    source = root.joinpath(*PurePosixPath(selected_rel).parts).resolve()
    if not source.is_file() or not source.is_relative_to(root):
        raise CadError("invalid_path", "The resolved frame descriptor is unavailable.")
    return source, selected_rel, resolved_idx


def load_result_octree_grid_binary(
    workspace,
    source_path: str | None,
    *,
    frame_index: int | None = 0,
    step: int | None = None,
    max_packet_bytes: int | None = None,
    job_id=_UNSPECIFIED,
    manifest_revision=_UNSPECIFIED,
    parts: bool = False,
):
    """Load 100% full-fidelity <f4 (N_leaf, 6) octree/degenerate leaf boxes on demand via MPB1."""
    import numpy as np
    from particraft_preprocessing.octree_preview import (
        octree_leaf_boxes_digest,
        pack_axes_leaf_boxes_f32,
        pack_octree_leaf_boxes_f32,
    )

    expected = _requested_identity(job_id, manifest_revision)
    limit = MAX_PACKET_BYTES
    if max_packet_bytes is not None:
        if type(max_packet_bytes) is not int or max_packet_bytes < 1:
            raise CadError("invalid_request", "Invalid grid byte budget.")
        limit = min(limit, max_packet_bytes)

    source, relative, resolved_idx = _resolve_octree_grid_target(workspace, source_path, frame_index, step)
    descriptor, series = read_frame_index(source, relative, expected)
    if step is not None and (type(step) is not int or descriptor.get("step") != step):
        raise CadError("invalid_request", "请求的物理步与帧不符。")
    if series is not None:
        resolved_idx = next(i for i, row in enumerate(series["frames"]) if row["path"] == relative)
    if "snapshot_stamps" in descriptor:
        _check_snapshot_stamps(descriptor, series)
    import_folder = source.parent.parent
    declared_phases = descriptor.get("phases") if isinstance(descriptor, dict) else {}
    snap_paths: list[Path] = []
    for phase_key in ("water", "solid", "rigid"):
        rel_snap = declared_phases.get(phase_key) if isinstance(declared_phases, dict) else None
        if not rel_snap:
            continue
        if "snapshot_stamps" in descriptor:
            sp = _contained(Path(series["source_run_dir"]).resolve(), str(rel_snap), "Invalid cached snapshot path.")
        else:
            sp = _resolve_phase_snapshot(import_folder, str(rel_snap), phase_key)
        snap_paths.append(sp)

    static_topo, topo_key = _find_static_topology_with_key(snap_paths[0]) if snap_paths else ({}, None)
    axes_m: dict[str, list[float]] | None = None
    if {"grid_axes_x_m", "grid_axes_y_m", "grid_axes_z_m"}.issubset(static_topo):
        cand_axes = {
            a: np.asarray(static_topo[f"grid_axes_{a}_m"], dtype=np.float64).tolist()
            for a in "xyz"
        }
        if all(len(cand_axes[a]) >= 2 for a in "xyz"):
            axes_m = cand_axes

    leaf_boxes_f32 = None
    grid_kind = "uniform"
    max_level = 0
    topo_digest = ""
    bbox = None
    origin_offset_m = [0.0, 0.0, 0.0]
    source_id = str(import_folder.resolve())

    static_raw_kind: str | None = None
    if "grid_kind" in static_topo:
        static_raw_kind = str(np.asarray(static_topo["grid_kind"]).item()).strip().lower()
    seq_preferred_offset = _resolve_sequence_origin_offset_m(
        import_folder, descriptor, series, snap_paths, static_topo=static_topo
    )

    # 1) Dynamic AMR octree in target frame snapshot
    for sp in snap_paths:
        if sp.suffix.lower() != ".npz" or not sp.is_file():
            continue
        try:
            with np.load(sp, allow_pickle=False) as z:
                files = set(z.files)
                if "octree_leaf_lower_m" in files and "octree_leaf_size_m" in files:
                    _check_column_budget(z, ("octree_leaf_lower_m", "octree_leaf_size_m", "octree_max_level",
                                             "grid_kind", "grid_axes_x_m", "grid_axes_y_m", "grid_axes_z_m"))
                    lo = z["octree_leaf_lower_m"]
                    sz = z["octree_leaf_size_m"]
                    lo_f64 = np.asarray(lo, dtype=np.float64)
                    sz_f64 = np.asarray(sz, dtype=np.float64)
                    snap_axes_m = axes_m
                    if {"grid_axes_x_m", "grid_axes_y_m", "grid_axes_z_m"}.issubset(files):
                        snap_axes_m = {
                            a: np.asarray(z[f"grid_axes_{a}_m"], dtype=np.float64).tolist()
                            for a in "xyz"
                        }
                    if snap_axes_m is not None:
                        snap_bbox = [[snap_axes_m[a][0] for a in "xyz"], [snap_axes_m[a][-1] for a in "xyz"]]
                    elif len(lo_f64):
                        snap_bbox = [lo_f64.min(axis=0).tolist(), (lo_f64 + sz_f64).max(axis=0).tolist()]
                    else:
                        snap_bbox = None
                    origin_offset_m = _resolve_origin_offset_m(
                        snap_bbox, static_topo, preferred_offset=seq_preferred_offset
                    )
                    lo_shifted = (
                        lo_f64 - np.asarray(origin_offset_m, dtype=np.float64).reshape(1, 3)
                        if _is_nonzero_offset(origin_offset_m)
                        else lo
                    )
                    topo_digest = _octree_topology_digest(lo_shifted, sz)
                    source_id = f"{sp.resolve()}:{int(sp.resolve().stat().st_mtime_ns)}"
                    cached = _octree_leaf_boxes_cache_get((source_id, topo_digest))
                    if cached is not None:
                        leaf_boxes_f32 = cached["leaf_boxes_f32"]
                        grid_kind = cached["grid_kind"]
                        max_level = cached["max_level"]
                        bbox = cached["bounding_box"]
                        axes_m = cached["axes_m"] or snap_axes_m
                        origin_offset_m = cached.get("origin_offset_m", origin_offset_m)
                    else:
                        _check_budget(12 + int(len(lo)) * 6 * 4, limit)
                        leaf_boxes_f32 = pack_octree_leaf_boxes_f32(lo_shifted, sz)
                        if "octree_max_level" in files:
                            max_level = int(np.asarray(z["octree_max_level"]).item())
                        elif "octree_max_level" in static_topo:
                            max_level = int(np.asarray(static_topo["octree_max_level"]).item())
                        else:
                            max_level = 1
                        if "grid_kind" in files:
                            snap_raw_kind = str(np.asarray(z["grid_kind"]).item()).strip().lower()
                        else:
                            snap_raw_kind = static_raw_kind
                        grid_kind = _resolve_leaf_grid_kind(snap_raw_kind, max_level)
                        axes_m = snap_axes_m
                        bbox = snap_bbox
                        _octree_leaf_boxes_cache_put(
                            (source_id, topo_digest),
                            {
                                "leaf_boxes_f32": leaf_boxes_f32,
                                "grid_kind": grid_kind,
                                "max_level": max_level,
                                "bounding_box": bbox,
                                "axes_m": axes_m,
                                "origin_offset_m": origin_offset_m,
                            },
                        )
                    break
        except CadError:
            raise
        except Exception:
            continue

    # 2) Fallback to static_topology.npz (octree or zero-level degenerate uniform/orthogonal)
    if leaf_boxes_f32 is None and static_topo:
        cid = f"{topo_key[0]}:{topo_key[1]}" if topo_key is not None else f"{source_id}:static"
        if "octree_leaf_lower_m" in static_topo and "octree_leaf_size_m" in static_topo:
            lo = static_topo["octree_leaf_lower_m"]
            sz = static_topo["octree_leaf_size_m"]
            lo_f64 = np.asarray(lo, dtype=np.float64)
            sz_f64 = np.asarray(sz, dtype=np.float64)
            if axes_m is not None:
                st_bbox = [[axes_m[a][0] for a in "xyz"], [axes_m[a][-1] for a in "xyz"]]
            elif len(lo_f64):
                st_bbox = [lo_f64.min(axis=0).tolist(), (lo_f64 + sz_f64).max(axis=0).tolist()]
            else:
                st_bbox = None
            origin_offset_m = _resolve_origin_offset_m(st_bbox, static_topo, preferred_offset=seq_preferred_offset)
            lo_shifted = (
                lo_f64 - np.asarray(origin_offset_m, dtype=np.float64).reshape(1, 3)
                if _is_nonzero_offset(origin_offset_m)
                else lo
            )
            topo_digest = _octree_topology_digest(lo_shifted, sz)
            cached = _octree_leaf_boxes_cache_get((cid, topo_digest))
            if cached is not None:
                leaf_boxes_f32 = cached["leaf_boxes_f32"]
                grid_kind = cached["grid_kind"]
                max_level = cached["max_level"]
                bbox = cached["bounding_box"]
                axes_m = cached["axes_m"] or axes_m
                origin_offset_m = cached.get("origin_offset_m", origin_offset_m)
            else:
                _check_budget(12 + int(len(lo)) * 6 * 4, limit)
                leaf_boxes_f32 = pack_octree_leaf_boxes_f32(lo_shifted, sz)
                if "octree_max_level" in static_topo:
                    max_level = int(np.asarray(static_topo["octree_max_level"]).item())
                else:
                    norm_st_kind = "orthogonal" if static_raw_kind == "rectilinear" else static_raw_kind
                    if norm_st_kind in ("uniform", "orthogonal"):
                        max_level = 0
                    else:
                        max_level = 1
                grid_kind = _resolve_leaf_grid_kind(static_raw_kind, max_level)
                bbox = st_bbox
                _octree_leaf_boxes_cache_put(
                    (cid, topo_digest),
                    {
                        "leaf_boxes_f32": leaf_boxes_f32,
                        "grid_kind": grid_kind,
                        "max_level": max_level,
                        "bounding_box": bbox,
                        "axes_m": axes_m,
                        "origin_offset_m": origin_offset_m,
                    },
                )
        elif axes_m is not None:
            raw_kind = str(np.asarray(static_topo["grid_kind"]).item()).strip().lower() if "grid_kind" in static_topo else "uniform"
            grid_kind = "orthogonal" if raw_kind in ("rectilinear", "orthogonal") else "uniform"
            max_level = 0
            n_cells = (len(axes_m["x"]) - 1) * (len(axes_m["y"]) - 1) * (len(axes_m["z"]) - 1)
            _check_budget(12 + n_cells * 6 * 4, limit)
            bbox = [[axes_m[a][0] for a in "xyz"], [axes_m[a][-1] for a in "xyz"]]
            origin_offset_m = _resolve_origin_offset_m(bbox, static_topo, preferred_offset=seq_preferred_offset)
            if _is_nonzero_offset(origin_offset_m):
                leaf_boxes_f32 = pack_axes_leaf_boxes_f32(
                    *(np.asarray(axes_m[a], dtype=np.float64) - origin_offset_m[i] for i, a in enumerate("xyz"))
                )
            else:
                leaf_boxes_f32 = pack_axes_leaf_boxes_f32(axes_m["x"], axes_m["y"], axes_m["z"])
            topo_digest = octree_leaf_boxes_digest(leaf_boxes_f32)
            _octree_leaf_boxes_cache_put(
                (cid, topo_digest),
                {
                    "leaf_boxes_f32": leaf_boxes_f32,
                    "grid_kind": grid_kind,
                    "max_level": max_level,
                    "bounding_box": bbox,
                    "axes_m": axes_m,
                    "origin_offset_m": origin_offset_m,
                },
            )

    # 3) Fallback to descriptor computational_domain or legacy YAML
    if leaf_boxes_f32 is None:
        desc_dom = descriptor.get("computational_domain") if isinstance(descriptor.get("computational_domain"), dict) else None
        if desc_dom is None:
            desc_dom, _ = _legacy_yaml_domain_fallback(import_folder, snap_paths, include_grid=False)
        if isinstance(desc_dom, dict) and isinstance(desc_dom.get("grid"), dict):
            g = desc_dom["grid"]
            g_axes = g.get("axes_m")
            if isinstance(g_axes, dict) and all(isinstance(g_axes.get(a), list) and len(g_axes[a]) >= 2 for a in "xyz"):
                axes_m = {a: [float(v) for v in g_axes[a]] for a in "xyz"}
                grid_kind = str(g.get("kind") or "uniform").strip().lower()
                if grid_kind == "rectilinear":
                    grid_kind = "orthogonal"
                max_level = int(g.get("max_level", 0)) if grid_kind == "octree" else 0
                n_cells = (len(axes_m["x"]) - 1) * (len(axes_m["y"]) - 1) * (len(axes_m["z"]) - 1)
                _check_budget(12 + n_cells * 6 * 4, limit)
                bbox = [[axes_m[a][0] for a in "xyz"], [axes_m[a][-1] for a in "xyz"]]
                origin_offset_m = _resolve_origin_offset_m(bbox, static_topo, preferred_offset=seq_preferred_offset)
                if _is_nonzero_offset(origin_offset_m):
                    leaf_boxes_f32 = pack_axes_leaf_boxes_f32(
                        *(np.asarray(axes_m[a], dtype=np.float64) - origin_offset_m[i] for i, a in enumerate("xyz"))
                    )
                else:
                    leaf_boxes_f32 = pack_axes_leaf_boxes_f32(axes_m["x"], axes_m["y"], axes_m["z"])
                topo_digest = octree_leaf_boxes_digest(leaf_boxes_f32)

    if leaf_boxes_f32 is None:
        leaf_boxes_f32 = np.empty((0, 6), dtype="<f4")
        topo_digest = octree_leaf_boxes_digest(leaf_boxes_f32)

    raw_view = memoryview(np.ascontiguousarray(leaf_boxes_f32, dtype="<f4")).cast("B")
    result: dict = {
        "source_path": relative,
        "frame_index": resolved_idx,
        "grid_kind": grid_kind,
        "leaf_count": int(leaf_boxes_f32.shape[0]),
        "cell_count": int(leaf_boxes_f32.shape[0]),
        "max_level": int(max_level),
        "topology_digest": topo_digest,
        "bounding_box": bbox,
        "axes_m": axes_m,
        "origin_offset_m": origin_offset_m,
        "unit": "m",
        "leaf_boxes_binary_view": {
            "offset": 0,
            "length": int(leaf_boxes_f32.size),
            "nbytes": int(len(raw_view)),
            "dtype": "<f4",
            "shape": [int(leaf_boxes_f32.shape[0]), 6],
            "unit": "m",
        },
    }
    if isinstance(descriptor.get("step"), int):
        result["step"] = int(descriptor["step"])
    if isinstance(descriptor.get("time"), (int, float)):
        result["time"] = float(descriptor["time"])
    if series is not None:
        result.update(job_id=descriptor["job_id"], manifest_revision=descriptor["manifest_revision"])
    meta_size = len(
        json.dumps(
            {"ok": True, "result": {"octree_grid": result}},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    _check_budget(meta_size, MAX_JSON_BYTES)
    _check_budget(12 + meta_size + len(raw_view), limit)
    payload = [raw_view] if parts else bytes(raw_view)
    if series is not None:
        if read_frame_index(source, relative, expected) != (descriptor, series):
            raise _identity_error()
        _check_snapshot_stamps(descriptor, series)
    return result, payload


def _json_safe_f32_list(buf) -> list:
    import numpy as np

    arr = np.frombuffer(buf, dtype="<f4")
    if np.all(np.isfinite(arr)):
        return arr.tolist()
    return [float(v) if math.isfinite(v) else None for v in arr.tolist()]


def _expand_frame(result, chunks):
    import numpy as np

    parts = iter(chunks)
    for phase in result["phases"].values():
        views = phase.pop("binary_views")
        phase["positions"] = np.frombuffer(next(parts), dtype="<f4").tolist()
        phase["particle_ids"] = np.frombuffer(next(parts), dtype="<u4").tolist()
        phase["scalars"] = {k: _json_safe_f32_list(next(parts)) for k in views["scalars"]}
        if "triangles" in views:
            phase["triangles"] = np.frombuffer(next(parts), dtype="<u4").tolist()
    grid = (result.get("computational_domain") or {}).get("grid") or {}
    if grid.pop("edges_binary_view", None) is not None:
        grid["edges_m"] = np.frombuffer(next(parts), dtype="<f4").tolist()
    return result


def load_result_frame(workspace, relative, **options):
    """Emit true point positions, bounded display samples and full per-frame field ranges."""
    import numpy as np

    source, kind = _source_path(workspace, relative)
    if kind == "dual_phase":
        return _frame_parts(workspace, relative, json_output=True, **options)[0]

    if "job_id" in options or "manifest_revision" in options:
        raise _identity_error()
    limit = options.get("max_packet_bytes")
    if limit is None:
        limit = MAX_JSON_BYTES
    if type(limit) is not int:
        raise CadError("invalid_request", "Invalid frame byte budget.")
    limit = min(limit, MAX_JSON_BYTES)
    metadata, read_points, reader_error = _reader()
    try:
        header = metadata(source)
        point_count = header["count"]
        selection = options.get("phase_fields")
        requested = (selection.get("solid") or next(iter(selection.values()), None)) if selection else None
        phase = _standalone_phase(source)
        columns = _standalone_columns(header, phase, requested)
        _check_budget(min(point_count, MAX_PREVIEW_POINTS) * (128 + 52 * columns), limit)
        array_values = (
            3 * point_count
            + header["cell_count"]
            + point_count * sum(array["components"] for array in header["point_arrays"].values())
            + header["cell_count"] * sum(array["components"] for array in header["cell_arrays"].values())
        )
        if point_count < 1:
            raise CadError("invalid_result", "The VTU snapshot has no points to display.")
        if point_count > MAX_POINTS or array_values > MAX_ARRAY_VALUES:
            raise CadError("result_too_large", "The VTU snapshot exceeds the preview reader limits.")
        positions, arrays = read_points(source)
    except reader_error as error:
        raise CadError("invalid_result", str(error)) from error

    indices = np.linspace(0, point_count - 1, min(point_count, MAX_PREVIEW_POINTS), dtype=np.int64)
    shown = [
        {"particle_id": int(index), "position": position}
        for index, position in zip(indices, positions[indices].tolist())
    ]
    fields, ranges = [], {}
    for name, array in _standalone_fields(arrays, phase):
        components = array[:, None] if array.ndim == 1 else array
        labels = header["point_arrays"][name].get("component_names", [])
        for component in range(min(components.shape[1], MAX_PREVIEW_FIELDS - len(fields))):
            values = components[:, component]
            key = "vtu." + sha256(f"{name}\0{component}".encode()).hexdigest()[:16]
            if array.ndim == 1:
                label = name
            else:
                suffix = labels[component] if labels else str(component + 1)
                label = f"{name} [{suffix}]"
            fields.append({"key": key, "label": label[:160]})
            if (requested is None and not _default_scalar(phase, name)) or (requested is not None and key != requested):
                continue
            values_f64 = np.asarray(values, dtype=np.float64)
            finite_mask = np.isfinite(values_f64)
            if np.any(finite_mask):
                finite_vals = values_f64[finite_mask]
                ranges[key] = [float(finite_vals.min()), float(finite_vals.max())]
            else:
                ranges[key] = [0.0, 0.0]
            for point, value in zip(shown, values_f64[indices].tolist()):
                point[key] = float(value) if math.isfinite(value) else None
        if len(fields) == MAX_PREVIEW_FIELDS:
            break
    result = {
        "source_path": relative,
        "points": shown,
        "total_points": point_count,
        "bounding_box": [positions.min(axis=0).tolist(), positions.max(axis=0).tolist()],
        "ranges": ranges,
        "fields": fields,
    }
    encoded = json.dumps({"ok": True, "result": {"result_frame": result}}, ensure_ascii=False,
                         allow_nan=False, separators=(",", ":")).encode("utf-8")
    _check_budget(len(encoded), limit)
    return result
