"""Pure-NumPy Morton octree forest, initial refinement, and deduplicated wireframe builder.

Matches the public octree topology rules
in SI units (meters) without requiring CUDA/CuPy on the host preview path.
"""
from __future__ import annotations

import ast
from bisect import bisect_left, bisect_right
import math
from pathlib import Path
import struct
from typing import Any

import numpy as np

from .axes import validate_axis
from .resources import check_allocation
from .boundary_ports import (
    build_boundary_ports_preview,
    classify_boundary_ports,
    mark_octree_port_leaves,
    octree_port_refinement_hints,
)

_AUTO_AMR_MODES = frozenset({"first_principles", "universal", "zz_equidistribution", "auto"})
_UNIVERSAL_MODES = _AUTO_AMR_MODES
_EXPLICIT_ADAPT_INDICATOR_KEYS = frozenset({
    "refinement",
    "contact_zones",
    "rigid_surfaces",
    "rigid_surface",
    "rigid_tip",
    "surface",
    "liquid_surface",
    "speed_m_s",
    "wall_layers",
    "solid_particles",
})
_LEGACY_INDICATOR_KEYS = _EXPLICIT_ADAPT_INDICATOR_KEYS

_EXPLICIT_OCTREE_TEMPLATE = (
    "显式八叉树加密配置模板：\n"
    "  静态加密区：grid.refinement: [{\"level\": 2, \"bounds_m\": [x0, y0, z0, x1, y1, z1]}]（另支持 cylinder / sphere / elevation_band / slab）\n"
    "  动态显式准则：grid.adapt: {\"mode\": \"explicit\", \"every_steps\": 5, "
    "\"contact_zones\": [{\"rigids\": [\"pile\"], \"near_media_only\": true, \"bands\": [{\"level\": 2, \"distance_m\": 0.15}]}], "
    "\"liquid_surface\": {\"level\": 2, \"min_speed_m_s\": 0.15, \"bounds_m\": [x0, y0, z0, x1, y1, z1]}}\n"
    "  零层静态退化网格：grid.max_level: 0（无需 refinement 与 adapt）。"
)


def _has_explicit_adapt_indicator(adapt_cfg: dict[str, Any]) -> bool:
    """Return True when ``adapt_cfg`` declares at least one active explicit indicator."""
    if not isinstance(adapt_cfg, dict):
        return False
    for list_key in ("refinement", "contact_zones", "rigid_surfaces"):
        val = adapt_cfg.get(list_key)
        if isinstance(val, list) and len(val) > 0:
            return True
    rs = adapt_cfg.get("rigid_surface")
    if isinstance(rs, dict) and rs:
        return True
    if isinstance(rs, list) and len(rs) > 0:
        return True
    tip = adapt_cfg.get("rigid_tip")
    if isinstance(tip, dict) and tip:
        return True
    for surf_key in ("surface", "liquid_surface"):
        sv = adapt_cfg.get(surf_key)
        if isinstance(sv, dict) and sv.get("enabled") is not False:
            return True
    spd = adapt_cfg.get("speed_m_s")
    if isinstance(spd, (int, float)) and not isinstance(spd, bool) and math.isfinite(float(spd)) and float(spd) >= 0.0:
        return True
    wl = adapt_cfg.get("wall_layers")
    if isinstance(wl, (int, np.integer)) and not isinstance(wl, bool) and int(wl) > 0:
        return True
    sp = adapt_cfg.get("solid_particles")
    if isinstance(sp, dict) and sp.get("enabled") is not False:
        return True
    return False


def _check_auto_amr_mode_forbidden(raw_adapt: Any) -> None:
    if isinstance(raw_adapt, dict):
        raw_mode = raw_adapt.get("mode")
        if isinstance(raw_mode, str) and raw_mode.strip().lower() in _AUTO_AMR_MODES:
            mode_val = raw_mode.strip()
            raise ValueError(
                f"OCTREE_AUTO_AMR_DISABLED: 八叉树自动默认 AMR 模式 mode={mode_val!r} 已禁用，"
                f"请改用显式静态 grid.refinement 和/或显式动态 grid.adapt（mode=\"explicit\"）。\n"
                f"{_EXPLICIT_OCTREE_TEMPLATE}"
            )


def normalize_adapt_config(raw_adapt: Any, *, has_fixed_refinement: bool = False) -> dict[str, Any] | None:
    """Normalize explicit ``grid.adapt`` config; reject disabled auto-AMR and bare ``True``/``{}``."""
    _check_auto_amr_mode_forbidden(raw_adapt)
    if raw_adapt is None or raw_adapt is False:
        return None
    if raw_adapt is True:
        raise ValueError(
            "OCTREE_REFINEMENT_REQUIRED: 八叉树 max_level >= 1 已禁用裸 adapt: true 自动 AMR，"
            "必须显式提供 grid.refinement 和/或 grid.adapt 显式动态准则。\n"
            f"{_EXPLICIT_OCTREE_TEMPLATE}"
        )
    if not isinstance(raw_adapt, dict):
        return None
    if raw_adapt.get("enabled") is False:
        return None
    if not raw_adapt and not has_fixed_refinement:
        raise ValueError(
            "OCTREE_REFINEMENT_REQUIRED: 八叉树 grid.adapt 不可为空对象 {}，"
            "必须显式指定加密准则（如 contact_zones / rigid_surfaces / rigid_tip / surface / liquid_surface / speed_m_s / wall_layers / solid_particles / refinement）。\n"
            f"{_EXPLICIT_OCTREE_TEMPLATE}"
        )
    has_dyn = _has_explicit_adapt_indicator(raw_adapt)
    if not has_dyn and not has_fixed_refinement:
        raise ValueError(
            "OCTREE_REFINEMENT_REQUIRED: 八叉树 grid.adapt 未包含任何有效显式加密准则且 grid.refinement 为空，"
            "请显式声明静态 refinement 或动态显式指示器。\n"
            f"{_EXPLICIT_OCTREE_TEMPLATE}"
        )
    out = dict(raw_adapt)
    raw_mode = out.get("mode")
    if raw_mode is None or (isinstance(raw_mode, str) and not raw_mode.strip()):
        mode = "explicit"
    else:
        mode = str(raw_mode).strip().lower()
    if mode in _AUTO_AMR_MODES:
        _check_auto_amr_mode_forbidden({"mode": mode})
    out["enabled"] = True
    out["mode"] = mode
    return out


def _parse_octree_max_level(raw: Any, default: int = 1) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, (int, np.integer)):
        raise ValueError("octree max_level must be an integer in [0, 12].")
    val = int(raw)
    if not 0 <= val <= 12:
        raise ValueError("octree max_level must be in [0, 12].")
    return val


def effective_octree_adapt(grid_spec: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve effective explicit ``adapt`` config; reject auto-AMR and bare max_level >= 1 octrees."""
    if not isinstance(grid_spec, dict) or grid_spec.get("kind") != "octree":
        return None
    raw_adapt = grid_spec.get("adapt")
    _check_auto_amr_mode_forbidden(raw_adapt)
    max_lvl = _parse_octree_max_level(grid_spec.get("max_level", 1))
    if max_lvl <= 0:
        return None
    raw_ref = grid_spec.get("refinement")
    raw_part_ref = grid_spec.get("particle_refinement")
    has_fixed = (isinstance(raw_ref, list) and len(raw_ref) > 0) or (
        isinstance(raw_part_ref, list) and len(raw_part_ref) > 0
    )
    if isinstance(raw_adapt, dict) and isinstance(raw_adapt.get("refinement"), list) and len(raw_adapt["refinement"]) > 0:
        has_fixed = True
    if raw_adapt is True:
        raise ValueError(
            "OCTREE_REFINEMENT_REQUIRED: 八叉树 max_level >= 1 不允许使用裸 adapt: true，"
            "请提供显式 grid.refinement 或显式 grid.adapt 规则对象。\n"
            f"{_EXPLICIT_OCTREE_TEMPLATE}"
        )
    if raw_adapt is None or raw_adapt is False or (isinstance(raw_adapt, dict) and raw_adapt.get("enabled") is False):
        if not has_fixed:
            raise ValueError(
                f"OCTREE_REFINEMENT_REQUIRED: 八叉树 max_level={max_lvl} (>= 1) 缺少有效加密准则"
                "（grid.refinement 为空且未配置有效显式动态 grid.adapt）。若需零加密静态网格，请设 max_level: 0。\n"
                f"{_EXPLICIT_OCTREE_TEMPLATE}"
            )
        return None
    return normalize_adapt_config(raw_adapt, has_fixed_refinement=has_fixed)


def normalize_octree_grid_adapt(grid_spec: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of ``grid_spec`` with canonical explicit ``adapt`` configuration."""
    out = dict(grid_spec)
    if out.get("kind") != "octree":
        return out
    raw_adapt = out.get("adapt")
    _check_auto_amr_mode_forbidden(raw_adapt)
    max_lvl = _parse_octree_max_level(out.get("max_level", 1))
    if max_lvl == 0:
        if raw_adapt in (None, False) or (
            isinstance(raw_adapt, dict) and raw_adapt.get("enabled") is False
        ):
            out["adapt"] = False
        return out
    eff = effective_octree_adapt(out)
    if raw_adapt is False or (isinstance(raw_adapt, dict) and raw_adapt.get("enabled") is False):
        if not out.get("refinement") and isinstance(raw_adapt, dict) and isinstance(raw_adapt.get("refinement"), list):
            out["refinement"] = list(raw_adapt["refinement"])
        out["adapt"] = {"enabled": False}
        return out
    if eff is not None:
        out["adapt"] = eff
    return out


def is_first_principles_adapt(adapt_cfg: Any) -> bool:
    """Return True only if ``adapt_cfg`` explicitly names a disabled auto-AMR mode."""
    if not isinstance(adapt_cfg, dict):
        return False
    if adapt_cfg.get("enabled") is False:
        return False
    raw_mode = adapt_cfg.get("mode")
    return isinstance(raw_mode, str) and raw_mode.strip().lower() in _AUTO_AMR_MODES

_CUBE_CORNER_BITS = np.array(
    [[(c >> 0) & 1, (c >> 1) & 1, (c >> 2) & 1] for c in range(8)],
    dtype=np.float64,
)

_CUBE_EDGES = np.array(
    [
        [0, 1], [2, 3], [4, 5], [6, 7],
        [0, 2], [1, 3], [4, 6], [5, 7],
        [0, 4], [1, 5], [2, 6], [3, 7],
    ],
    dtype=np.int64,
)


def morton_encode_3d(xyz: np.ndarray, depth: int) -> np.ndarray:
    """Interleave integer coordinates ``xyz[N, 3]`` into 64-bit Morton codes."""
    coords = np.asarray(xyz, dtype=np.int64)
    code = np.zeros(coords.shape[0], dtype=np.int64)
    for b in range(int(depth)):
        for a in range(3):
            code |= ((coords[:, a] >> b) & 1) << (3 * b + a)
    return code


def morton_decode_3d(code: np.ndarray, depth: int) -> np.ndarray:
    """Decode 64-bit Morton ``code[N]`` into integer coordinates ``[N, 3]``."""
    codes = np.asarray(code, dtype=np.int64)
    out = np.zeros((codes.shape[0], 3), dtype=np.int64)
    for b in range(int(depth)):
        for a in range(3):
            out[:, a] |= ((codes >> (3 * b + a)) & 1) << b
    return out


class CpuOctreeForest:
    """Balanced Morton octree forest over a uniform or rectilinear root grid."""

    def __init__(
        self,
        axes_m: dict[str, Any],
        max_level: int,
        *,
        keys: np.ndarray | None = None,
        levels: np.ndarray | None = None,
    ) -> None:
        self.axes_m = {name: validate_axis(axes_m[name]) for name in ("x", "y", "z")}
        self.widths_m = {name: np.diff(self.axes_m[name]) for name in ("x", "y", "z")}
        self.nx = int(len(self.axes_m["x"]) - 1)
        self.ny = int(len(self.axes_m["y"]) - 1)
        self.nz = int(len(self.axes_m["z"]) - 1)
        self.max_level = _parse_octree_max_level(max_level)
        self.scale = 1 << self.max_level
        self.span = 1 << (3 * self.max_level)
        self.nroot = int(self.nx * self.ny * self.nz)
        if self.nroot * self.span >= 2**63:
            raise ValueError("Octree Morton keys exceed signed int64 capacity.")
        check_allocation(self.nroot * 256)
        self.key = (
            np.arange(self.nroot, dtype=np.int64) * self.span
            if keys is None
            else np.asarray(keys, dtype=np.int64).copy()
        )
        self.level = (
            np.zeros(self.nroot, dtype=np.int8)
            if levels is None
            else np.asarray(levels, dtype=np.int8).copy()
        )
        self._geometry(sorted_keys=keys is None)

    @property
    def is_level0(self) -> bool:
        return self.max_level == 0

    def _geometry(self, *, sorted_keys: bool = False) -> None:
        if not sorted_keys:
            order = np.argsort(self.key)
            self.key = self.key[order]
            self.level = self.level[order]
        self.nleaf = int(self.key.size)
        r = self.key // self.span
        code = self.key % self.span
        ix = r % self.nx
        iy = (r // self.nx) % self.ny
        iz = r // (self.nx * self.ny)
        ijk = (ix, iy, iz)
        local = morton_decode_3d(code, self.max_level)
        side = (np.int64(1) << (self.max_level - self.level.astype(np.int64)))
        self.root = r.astype(np.int32)
        self.integer_size = side
        self.integer_origin = np.empty((self.nleaf, 3), dtype=np.int64)
        self.lower_m = np.empty((self.nleaf, 3), dtype=np.float64)
        self.size_m = np.empty((self.nleaf, 3), dtype=np.float64)
        inv_scale = 1.0 / float(self.scale)
        for a, axis in enumerate(("x", "y", "z")):
            edges = self.axes_m[axis]
            widths = self.widths_m[axis]
            idx = ijk[a]
            self.integer_origin[:, a] = idx * self.scale + local[:, a]
            self.lower_m[:, a] = edges[idx] + widths[idx] * (local[:, a].astype(np.float64) * inv_scale)
            self.size_m[:, a] = widths[idx] * (side.astype(np.float64) * inv_scale)
        self.cell_volume_m3 = self.size_m[:, 0] * self.size_m[:, 1] * self.size_m[:, 2]

    def refine(self, marked: np.ndarray) -> bool:
        if self.max_level <= 0:
            return False
        selected = np.asarray(marked, dtype=bool) & (self.level < self.max_level)
        if not np.any(selected):
            return False
        counts = np.where(selected, 8, 1)
        end = np.cumsum(counts, dtype=np.int64)
        total = int(end[-1])
        if total == self.nleaf:
            return False
        check_allocation(total * 320)
        start = np.empty_like(end)
        start[0] = 0
        start[1:] = end[:-1]

        next_keys = np.empty(total, dtype=np.int64)
        next_levels = np.empty(total, dtype=np.int8)

        keep = ~selected
        if np.any(keep):
            keep_pos = start[keep]
            next_keys[keep_pos] = self.key[keep]
            next_levels[keep_pos] = self.level[keep]

        split_idx = np.flatnonzero(selected)
        if split_idx.size:
            split_pos = start[split_idx]
            new_lvl = (self.level[split_idx].astype(np.int64) + 1)
            stride = np.int64(1) << (3 * (self.max_level - new_lvl))
            children = np.arange(8, dtype=np.int64)[None, :]
            child_keys = self.key[split_idx, None] + children * stride[:, None]
            offsets = (split_pos[:, None] + children).ravel()
            next_keys[offsets] = child_keys.ravel()
            next_levels[offsets] = np.repeat(new_lvl.astype(np.int8), 8)

        self.key = next_keys
        self.level = next_levels
        self._geometry(sorted_keys=True)
        return True

    def balance(self) -> None:
        """Enforce 26-neighbor 2:1 balance across adjacent leaves."""
        dims = np.array(
            [self.nx * self.scale, self.ny * self.scale, self.nz * self.scale],
            dtype=np.int64,
        )
        directions = [
            (dx, dy, dz)
            for dz in (-1, 0, 1)
            for dy in (-1, 0, 1)
            for dx in (-1, 0, 1)
            if not (dx == 0 and dy == 0 and dz == 0)
        ]
        use_lut = self.max_level <= 8
        lut: np.ndarray | None = None
        if use_lut:
            vals = np.arange(self.scale, dtype=np.int64)
            enc = np.zeros_like(vals)
            for bit in range(self.max_level):
                enc |= ((vals >> bit) & 1) << (3 * bit)
            lut = enc

        # Track active keys whose 26-neighbors may still be coarser than level - 1.
        # Refining other leaves only makes neighbors finer, so once all 26 neighbors
        # of a leaf satisfy level >= leaf.level - 1 it never needs re-probing.
        active_keys: np.ndarray | None = None
        for _ in range(self.max_level):
            if active_keys is None:
                fine = np.flatnonzero(self.level > 1)
            else:
                if active_keys.size == 0:
                    break
                pos = np.searchsorted(self.key, active_keys)
                ok = (pos < self.nleaf) & (self.key[np.minimum(pos, self.nleaf - 1)] == active_keys)
                fine = pos[ok]
                fine = fine[self.level[fine] > 1]
            if not fine.size:
                break
            fine_lvl = self.level[fine]
            # Every 26-neighbor v with level(v) <= L-2 of a level-L leaf u is also a
            # 26-neighbor of u's level-(L-1) parent cell P (since size(v) >= 4*size(u) = 2*size(P)).
            # Deduplicating contiguous siblings by (parent_key, fine_lvl) cuts probing by ~8x identically.
            p_shift = 3 * (self.max_level - fine_lvl.astype(np.int64) + 1)
            parent_key = self.key[fine] & ~((np.int64(1) << p_shift) - 1)
            keep_parent = np.empty(fine.size, dtype=bool)
            keep_parent[0] = True
            if fine.size > 1:
                keep_parent[1:] = (parent_key[1:] != parent_key[:-1]) | (fine_lvl[1:] != fine_lvl[:-1])
            fine_p = fine[keep_parent]
            p_lvl = fine_lvl[keep_parent]
            p_sz = self.integer_size[fine_p] * np.int64(2)
            p_orig = self.integer_origin[fine_p] & ~(p_sz[:, None] - 1)
            # Any neighbor inside the same grandparent cell (level L-2, size 2*p_sz)
            # already has level >= L-1 and can never violate 2:1 balance.
            gp_mask = ~(np.int64(2) * p_sz - 1)
            gx0 = p_orig[:, 0] & gp_mask
            gy0 = p_orig[:, 1] & gp_mask
            gz0 = p_orig[:, 2] & gp_mask
            marked = np.zeros(self.nleaf, dtype=bool)
            triggered = np.zeros(fine_p.size, dtype=bool)
            half = p_sz // 2
            scale = self.scale
            span = self.span
            nx = self.nx
            ny = self.ny
            nxy = nx * ny
            for d in directions:
                q0 = p_orig[:, 0] - 1 if d[0] < 0 else (p_orig[:, 0] + p_sz if d[0] > 0 else p_orig[:, 0] + half)
                q1 = p_orig[:, 1] - 1 if d[1] < 0 else (p_orig[:, 1] + p_sz if d[1] > 0 else p_orig[:, 1] + half)
                q2 = p_orig[:, 2] - 1 if d[2] < 0 else (p_orig[:, 2] + p_sz if d[2] > 0 else p_orig[:, 2] + half)
                valid = (
                    (q0 >= 0) & (q0 < dims[0])
                    & (q1 >= 0) & (q1 < dims[1])
                    & (q2 >= 0) & (q2 < dims[2])
                    & (
                        ((q0 & gp_mask) != gx0)
                        | ((q1 & gp_mask) != gy0)
                        | ((q2 & gp_mask) != gz0)
                    )
                )
                if not np.any(valid):
                    continue
                v_idx = np.flatnonzero(valid)
                qx = q0[v_idx]
                qy = q1[v_idx]
                qz = q2[v_idx]
                lv = p_lvl[v_idx]
                rx = qx // scale
                ry = qy // scale
                rz = qz // scale
                root_id = rx + nx * ry + nxy * rz
                if lut is not None:
                    m_code = lut[qx - rx * scale] | (lut[qy - ry * scale] << 1) | (lut[qz - rz * scale] << 2)
                else:
                    loc = np.column_stack((qx - rx * scale, qy - ry * scale, qz - rz * scale))
                    m_code = morton_encode_3d(loc, self.max_level)
                probe_key = root_id * span + m_code
                owner = np.searchsorted(self.key, probe_key, side="right") - 1
                need_split = self.level[owner] < (lv - 1)
                if np.any(need_split):
                    marked[owner[need_split]] = True
                    triggered[v_idx[need_split]] = True
            if not np.any(marked):
                break
            next_active_parts: list[np.ndarray] = []
            if np.any(triggered):
                next_active_parts.append(self.key[fine_p[triggered]])
            # Newly created children of split leaves with new_level > 1 may also need balancing.
            split_idx = np.flatnonzero(marked & (self.level >= 1) & (self.level < self.max_level))
            if split_idx.size:
                new_lvl = self.level[split_idx].astype(np.int64) + 1
                stride = np.int64(1) << (3 * (self.max_level - new_lvl))
                children = np.arange(8, dtype=np.int64)[None, :]
                child_keys = (self.key[split_idx, None] + children * stride[:, None]).ravel()
                next_active_parts.append(child_keys)
            if not self.refine(marked):
                break
            active_keys = np.unique(np.concatenate(next_active_parts)) if next_active_parts else np.empty(0, dtype=np.int64)


def resolve_root_axes_m(grid_spec: dict[str, Any]) -> dict[str, np.ndarray]:
    """Extract world-space root grid edge arrays ``{x, y, z}`` in meters."""
    if "axes_m" in grid_spec and isinstance(grid_spec["axes_m"], dict):
        return {axis: validate_axis(grid_spec["axes_m"][axis]) for axis in ("x", "y", "z")}
    counts = grid_spec.get("cells")
    lengths = grid_spec.get("lengths_m")
    origin = grid_spec.get("origin_m", [0.0, 0.0, 0.0])
    if (
        not isinstance(counts, (list, tuple))
        or len(counts) != 3
        or any(type(n) is not int or n < 1 for n in counts)
    ):
        raise ValueError("Octree/uniform grid requires valid integer cells [nx, ny, nz].")
    if (
        not isinstance(lengths, (list, tuple))
        or len(lengths) != 3
        or any(not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(float(v)) or float(v) <= 0.0 for v in lengths)
    ):
        raise ValueError("Octree/uniform grid requires positive finite lengths_m [Lx, Ly, Lz].")
    if (
        not isinstance(origin, (list, tuple))
        or len(origin) != 3
        or any(not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(float(v)) for v in origin)
    ):
        raise ValueError("Grid origin_m must be three finite numbers.")
    return {
        axis: float(origin[i]) + np.linspace(0.0, float(lengths[i]), int(counts[i]) + 1, dtype=np.float64)
        for i, axis in enumerate(("x", "y", "z"))
    }


def _axis_overlaps(lo, hi, low, high, origin):
    """Open overlap after local edge reconstruction and world translation."""
    eps = np.finfo(np.float64).eps
    local = np.maximum(np.abs(lo - origin), np.abs(hi - origin))
    roundoff = (8.0 * eps) * local + (2.0 * eps) * np.abs(origin)
    return (hi - low > roundoff) & (high - lo > roundoff)


def _cylinder_overlaps_xy(lo, hi, centre, radius):
    """Match the fixed-forest circle test without squaring world distances."""
    gap = np.abs(np.clip(centre, lo, hi) - centre)
    relative = np.minimum(gap, radius) / radius
    distance = np.hypot(relative[:, 0], relative[:, 1])
    eps = np.finfo(np.float64).eps
    # Only axes separating the centre from the cell contribute translation error.
    translated = np.where(gap > 0.0, np.abs(centre) * (2.0 * eps), 0.0)
    uncertainty = 8.0 * eps + np.hypot(translated[:, 0], translated[:, 1]) / radius
    return distance < 1.0 - uncertainty


def _sphere_overlaps_aabb(lo: np.ndarray, hi: np.ndarray, centre: np.ndarray, radius: float) -> np.ndarray:
    """Open overlap between a 3D sphere and axis-aligned leaf boxes."""
    closest = np.clip(centre[None, :], lo, hi)
    gap = np.abs(closest - centre[None, :])
    rel = np.minimum(gap, radius) / radius
    dist = np.sqrt(rel[:, 0] ** 2 + rel[:, 1] ** 2 + rel[:, 2] ** 2)
    eps = np.finfo(np.float64).eps
    translated = np.where(gap > 0.0, np.abs(centre)[None, :] * (2.0 * eps), 0.0)
    uncertainty = 8.0 * eps + np.linalg.norm(translated, axis=1) / radius
    return dist < 1.0 - uncertainty


def _segment_cylinder_overlaps_aabb(
    lo: np.ndarray,
    hi: np.ndarray,
    p_a: np.ndarray,
    p_b: np.ndarray,
    radius: float,
) -> np.ndarray:
    """Exact segment-to-AABB radial distance combined with axial slab overlap for arbitrary-axis cylinders."""
    u = p_b - p_a
    seg_len = float(np.linalg.norm(u))
    if not math.isfinite(seg_len) or seg_len <= 1.0e-15:
        return _sphere_overlaps_aabb(lo, hi, p_a, radius)

    n = len(lo)
    eps = np.finfo(np.float64).eps
    axis = u / seg_len
    centre = 0.5 * (lo + hi)
    half = 0.5 * (hi - lo)
    s_c = (centre - p_a[None, :]) @ axis
    s_half = (
        half[:, 0] * abs(axis[0])
        + half[:, 1] * abs(axis[1])
        + half[:, 2] * abs(axis[2])
    )
    ax_tol = 8.0 * eps * max(seg_len, float(np.max(np.abs(p_a))), float(np.max(np.abs(p_b))), 1.0)
    axial_ok = (s_c + s_half > ax_tol) & (s_c - s_half < seg_len - ax_tol)
    if not np.any(axial_ok):
        return np.zeros(n, dtype=bool)

    idx = np.flatnonzero(axial_ok)
    lo_s = lo[idx]
    hi_s = hi[idx]
    m = len(idx)

    # Breakpoints in [0, 1] where the line p_a + t*u crosses each of the 6 AABB planes.
    t_pts = np.empty((m, 8), dtype=np.float64)
    t_pts[:, 0] = 0.0
    t_pts[:, 1] = 1.0
    for k in range(3):
        uk = float(u[k])
        if abs(uk) > 1.0e-15:
            t_pts[:, 2 + 2 * k] = np.clip((lo_s[:, k] - p_a[k]) / uk, 0.0, 1.0)
            t_pts[:, 3 + 2 * k] = np.clip((hi_s[:, k] - p_a[k]) / uk, 0.0, 1.0)
        else:
            t_pts[:, 2 + 2 * k] = 0.0
            t_pts[:, 3 + 2 * k] = 1.0
    t_pts.sort(axis=1)

    u2 = u * u
    min_d2 = np.full(m, np.inf, dtype=np.float64)
    for pt in (p_a, p_b):
        clamped = np.clip(pt[None, :], lo_s, hi_s)
        d2 = np.sum((pt[None, :] - clamped) ** 2, axis=1)
        min_d2 = np.minimum(min_d2, d2)

    for seg_i in range(7):
        ta = t_pts[:, seg_i]
        tb = t_pts[:, seg_i + 1]
        tm = 0.5 * (ta + tb)
        pm = p_a[None, :] + tm[:, None] * u[None, :]
        below = pm < lo_s
        above = pm > hi_s
        active = below | above
        bound = np.where(below, lo_s, hi_s)
        num = np.sum(np.where(active, (bound - p_a[None, :]) * u[None, :], 0.0), axis=1)
        den = np.sum(np.where(active, u2[None, :], 0.0), axis=1)
        t_opt = np.where(den > 1.0e-30, np.clip(num / np.where(den > 1.0e-30, den, 1.0), ta, tb), tm)
        p_opt = p_a[None, :] + t_opt[:, None] * u[None, :]
        clamped = np.clip(p_opt, lo_s, hi_s)
        d2 = np.sum((p_opt - clamped) ** 2, axis=1)
        min_d2 = np.minimum(min_d2, d2)

    r_eff = radius * (1.0 - 8.0 * eps)
    out = np.zeros(n, dtype=bool)
    out[idx] = min_d2 < r_eff * r_eff
    return out


def _cylinder_spec_overlaps(
    cyl: dict[str, Any],
    lo: np.ndarray,
    hi: np.ndarray,
    origin: np.ndarray,
    domain_lo: np.ndarray,
    domain_hi: np.ndarray,
) -> np.ndarray:
    radius = float(cyl["radius_m"])
    if not math.isfinite(radius) or radius <= 0.0:
        raise ValueError("Cylinder refinement radius must be finite and positive.")
    if "center_a_m" in cyl and "center_b_m" in cyl:
        pa = np.asarray(cyl["center_a_m"], dtype=np.float64)
        pb = np.asarray(cyl["center_b_m"], dtype=np.float64)
        if pa.size != 3 or pb.size != 3:
            raise ValueError("Cylinder center_a_m and center_b_m must each have 3 coordinates.")
        return _segment_cylinder_overlaps_aabb(lo, hi, pa, pb, radius)
    if "center_xy_m" in cyl:
        centre = np.asarray(cyl["center_xy_m"], dtype=np.float64)
        if "z_range_m" in cyl and isinstance(cyl["z_range_m"], (list, tuple)) and len(cyl["z_range_m"]) == 2:
            z0, z1 = float(cyl["z_range_m"][0]), float(cyl["z_range_m"][1])
        else:
            z0 = float(cyl.get("z_min_m", domain_lo[2]))
            z1 = float(cyl.get("z_max_m", domain_hi[2]))
        if z0 > z1:
            z0, z1 = z1, z0
        radial = _cylinder_overlaps_xy(lo[:, :2], hi[:, :2], centre, radius)
        return radial & _axis_overlaps(lo[:, 2], hi[:, 2], z0, z1, origin[2])
    raise ValueError("Cylinder refinement requires either center_xy_m or center_a_m/center_b_m.")


def _fixed_region_marks(tree: CpuOctreeForest, depth: int, regions: list[dict[str, Any]]) -> np.ndarray:
    lo = tree.lower_m
    hi = lo + tree.size_m
    origin = np.array([tree.axes_m[axis][0] for axis in "xyz"], dtype=np.float64)
    domain_hi = np.array([tree.axes_m[axis][-1] for axis in "xyz"], dtype=np.float64)
    mask = np.zeros(tree.nleaf, dtype=bool)
    for region in regions:
        if not isinstance(region, dict) or int(region.get("level", 0)) <= depth:
            continue
        sub: np.ndarray | None = None
        if "cylinder" in region and isinstance(region["cylinder"], dict):
            sub = _cylinder_spec_overlaps(region["cylinder"], lo, hi, origin, origin, domain_hi)
        elif "sphere" in region and isinstance(region["sphere"], dict):
            sph = region["sphere"]
            centre = np.asarray(sph["center_m"], dtype=np.float64)
            radius = float(sph["radius_m"])
            if centre.size != 3 or not math.isfinite(radius) or radius <= 0.0:
                raise ValueError("Sphere refinement requires 3D center_m and positive finite radius_m.")
            sub = _sphere_overlaps_aabb(lo, hi, centre, radius)
        elif isinstance(region.get("elevation_band"), dict) or isinstance(region.get("slab"), dict):
            band = region["elevation_band"] if isinstance(region.get("elevation_band"), dict) else region["slab"]
            axis_name = str(band.get("axis", "z")).strip().lower()
            ax_idx = {"x": 0, "y": 1, "z": 2}.get(axis_name, 2)
            has_ax_bounds = False
            a0 = float(origin[ax_idx])
            a1 = float(domain_hi[ax_idx])
            if "min_m" in band or "max_m" in band:
                a0 = float(band.get("min_m", origin[ax_idx]))
                a1 = float(band.get("max_m", domain_hi[ax_idx]))
                has_ax_bounds = True
            elif "z_m" in band or "center_m" in band:
                c_val = float(band["z_m"]) if "z_m" in band else float(band["center_m"])
                half_t = max(float(band.get("half_thickness_m", 0.0)), 1.0e-9)
                a0, a1 = c_val - half_t, c_val + half_t
                has_ax_bounds = True
            if a0 > a1:
                a0, a1 = a1, a0
            sub = _axis_overlaps(lo[:, ax_idx], hi[:, ax_idx], a0, a1, origin[ax_idx]) if has_ax_bounds else np.ones(tree.nleaf, dtype=bool)
            xy_b = band.get("xy_bounds_m")
            if isinstance(xy_b, (list, tuple)) and len(xy_b) == 4:
                x0, y0, x1, y1 = (float(v) for v in xy_b)
                sub &= _axis_overlaps(lo[:, 0], hi[:, 0], min(x0, x1), max(x0, x1), origin[0])
                sub &= _axis_overlaps(lo[:, 1], hi[:, 1], min(y0, y1), max(y0, y1), origin[1])
            full_b = band.get("bounds_m")
            if isinstance(full_b, (list, tuple)) and len(full_b) == 6:
                fb = np.asarray(full_b, dtype=np.float64)
                sub &= np.all(_axis_overlaps(lo, hi, fb[:3], fb[3:], origin), axis=1)
        elif "bounds_m" in region:
            bounds = np.asarray(region["bounds_m"], dtype=np.float64)
            if bounds.size == 6:
                low, high = bounds[:3], bounds[3:]
                sub = np.all(_axis_overlaps(lo, hi, low, high, origin), axis=1)
        if sub is not None:
            clip_cyl = region.get("_clip_cylinder")
            if isinstance(clip_cyl, dict):
                sub = sub & _cylinder_spec_overlaps(clip_cyl, lo, hi, origin, origin, domain_hi)
            mask |= sub
    return mask


_SAFE_T0_FUNCS: dict[str, Any] = {
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "atan2": math.atan2,
    "sinh": math.sinh,
    "cosh": math.cosh,
    "tanh": math.tanh,
    "exp": math.exp,
    "log": math.log,
    "sqrt": math.sqrt,
    "abs": abs,
    "min": min,
    "max": max,
}


def _eval_ast_t0(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast_t0(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id in ("t", "time", "step"):
            return 0.0
        if node.id == "pi":
            return math.pi
        if node.id == "e":
            return math.e
        raise ValueError(node.id)
    if isinstance(node, ast.UnaryOp):
        v = _eval_ast_t0(node.operand)
        if isinstance(node.op, ast.UAdd):
            return v
        if isinstance(node.op, ast.USub):
            return -v
    if isinstance(node, ast.BinOp):
        a = _eval_ast_t0(node.left)
        b = _eval_ast_t0(node.right)
        if isinstance(node.op, ast.Add):
            return a + b
        if isinstance(node.op, ast.Sub):
            return a - b
        if isinstance(node.op, ast.Mult):
            return a * b
        if isinstance(node.op, ast.Div):
            return a / b if b != 0.0 else 0.0
        if isinstance(node.op, ast.Pow):
            return float(a ** b)
    if isinstance(node, ast.IfExp):
        return _eval_ast_t0(node.body) if bool(_eval_ast_t0(node.test)) else _eval_ast_t0(node.orelse)
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and len(node.comparators) == 1:
        a = _eval_ast_t0(node.left)
        b = _eval_ast_t0(node.comparators[0])
        op = node.ops[0]
        if isinstance(op, ast.Lt):
            return 1.0 if a < b else 0.0
        if isinstance(op, ast.LtE):
            return 1.0 if a <= b else 0.0
        if isinstance(op, ast.Gt):
            return 1.0 if a > b else 0.0
        if isinstance(op, ast.GtE):
            return 1.0 if a >= b else 0.0
        if isinstance(op, ast.Eq):
            return 1.0 if a == b else 0.0
        if isinstance(op, ast.NotEq):
            return 1.0 if a != b else 0.0
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _SAFE_T0_FUNCS:
        args = [_eval_ast_t0(arg) for arg in node.args]
        return float(_SAFE_T0_FUNCS[node.func.id](*args))
    raise ValueError("Unsupported expression")


def _eval_t0_scalar(raw: Any, default: float = 0.0) -> float:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        return val if math.isfinite(val) else default
    if isinstance(raw, dict):
        table = raw.get("table")
        if isinstance(table, list) and table:
            first = table[0]
            if isinstance(first, (list, tuple)) and len(first) >= 2:
                return _eval_t0_scalar(first[1], default)
        for key in ("value", "expr", "expression", "initial"):
            if key in raw:
                return _eval_t0_scalar(raw[key], default)
        return default
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return default
        try:
            val = float(s)
            return val if math.isfinite(val) else default
        except ValueError:
            pass
        try:
            val = _eval_ast_t0(ast.parse(s, mode="eval"))
            return val if math.isfinite(val) else default
        except Exception:
            return default
    return default


def _eval_t0_vec3(raw: Any) -> list[float]:
    if isinstance(raw, (list, tuple)) and len(raw) == 3:
        return [_eval_t0_scalar(v, 0.0) for v in raw]
    if isinstance(raw, dict):
        if "table" in raw and isinstance(raw["table"], list) and raw["table"]:
            row0 = raw["table"][0]
            if isinstance(row0, (list, tuple)) and len(row0) >= 4:
                return [_eval_t0_scalar(row0[1], 0.0), _eval_t0_scalar(row0[2], 0.0), _eval_t0_scalar(row0[3], 0.0)]
        if all(k in raw for k in ("x", "y", "z")):
            return [_eval_t0_scalar(raw["x"], 0.0), _eval_t0_scalar(raw["y"], 0.0), _eval_t0_scalar(raw["z"], 0.0)]
    return [0.0, 0.0, 0.0]


def _eval_vec3_table_at(raw_table: Any, t_val: float) -> list[float] | None:
    """Evaluate a piecewise-linear ``[[t, vx, vy, vz], ...]`` or ``[{time_s, ...}, ...]`` table at ``t_val``."""
    if not isinstance(raw_table, list) or not raw_table:
        return None
    pts: list[tuple[float, list[float]]] = []
    for row in raw_table:
        if isinstance(row, (list, tuple)) and len(row) >= 4:
            t_i = _eval_t0_scalar(row[0], 0.0)
            v_i = [_eval_t0_scalar(row[1], 0.0), _eval_t0_scalar(row[2], 0.0), _eval_t0_scalar(row[3], 0.0)]
            pts.append((t_i, v_i))
        elif isinstance(row, (list, tuple)) and len(row) == 2 and isinstance(row[1], (list, tuple)) and len(row[1]) == 3:
            t_i = _eval_t0_scalar(row[0], 0.0)
            v_i = [_eval_t0_scalar(c, 0.0) for c in row[1]]
            pts.append((t_i, v_i))
        elif isinstance(row, dict):
            t_i = _eval_t0_scalar(row.get("time_s", row.get("t", 0.0)), 0.0)
            vec_raw = row.get("translation_m") or row.get("position_m") or row.get("velocity_m_s") or row.get("value")
            if isinstance(vec_raw, (list, tuple)) and len(vec_raw) == 3:
                pts.append((t_i, [_eval_t0_scalar(c, 0.0) for c in vec_raw]))
    if not pts:
        return None
    pts.sort(key=lambda item: item[0])
    if t_val <= pts[0][0]:
        return list(pts[0][1])
    if t_val >= pts[-1][0]:
        return list(pts[-1][1])
    for idx in range(len(pts) - 1):
        t0, v0 = pts[idx]
        t1, v1 = pts[idx + 1]
        if t0 <= t_val <= t1:
            dt = t1 - t0
            alpha = (t_val - t0) / dt if dt > 1.0e-15 else 0.0
            return [v0[a] + alpha * (v1[a] - v0[a]) for a in range(3)]
    return list(pts[-1][1])


def _rigid_t0_displacement(body: dict[str, Any], horizon: float) -> list[float]:
    """Compute finite 3D displacement over ``[0, horizon]`` for constant, table, expression, or path motions."""
    motion = body.get("motion") if isinstance(body.get("motion"), dict) else {}
    if not motion or horizon <= 0.0:
        return [0.0, 0.0, 0.0]
    for path_key in ("pose_table", "translation_path"):
        raw_path = motion.get(path_key)
        if isinstance(raw_path, dict) and isinstance(raw_path.get("table"), list):
            raw_path = raw_path["table"]
        if isinstance(raw_path, list) and len(raw_path) >= 2:
            p_start = _eval_vec3_table_at(raw_path, 0.0)
            p_end = _eval_vec3_table_at(raw_path, horizon)
            if p_start is not None and p_end is not None:
                return [p_end[a] - p_start[a] for a in range(3)]
    raw_vel = motion.get("velocity_m_s")
    if isinstance(raw_vel, dict) and isinstance(raw_vel.get("table"), list):
        v0 = _eval_vec3_table_at(raw_vel["table"], 0.0) or [0.0, 0.0, 0.0]
        v1 = _eval_vec3_table_at(raw_vel["table"], horizon) or v0
        return [0.5 * (v0[a] + v1[a]) * horizon for a in range(3)]
    vel = _eval_t0_vec3(raw_vel if raw_vel is not None else [0.0, 0.0, 0.0])
    return [horizon * float(v) for v in vel]


def _clip_bounds_m(b: list[float], clip_box: list[float] | np.ndarray) -> list[float] | None:
    cb = [float(v) for v in clip_box]
    if len(cb) != 6:
        return b
    out = [
        max(float(b[0]), min(cb[0], cb[3])),
        max(float(b[1]), min(cb[1], cb[4])),
        max(float(b[2]), min(cb[2], cb[5])),
        min(float(b[3]), max(cb[0], cb[3])),
        min(float(b[4]), max(cb[1], cb[4])),
        min(float(b[5]), max(cb[2], cb[5])),
    ]
    if out[0] >= out[3] or out[1] >= out[4] or out[2] >= out[5]:
        return None
    return out


def _tip_regions_t0(parameters: dict[str, Any]) -> list[dict[str, Any]]:
    grid = parameters.get("grid") or {}
    max_level = _parse_octree_max_level(grid.get("max_level", 1))
    adapt = effective_octree_adapt(grid)
    if adapt is None:
        return []
    tip = adapt.get("rigid_tip")
    if not isinstance(tip, dict):
        return []
    rigids = parameters.get("rigids") if isinstance(parameters.get("rigids"), list) else []
    target_ref = tip.get("rigid")
    body = next(
        (r for r in rigids if isinstance(r, dict) and (r.get("id") == target_ref or r.get("name") == target_ref)),
        None,
    )
    if body is None:
        return []
    time_cfg = parameters.get("time") if isinstance(parameters.get("time"), dict) else {}
    every = int(adapt.get("every_steps", 8))
    dt_max = _eval_t0_scalar(time_cfg.get("max_dt_s", time_cfg.get("initial_dt_s", 0.01)), 0.01)
    horizon = max(0.0, every * dt_max)
    p0 = [_eval_t0_scalar(v, 0.0) for v in tip.get("initial_point_m", [0.0, 0.0, 0.0])]
    if str(tip.get("point_frame", "world_initial")).strip().lower() == "body_local":
        from .rigid_pose import world_vertices_m

        pose = body.get("initial_pose") or {
            "translation_m": body.get("position_m") or body.get("translation_m") or [0.0, 0.0, 0.0]
        }
        p0 = world_vertices_m(np.asarray([p0], dtype=np.float64), pose)[0].tolist()
    disp = _rigid_t0_displacement(body, horizon)
    p1 = [p + d for p, d in zip(p0, disp)]
    band_pairs = _normalize_band_pairs(tip, max_level)
    active_bounds = tip.get("active_bounds_m")
    out: list[dict[str, Any]] = []
    for lvl_idx, r in band_pairs:
        box = [min(a, b) - float(r) for a, b in zip(p0, p1)] + [max(a, b) + float(r) for a, b in zip(p0, p1)]
        if isinstance(active_bounds, (list, tuple)) and len(active_bounds) == 6:
            clipped = _clip_bounds_m(box, active_bounds)
            if clipped is None:
                continue
            box = clipped
        out.append({"level": lvl_idx, "bounds_m": box})
    return out


def _read_stl_triangles(path: Path) -> np.ndarray | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) >= 84:
        count = struct.unpack_from("<I", data, 80)[0]
        if 84 + 50 * count == len(data) and count > 0:
            rec = np.frombuffer(
                data,
                dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")]),
                count=count,
                offset=84,
            )
            return rec["v"].astype(np.float64)
    verts = [
        [float(v) for v in line.split()[1:4]]
        for line in data.decode("utf-8", "replace").splitlines()
        if line.strip().startswith("vertex")
    ]
    if not verts or len(verts) % 3 != 0:
        return None
    return np.asarray(verts, dtype=np.float64).reshape(-1, 3, 3)


def _normalize_band_pairs(spec: dict[str, Any], max_level: int) -> list[tuple[int, float]]:
    """Normalize either v1.8 `bands: [{level, distance_m}]` or legacy `bands_m: [r1, r2, ...]`."""
    raw_bands = spec.get("bands")
    pairs: list[tuple[int, float]] = []
    if isinstance(raw_bands, list) and raw_bands:
        for idx, item in enumerate(raw_bands, start=1):
            if isinstance(item, dict):
                lvl = min(int(item.get("level", idx)), max_level)
                dist = float(item.get("distance_m", item.get("radius_m", 0.0)))
                if lvl >= 1 and dist >= 0.0:
                    pairs.append((lvl, dist))
            elif isinstance(item, (int, float)) and not isinstance(item, bool):
                if idx <= max_level:
                    pairs.append((idx, float(item)))
    elif isinstance(spec.get("bands_m"), list) and spec["bands_m"]:
        for idx, val in enumerate(spec["bands_m"], start=1):
            if idx <= max_level and isinstance(val, (int, float)) and not isinstance(val, bool):
                pairs.append((idx, float(val)))
    elif "distance_m" in spec:
        lvl = min(int(spec.get("level", max_level)), max_level)
        if lvl >= 1:
            pairs.append((lvl, float(spec["distance_m"])))
    return pairs


def _read_mesh_triangles(path: Path) -> np.ndarray | None:
    suffix = path.suffix.lower()
    if suffix == ".npz":
        try:
            with np.load(path, allow_pickle=False) as data:
                v_key = next((k for k in ("vertices", "vertices_m", "positions", "position_m", "points", "coordinates") if k in data.files), None)
                t_key = next((k for k in ("triangles", "faces") if k in data.files), None)
                if v_key and t_key:
                    verts = np.asarray(data[v_key], dtype=np.float64)
                    tris = np.asarray(data[t_key], dtype=np.int64)
                    if verts.ndim == 2 and verts.shape[1] == 3 and tris.ndim == 2 and tris.shape[1] == 3 and len(tris):
                        return verts[tris]
        except Exception:
            return None
        return None
    return _read_stl_triangles(path)


def _resolve_rigid_mesh_path(
    mesh_ref: str,
    parameters: dict[str, Any],
    *,
    root_dir: Path | None = None,
    input_path: str | None = None,
) -> Path | None:
    ref = mesh_ref.strip()
    if not ref:
        return None
    if ref.startswith("asset:"):
        role = ref[6:].strip()
        assets_cfg = parameters.get("assets")
        if isinstance(assets_cfg, dict) and role in assets_cfg:
            mapped = assets_cfg[role]
            if isinstance(mapped, dict):
                mapped = mapped.get("path") or mapped.get("file")
            if isinstance(mapped, str) and mapped.strip():
                return _resolve_rigid_mesh_path(mapped, {}, root_dir=root_dir, input_path=input_path)
        elif isinstance(assets_cfg, list):
            for entry in assets_cfg:
                if isinstance(entry, dict) and (entry.get("role") == role or entry.get("id") == role or entry.get("name") == role):
                    mapped = entry.get("path") or entry.get("file")
                    if isinstance(mapped, str) and mapped.strip():
                        return _resolve_rigid_mesh_path(mapped, {}, root_dir=root_dir, input_path=input_path)
        return None
    p_ref = Path(ref)
    if p_ref.is_absolute():
        return p_ref if p_ref.is_file() else None
    candidates: list[Path] = []
    if input_path:
        candidates.append((Path(input_path).resolve().parent / p_ref).resolve())
    if root_dir:
        candidates.append((Path(root_dir).resolve() / p_ref).resolve())
    return next((c for c in candidates if c.is_file()), None)


_SHAPE_ALIASES = {
    "box": "box",
    "axis_aligned_box": "box",
    "aabb": "box",
    "cylinder": "cylinder",
    "sphere": "sphere",
    "capsule": "capsule",
    "polygon_prism": "polygon_prism",
    "distribution": "distribution",
    "particles": "distribution",
    "npz": "distribution",
    "file": "distribution",
}


def _normalize_phase_entry(raw_spec: Any) -> dict[str, Any] | None:
    if not isinstance(raw_spec, dict):
        return None
    base = raw_spec.get("initial") if isinstance(raw_spec.get("initial"), dict) else raw_spec
    if not isinstance(base, dict):
        return None
    merged = dict(base)
    for nested_key in ("shape", "geometry"):
        nested = merged.get(nested_key)
        if isinstance(nested, dict):
            outer_copy = {k: v for k, v in merged.items() if k != nested_key}
            merged = {**outer_copy, **nested}
    if "bounds_m" not in merged and "bounds" in merged:
        merged["bounds_m"] = merged["bounds"]

    raw_kind = None
    for key in ("kind", "shape", "type"):
        val = merged.get(key)
        if isinstance(val, str) and val.strip():
            raw_kind = _SHAPE_ALIASES.get(val.strip().lower(), val.strip().lower())
            break
    if raw_kind is None:
        if merged.get("file"):
            raw_kind = "distribution"
        elif any(k in merged for k in ("vertices_xy_m", "vertices_xz_m", "vertices_yz_m")):
            raw_kind = "polygon_prism"
        elif "radius_m" in merged and any(
            k in merged for k in ("center_a_m", "center_b_m", "center_xy_m", "z_range_m", "height_m", "length_m", "axis", "base_m")
        ):
            raw_kind = "cylinder"
        elif "radius_m" in merged and "center_m" in merged:
            raw_kind = "sphere"
        elif "bounds_m" in merged:
            raw_kind = "box"
    if raw_kind not in ("box", "cylinder", "sphere", "capsule", "polygon_prism", "distribution"):
        return None
    merged["kind"] = raw_kind
    if "exclusions" in raw_spec and "exclusions" not in merged:
        merged["exclusions"] = raw_spec["exclusions"]
    return merged


def _collect_phase_entries(parameters: dict[str, Any], phase_key: str) -> list[dict[str, Any]]:
    spec = parameters.get(phase_key)
    if not isinstance(spec, dict):
        return []
    out: list[dict[str, Any]] = []
    if isinstance(spec.get("initial"), dict):
        norm = _normalize_phase_entry(spec["initial"])
        if norm is not None:
            out.append(norm)
    if isinstance(spec.get("regions"), list):
        for reg in spec["regions"]:
            norm = _normalize_phase_entry(reg)
            if norm is not None:
                out.append(norm)
    return out


def _axis_unit(axis_raw: Any) -> np.ndarray:
    if isinstance(axis_raw, str):
        tok = axis_raw.strip().lower()
        v = {"x": [1.0, 0.0, 0.0], "y": [0.0, 1.0, 0.0], "z": [0.0, 0.0, 1.0]}.get(tok.lstrip("+-"), [0.0, 0.0, 1.0])
        if tok.startswith("-"):
            v = [-c for c in v]
    else:
        v = axis_raw
    arr = np.asarray(v, dtype=np.float64)
    n = float(np.linalg.norm(arr)) or 1.0
    return arr / n


def _cyl_segment(
    spec: dict[str, Any],
    domain_lo: np.ndarray,
    domain_hi: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, float] | None:
    if "radius_m" not in spec:
        return None
    r = float(spec["radius_m"])
    if "center_a_m" in spec and "center_b_m" in spec:
        return np.asarray(spec["center_a_m"], dtype=np.float64), np.asarray(spec["center_b_m"], dtype=np.float64), r
    if "center_xy_m" in spec:
        cx, cy = float(spec["center_xy_m"][0]), float(spec["center_xy_m"][1])
        z0 = float(spec["z_range_m"][0]) if "z_range_m" in spec else float(domain_lo[2])
        z1 = float(spec["z_range_m"][1]) if "z_range_m" in spec else float(domain_hi[2])
        return np.array([cx, cy, z0], dtype=np.float64), np.array([cx, cy, z1], dtype=np.float64), r
    if "center_m" in spec and "z_range_m" in spec:
        cx, cy = float(spec["center_m"][0]), float(spec["center_m"][1])
        z0, z1 = float(spec["z_range_m"][0]), float(spec["z_range_m"][1])
        return np.array([cx, cy, z0], dtype=np.float64), np.array([cx, cy, z1], dtype=np.float64), r
    if ("base_m" in spec or "center_m" in spec) and ("height_m" in spec or "length_m" in spec):
        d = _axis_unit(spec.get("axis", [0.0, 0.0, 1.0]))
        length = float(spec.get("height_m", spec.get("length_m", 0.0)))
        if "base_m" in spec:
            a = np.asarray(spec["base_m"], dtype=np.float64)
            return a, a + d * length, r
        c = np.asarray(spec["center_m"], dtype=np.float64)
        return c - 0.5 * d * length, c + 0.5 * d * length, r
    if "center_m" in spec:
        c = np.asarray(spec["center_m"], dtype=np.float64)
        d = _axis_unit(spec.get("axis", [0.0, 0.0, 1.0]))
        corners = domain_lo[None, :] + (domain_hi - domain_lo)[None, :] * _CUBE_CORNER_BITS
        proj = (corners - c[None, :]) @ d
        return c + float(proj.min()) * d, c + float(proj.max()) * d, r
    return None


def _entry_aabb(entry: dict[str, Any], domain_lo: np.ndarray, domain_hi: np.ndarray) -> np.ndarray | None:
    kind = entry.get("kind", "box")
    if kind == "box" and "bounds_m" in entry:
        b = np.asarray(entry["bounds_m"], dtype=np.float64).copy()
        if b.size != 6:
            return None
        for extra in entry.get("additional_bounds_m") or ():
            eb = np.asarray(extra, dtype=np.float64)
            if eb.size == 6:
                b[:3] = np.minimum(b[:3], eb[:3])
                b[3:] = np.maximum(b[3:], eb[3:])
        return b
    if kind == "sphere" and "center_m" in entry and "radius_m" in entry:
        c = np.asarray(entry["center_m"], dtype=np.float64)
        r = float(entry["radius_m"])
        return np.array([*(c - r).tolist(), *(c + r).tolist()], dtype=np.float64)
    if kind in ("cylinder", "capsule"):
        seg = _cyl_segment(entry, domain_lo, domain_hi)
        if seg is None:
            return None
        a, b, r = seg
        return np.array([*(np.minimum(a, b) - r).tolist(), *(np.maximum(a, b) + r).tolist()], dtype=np.float64)
    if kind == "polygon_prism":
        if "vertices_xy_m" in entry:
            p = np.asarray(entry["vertices_xy_m"], dtype=np.float64)
            z0 = float(entry["z_range_m"][0]) if "z_range_m" in entry else float(domain_lo[2])
            z1 = float(entry["z_range_m"][1]) if "z_range_m" in entry else float(domain_hi[2])
            return np.array([p[:, 0].min(), p[:, 1].min(), z0, p[:, 0].max(), p[:, 1].max(), z1], dtype=np.float64)
        if "vertices_xz_m" in entry:
            p = np.asarray(entry["vertices_xz_m"], dtype=np.float64)
            y0 = float(entry["y_range_m"][0]) if "y_range_m" in entry else float(domain_lo[1])
            y1 = float(entry["y_range_m"][1]) if "y_range_m" in entry else float(domain_hi[1])
            return np.array([p[:, 0].min(), y0, p[:, 1].min(), p[:, 0].max(), y1, p[:, 1].max()], dtype=np.float64)
        if "vertices_yz_m" in entry:
            p = np.asarray(entry["vertices_yz_m"], dtype=np.float64)
            x0 = float(entry["x_range_m"][0]) if "x_range_m" in entry else float(domain_lo[0])
            x1 = float(entry["x_range_m"][1]) if "x_range_m" in entry else float(domain_hi[0])
            return np.array([x0, p[:, 0].min(), p[:, 1].min(), x1, p[:, 0].max(), p[:, 1].max()], dtype=np.float64)
    return None


def _fluid_free_surface_slabs(
    parameters: dict[str, Any],
    domain_lo: np.ndarray,
    domain_hi: np.ndarray,
) -> list[tuple[np.ndarray, np.ndarray]]:
    fluid = parameters.get("fluid")
    if not isinstance(fluid, dict):
        return []
    entries = _collect_phase_entries(parameters, "fluid")
    eps_wall = 1.0e-6 * max(float(np.max(domain_hi - domain_lo)), 1.0e-12)
    free_slabs: list[tuple[np.ndarray, np.ndarray]] = []
    for entry in entries:
        b = _entry_aabb(entry, domain_lo, domain_hi)
        if b is None or b.size != 6 or np.any(b[:3] >= b[3:]):
            continue
        lo = np.maximum(b[:3], domain_lo)
        hi = np.minimum(b[3:], domain_hi)
        if np.any(lo >= hi):
            continue
        for axis in range(3):
            if lo[axis] > domain_lo[axis] + eps_wall:
                s_lo, s_hi = lo.copy(), hi.copy()
                s_hi[axis] = lo[axis]
                free_slabs.append((s_lo, s_hi))
            if hi[axis] < domain_hi[axis] - eps_wall:
                s_lo, s_hi = lo.copy(), hi.copy()
                s_lo[axis] = hi[axis]
                free_slabs.append((s_lo, s_hi))
    fs = fluid.get("free_surface")
    if isinstance(fs, dict) and isinstance(fs.get("z_m"), (int, float)) and not isinstance(fs.get("z_m"), bool):
        z_fs = float(fs["z_m"])
        if domain_lo[2] + eps_wall < z_fs < domain_hi[2] - eps_wall:
            free_slabs.append(
                (
                    np.array([domain_lo[0], domain_lo[1], z_fs], dtype=np.float64),
                    np.array([domain_hi[0], domain_hi[1], z_fs], dtype=np.float64),
                )
            )
    return free_slabs


def _max_phase_t0_speed(parameters: dict[str, Any], phase_key: str) -> float:
    max_spd = 0.0
    for entry in _collect_phase_entries(parameters, phase_key):
        raw_v = entry.get("velocity_m_s")
        if raw_v is None:
            continue
        v = _eval_t0_vec3(raw_v)
        spd = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        if math.isfinite(spd) and spd > max_spd:
            max_spd = spd
    return max_spd


def _initial_surface_plane_regions(
    parameters: dict[str, Any],
    domain_lo: np.ndarray,
    domain_hi: np.ndarray,
    max_level: int,
) -> list[dict[str, Any]]:
    """Build initial t=0 free-surface refinement bands honoring spatial windows and min_speed_m_s."""
    grid = parameters.get("grid") or {}
    adapt = effective_octree_adapt(grid)
    if adapt is None:
        return []
    surf_specs = [
        s for s in (adapt.get("surface"), adapt.get("liquid_surface"))
        if isinstance(s, dict) and s.get("enabled") is not False
    ]
    if not surf_specs:
        return []
    free_slabs = _fluid_free_surface_slabs(parameters, domain_lo, domain_hi)
    if not free_slabs:
        return []
    max_fluid_spd = _max_phase_t0_speed(parameters, "fluid")
    out: list[dict[str, Any]] = []
    for surf in surf_specs:
        min_spd = _eval_t0_scalar(surf.get("min_speed_m_s", 0.0), 0.0)
        if min_spd > 0.0 and surf.get("bootstrap_t0") is not True and max_fluid_spd < min_spd:
            continue
        target_level = min(int(surf.get("level", max_level)), max_level)
        if target_level < 1:
            continue
        band_pairs = _normalize_band_pairs(surf, max_level)
        win_bounds = surf.get("bounds_m") if isinstance(surf.get("bounds_m"), (list, tuple)) and len(surf.get("bounds_m")) == 6 else None
        win_xy = surf.get("xy_bounds_m") if isinstance(surf.get("xy_bounds_m"), (list, tuple)) and len(surf.get("xy_bounds_m")) == 4 else None
        win_cyl = surf.get("cylinder") if isinstance(surf.get("cylinder"), dict) else None
        for s_lo, s_hi in free_slabs:
            pairs = band_pairs if band_pairs else [(target_level, 1.0e-9)]
            for lvl_idx, radius in pairs:
                r = max(float(radius), 1.0e-9)
                box = [*(s_lo - r).tolist(), *(s_hi + r).tolist()]
                if win_bounds is not None:
                    clipped = _clip_bounds_m(box, win_bounds)
                    if clipped is None:
                        continue
                    box = clipped
                if win_xy is not None:
                    xy_box = [float(win_xy[0]), float(win_xy[1]), box[2], float(win_xy[2]), float(win_xy[3]), box[5]]
                    clipped = _clip_bounds_m(box, xy_box)
                    if clipped is None:
                        continue
                    box = clipped
                entry: dict[str, Any] = {"level": lvl_idx, "bounds_m": box}
                if win_cyl is not None:
                    entry["_clip_cylinder"] = win_cyl
                out.append(entry)
    return out


def _point_to_triangles_sq_dist(
    p: np.ndarray,
    a: np.ndarray,
    b: np.ndarray,
    c: np.ndarray,
) -> np.ndarray:
    """Exact vectorized squared Euclidean distance from points p[i] to triangles (a[i], b[i], c[i])."""
    ab = b - a
    ac = c - a
    ap = p - a
    d1 = np.einsum("ij,ij->i", ab, ap)
    d2 = np.einsum("ij,ij->i", ac, ap)

    bp = p - b
    d3 = np.einsum("ij,ij->i", ab, bp)
    d4 = np.einsum("ij,ij->i", ac, bp)

    cp = p - c
    d5 = np.einsum("ij,ij->i", ab, cp)
    d6 = np.einsum("ij,ij->i", ac, cp)

    vc = d1 * d4 - d3 * d2
    vb = d5 * d2 - d1 * d6
    va = d3 * d6 - d5 * d4

    closest = a.copy()
    m_a = (d1 <= 0.0) & (d2 <= 0.0)
    rem = ~m_a

    m_b = rem & (d3 >= 0.0) & (d4 <= d3)
    if np.any(m_b):
        closest[m_b] = b[m_b]
    rem &= ~m_b

    m_ab = rem & (vc <= 0.0) & (d1 >= 0.0) & (d3 <= 0.0)
    if np.any(m_ab):
        den = d1[m_ab] - d3[m_ab]
        v = np.where(den > 1.0e-30, d1[m_ab] / np.where(den > 1.0e-30, den, 1.0), 0.0)
        closest[m_ab] = a[m_ab] + v[:, None] * ab[m_ab]
    rem &= ~m_ab

    m_c = rem & (d6 >= 0.0) & (d5 <= d6)
    if np.any(m_c):
        closest[m_c] = c[m_c]
    rem &= ~m_c

    m_ac = rem & (vb <= 0.0) & (d2 >= 0.0) & (d6 <= 0.0)
    if np.any(m_ac):
        den = d2[m_ac] - d6[m_ac]
        w = np.where(den > 1.0e-30, d2[m_ac] / np.where(den > 1.0e-30, den, 1.0), 0.0)
        closest[m_ac] = a[m_ac] + w[:, None] * ac[m_ac]
    rem &= ~m_ac

    m_bc = rem & (va <= 0.0) & ((d4 - d3) >= 0.0) & ((d5 - d6) >= 0.0)
    if np.any(m_bc):
        num = d4[m_bc] - d3[m_bc]
        den = num + (d5[m_bc] - d6[m_bc])
        w = np.where(den > 1.0e-30, num / np.where(den > 1.0e-30, den, 1.0), 0.0)
        closest[m_bc] = b[m_bc] + w[:, None] * (c[m_bc] - b[m_bc])
    rem &= ~m_bc

    if np.any(rem):
        denom = va[rem] + vb[rem] + vc[rem]
        safe = np.where(np.abs(denom) > 1.0e-30, denom, 1.0)
        inv = np.where(np.abs(denom) > 1.0e-30, 1.0 / safe, 0.0)
        v = vb[rem] * inv
        w = vc[rem] * inv
        closest[rem] = a[rem] + v[:, None] * ab[rem] + w[:, None] * ac[rem]

    diff = p - closest
    return np.einsum("ij,ij->i", diff, diff)


def _mesh_is_closed(vertices: np.ndarray, triangles: np.ndarray) -> bool:
    """Return True if dimensionless-welded triangles form an oriented watertight solid with non-zero enclosed volume."""
    verts = np.asarray(vertices, dtype=np.float64)
    tris = np.asarray(triangles, dtype=np.int64)
    if tris.ndim != 2 or tris.shape[1] != 3 or len(tris) < 4:
        return False
    if verts.ndim != 2 or verts.shape[1] != 3 or len(verts) < 4:
        return False
    if not np.isfinite(verts).all():
        return False
    if int(tris.min()) < 0 or int(tris.max()) >= len(verts):
        return False

    va = verts[tris[:, 0]]
    vb = verts[tris[:, 1]]
    vc = verts[tris[:, 2]]
    lo = np.minimum(np.minimum(va.min(axis=0), vb.min(axis=0)), vc.min(axis=0))
    hi = np.maximum(np.maximum(va.max(axis=0), vb.max(axis=0)), vc.max(axis=0))
    scale = max(float(np.linalg.norm(hi - lo)), 1.0e-12)
    inv_tol = 1.0 / (1.0e-9 * scale)
    shift = np.array([0.13719, 0.27183, 0.38941], dtype=np.float64)

    used_v = verts[tris.ravel()]
    q = np.ascontiguousarray(np.floor((used_v - lo[None, :]) * inv_tol + shift[None, :]), dtype=np.int64)
    q_view = q.view([("x", np.int64), ("y", np.int64), ("z", np.int64)]).ravel()
    uniq_q, inv_ids = np.unique(q_view, return_inverse=True)
    n_welded = int(len(uniq_q))
    if n_welded < 4:
        return False

    w_tris = inv_ids.reshape(-1, 3)
    non_deg = (
        (w_tris[:, 0] != w_tris[:, 1])
        & (w_tris[:, 1] != w_tris[:, 2])
        & (w_tris[:, 2] != w_tris[:, 0])
    )
    if not np.all(non_deg):
        w_tris = w_tris[non_deg]
        va = va[non_deg]
        vb = vb[non_deg]
        vc = vc[non_deg]
    if len(w_tris) < 4:
        return False

    cross = np.cross(vb - va, vc - va)
    area2_sq = np.einsum("ij,ij->i", cross, cross)
    area_ok = area2_sq > (1.0e-12 * scale * scale) ** 2
    if not np.all(area_ok):
        w_tris = w_tris[area_ok]
        va = va[area_ok]
        cross = cross[area_ok]
        area2_sq = area2_sq[area_ok]
    if len(w_tris) < 4:
        return False

    # Reject pure double-covered zero-thickness triangle soups where every triangle shares its 3 vertices.
    s_tris = np.ascontiguousarray(np.sort(w_tris, axis=1), dtype=np.int64)
    _, tri_counts = np.unique(
        s_tris.view([("a", np.int64), ("b", np.int64), ("c", np.int64)]).ravel(),
        return_counts=True,
    )
    if bool(np.all(tri_counts > 1)):
        return False

    # Directed half-edge orientation balance: every (u -> v) must match a reverse (v -> u).
    du = w_tris[:, [0, 1, 2]].ravel()
    dv = w_tris[:, [1, 2, 0]].ravel()
    fwd_keys = du * n_welded + dv
    rev_keys = dv * n_welded + du
    if not np.array_equal(np.sort(fwd_keys), np.sort(rev_keys)):
        return False

    # Non-zero enclosed 3D volume: rejects coplanar/curved zero-thickness double-sided shells.
    vol6 = float(np.sum(np.einsum("ij,ij->i", va - lo[None, :], cross)))
    area2 = float(np.sum(np.sqrt(area2_sq)))
    return bool(area2 > 0.0 and abs(vol6) > 1.0e-8 * area2 * scale)


class _FastSurfaceDistance:
    """Vectorized NumPy/SciPy exact narrow-band surface distance + closed-mesh interior parity."""

    _DIRECT_TRI_LIMIT = 64
    _MAX_SUBDIV_K = 12
    _PAIR_CHUNK = 250_000

    def __init__(self, vertices: np.ndarray, triangles: np.ndarray, *, closed=False) -> None:
        self.vertices = np.ascontiguousarray(vertices, dtype=np.float64)
        self.triangles = np.ascontiguousarray(triangles, dtype=np.int64)
        self.n_tris = int(len(self.triangles))
        if self.n_tris == 0 or len(self.vertices) == 0:
            self.a = np.empty((0, 3), dtype=np.float64)
            self.b = np.empty((0, 3), dtype=np.float64)
            self.c = np.empty((0, 3), dtype=np.float64)
            self.tri_lo = np.empty((0, 3), dtype=np.float64)
            self.tri_hi = np.empty((0, 3), dtype=np.float64)
            self.tri_max_edge = np.empty(0, dtype=np.float64)
            self.lower = np.zeros(3, dtype=np.float64)
            self.upper = np.zeros(3, dtype=np.float64)
            self.is_closed = False
        else:
            self.a = np.ascontiguousarray(self.vertices[self.triangles[:, 0]], dtype=np.float64)
            self.b = np.ascontiguousarray(self.vertices[self.triangles[:, 1]], dtype=np.float64)
            self.c = np.ascontiguousarray(self.vertices[self.triangles[:, 2]], dtype=np.float64)
            self.tri_lo = np.minimum(np.minimum(self.a, self.b), self.c)
            self.tri_hi = np.maximum(np.maximum(self.a, self.b), self.c)
            self.tri_centroid = (self.a + self.b + self.c) * (1.0 / 3.0)
            r0 = np.linalg.norm(self.a - self.tri_centroid, axis=1)
            r1 = np.linalg.norm(self.b - self.tri_centroid, axis=1)
            r2 = np.linalg.norm(self.c - self.tri_centroid, axis=1)
            self.tri_radius = np.maximum(np.maximum(r0, r1), r2)
            self.lower = self.tri_lo.min(axis=0)
            self.upper = self.tri_hi.max(axis=0)
            self.is_closed = closed or _mesh_is_closed(self.vertices, self.triangles)
        self._sample_index: dict[str, Any] | None = None
        self._ray_grid: dict[str, Any] | None = None

    def _build_sample_index(self, target_err: float) -> dict[str, Any]:
        """Build sub-triangle centroid cKDTree with strict covering radius r_err."""
        from scipy.spatial import cKDTree

        # Splitting each triangle into k^2 congruent sub-triangles places every point
        # on the triangle within tri_radius / k of one of the k^2 sub-triangle centroids,
        # with zero duplicated vertex samples across adjacent triangles.
        span = float(np.max(self.upper - self.lower)) or 1.0
        r_target = max(float(target_err), span / 512.0, 1.0e-9)
        k_req = np.maximum(1, np.ceil(self.tri_radius / r_target).astype(np.int64))
        mega_mask = k_req > self._MAX_SUBDIV_K
        mega_ids = np.flatnonzero(mega_mask)
        norm_mask = ~mega_mask
        if not np.any(norm_mask):
            return {
                "r_target": r_target,
                "r_err": 0.0,
                "kdtree": None,
                "sample_tri_ids": np.empty(0, dtype=np.int64),
                "mega_ids": mega_ids,
            }

        # Cap total sample count to ~180k to keep cKDTree build & query ultra-fast.
        k_norm = k_req[norm_mask]
        est_samples = int(np.sum(k_norm * k_norm))
        if est_samples > 180_000:
            scale_up = math.sqrt(est_samples / 180_000.0)
            r_target *= scale_up
            k_req = np.maximum(1, np.ceil(self.tri_radius / r_target).astype(np.int64))
            mega_mask = k_req > self._MAX_SUBDIV_K
            mega_ids = np.flatnonzero(mega_mask)
            norm_mask = ~mega_mask

        pts_parts: list[np.ndarray] = []
        tri_parts: list[np.ndarray] = []
        actual_r_err = 0.0

        k1_ids = np.flatnonzero(norm_mask & (k_req == 1))
        if k1_ids.size:
            pts_parts.append(self.tri_centroid[k1_ids])
            tri_parts.append(k1_ids)
            actual_r_err = max(actual_r_err, float(np.max(self.tri_radius[k1_ids])))

        for k in range(2, self._MAX_SUBDIV_K + 1):
            kids = np.flatnonzero(norm_mask & (k_req == k))
            if kids.size == 0:
                continue
            # Centroids of the k^2 congruent sub-triangles in barycentric coordinates:
            # upward sub-triangles: ((i+1/3)/k, (j+1/3)/k) for i+j <= k-1
            # downward sub-triangles: ((i+2/3)/k, (j+2/3)/k) for i+j <= k-2
            u_list: list[float] = []
            v_list: list[float] = []
            inv_k = 1.0 / float(k)
            for i in range(k):
                for j in range(k - i):
                    u_list.append((i + 1.0 / 3.0) * inv_k)
                    v_list.append((j + 1.0 / 3.0) * inv_k)
                    if i + j <= k - 2:
                        u_list.append((i + 2.0 / 3.0) * inv_k)
                        v_list.append((j + 2.0 / 3.0) * inv_k)
            u_arr = np.asarray(u_list, dtype=np.float64)[None, :, None]
            v_arr = np.asarray(v_list, dtype=np.float64)[None, :, None]
            w_arr = 1.0 - u_arr - v_arr
            n_g = len(u_list)
            sub_pts = (
                w_arr * self.a[kids, None, :]
                + u_arr * self.b[kids, None, :]
                + v_arr * self.c[kids, None, :]
            ).reshape(-1, 3)
            pts_parts.append(sub_pts)
            tri_parts.append(np.repeat(kids, n_g))
            actual_r_err = max(actual_r_err, float(np.max(self.tri_radius[kids])) * inv_k)

        all_pts = np.vstack(pts_parts)
        all_tri_ids = np.concatenate(tri_parts)
        kdtree = cKDTree(all_pts, compact_nodes=False, balanced_tree=False)
        return {
            "r_target": r_target,
            "r_err": actual_r_err * (1.0 + 1.0e-9),
            "kdtree": kdtree,
            "sample_tri_ids": all_tri_ids,
            "mega_ids": mega_ids,
        }

    def _get_sample_index(self, max_thresh: float) -> dict[str, Any]:
        want_err = max(float(max_thresh) * 0.35, 1.0e-6)
        if self._sample_index is not None and self._sample_index["r_target"] <= want_err * 2.5:
            return self._sample_index
        self._sample_index = self._build_sample_index(want_err)
        return self._sample_index

    def _check_points_against_tris(
        self,
        pts: np.ndarray,
        thresh: np.ndarray,
        tri_ids: np.ndarray,
    ) -> np.ndarray:
        """Exact vectorized check whether each point is within thresh[i] of any triangle in tri_ids."""
        n_pts = len(pts)
        hit = np.zeros(n_pts, dtype=bool)
        if n_pts == 0 or tri_ids.size == 0:
            return hit
        t_lo = self.tri_lo[tri_ids]
        t_hi = self.tri_hi[tri_ids]
        t_a = self.a[tri_ids]
        t_b = self.b[tri_ids]
        t_c = self.c[tri_ids]
        n_t = int(tri_ids.size)
        pt_batch = max(1, self._PAIR_CHUNK // max(1, n_t))
        for start in range(0, n_pts, pt_batch):
            end = min(n_pts, start + pt_batch)
            p_sub = pts[start:end]
            r_sub = thresh[start:end]
            gap = np.maximum(np.maximum(t_lo[None, :, :] - p_sub[:, None, :], p_sub[:, None, :] - t_hi[None, :, :]), 0.0)
            aabb_ok = np.einsum("ijk,ijk->ij", gap, gap) <= (r_sub[:, None] ** 2)
            pi, ti = np.nonzero(aabb_ok)
            if pi.size == 0:
                continue
            d2 = _point_to_triangles_sq_dist(p_sub[pi], t_a[ti], t_b[ti], t_c[ti])
            ok = d2 <= (r_sub[pi] ** 2)
            if np.any(ok):
                hit[start + pi[ok]] = True
        return hit

    def _build_ray_grid(self) -> dict[str, Any]:
        span_yz = np.maximum(self.upper[1:] - self.lower[1:], 1.0e-12)
        g = max(32, min(192, int(math.sqrt(max(1, self.n_tris)))))
        dims = np.array([g, g], dtype=np.int64)
        inv_h = dims.astype(np.float64) / span_yz
        lo_c = np.clip(np.floor((self.tri_lo[:, 1:] - self.lower[1:]) * inv_h).astype(np.int64), 0, dims - 1)
        hi_c = np.clip(np.floor((self.tri_hi[:, 1:] - self.lower[1:]) * inv_h).astype(np.int64), 0, dims - 1)
        ext = hi_c - lo_c + 1
        area_cells = ext[:, 0] * ext[:, 1]
        normal_mask = area_cells <= 48
        normal_ids = np.flatnonzero(normal_mask)
        large_ids = np.flatnonzero(~normal_mask)
        n_bins = int(dims[0] * dims[1])
        if normal_ids.size:
            n_lo = lo_c[normal_ids]
            n_ext = ext[normal_ids]
            n_cnt = area_cells[normal_ids]
            total = int(n_cnt.sum())
            rep_t = np.repeat(normal_ids, n_cnt)
            rep_lo = np.repeat(n_lo, n_cnt, axis=0)
            rep_ez = np.repeat(n_ext[:, 1], n_cnt)
            starts = np.cumsum(n_cnt) - n_cnt
            local = np.arange(total, dtype=np.int64) - np.repeat(starts, n_cnt)
            dz = local % rep_ez
            dy = local // rep_ez
            by = rep_lo[:, 0] + dy
            bz = rep_lo[:, 1] + dz
            bids = by * int(dims[1]) + bz
            order = np.argsort(bids, kind="mergesort")
            bids_s = bids[order]
            tris_s = rep_t[order]
            counts = np.bincount(bids_s, minlength=n_bins)
            offsets = np.empty(n_bins + 1, dtype=np.int64)
            offsets[0] = 0
            np.cumsum(counts, out=offsets[1:])
        else:
            offsets = np.zeros(n_bins + 1, dtype=np.int64)
            tris_s = np.empty(0, dtype=np.int64)
        scale = float(np.max(self.upper - self.lower)) or 1.0
        jitter = np.array([0.0, 1.1e-9 * scale, 0.7e-9 * scale], dtype=np.float64)
        return {
            "dims": dims,
            "inv_h": inv_h,
            "offsets": offsets,
            "tris": tris_s,
            "large_ids": large_ids,
            "jitter": jitter,
        }

    def _inside_closed_mesh(self, pts: np.ndarray, *, assume_closed=False) -> np.ndarray:
        """Vectorized +X ray-parity inside test for closed meshes, accelerated by 2D (Y, Z) bins."""
        n_pts = len(pts)
        inside = np.zeros(n_pts, dtype=bool)
        if n_pts == 0 or not (self.is_closed or assume_closed):
            return inside
        in_aabb = np.all((pts >= self.lower[None, :]) & (pts <= self.upper[None, :]), axis=1)
        idx = np.flatnonzero(in_aabb)
        if idx.size == 0:
            return inside

        if self._ray_grid is None:
            self._ray_grid = self._build_ray_grid()
        rg = self._ray_grid
        p_sub = pts[idx]
        shifted_yz = np.ascontiguousarray(p_sub[:, 1:] + rg["jitter"][1:], dtype=np.float64)
        yz_view = shifted_yz.view([("y", np.float64), ("z", np.float64)]).ravel()
        uniq_view, inv = np.unique(yz_view, return_inverse=True)
        uniq_yz = uniq_view.view(np.float64).reshape(-1, 2)
        n_rays = len(uniq_yz)

        dims = rg["dims"]
        bin_yz = np.clip(np.floor((uniq_yz - self.lower[1:]) * rg["inv_h"]).astype(np.int64), 0, dims - 1)
        bids = bin_yz[:, 0] * int(dims[1]) + bin_yz[:, 1]
        offsets = rg["offsets"]
        tris_arr = rg["tris"]
        starts = offsets[bids]
        ends = offsets[bids + 1]
        counts = ends - starts

        hit_ray_parts: list[np.ndarray] = []
        hit_x_parts: list[np.ndarray] = []

        def _intersect_pairs(r_ids: np.ndarray, t_ids: np.ndarray) -> None:
            if r_ids.size == 0:
                return
            for s in range(0, r_ids.size, self._PAIR_CHUNK):
                e = min(r_ids.size, s + self._PAIR_CHUNK)
                ri = r_ids[s:e]
                ti = t_ids[s:e]
                ry = uniq_yz[ri, 0]
                rz = uniq_yz[ri, 1]
                tlo = self.tri_lo[ti]
                thi = self.tri_hi[ti]
                ok_bb = (tlo[:, 1] <= ry) & (thi[:, 1] >= ry) & (tlo[:, 2] <= rz) & (thi[:, 2] >= rz)
                if not np.any(ok_bb):
                    continue
                ri = ri[ok_bb]
                ti = ti[ok_bb]
                ry = ry[ok_bb]
                rz = rz[ok_bb]
                a = self.a[ti]
                b = self.b[ti]
                c = self.c[ti]
                bay = b[:, 1] - a[:, 1]
                baz = b[:, 2] - a[:, 2]
                cay = c[:, 1] - a[:, 1]
                caz = c[:, 2] - a[:, 2]
                det = bay * caz - cay * baz
                ok_det = np.abs(det) > 1.0e-30
                if not np.any(ok_det):
                    continue
                ri = ri[ok_det]
                ry = ry[ok_det]
                rz = rz[ok_det]
                a = a[ok_det]
                b = b[ok_det]
                c = c[ok_det]
                bay = bay[ok_det]
                baz = baz[ok_det]
                cay = cay[ok_det]
                caz = caz[ok_det]
                inv_d = 1.0 / det[ok_det]
                py = ry - a[:, 1]
                pz = rz - a[:, 2]
                u = (py * caz - cay * pz) * inv_d
                v = (bay * pz - py * baz) * inv_d
                ok_tri = (u >= 0.0) & (v >= 0.0) & (u + v <= 1.0)
                if not np.any(ok_tri):
                    continue
                hx = a[ok_tri, 0] + u[ok_tri] * (b[ok_tri, 0] - a[ok_tri, 0]) + v[ok_tri] * (c[ok_tri, 0] - a[ok_tri, 0])
                hit_ray_parts.append(ri[ok_tri])
                hit_x_parts.append(hx)

        total_pairs = int(counts.sum())
        if total_pairs > 0:
            active_rays = np.flatnonzero(counts > 0)
            a_cnt = counts[active_rays]
            a_starts = starts[active_rays]
            r_rep = np.repeat(active_rays, a_cnt)
            local = np.arange(total_pairs, dtype=np.int64) - np.repeat(np.cumsum(a_cnt) - a_cnt, a_cnt)
            t_rep = tris_arr[np.repeat(a_starts, a_cnt) + local]
            _intersect_pairs(r_rep, t_rep)

        large_ids = rg["large_ids"]
        if large_ids.size:
            n_l = int(large_ids.size)
            lt_lo = self.tri_lo[large_ids]
            lt_hi = self.tri_hi[large_ids]
            r_batch = max(1, self._PAIR_CHUNK // max(1, n_l))
            for rs in range(0, n_rays, r_batch):
                re_ = min(n_rays, rs + r_batch)
                ry = uniq_yz[rs:re_, 0][:, None]
                rz = uniq_yz[rs:re_, 1][:, None]
                ok = (lt_lo[None, :, 1] <= ry) & (lt_hi[None, :, 1] >= ry) & (lt_lo[None, :, 2] <= rz) & (lt_hi[None, :, 2] >= rz)
                ri, li = np.nonzero(ok)
                if ri.size:
                    _intersect_pairs(rs + ri, large_ids[li])

        if not hit_ray_parts:
            return inside

        all_hr = np.concatenate(hit_ray_parts)
        all_hx = np.concatenate(hit_x_parts)
        x_lo = float(self.lower[0])
        span_x = max(float(self.upper[0] - x_lo), 1.0e-6)
        stride = 4.0 * span_x
        hit_keys = all_hr.astype(np.float64) * stride + np.clip(all_hx - x_lo, -0.5 * span_x, 1.5 * span_x)
        hit_keys.sort()

        pt_keys = inv.astype(np.float64) * stride + (p_sub[:, 0] - x_lo)
        ray_hi_keys = inv.astype(np.float64) * stride + (2.0 * span_x)
        pos = np.searchsorted(hit_keys, pt_keys, side="right")
        end_pos = np.searchsorted(hit_keys, ray_hi_keys, side="right")
        inside[idx] = ((end_pos - pos) & 1) == 1
        return inside

    def within_distance(self, centres: np.ndarray, thresholds: np.ndarray, *, signed=True) -> np.ndarray:
        """Test signed distance, or unsigned distance for a two-sided surface band."""
        pts = np.ascontiguousarray(centres, dtype=np.float64)
        thresh = np.ascontiguousarray(thresholds, dtype=np.float64)
        n_pts = len(pts)
        if n_pts == 0 or self.n_tris == 0:
            return np.zeros(n_pts, dtype=bool)

        if self.n_tris <= self._DIRECT_TRI_LIMIT:
            all_tris = np.arange(self.n_tris, dtype=np.int64)
            marked = self._check_points_against_tris(pts, thresh, all_tris)
            if signed and self.is_closed:
                rem = np.flatnonzero(~marked)
                if rem.size:
                    marked[rem] = self._inside_closed_mesh(pts[rem])
            return marked

        max_t = float(np.max(thresh))
        sidx = self._get_sample_index(max_t)
        kdtree = sidx["kdtree"]
        r_err = float(sidx["r_err"])
        sample_tri_ids = sidx["sample_tri_ids"]
        mega_ids = sidx["mega_ids"]

        marked = np.zeros(n_pts, dtype=bool)

        # Step 1a/1b: strict upper-bound accept (d_s <= thresh) AND strict lower-bound reject (d_s > thresh + r_err)
        if kdtree is not None:
            d_s, nn_idx = kdtree.query(pts, distance_upper_bound=max_t + r_err, workers=-1)
            accept = d_s <= thresh
            if np.any(accept):
                marked[accept] = True

            # Only the razor-thin shell (thresh < d_s <= thresh + r_err) needs exact point-to-triangle check!
            undec = np.flatnonzero((~accept) & (d_s <= thresh + r_err))
            if undec.size:
                # Fast pass: check each undecided point against its nearest sample's owning triangle first
                nn_t = sample_tri_ids[nn_idx[undec]]
                d2_nn = _point_to_triangles_sq_dist(pts[undec], self.a[nn_t], self.b[nn_t], self.c[nn_t])
                hit_nn = d2_nn <= (thresh[undec] ** 2)
                if np.any(hit_nn):
                    marked[undec[hit_nn]] = True
                    undec = undec[~hit_nn]

            if undec.size:
                # Exact pass: every triangle within thresh[i] has a sample within thresh[i] + r_err.
                # Because d_s > thresh[i], query_ball_point only returns samples in the thin shell (thresh, thresh+r_err].
                radii = thresh[undec] + r_err
                neighbor_lists = kdtree.query_ball_point(pts[undec], radii, workers=-1)
                lens = np.fromiter((len(lst) for lst in neighbor_lists), dtype=np.int64, count=undec.size)
                total_pairs = int(lens.sum())
                if total_pairs > 0:
                    from itertools import chain

                    p_rep = np.repeat(undec, lens)
                    s_flat = np.fromiter(chain.from_iterable(neighbor_lists), dtype=np.int64, count=total_pairs)
                    t_rep = sample_tri_ids[s_flat]
                    for s in range(0, total_pairs, self._PAIR_CHUNK):
                        e = min(total_pairs, s + self._PAIR_CHUNK)
                        pi = p_rep[s:e]
                        alive = ~marked[pi]
                        if not np.any(alive):
                            continue
                        pi = pi[alive]
                        ti = t_rep[s:e][alive]
                        p_cur = pts[pi]
                        thr2 = thresh[pi] ** 2
                        gap = np.maximum(np.maximum(self.tri_lo[ti] - p_cur, p_cur - self.tri_hi[ti]), 0.0)
                        ok_bb = np.einsum("ij,ij->i", gap, gap) <= thr2
                        if not np.any(ok_bb):
                            continue
                        pi = pi[ok_bb]
                        ti = ti[ok_bb]
                        d2 = _point_to_triangles_sq_dist(pts[pi], self.a[ti], self.b[ti], self.c[ti])
                        ok_d = d2 <= (thresh[pi] ** 2)
                        if np.any(ok_d):
                            marked[pi[ok_d]] = True

        if mega_ids.size:
            res_mega = np.flatnonzero(~marked)
            if res_mega.size:
                marked[res_mega] = self._check_points_against_tris(pts[res_mega], thresh[res_mega], mega_ids)

        # Step 2: closed-mesh interior parity check for points inside mesh AABB not yet marked
        if signed and self.is_closed:
            rem = np.flatnonzero(~marked)
            if rem.size:
                marked[rem] = self._inside_closed_mesh(pts[rem])
        return marked

    def __call__(self, point: Any) -> Any:
        """Exact signed distance for a single 3D point (or batch), compatible with scalar callers."""
        arr = np.asarray(point, dtype=np.float64)
        single = arr.ndim == 1
        pts = arr.reshape(1, 3) if single else np.ascontiguousarray(arr, dtype=np.float64)
        n_pts = len(pts)
        if n_pts == 0 or self.n_tris == 0:
            return float("inf") if single else np.full(n_pts, np.inf, dtype=np.float64)
        out = np.empty(n_pts, dtype=np.float64)
        for i in range(n_pts):
            p = np.broadcast_to(pts[i : i + 1], (self.n_tris, 3))
            d_min = float(np.sqrt(np.min(_point_to_triangles_sq_dist(p, self.a, self.b, self.c))))
            out[i] = d_min
        if self.is_closed:
            inside = self._inside_closed_mesh(pts)
            out[inside] = -out[inside]
        return float(out[0]) if single else out


def _surface_distance(vertices, triangles):
    """Vectorized CPU signed distance evaluator on closed oriented rigid display meshes."""
    return _FastSurfaceDistance(vertices, triangles)


def _collect_media_aabbs(
    parameters: dict[str, Any],
    domain_lo: np.ndarray,
    domain_hi: np.ndarray,
    *,
    root_dir: Path | None = None,
    input_path: str | None = None,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """Collect world-space AABBs for all solid (mpm) and fluid phase regions."""
    out: list[tuple[np.ndarray, np.ndarray]] = []
    for phase_key in ("mpm", "fluid"):
        for entry in _collect_phase_entries(parameters, phase_key):
            b = _entry_aabb(entry, domain_lo, domain_hi)
            if b is None:
                ref_b = entry.get("reference_bounds_m")
                if isinstance(ref_b, (list, tuple)) and len(ref_b) == 6:
                    b = np.asarray(ref_b, dtype=np.float64)
                elif entry.get("kind") == "distribution":
                    pts = _load_distribution_sample_pts(
                        entry, parameters, domain_lo, domain_hi, root_dir=root_dir, input_path=input_path
                    )
                    if pts is not None and len(pts) > 0:
                        b = np.array([*pts.min(axis=0).tolist(), *pts.max(axis=0).tolist()], dtype=np.float64)
            if b is not None and b.size == 6 and np.all(np.isfinite(b)):
                lo = np.minimum(b[:3], b[3:])
                hi = np.maximum(b[:3], b[3:])
                out.append((lo, hi))
    return out


def _single_rigid_marker(
    body,
    band_pairs,
    parameters,
    mesh,
    warnings,
    *,
    active_bounds_m: list[float] | None = None,
    media_aabbs: list[tuple[np.ndarray, np.ndarray]] | None = None,
    near_media_only: bool = False,
    media_clearance_m: float | None = None,
):
    vertices, triangles = mesh
    name = body.get("id") or body.get("name") or "?"
    motion = body.get("motion") if isinstance(body.get("motion"), dict) else {}
    time = parameters.get("time") or {}
    eff_adapt = effective_octree_adapt(parameters["grid"]) or {}
    interval = int(eff_adapt.get("every_steps", 5))
    dt_max = _eval_t0_scalar(time.get("max_dt_s", time.get("initial_dt_s", 0.01)), 0.01)
    horizon = max(0.0, interval * dt_max)
    travel = np.zeros(3, dtype=np.float64)
    m_kind = str(motion.get("kind") or "fixed").strip().lower()
    if m_kind in ("fixed", "static", "none", ""):
        travel = np.zeros(3, dtype=np.float64)
    elif m_kind in ("constant_velocity", "prescribed_velocity", "prescribed", "kinematic", "translation_path", "pose_table"):
        disp = _rigid_t0_displacement(body, horizon)
        travel = np.asarray(disp, dtype=np.float64)
        omega = _eval_t0_vec3(motion.get("angular_velocity_rad_s", [0.0, 0.0, 0.0]))
        if any(abs(w) > 1.0e-12 for w in omega):
            warnings.append(f"刚体 {name} 的表面加密按初始位姿与平移扫掠估算，未计入旋转扫掠。")
    else:
        warnings.append(f"刚体 {name} 的表面加密仅按初始位姿估算，未计入后续运动扫掠。")

    try:
        signed = _surface_distance(vertices, triangles)
    except (ImportError, OSError):
        signed = None
        warnings.append(f"缺少 CPU 曲面距离组件，刚体 {name} 的表面加密仅按扫掠包围盒估算。")

    length = float(np.linalg.norm(travel))
    positive_radii = [r for _, r in band_pairs if r > 0]
    resolution = min(positive_radii) if positive_radii else 1.0e-6
    steps = max(1, math.ceil(length / resolution))
    lower, upper = vertices.min(axis=0), vertices.max(axis=0)
    pad = length / (2 * steps)
    eps = 64 * np.finfo(float).eps * max(1.0, float(np.max(np.abs(vertices))), length)
    active_lo = np.array([min(active_bounds_m[0], active_bounds_m[3]), min(active_bounds_m[1], active_bounds_m[4]), min(active_bounds_m[2], active_bounds_m[5])], dtype=np.float64) if active_bounds_m is not None else None
    active_hi = np.array([max(active_bounds_m[0], active_bounds_m[3]), max(active_bounds_m[1], active_bounds_m[4]), max(active_bounds_m[2], active_bounds_m[5])], dtype=np.float64) if active_bounds_m is not None else None

    def mark(tree, depth):
        marked = np.zeros(tree.nleaf, dtype=bool)
        distance = max((r for level, r in band_pairs if level > depth), default=0.0)
        if not distance:
            return marked
        reach = distance + pad + eps
        for step in range(steps):
            shift = travel * ((step + 0.5) / steps)
            lo = tree.lower_m - shift
            gap = np.maximum(np.maximum(lower - (lo + tree.size_m), lo - upper), 0.0)
            candidates = (tree.level == depth) & ~marked & (np.linalg.norm(gap, axis=1) <= reach)
            idx = np.flatnonzero(candidates)
            if signed is None:
                marked[idx] = True
            elif idx.size:
                half = tree.size_m[idx] * 0.5
                centre = lo[idx] + half
                thresholds = reach + np.linalg.norm(half, axis=1)
                within_fn = getattr(signed, "within_distance", None)
                if callable(within_fn):
                    marked[idx] = within_fn(centre, thresholds)
                else:
                    values = np.fromiter(map(signed, centre), dtype=float, count=len(idx))
                    marked[idx] = values <= thresholds
        if active_lo is not None and active_hi is not None and np.any(marked):
            lo_w = tree.lower_m
            hi_w = lo_w + tree.size_m
            in_active = np.all((hi_w > active_lo[None, :]) & (lo_w < active_hi[None, :]), axis=1)
            marked &= in_active
        if near_media_only and media_aabbs and np.any(marked):
            lo_w = tree.lower_m
            hi_w = lo_w + tree.size_m
            clear = float(media_clearance_m) if media_clearance_m is not None else float(distance)
            near = np.zeros(tree.nleaf, dtype=bool)
            for m_lo, m_hi in media_aabbs:
                near |= np.all((hi_w >= m_lo[None, :] - clear) & (lo_w <= m_hi[None, :] + clear), axis=1)
            marked &= near
        return marked

    return mark


def _rigid_surface_marker_t0(
    parameters: dict[str, Any],
    *,
    rigid_meshes,
    warnings,
    domain_lo: np.ndarray | None = None,
    domain_hi: np.ndarray | None = None,
    root_dir: Path | None = None,
    input_path: str | None = None,
):
    grid = parameters.get("grid") or {}
    max_level = _parse_octree_max_level(grid.get("max_level", 1))
    adapt = effective_octree_adapt(grid)
    if adapt is None:
        return None
    specs: list[dict[str, Any]] = []
    for key in ("contact_zones", "rigid_surfaces", "rigid_surface"):
        raw_spec = adapt.get(key)
        if isinstance(raw_spec, dict):
            specs.append(raw_spec)
        elif isinstance(raw_spec, list):
            specs.extend(item for item in raw_spec if isinstance(item, dict))
    if not specs:
        return None
    rigids = parameters.get("rigids") or []
    media_aabbs: list[tuple[np.ndarray, np.ndarray]] | None = None
    if any(bool(s.get("near_media_only")) for s in specs):
        d_lo = domain_lo if domain_lo is not None else np.zeros(3, dtype=np.float64)
        d_hi = domain_hi if domain_hi is not None else np.ones(3, dtype=np.float64)
        media_aabbs = _collect_media_aabbs(parameters, d_lo, d_hi, root_dir=root_dir, input_path=input_path)

    markers = []
    for spec in specs:
        band_pairs = _normalize_band_pairs(spec, max_level)
        if not any(radius > 0 for _, radius in band_pairs):
            continue
        raw_targets = spec.get("rigids")
        target_ids: set[str] | None = None
        match_all = False
        if isinstance(raw_targets, list) and raw_targets:
            if "*" in raw_targets:
                match_all = True
            else:
                target_ids = {str(t) for t in raw_targets if isinstance(t, str) and t.strip()}
        elif spec.get("rigid") is not None:
            tid = str(spec["rigid"]).strip()
            if tid == "*":
                match_all = True
            elif tid:
                target_ids = {tid}
        else:
            match_all = True

        exclude_fixed_boxes = bool(spec.get("exclude_fixed_boxes", False))
        raw_active = spec.get("active_bounds_m")
        active_bounds = [float(v) for v in raw_active] if isinstance(raw_active, (list, tuple)) and len(raw_active) == 6 else None
        near_media_only = bool(spec.get("near_media_only", False))
        raw_clear = spec.get("media_clearance_m")
        media_clear = float(raw_clear) if isinstance(raw_clear, (int, float)) and not isinstance(raw_clear, bool) else None

        if target_ids is not None:
            known_ids = {
                str(b.get("id") or b.get("name"))
                for b in rigids
                if isinstance(b, dict) and (b.get("id") or b.get("name"))
            }
            for missing in sorted(target_ids - known_ids):
                warnings.append(f"未找到指定刚体 {missing}，网格未包含该刚体表面加密。")

        for idx, body in enumerate(rigids):
            if not isinstance(body, dict):
                continue
            body_id = str(body.get("id") or body.get("name") or "")
            if not match_all and (target_ids is None or body_id not in target_ids):
                continue
            if exclude_fixed_boxes and _is_fixed_rigid_box(body):
                continue
            if rigid_meshes is not None:
                mesh = rigid_meshes.get(idx)
            else:
                from .rigid_pose import world_vertices_m

                geom = body.get("geometry") if isinstance(body.get("geometry"), dict) else body
                ref = geom.get("file") or geom.get("mesh") or body.get("mesh") or ""
                if not ref and (geom.get("kind") or geom.get("shape")) in ("box", "axis_aligned_box"):
                    from .boundary_ports import _port_box_mesh

                    verts, faces, _ = _port_box_mesh(geom.get("bounds_m") or geom["bounds"])
                    points, triangles = np.asarray(verts), np.asarray(faces)
                else:
                    path = _resolve_rigid_mesh_path(ref, parameters, root_dir=root_dir, input_path=input_path)
                    tris = _read_mesh_triangles(path) if path else None
                    if tris is None or not len(tris):
                        warnings.append(f"无法读取刚体 {body_id or idx} 的网格，未包含该刚体表面加密。")
                        continue
                    points = tris.reshape(-1, 3)
                    triangles = np.arange(len(points)).reshape(-1, 3)
                scale = float(body.get("mesh_scale", geom.get("scale", 1.0)))
                pose = body.get("initial_pose") or {
                    "translation_m": body.get("position_m") or body.get("translation_m") or [0.0, 0.0, 0.0]
                }
                mesh = (world_vertices_m(points * scale, pose), triangles)
            if mesh is not None:
                markers.append(
                    _single_rigid_marker(
                        body,
                        band_pairs,
                        parameters,
                        mesh,
                        warnings,
                        active_bounds_m=active_bounds,
                        media_aabbs=media_aabbs,
                        near_media_only=near_media_only,
                        media_clearance_m=media_clear,
                    )
                )
    if not markers:
        return None
    if len(markers) == 1:
        return markers[0]

    def mark_combined(tree: CpuOctreeForest, depth: int) -> np.ndarray:
        out = np.zeros(tree.nleaf, dtype=bool)
        for m in markers:
            out |= m(tree, depth)
        return out

    return mark_combined


def _point_in_poly_2d(u: np.ndarray, v: np.ndarray, poly: np.ndarray) -> np.ndarray:
    n = len(poly)
    inside = np.zeros(len(u), dtype=bool)
    if n < 3:
        return inside
    j = n - 1
    for i in range(n):
        ui, vi = poly[i, 0], poly[i, 1]
        uj, vj = poly[j, 0], poly[j, 1]
        denom = np.where(np.abs(vj - vi) > 1.0e-30, vj - vi, 1.0e-30)
        cond = ((vi > v) != (vj > v)) & (u < (uj - ui) * (v - vi) / denom + ui)
        inside ^= cond
        j = i
    return inside


def _shape_mask_3d(
    pts: np.ndarray,
    raw_entry: dict[str, Any],
    domain_lo: np.ndarray,
    domain_hi: np.ndarray,
) -> np.ndarray:
    entry = _normalize_phase_entry(raw_entry) or raw_entry
    kind = entry.get("kind", "box")
    if kind == "box" and "bounds_m" in entry:
        b = np.asarray(entry["bounds_m"], dtype=np.float64)
        if b.size != 6:
            return np.zeros(len(pts), dtype=bool)
        mask = np.all((pts >= b[None, :3]) & (pts <= b[None, 3:]), axis=1)
        for extra in entry.get("additional_bounds_m") or ():
            eb = np.asarray(extra, dtype=np.float64)
            if eb.size == 6:
                mask |= np.all((pts >= eb[None, :3]) & (pts <= eb[None, 3:]), axis=1)
        return mask
    if kind == "sphere" and "center_m" in entry and "radius_m" in entry:
        c = np.asarray(entry["center_m"], dtype=np.float64)
        r = float(entry["radius_m"])
        return np.sum((pts - c[None, :]) ** 2, axis=1) <= r * r
    if kind in ("cylinder", "capsule"):
        seg = _cyl_segment(entry, domain_lo, domain_hi)
        if seg is None:
            return np.zeros(len(pts), dtype=bool)
        a, b, r = seg
        ab = b - a
        ab2 = float(np.dot(ab, ab))
        if ab2 <= 1.0e-30:
            return np.sum((pts - a[None, :]) ** 2, axis=1) <= r * r
        t = (pts - a[None, :]) @ ab / ab2
        if kind == "cylinder":
            in_ax = (t >= 0.0) & (t <= 1.0)
            proj = a[None, :] + t[:, None] * ab[None, :]
            return in_ax & (np.sum((pts - proj) ** 2, axis=1) <= r * r)
        tc = np.clip(t, 0.0, 1.0)
        proj = a[None, :] + tc[:, None] * ab[None, :]
        return np.sum((pts - proj) ** 2, axis=1) <= r * r
    if kind == "polygon_prism":
        if "vertices_xy_m" in entry:
            poly = np.asarray(entry["vertices_xy_m"], dtype=np.float64)
            in_z = (
                (pts[:, 2] >= float(entry["z_range_m"][0])) & (pts[:, 2] <= float(entry["z_range_m"][1]))
                if "z_range_m" in entry
                else np.ones(len(pts), dtype=bool)
            )
            return in_z & _point_in_poly_2d(pts[:, 0], pts[:, 1], poly)
        if "vertices_xz_m" in entry:
            poly = np.asarray(entry["vertices_xz_m"], dtype=np.float64)
            in_y = (
                (pts[:, 1] >= float(entry["y_range_m"][0])) & (pts[:, 1] <= float(entry["y_range_m"][1]))
                if "y_range_m" in entry
                else np.ones(len(pts), dtype=bool)
            )
            return in_y & _point_in_poly_2d(pts[:, 0], pts[:, 2], poly)
        if "vertices_yz_m" in entry:
            poly = np.asarray(entry["vertices_yz_m"], dtype=np.float64)
            in_x = (
                (pts[:, 0] >= float(entry["x_range_m"][0])) & (pts[:, 0] <= float(entry["x_range_m"][1]))
                if "x_range_m" in entry
                else np.ones(len(pts), dtype=bool)
            )
            return in_x & _point_in_poly_2d(pts[:, 1], pts[:, 2], poly)
    return np.zeros(len(pts), dtype=bool)


def _entry_mask_with_exclusions(
    pts: np.ndarray,
    entry: dict[str, Any],
    domain_lo: np.ndarray,
    domain_hi: np.ndarray,
) -> np.ndarray:
    mask = _shape_mask_3d(pts, entry, domain_lo, domain_hi)
    exclusions = entry.get("exclusions")
    if isinstance(exclusions, list) and exclusions and np.any(mask):
        idx = np.flatnonzero(mask)
        sub_pts = pts[idx]
        keep = np.ones(len(sub_pts), dtype=bool)
        for exc in exclusions:
            if isinstance(exc, dict):
                keep &= ~_shape_mask_3d(sub_pts, exc, domain_lo, domain_hi)
        mask[idx] = keep
    return mask


def _dilate_marked_leaves(tree: CpuOctreeForest, marked: np.ndarray, buffer_cells: int) -> np.ndarray:
    cur = np.asarray(marked, dtype=bool).copy()
    if buffer_cells <= 0 or not np.any(cur):
        return cur
    dims = np.array([tree.nx * tree.scale, tree.ny * tree.scale, tree.nz * tree.scale], dtype=np.int64)
    directions = [
        (dx, dy, dz)
        for dz in (-1, 0, 1)
        for dy in (-1, 0, 1)
        for dx in (-1, 0, 1)
        if not (dx == 0 and dy == 0 and dz == 0)
    ]
    for _ in range(int(buffer_cells)):
        sel = np.flatnonzero(cur)
        if not sel.size or sel.size == tree.nleaf:
            break
        orig = tree.integer_origin[sel]
        sz = tree.integer_size[sel]
        half = np.maximum(sz // 2, 0)
        nxt = cur.copy()
        for d in directions:
            q = np.empty_like(orig)
            for a in range(3):
                if d[a] < 0:
                    q[:, a] = orig[:, a] - 1
                elif d[a] > 0:
                    q[:, a] = orig[:, a] + sz
                else:
                    q[:, a] = orig[:, a] + half
            valid = (
                (q[:, 0] >= 0) & (q[:, 0] < dims[0])
                & (q[:, 1] >= 0) & (q[:, 1] < dims[1])
                & (q[:, 2] >= 0) & (q[:, 2] < dims[2])
            )
            if not np.any(valid):
                continue
            qv = q[valid]
            ijk_root = qv // tree.scale
            loc = qv % tree.scale
            root_id = ijk_root[:, 0] + tree.nx * (ijk_root[:, 1] + tree.ny * ijk_root[:, 2])
            probe_key = root_id * tree.span + morton_encode_3d(loc, tree.max_level)
            owner = np.searchsorted(tree.key, probe_key, side="right") - 1
            nxt[owner] = True
        cur = nxt
    return cur


def _is_fixed_rigid_box(body: dict[str, Any]) -> bool:
    geom = body.get("geometry") if isinstance(body.get("geometry"), dict) else body
    g_kind = str(geom.get("kind") or geom.get("shape") or "").strip().lower()
    if g_kind not in ("box", "axis_aligned_box"):
        return False
    if body.get("hinge") or body.get("spring") or body.get("free_dofs") or body.get("dynamic"):
        return False
    motion = body.get("motion") if isinstance(body.get("motion"), dict) else {}
    m_kind = str(motion.get("kind") or body.get("motion_kind") or "fixed").strip().lower()
    if m_kind not in ("fixed", "static", "none", ""):
        return False
    vel = _eval_t0_vec3(motion.get("velocity_m_s", [0.0, 0.0, 0.0]))
    omega = _eval_t0_vec3(motion.get("angular_velocity_rad_s", [0.0, 0.0, 0.0]))
    return all(abs(v) <= 1.0e-15 for v in vel) and all(abs(w) <= 1.0e-15 for w in omega)


def _prepare_first_principles_rigid_samplers(
    parameters: dict[str, Any],
    eff_adapt: dict[str, Any],
    *,
    root_dir: Path | None = None,
    input_path: str | None = None,
):
    rigids = [r for r in (parameters.get("rigids") or []) if isinstance(r, dict)]
    if not rigids:
        return []
    skip_fixed_boxes = bool(eff_adapt.get("skip_fixed_rigid_boxes", True))
    time_cfg = parameters.get("time") if isinstance(parameters.get("time"), dict) else {}
    every = max(1, int(eff_adapt.get("every_steps", 5)))
    dt_max = _eval_t0_scalar(time_cfg.get("max_dt_s", time_cfg.get("initial_dt_s", 0.005)), 0.005)
    horizon = max(0.0, every * dt_max)
    samplers = []

    for body in rigids:
        if skip_fixed_boxes and _is_fixed_rigid_box(body):
            continue
        geom = body.get("geometry") if isinstance(body.get("geometry"), dict) else body
        offset = np.asarray(body.get("position_m") or body.get("translation_m") or [0.0, 0.0, 0.0], dtype=np.float64)
        motion = body.get("motion") if isinstance(body.get("motion"), dict) else {}
        vel = np.asarray(_eval_t0_vec3(motion.get("velocity_m_s", [0.0, 0.0, 0.0])), dtype=np.float64)
        disp = vel * horizon
        sweep_neg = np.minimum(0.0, disp)
        sweep_pos = np.maximum(0.0, disp)

        g_kind = str(geom.get("kind") or geom.get("shape") or "").strip().lower()
        if g_kind in ("box", "axis_aligned_box"):
            raw_b = geom.get("bounds_m") or geom.get("bounds")
            if isinstance(raw_b, (list, tuple)) and len(raw_b) == 6:
                blo = np.asarray(raw_b[:3], dtype=np.float64) + offset + sweep_neg
                bhi = np.asarray(raw_b[3:], dtype=np.float64) + offset + sweep_pos

                def _mark_rbox(tree: CpuOctreeForest, _blo=blo, _bhi=bhi) -> np.ndarray:
                    lo, hi = tree.lower_m, tree.lower_m + tree.size_m
                    pad = 1.5 * np.max(tree.size_m, axis=1)
                    outer = np.all((hi >= _blo[None, :] - pad[:, None]) & (lo <= _bhi[None, :] + pad[:, None]), axis=1)
                    inner = np.all((lo >= _blo[None, :] + pad[:, None]) & (hi <= _bhi[None, :] - pad[:, None]), axis=1)
                    return outer & ~inner

                samplers.append(_mark_rbox)
                continue

        mesh_ref = geom.get("file") or geom.get("mesh") or body.get("file")
        if isinstance(mesh_ref, str) and mesh_ref.strip():
            mesh_file = _resolve_rigid_mesh_path(mesh_ref, parameters, root_dir=root_dir, input_path=input_path)
            if mesh_file is not None:
                tris = _read_mesh_triangles(mesh_file)
                if tris is not None and len(tris):
                    scale = float(geom.get("scale", 1.0))
                    v_all = tris.reshape(-1, 3) * scale + offset[None, :]
                    c_all = tris.mean(axis=1) * scale + offset[None, :]
                    e01 = (0.5 * (tris[:, 0] + tris[:, 1])) * scale + offset[None, :]
                    e12 = (0.5 * (tris[:, 1] + tris[:, 2])) * scale + offset[None, :]
                    e20 = (0.5 * (tris[:, 2] + tris[:, 0])) * scale + offset[None, :]
                    raw_pts = np.vstack([
                        v_all[:: max(1, len(v_all) // 3000)],
                        c_all[:: max(1, len(c_all) // 3000)],
                        e01[:: max(1, len(e01) // 2000)],
                        e12[:: max(1, len(e12) // 2000)],
                        e20[:: max(1, len(e20) // 2000)],
                    ])
                    if np.linalg.norm(disp) > 1.0e-12:
                        raw_pts = np.vstack([raw_pts, raw_pts + disp[None, :]])
                    s_lo = raw_pts.min(axis=0)
                    s_hi = raw_pts.max(axis=0)

                    def _mark_rmesh(tree: CpuOctreeForest, _pts=raw_pts, _slo=s_lo, _shi=s_hi) -> np.ndarray:
                        lo, hi = tree.lower_m, tree.lower_m + tree.size_m
                        pad = 1.5 * np.max(tree.size_m, axis=1)
                        broad = np.all((hi >= _slo[None, :] - pad[:, None]) & (lo <= _shi[None, :] + pad[:, None]), axis=1)
                        idx = np.flatnonzero(broad)
                        out = np.zeros(tree.nleaf, dtype=bool)
                        if not idx.size:
                            return out
                        for leaf_i in idx:
                            r = float(pad[leaf_i])
                            c_lo, c_hi = lo[leaf_i], hi[leaf_i]
                            clamped = np.clip(_pts, c_lo[None, :], c_hi[None, :])
                            if np.any(np.sum((_pts - clamped) ** 2, axis=1) <= r * r):
                                out[leaf_i] = True
                        return out

                    samplers.append(_mark_rmesh)
    return samplers


_PROBE_INSET_CORNERS = 0.02 + 0.96 * _CUBE_CORNER_BITS  # (8, 3)
_PROBE_OUTWARD_FACES = np.array(
    [
        [-0.15, 0.50, 0.50],
        [1.15, 0.50, 0.50],
        [0.50, -0.15, 0.50],
        [0.50, 1.15, 0.50],
        [0.50, 0.50, -0.15],
        [0.50, 0.50, 1.15],
    ],
    dtype=np.float64,
)


def _load_distribution_sample_pts(
    entry: dict[str, Any],
    parameters: dict[str, Any],
    domain_lo: np.ndarray,
    domain_hi: np.ndarray,
    *,
    root_dir: Path | None = None,
    input_path: str | None = None,
) -> np.ndarray | None:
    file_ref = entry.get("file")
    if not isinstance(file_ref, str) or not file_ref.strip():
        return None
    resolved = _resolve_rigid_mesh_path(file_ref, parameters, root_dir=root_dir, input_path=input_path)
    if resolved is None or resolved.suffix.lower() != ".npz":
        return None
    try:
        with np.load(resolved, allow_pickle=False) as data:
            for key in ("positions", "positions_m", "coordinates", "points", "x"):
                if key in data.files:
                    arr = np.asarray(data[key], dtype=np.float64)
                    if arr.ndim == 2 and arr.shape[1] == 3 and len(arr) > 0:
                        if "domain_origin_m" in data.files:
                            arr = arr + np.asarray(data["domain_origin_m"], dtype=np.float64).reshape(1, 3)
                        elif np.any(domain_lo != 0.0):
                            eps = 1.0e-9 * max(float(np.max(domain_hi - domain_lo)), 1.0)
                            world_ok = bool(np.all(arr >= domain_lo[None, :] - eps) and np.all(arr <= domain_hi[None, :] + eps))
                            loc_arr = arr + domain_lo[None, :]
                            loc_ok = bool(np.all(loc_arr >= domain_lo[None, :] - eps) and np.all(loc_arr <= domain_hi[None, :] + eps))
                            if loc_ok and not world_ok:
                                arr = loc_arr
                        stride = max(1, len(arr) // 12000)
                        return arr[::stride]
    except Exception:
        return None
    return None


def _bootstrap_first_principles_t0(
    live_tree: CpuOctreeForest,
    parameters: dict[str, Any],
    eff_adapt: dict[str, Any],
    domain_lo: np.ndarray,
    domain_hi: np.ndarray,
    *,
    root_dir: Path | None = None,
    input_path: str | None = None,
) -> None:
    """Dimensionless t=0 interface/contact bootstrap matching solver ``OctreeFirstPrinciplesAMR``."""
    max_level = live_tree.max_level
    buffer_cells = max(0, int(eff_adapt.get("buffer_cells", 1)))
    max_leaves = max(live_tree.nroot, int(eff_adapt.get("max_leaves", 650_000)))
    raw_budget = max(live_tree.nroot, int(max_leaves / 1.85))
    eps_wall = 1.0e-6 * max(float(np.max(domain_hi - domain_lo)), 1.0e-12)

    fluid_slabs = _fluid_free_surface_slabs(parameters, domain_lo, domain_hi)
    rigid_samplers = _prepare_first_principles_rigid_samplers(
        parameters, eff_adapt, root_dir=root_dir, input_path=input_path
    )
    solid_entries = _collect_phase_entries(parameters, "mpm")
    fluid_entries = _collect_phase_entries(parameters, "fluid")
    analytical_solid = [e for e in solid_entries if e.get("kind") != "distribution"]
    analytical_fluid = [e for e in fluid_entries if e.get("kind") != "distribution"]
    dist_clouds = [
        pts
        for e in (*solid_entries, *fluid_entries)
        if e.get("kind") == "distribution"
        for pts in (_load_distribution_sample_pts(e, parameters, domain_lo, domain_hi, root_dir=root_dir, input_path=input_path),)
        if pts is not None and len(pts) > 0
    ]
    root_cell_sizes = [float(np.mean(live_tree.widths_m[a])) for a in ("x", "y", "z")]

    for depth in range(max_level):
        eligible = live_tree.level == depth
        if not np.any(eligible):
            continue
        nleaf = live_tree.nleaf
        lo = live_tree.lower_m
        sz = live_tree.size_m
        hi = lo + sz
        h_max = np.max(sz, axis=1)

        m_rigid = np.zeros(nleaf, dtype=bool)
        for sampler in rigid_samplers:
            m_rigid |= sampler(live_tree)

        m_port = mark_octree_port_leaves(
            lo,
            sz,
            live_tree.level,
            depth,
            max_level,
            parameters,
            domain_lo,
            domain_hi,
            root_cell_sizes,
        )

        m_fluid_surf = np.zeros(nleaf, dtype=bool)
        for s_lo, s_hi in fluid_slabs:
            band = 1.25 * h_max
            m_fluid_surf |= np.all(
                (hi >= s_lo[None, :] - band[:, None]) & (lo <= s_hi[None, :] + band[:, None]),
                axis=1,
            )

        m_interface = np.zeros(nleaf, dtype=bool)
        if analytical_solid or analytical_fluid:
            # 1 + 8 + 6 = 15 dimensionless probes per leaf (center, inset corners, outward neighbor face probes)
            rel_offsets = np.vstack([
                np.array([[0.5, 0.5, 0.5]], dtype=np.float64),
                _PROBE_INSET_CORNERS,
                _PROBE_OUTWARD_FACES,
            ])  # (15, 3)
            probes = lo[:, None, :] + sz[:, None, :] * rel_offsets[None, :, :]  # (nleaf, 15, 3)
            flat_probes = probes.reshape(-1, 3)
            face_probes = probes[:, 9:, :]  # (nleaf, 6, 3)
            face_in_domain = np.all(
                (face_probes >= domain_lo[None, None, :] + eps_wall)
                & (face_probes <= domain_hi[None, None, :] - eps_wall),
                axis=2,
            )  # (nleaf, 6)

            solid_occ = np.zeros((nleaf, 15), dtype=bool)
            region_owner = np.full((nleaf, 15), -1, dtype=np.int32)
            for r_idx, s_entry in enumerate(analytical_solid):
                in_reg = _entry_mask_with_exclusions(flat_probes, s_entry, domain_lo, domain_hi).reshape(nleaf, 15)
                solid_occ |= in_reg
                region_owner = np.where(in_reg, r_idx, region_owner)

            if analytical_solid:
                inner_cnt = np.sum(solid_occ[:, :9], axis=1)
                partial_cut = (inner_cnt > 0) & (inner_cnt < 9)
                center_in = solid_occ[:, 0]
                # Grid-aligned free surface or interior step (away from outer domain walls)
                face_diff = (solid_occ[:, 9:] != center_in[:, None]) & face_in_domain
                aligned_free = np.any(face_diff, axis=1)
                m_interface |= partial_cut | aligned_free

                if len(analytical_solid) > 1:
                    valid_owner = np.where(
                        np.hstack([np.ones((nleaf, 9), dtype=bool), face_in_domain]) & (region_owner >= 0),
                        region_owner,
                        -1,
                    )
                    max_reg = np.max(valid_owner, axis=1)
                    min_pos_reg = np.min(np.where(valid_owner >= 0, valid_owner, 1_000_000), axis=1)
                    m_interface |= (max_reg >= 0) & (min_pos_reg < max_reg)

            if analytical_fluid and analytical_solid:
                fluid_occ = np.zeros((nleaf, 15), dtype=bool)
                for f_entry in analytical_fluid:
                    fluid_occ |= _entry_mask_with_exclusions(flat_probes, f_entry, domain_lo, domain_hi).reshape(nleaf, 15)
                m_interface |= np.any(solid_occ, axis=1) & np.any(fluid_occ, axis=1)

        for cloud in dist_clouds:
            in_leaf = np.zeros(nleaf, dtype=bool)
            ijk_root = np.clip(
                np.array([np.searchsorted(live_tree.axes_m[a], cloud[:, i], side="right") - 1 for i, a in enumerate(("x", "y", "z"))]).T,
                0,
                [live_tree.nx - 1, live_tree.ny - 1, live_tree.nz - 1],
            )
            rel = np.empty_like(cloud)
            for i, a in enumerate(("x", "y", "z")):
                idx_a = ijk_root[:, i]
                rel[:, i] = (cloud[:, i] - live_tree.axes_m[a][idx_a]) / np.maximum(live_tree.widths_m[a][idx_a], 1.0e-30)
            loc = np.clip((rel * live_tree.scale).astype(np.int64), 0, live_tree.scale - 1)
            r_id = ijk_root[:, 0] + live_tree.nx * (ijk_root[:, 1] + live_tree.ny * ijk_root[:, 2])
            p_key = r_id * live_tree.span + morton_encode_3d(loc, max_level)
            owners = np.clip(np.searchsorted(live_tree.key, p_key, side="right") - 1, 0, nleaf - 1)
            in_leaf[owners] = True
            if np.any(in_leaf) and not np.all(in_leaf):
                dilated_occ = _dilate_marked_leaves(live_tree, in_leaf, 1)
                boundary_ring = dilated_occ & ~in_leaf
                inner_boundary = in_leaf & _dilate_marked_leaves(live_tree, ~in_leaf, 1)
                # Exclude leaves whose only empty neighbors are outside domain walls
                away_from_all_walls = np.any(
                    (lo > domain_lo[None, :] + eps_wall) & (hi < domain_hi[None, :] - eps_wall),
                    axis=1,
                )
                m_interface |= (boundary_ring | inner_boundary) & away_from_all_walls

        raw_mark = (m_rigid | m_port | m_fluid_surf | m_interface) & eligible
        if not np.any(raw_mark):
            break
        marked = _dilate_marked_leaves(live_tree, raw_mark, buffer_cells) & (live_tree.level < max_level)
        n_split = int(np.count_nonzero(marked))
        if n_split == 0:
            break
        if live_tree.nleaf + 7 * n_split > raw_budget:
            avail_splits = max(0, (raw_budget - live_tree.nleaf) // 7)
            if avail_splits <= 0:
                break
            priority = np.where(m_rigid | m_port, 0, np.where(m_fluid_surf, 1, np.where(raw_mark, 2, 3)))
            cand_idx = np.flatnonzero(marked)
            chosen = cand_idx[np.argsort(priority[cand_idx], kind="stable")[:avail_splits]]
            marked = np.zeros(nleaf, dtype=bool)
            marked[chosen] = True
        if not live_tree.refine(marked):
            break


def _initial_solid_particle_regions(
    parameters: dict[str, Any],
    domain_lo: np.ndarray,
    domain_hi: np.ndarray,
    max_level: int,
    *,
    root_dir: Path | None = None,
    input_path: str | None = None,
) -> list[dict[str, Any]]:
    """Build initial t=0 solid_particles regions when thresholds permit initial refinement."""
    grid = parameters.get("grid") or {}
    adapt = effective_octree_adapt(grid)
    if adapt is None:
        return []
    sp = adapt.get("solid_particles")
    if not isinstance(sp, dict) or sp.get("enabled") is False:
        return []
    min_spd = _eval_t0_scalar(sp.get("min_speed_m_s", 0.0), 0.0)
    min_ep = _eval_t0_scalar(sp.get("min_plastic_strain", 0.0), 0.0)
    if min_ep > 0.0:
        return []
    if min_spd > 0.0 and _max_phase_t0_speed(parameters, "mpm") < min_spd:
        return []
    target_level = min(int(sp.get("level", max_level)), max_level)
    if target_level < 1:
        return []
    win_bounds = sp.get("bounds_m") if isinstance(sp.get("bounds_m"), (list, tuple)) and len(sp.get("bounds_m")) == 6 else None
    win_cyl = sp.get("cylinder") if isinstance(sp.get("cylinder"), dict) else None
    out: list[dict[str, Any]] = []
    for entry in _collect_phase_entries(parameters, "mpm"):
        b = _entry_aabb(entry, domain_lo, domain_hi)
        if b is None:
            ref_b = entry.get("reference_bounds_m")
            if isinstance(ref_b, (list, tuple)) and len(ref_b) == 6:
                b = np.asarray(ref_b, dtype=np.float64)
            elif entry.get("kind") == "distribution":
                pts = _load_distribution_sample_pts(
                    entry, parameters, domain_lo, domain_hi, root_dir=root_dir, input_path=input_path
                )
                if pts is not None and len(pts) > 0:
                    b = np.array([*pts.min(axis=0).tolist(), *pts.max(axis=0).tolist()], dtype=np.float64)
        if b is None or b.size != 6:
            continue
        box = [float(v) for v in b]
        if win_bounds is not None:
            clipped = _clip_bounds_m(box, win_bounds)
            if clipped is None:
                continue
            box = clipped
        reg: dict[str, Any] = {"level": target_level, "bounds_m": box}
        if win_cyl is not None:
            reg["_clip_cylinder"] = win_cyl
        out.append(reg)
    return out


_WALL_PLANE_TO_AXIS_SIDE: dict[str, tuple[int, int]] = {
    "x_min": (0, 0), "xmin": (0, 0),
    "x_max": (0, 1), "xmax": (0, 1),
    "y_min": (1, 0), "ymin": (1, 0),
    "y_max": (1, 1), "ymax": (1, 1),
    "z_min": (2, 0), "zmin": (2, 0),
    "z_max": (2, 1), "zmax": (2, 1),
}


def build_octree_from_unified_spec(
    grid_spec: dict[str, Any],
    parameters: dict[str, Any] | None = None,
    *,
    rigid_meshes=None,
    warnings=None,
    root_dir: Path | None = None,
    input_path: str | None = None,
) -> tuple[CpuOctreeForest, CpuOctreeForest | None]:
    """Construct the initial 2:1-balanced live octree and optional particle seed_tree."""
    params = dict(parameters) if isinstance(parameters, dict) else {"grid": grid_spec}
    if "grid" not in params:
        params["grid"] = grid_spec
    _check_auto_amr_mode_forbidden(grid_spec.get("adapt") if isinstance(grid_spec, dict) else None)
    axes_m = resolve_root_axes_m(grid_spec)
    max_level = _parse_octree_max_level(grid_spec.get("max_level", 1))
    if max_level == 0:
        return CpuOctreeForest(axes_m, 0), None
    domain_lo = np.array([axes_m["x"][0], axes_m["y"][0], axes_m["z"][0]], dtype=np.float64)
    domain_hi = np.array([axes_m["x"][-1], axes_m["y"][-1], axes_m["z"][-1]], dtype=np.float64)

    eff_adapt = effective_octree_adapt(grid_spec)
    raw_adapt = grid_spec.get("adapt")

    regions: list[dict[str, Any]] = []
    raw_ref = grid_spec.get("refinement")
    if isinstance(raw_ref, list) and raw_ref:
        regions.extend(r for r in raw_ref if isinstance(r, dict))
    elif isinstance(raw_adapt, dict) and isinstance(raw_adapt.get("refinement"), list):
        regions.extend(r for r in raw_adapt["refinement"] if isinstance(r, dict))
    regions.extend(_tip_regions_t0(params))
    regions.extend(_initial_surface_plane_regions(params, domain_lo, domain_hi, max_level))
    regions.extend(
        _initial_solid_particle_regions(params, domain_lo, domain_hi, max_level, root_dir=root_dir, input_path=input_path)
    )

    rigid_marker = _rigid_surface_marker_t0(
        params,
        root_dir=root_dir,
        input_path=input_path,
        rigid_meshes=rigid_meshes,
        warnings=warnings if warnings is not None else [],
        domain_lo=domain_lo,
        domain_hi=domain_hi,
    )
    wall_layers = eff_adapt.get("wall_layers") if isinstance(eff_adapt, dict) else None
    wall_count = int(wall_layers) if isinstance(wall_layers, int) and not isinstance(wall_layers, bool) else 0
    wall_level = min(int(eff_adapt.get("wall_level", max_level)), max_level) if isinstance(eff_adapt, dict) else 0
    raw_wall_planes = eff_adapt.get("wall_planes") if isinstance(eff_adapt, dict) else None
    active_wall_faces: list[tuple[int, int]] | None = None
    if isinstance(raw_wall_planes, list) and raw_wall_planes:
        parsed_faces = [
            _WALL_PLANE_TO_AXIS_SIDE[str(p).strip().lower()]
            for p in raw_wall_planes
            if str(p).strip().lower() in _WALL_PLANE_TO_AXIS_SIDE
        ]
        if parsed_faces:
            active_wall_faces = parsed_faces

    live_tree = CpuOctreeForest(axes_m, max_level)
    explicit_port_refine = eff_adapt is not None
    root_cell_sizes = [float(np.mean(live_tree.widths_m[a])) for a in ("x", "y", "z")]
    for depth in range(max_level):
        marked = _fixed_region_marks(live_tree, depth, regions)
        if rigid_marker is not None:
            marked |= rigid_marker(live_tree, depth)
        if explicit_port_refine:
            marked |= mark_octree_port_leaves(
                live_tree.lower_m,
                live_tree.size_m,
                live_tree.level,
                depth,
                max_level,
                params,
                domain_lo,
                domain_hi,
                root_cell_sizes,
            )
        if wall_count > 0 and depth < wall_level:
            lo, hi, sz = live_tree.lower_m, live_tree.lower_m + live_tree.size_m, live_tree.size_m
            near_wall = np.zeros(live_tree.nleaf, dtype=bool)
            if active_wall_faces is not None:
                for a, side in active_wall_faces:
                    band = wall_count * sz[:, a] + 1.0e-12
                    if side == 0:
                        near_wall |= lo[:, a] <= domain_lo[a] + band
                    else:
                        near_wall |= hi[:, a] >= domain_hi[a] - band
            else:
                for a in range(3):
                    band = wall_count * sz[:, a] + 1.0e-12
                    near_wall |= (lo[:, a] <= domain_lo[a] + band) | (hi[:, a] >= domain_hi[a] - band)
            marked |= near_wall
        if not live_tree.refine(marked):
            break

    live_tree.balance()

    part_ref = grid_spec.get("particle_refinement")
    seed_tree: CpuOctreeForest | None = None
    if isinstance(part_ref, list) and part_ref:
        seed_candidate = CpuOctreeForest(axes_m, max_level, keys=live_tree.key, levels=live_tree.level)
        changed = False
        valid_part_ref = [r for r in part_ref if isinstance(r, dict)]
        for depth in range(max_level):
            marked = (seed_candidate.level == depth) & _fixed_region_marks(seed_candidate, depth, valid_part_ref)
            changed |= seed_candidate.refine(marked)
        if changed:
            seed_candidate.balance()
            seed_tree = seed_candidate
        else:
            seed_tree = live_tree

    return live_tree, seed_tree


def octree_leaf_wireframe(
    leaf_lower_m: np.ndarray,
    leaf_size_m: np.ndarray,
    *,
    max_edges: int | None = None,
) -> tuple[np.ndarray, np.ndarray, int]:
    """Deduplicate axis-aligned leaf boxes into unique 3D wireframe points and edges."""
    lower = np.asarray(leaf_lower_m, dtype=np.float64)
    size = np.asarray(leaf_size_m, dtype=np.float64)
    if lower.ndim != 2 or lower.shape[1] != 3 or size.shape != lower.shape or len(lower) == 0:
        return np.empty((0, 3), dtype=np.float64), np.empty((0, 2), dtype=np.int64), 0

    corners = lower[:, None, :] + size[:, None, :] * _CUBE_CORNER_BITS[None, :, :]
    flat_corners = corners.reshape(-1, 3)

    positive_sizes = size[size > 0.0]
    min_h = float(positive_sizes.min()) if positive_sizes.size else 1.0
    q_step = max(min_h * 1.0e-5, 1.0e-12)
    origin_ref = flat_corners.min(axis=0)
    quantized = np.rint((flat_corners - origin_ref[None, :]) / q_step).astype(np.int64)

    row_dtype = np.dtype([("x", np.int64), ("y", np.int64), ("z", np.int64)])
    q_struct = np.ascontiguousarray(quantized).view(row_dtype).ravel()
    _, first_idx, inverse = np.unique(q_struct, return_index=True, return_inverse=True)
    points_m = flat_corners[first_idx]
    corner_vid = inverse.reshape(len(lower), 8)

    raw_edges = corner_vid[:, _CUBE_EDGES].reshape(-1, 2)
    u = np.minimum(raw_edges[:, 0], raw_edges[:, 1])
    v = np.maximum(raw_edges[:, 0], raw_edges[:, 1])
    non_degenerate = u != v
    u, v = u[non_degenerate], v[non_degenerate]
    if not u.size:
        return points_m, np.empty((0, 2), dtype=np.int64), 0

    edge_dtype = np.dtype([("u", np.int64), ("v", np.int64)])
    uv = np.column_stack((u, v))
    uv_struct = np.ascontiguousarray(uv).view(edge_dtype).ravel()
    _, edge_first = np.unique(uv_struct, return_index=True)
    edges = uv[np.sort(edge_first)].astype(np.int64, copy=False)
    total_edges = int(len(edges))

    if max_edges is not None and total_edges > int(max_edges):
        budget = max(0, int(max_edges))
        if budget == 0:
            return np.empty((0, 3), dtype=np.float64), np.empty((0, 2), dtype=np.int64), total_edges
        p0 = points_m[edges[:, 0]]
        p1 = points_m[edges[:, 1]]
        dom_lo = points_m.min(axis=0)
        dom_hi = points_m.max(axis=0)
        tol = q_step * 4.0
        on_boundary = np.any(
            (np.abs(p0 - dom_lo[None, :]) <= tol) & (np.abs(p1 - dom_lo[None, :]) <= tol)
            | (np.abs(p0 - dom_hi[None, :]) <= tol) & (np.abs(p1 - dom_hi[None, :]) <= tol),
            axis=1,
        )
        lengths = np.linalg.norm(p1 - p0, axis=1)
        priority = np.lexsort((lengths, ~on_boundary))
        chosen = np.sort(priority[:budget])
        edges = edges[chosen]
        used_nodes = np.unique(edges.ravel())
        points_m = points_m[used_nodes]
        edges = np.searchsorted(used_nodes, edges).astype(np.int64)

    return points_m, edges, total_edges


def pack_octree_leaf_boxes_f32(
    leaf_lower_m: np.ndarray,
    leaf_size_m: np.ndarray,
) -> np.ndarray:
    """Pack 100% of octree leaf boxes into contiguous little-endian <f4 (N_leaf, 6) [lx, ly, lz, sx, sy, sz] in meters."""
    from .resources import check_allocation

    lo = np.asarray(leaf_lower_m, dtype="<f4")
    sz = np.asarray(leaf_size_m, dtype="<f4")
    if lo.size == 0 and sz.size == 0:
        return np.empty((0, 6), dtype="<f4")
    if lo.ndim != 2 or lo.shape[1] != 3 or sz.shape != lo.shape:
        raise ValueError("leaf_lower_m 与 leaf_size_m 必须为形状一致的 (N, 3) 数组。")
    n_leaf = int(lo.shape[0])
    check_allocation(n_leaf * 6 * 4)
    boxes = np.empty((n_leaf, 6), dtype="<f4")
    boxes[:, :3] = lo
    boxes[:, 3:] = sz
    return np.ascontiguousarray(boxes, dtype="<f4")


def pack_axes_leaf_boxes_f32(
    axes_x_m: np.ndarray,
    axes_y_m: np.ndarray,
    axes_z_m: np.ndarray,
) -> np.ndarray:
    """Pack zero-level degenerate uniform/orthogonal grid cells into contiguous <f4 (N_cells, 6) [lx, ly, lz, sx, sy, sz] in meters."""
    from .resources import check_allocation

    x = np.asarray(axes_x_m, dtype="<f4").ravel()
    y = np.asarray(axes_y_m, dtype="<f4").ravel()
    z = np.asarray(axes_z_m, dtype="<f4").ravel()
    if x.size < 2 or y.size < 2 or z.size < 2:
        return np.empty((0, 6), dtype="<f4")
    lx, dx = x[:-1], x[1:] - x[:-1]
    ly, dy = y[:-1], y[1:] - y[:-1]
    lz, dz = z[:-1], z[1:] - z[:-1]
    nx, ny, nz = int(lx.size), int(ly.size), int(lz.size)
    n_cells = nx * ny * nz
    check_allocation(n_cells * 6 * 4)
    out = np.empty((nx, ny, nz, 6), dtype="<f4")
    out[..., 0] = lx[:, None, None]
    out[..., 1] = ly[None, :, None]
    out[..., 2] = lz[None, None, :]
    out[..., 3] = dx[:, None, None]
    out[..., 4] = dy[None, :, None]
    out[..., 5] = dz[None, None, :]
    return np.ascontiguousarray(out.reshape(n_cells, 6), dtype="<f4")


def octree_leaf_boxes_digest(leaf_boxes_m: np.ndarray) -> str:
    """Compute stable 16-hex SHA-256 digest matching (leaf_lower_m <f4, leaf_size_m <f4) topology digest."""
    import hashlib

    boxes = np.asarray(leaf_boxes_m, dtype="<f4")
    if boxes.ndim != 2 or boxes.shape[1] != 6:
        raise ValueError("leaf_boxes_m 必须为 (N, 6) 数组。")
    digest = hashlib.sha256()
    digest.update(np.ascontiguousarray(boxes[:, :3], dtype="<f4").tobytes())
    digest.update(np.ascontiguousarray(boxes[:, 3:], dtype="<f4").tobytes())
    return digest.hexdigest()[:16]


def phase_seed_mode(parameters, phase):
    """Match native geometry preparation without importing the solver in an offline host."""
    grid = parameters["grid"]
    spec = parameters[phase]
    initial = spec.get("initial") or {}
    if grid.get("particle_refinement"):
        return "aligned"
    if phase == "fluid":
        # Native boxes keep their geometry when a velocity is evaluated at t=0.
        if spec.get("regions"):
            return "aligned" if (grid.get("_raw_kind") or grid.get("kind")) == "octree" else "center"
    else:
        material = str((spec.get("material") or {}).get("model", "")).strip().lower()
        geo = ((parameters.get("loads") or {}).get("geostatic") or {}).get("enable")
        if (spec.get("regions") or initial.get("exclusions") or initial.get("velocity_m_s") is not None
                or initial.get("initial_stress_pa") is not None
                or (geo and material not in ("modified_cam_clay", "mcc", "drucker_prager", "dp"))):
            return "aligned"
    return "clip"


def validate_fluid_boxes(boxes, lengths):
    """Mirror the native positive-volume test for the main box and all extras."""
    tolerance = 1.e-12 * max(1., float(max(lengths)))
    bounds = np.asarray(boxes, dtype=np.float64)
    if (bounds.ndim != 2 or bounds.shape[1] != 6 or not np.isfinite(bounds).all()
            or np.any(bounds[:, :3] >= bounds[:, 3:])):
        raise ValueError("初始液体盒边界无效。")
    for i, box in enumerate(bounds):
        other = bounds[:i]
        overlap = np.minimum(box[3:], other[:, 3:]) - np.maximum(box[:3], other[:, :3])
        if np.any(np.all(overlap > tolerance, axis=1)):
            raise ValueError("初始液体盒不能重叠。")


def uses_native_box_chunks(data):
    """Only a known static root grid can reproduce the native mesh exactly."""
    grid = data["grid"]
    fluid = data.get("fluid") or {}
    initial = fluid.get("initial") or {}
    if (fluid.get("regions") or initial.get("kind") != "box"
            or grid.get("refinement") or grid.get("particle_refinement")
            or phase_seed_mode(data, "fluid") != "clip"):
        return False
    if grid.get("max_level", 0) == 0:
        return True
    adapt = grid.get("adapt", True)
    return adapt is None or adapt is False or (isinstance(adapt, dict) and adapt.get("enabled") is False)


def aligned_particle_planes(planes, lo, hi) -> np.ndarray:
    """Clip sorted unique planes to the material interval, absorbing thin ends."""
    planes = np.array(planes, dtype=np.float64, copy=True)
    candidates = []
    for end, j in ((lo, np.searchsorted(planes, lo, side="left")),
                   (hi, np.searchsorted(planes, hi, side="right") - 1)):
        if 0 < j < len(planes) - 1 and lo < planes[j] < hi:
            gap = abs(planes[j] - end)
            if gap < .5 * min(planes[j] - planes[j - 1], planes[j + 1] - planes[j]):
                candidates.append((gap, j, end))
    used = set()
    for _, j, end in sorted(candidates):
        if j not in used:
            planes[j] = end
            used.add(j)
    return np.clip(planes, lo, hi, out=planes)


class _NativeBoxAxis:
    """One-dimensional view of the exact level-zero mesh and box intersection with thin-end alignment."""

    def __init__(self, grid, dim, npp, bounds):
        if isinstance(npp, bool) or not isinstance(npp, (int, np.integer)) or npp <= 0:
            raise ValueError("粒子分批上限和三轴细分数必须为正数。")
        self.npp = int(npp)
        self.low, self.high = float(bounds[dim]), float(bounds[dim + 3])
        if "axes_m" in grid:
            world = np.asarray(grid["axes_m"]["xyz"[dim]], dtype=np.float64)
            self.origin = float(world[0])
            self.edges = world - self.origin
            self.cells = len(world) - 1
            self.length = float(self.edges[-1])
        else:
            self.origin = float(grid.get("origin_m", (0., 0., 0.))[dim])
            self.cells = int(grid["cells"][dim])
            self.length = float(grid["lengths_m"][dim])
            self.edges = None
            self.pitch = self.length / self.cells
        self.total_sub = self.cells * self.npp
        dom_lo = float(self._plane(0))
        dom_hi = float(self._plane(self.total_sub))
        self.lo_clip = max(dom_lo, self.low)
        self.hi_clip = min(dom_hi, self.high)
        self._overrides: dict[int, float] = {}
        if self.hi_clip - self.lo_clip <= 2.e-15 * self.length:
            self._k_min = 0
            self._k_max = 0
            self.first = 0
            self.count = 0
        else:
            planes = range(self.total_sub + 1)
            k_start = max(0, bisect_right(planes, self.lo_clip, key=self._plane) - 1)
            k_stop = min(self.total_sub, bisect_left(planes, self.hi_clip, key=self._plane))
            idx = sorted(
                set(range(max(0, k_start - 1), min(self.total_sub + 1, k_start + 3)))
                | set(range(max(0, k_stop - 2), min(self.total_sub + 1, k_stop + 2)))
            )
            local_p = np.array([self._plane(k) for k in idx], dtype=np.float64)
            aligned_p = aligned_particle_planes(local_p, self.lo_clip, self.hi_clip)
            for k, p_new, p_old in zip(idx, aligned_p, local_p):
                if p_new != p_old:
                    self._overrides[k] = float(p_new)
            self._k_min = idx[int(np.searchsorted(aligned_p, self.lo_clip, side="right")) - 1]
            self._k_max = idx[int(np.searchsorted(aligned_p, self.hi_clip, side="left"))]
            if self._k_max <= self._k_min:
                self.first = 0
                self.count = 0
            else:
                self.first = self._k_min // self.npp
                last_root = (self._k_max - 1) // self.npp
                self.count = max(0, min(self.cells, last_root + 1) - self.first)

    def _node(self, j):
        if self.edges is not None:
            return self.edges[j]
        return np.where(j == self.cells, self.length, j * self.pitch)

    def _plane(self, k):
        j = np.minimum(k // self.npp, self.cells - 1)
        s = k - j * self.npp
        local = self._node(j)
        size = self._node(j + 1) - local
        lower = local + self.origin
        delta = size / self.npp
        return np.where(s == self.npp, lower + size, lower + delta * s)

    def _aligned_plane(self, k):
        vals = np.asarray(self._plane(k), dtype=np.float64)
        if self._overrides:
            vals = vals.copy()
            for idx_k, p_val in self._overrides.items():
                vals = np.where(k == idx_k, p_val, vals)
        return np.clip(vals, self.lo_clip, self.hi_clip)

    def samples(self, root, sub):
        j = root + self.first
        k = j * self.npp + sub
        a = self._aligned_plane(k)
        b = self._aligned_plane(k + 1)
        width = b - a
        active = (k >= self._k_min) & (k < self._k_max) & (width > 2.e-15 * self.length)
        return a + .5 * width, width, active


def native_box_chunks(grid, npp, bounds, *, chunk_size=32768, max_candidates=None):
    """Clip FP64 slots on a static native liquid mesh, in native particle order."""
    from .resources import check_allocation

    box = np.asarray(bounds, dtype=np.float64)
    if box.shape != (6,) or not np.isfinite(box).all() or np.any(box[:3] >= box[3:]):
        raise ValueError("初始液体盒边界无效。")
    if len(npp) != 3 or any(isinstance(v, bool) or not isinstance(v, (int, np.integer)) or v <= 0
                            for v in (*npp, chunk_size)):
        raise ValueError("粒子分批上限和三轴细分数必须为正数。")
    axes = [_NativeBoxAxis(grid, i, npp[i], box) for i in range(3)]
    if any(axis.count == 0 for axis in axes):
        return

    per_cell = math.prod(axis.npp for axis in axes)
    count = math.prod(axis.count for axis in axes) * per_cell
    if max_candidates is not None:
        if count > max_candidates:
            raise OverflowError("候选粒子数量超出单次预览上限。")
        check_allocation(count * 3 * 8)
    for start in range(0, count, int(chunk_size)):
        indices = np.arange(start, min(start + int(chunk_size), count), dtype=np.int64)
        roots, sub = np.divmod(indices, per_cell)
        centres = np.empty((len(indices), 3), dtype=np.float64)
        widths = np.empty_like(centres)
        keep = np.ones(len(indices), dtype=bool)
        stride = per_cell
        for dim, axis in enumerate(axes):
            roots, cell = np.divmod(roots, axis.count)
            stride //= axis.npp
            q, sub = np.divmod(sub, stride)
            centres[:, dim], widths[:, dim], active = axis.samples(cell, q)
            keep &= active
        if np.any(keep):
            yield centres[keep], widths[keep]


def center_axis_lattice(axis, npp, low, high, *, length=None):
    """World-space centres and full pitches on the original fluid root cells."""
    edges = np.asarray(axis, dtype=np.float64)
    low = max(low, edges[0])
    high = min(high, edges[-1])
    if low >= high:
        return np.empty(0), np.empty(0)
    # The inclusive endpoint tolerance belongs to the v1.1 region selector.
    lo, hi = low - 1.e-12, high + 1.e-12
    start = max(0, int(np.searchsorted(edges, lo, side="left")) - 1)
    stop = min(len(edges) - 1, int(np.searchsorted(edges, hi, side="right")))
    # Only an original uniform grid has a declared length. Subtracting
    # translated endpoints can lose precision even on a regular grid.
    if length is not None:
        pitch = length / (len(edges) - 1) / npp
        centers = edges[0] + (np.arange(start * npp, stop * npp, dtype=np.float64) + .5) * pitch
        widths = np.full_like(centers, pitch)
    else:
        widths = np.diff(edges[start:stop + 1]) / npp
        offsets = np.arange(npp, dtype=np.float64) + .5
        centers = (edges[start:stop, None] + widths[:, None] * offsets).ravel()
        widths = np.repeat(widths, npp)
    keep = (centers >= lo) & (centers <= hi)
    return centers[keep], widths[keep]


def _align_faces(planes, edges, count, coordinate, low, high):
    """Move only a shared interior plane closer than half either adjacent pitch.

    Search the 1D projection of *all* leaves, including neighbours outside the
    material. Integer slots keep coincident faces identical across graded seams.
    """
    last = (len(edges) - 1) * count

    def at(index):
        cell, slot = divmod(index, count)
        key = edges[cell] * count
        if slot:
            key += slot * (edges[cell + 1] - edges[cell])
        return coordinate(key)

    ranks = range(last + 1)
    first = bisect_left(ranks, low, key=at)
    final = bisect_right(ranks, high, key=at) - 1
    changes = {}
    for rank, face in ((first, low), (final, high)):
        if 0 < rank < last:
            x = at(rank)
            gap = abs(x - face)
            if low < x < high and 2 * gap < min(x - at(rank-1), at(rank+1) - x):
                # Both faces can compete for the same interior plane.
                changes[x] = min(changes.get(x, (math.inf, face)), (gap, face))
    for x, (_, face) in changes.items():
        planes[planes == x] = face


def particle_axis_centres(axis, low, high, count, mode, phase, *, tree=None, axis_index=0, leaves=None, length=None):
    """Return world-space slot centres and their inclusion mask."""
    if mode == "center" and tree is None:
        centers, _ = center_axis_lattice(axis, count, low, high, length=length)
        return centers, np.ones(centers.shape, dtype=bool)
    origin = float(axis[0])
    nodes = axis - origin
    liquid_clip = mode == "clip" and phase == "fluid"
    world_low, world_high = float(low), float(high)
    low, high = np.clip([world_low - origin, world_high - origin], 0., nodes[-1])
    if tree is None:
        start = np.flatnonzero((nodes[:-1] < high) & (nodes[1:] > low))
        widths = 1
        scale = 1
    else:
        start = tree.integer_origin[leaves, axis_index]
        widths = tree.integer_size[leaves, None]
        scale = tree.scale
    stride = scale * count
    spans = np.diff(nodes)
    keys = start[:, None] * count + widths * np.arange(count + 1)

    if liquid_clip:
        dom_hi_w = float((nodes[-2] + origin) + spans[-1])
        lo_w = max(origin, world_low)
        hi_w = min(dom_hi_w, world_high)

        def coordinate_w(key):
            cell = np.minimum(key // stride, len(spans) - 1)
            if np.isscalar(key) and key == len(spans) * stride:
                return dom_hi_w
            return (nodes[cell] + origin) + spans[cell] * ((key - cell * stride) / stride)

        planes = coordinate_w(keys)
        planes[keys == len(spans) * stride] = dom_hi_w
        if hi_w - lo_w <= 2.e-15 * float(nodes[-1]):
            empty_c = np.empty((planes.shape[0], count), dtype=np.float64)
            return empty_c, np.zeros((planes.shape[0], count), dtype=bool)
        edges = range(len(nodes)) if tree is None else np.unique(np.append(tree.integer_origin[:, axis_index], len(spans) * scale))
        _align_faces(planes, edges, count, coordinate_w, lo_w, hi_w)
        np.clip(planes, lo_w, hi_w, out=planes)
        left = planes[:, :-1]
        pitch = np.diff(planes)
        centres = left + .5 * pitch
        valid = pitch > 2.e-15 * float(nodes[-1])
        return centres, valid

    def coordinate(key):
        cell = np.minimum(key // stride, len(spans) - 1)
        if np.isscalar(key) and key == len(spans) * stride:
            return nodes[-1]
        return nodes[cell] + spans[cell] * ((key - cell * stride) / stride)

    planes = coordinate(keys)
    planes[keys == len(spans) * stride] = nodes[-1]
    if mode == "aligned":
        if tree is None:
            edges = range(len(nodes))
        else:
            edges = np.unique(np.append(tree.integer_origin[:, axis_index], len(spans) * scale))
        _align_faces(planes, edges, count, coordinate, low, high)
    if mode != "center":
        np.clip(planes, low, high, out=planes)
    left = planes[:, :-1]
    pitch = np.diff(planes)
    centres = left + .5 * pitch
    if mode == "center":
        valid = (centres >= low) & (centres <= high)
    elif mode == "clip":
        valid = pitch > 8 * np.finfo(float).eps * np.maximum(abs(left), abs(planes[:, 1:]))
    else:
        valid = pitch > 0
    return centres + origin, valid


def sample_octree_box_positions(
    tree: CpuOctreeForest,
    initial: dict[str, Any],
    per_axis: tuple[int, int, int],
    remaining_budget: int,
    *, mode: str = "center", phase: str = "mpm",
) -> tuple[np.ndarray | None, str | None]:
    """Seed box-contained particles across octree leaves matching solver quadrature."""
    bounds = np.asarray(initial["bounds_m"], dtype=np.float64)
    if bounds.shape != (6,) or not np.isfinite(bounds).all() or np.any(bounds[:3] >= bounds[3:]):
        raise ValueError("初始长方体须提供六个有效且按各轴递增的边界坐标。")
    b_lo, b_hi = bounds[:3], bounds[3:]
    lo = tree.lower_m
    hi = lo + tree.size_m
    overlap = np.flatnonzero(np.all((hi > b_lo[None, :]) & (lo < b_hi[None, :]), axis=1))
    if not overlap.size:
        return None, "该相的初始区域与背景网格没有有效交集。"

    nx_p, ny_p, nz_p = (int(v) for v in per_axis)
    npp_total = nx_p * ny_p * nz_p
    if int(overlap.size) * npp_total > int(remaining_budget):
        return None, "候选粒子数量超出单次预览上限。"

    slots = [particle_axis_centres(tree.axes_m[a], b_lo[i], b_hi[i], per_axis[i], mode, phase,
                                   tree=tree, axis_index=i, leaves=overlap)
             for i, a in enumerate("xyz")]
    # Broadcast independent axis slots in x-fastest order.
    (x, mx), (y, my), (z, mz) = slots
    leaf, k, j, i = np.nonzero(mx[:, None, None, :] & my[:, None, :, None] & mz[:, :, None, None])
    accepted = np.column_stack((x[leaf, i], y[leaf, j], z[leaf, k]))
    if not len(accepted):
        return None, "该相的初始区域与背景网格没有有效交集。"
    return accepted, None
