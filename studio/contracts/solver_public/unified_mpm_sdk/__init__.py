"""Unified MPM Solver Decoupled UDF SDK v2 (`unified_mpm_sdk`).

Host-neutral SDK for external developers and AI agents (Codex, Claude Code,
Cursor, PartiCraft, etc.). Import from ``unified_mpm_sdk`` (or its 100%-compatible
alias ``particraft_udf_sdk``) to implement custom solid constitutive laws,
non-Newtonian fluid rheology models, porous solid-fluid coupling drag laws, and
closed-loop 6-DOF rigid body controllers without any internal solver imports.

Every plugin module exports ``PLUGINS = (MyPlugin(), ...)``.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
import re
import struct
from typing import Any, Mapping, Sequence
import zipfile

import numpy as np
from numpy.lib import format as _np_format

SDK_VERSION = "2.0.0"
SQRT2 = 1.4142135623730951
INV_SQRT2 = 0.7071067811865475

__all__ = [
    "SDK_VERSION",
    "SQRT2",
    "INV_SQRT2",
    "UDFCutbackError",
    "HistoryVar",
    "ConstitutiveContext",
    "ConstitutiveOutput",
    "ConstitutivePlugin",
    "RheologyContext",
    "RheologyPlugin",
    "CouplingContext",
    "CouplingLawPlugin",
    "RigidControllerContext",
    "RigidControllerCommand",
    "RigidControllerPlugin",
    "isotropic_elastic_mandel",
    "mandel_from_tensor6",
    "tensor6_from_mandel",
    "read_compact_frame",
    "read_octree_leaves",
]


class UDFCutbackError(RuntimeError):
    """Raised by a UDF plugin to request an automatic solver time-step cutback."""

    def __init__(self, reason: str, *, max_dt_s: float | None = None):
        super().__init__(reason)
        if max_dt_s is not None and (
            type(max_dt_s) not in (int, float) or not math.isfinite(float(max_dt_s)) or float(max_dt_s) <= 0.0
        ):
            raise ValueError("UDFCutbackError max_dt_s must be finite and positive.")
        self.max_dt_s = None if max_dt_s is None else float(max_dt_s)


@dataclass(frozen=True, slots=True)
class HistoryVar:
    """Per-particle intensive scalar state variable."""

    name: str
    initial: float = 0.0
    unit: str = "1"


@dataclass(frozen=True, slots=True)
class ConstitutiveContext:
    """Batch constitutive evaluation inputs on the active array backend (`xp` = CuPy or NumPy).

    Voigt/tensor component order is ``[xx, yy, zz, xy, xz, yz]`` with tensor shear
    (off-diagonal components equal $\\sigma_{xy}$ and $\\Delta \\varepsilon_{xy}$, NOT $2\\varepsilon_{xy}$).
    """

    d_strain: Any  # (N, 6) incremental co-rotational logarithmic strain (tensor shear)
    rotation: Any  # (N, 3, 3) incremental polar rotation R
    stress_rot: Any  # (N, 6) co-rotated previous Cauchy stress R @ sigma_n @ R^T
    stress_n: Any  # (N, 6) unrotated previous Cauchy stress
    grad: Any  # (N, 3, 3) incremental displacement gradient (Q = I + grad)
    F_n: Any  # (N, 3, 3) accepted deformation gradient at start of step
    F_trial: Any  # (N, 3, 3) trial deformation gradient Q @ F_n
    history_n: Any  # (N, H) previous history variables or None when H == 0
    dt_s: float
    E_pa: float
    nu: float
    bulk_pa: float
    shear_pa: float
    params: Mapping[str, Any]
    xp: Any


@dataclass(frozen=True, slots=True)
class ConstitutiveOutput:
    """Batch constitutive evaluation result.

    Provide either ``tangent_6x6`` (co-rotational algorithmic tangent of shape ``(N, 6, 6)``
    or ``(6, 6)`` or a zero-arg callable returning it, automatically lifted to exact finite
    rotation by the solver) OR ``tangent_6x9`` (full spatial tangent $d\\sigma_{\\text{Mandel}}/d\\operatorname{vec}(Q)$).
    """

    stress: Any  # (N, 6) Cauchy stress in Pa [xx, yy, zz, xy, xz, yz]
    tangent_6x6: Any = None  # (N, 6, 6) or () -> (N, 6, 6)
    history: Any = None  # (N, H) or None
    tangent_convention: str = "mandel"  # 'mandel' | 'tensor'
    tangent_6x9: Any = None  # Optional advanced override (N, 6, 9)
    max_dt_s: float | None = None


class ConstitutivePlugin:
    """Base class for decoupled solid constitutive plugins."""

    plugin_id: str = ""
    revision: str = "1.0.0"
    history_vars: tuple[HistoryVar, ...] = ()
    nonsymmetric: bool = True

    def validate_parameters(self, params: dict[str, Any]) -> dict[str, Any]:
        return dict(params)

    def initialize_state(
        self,
        params: Mapping[str, Any],
        positions_m: tuple[Any, Any, Any],
        xp: Any,
    ) -> tuple[Any, Any] | None:
        return None

    def evaluate(self, ctx: ConstitutiveContext) -> ConstitutiveOutput:
        raise NotImplementedError("ConstitutivePlugin subclasses must implement evaluate(ctx).")


@dataclass(frozen=True, slots=True)
class RheologyContext:
    """Inputs for non-Newtonian apparent viscosity $\\mu(\\dot{\\gamma}, p, t)$ evaluation."""

    gamma_dot: Any  # effective shear rate sqrt(2 D:D) [1/s]
    pressure_pa: Any  # fluid pressure [Pa] or None
    time_s: float
    dt_s: float
    base_viscosity_pa_s: float
    density_kg_m3: float
    params: Mapping[str, Any]
    xp: Any


class RheologyPlugin:
    """Base class for non-Newtonian fluid rheology plugins (e.g. Bingham, Herschel-Bulkley)."""

    plugin_id: str = ""
    revision: str = "1.0.0"

    def validate_parameters(self, params: dict[str, Any]) -> dict[str, Any]:
        return dict(params)

    def effective_viscosity(self, ctx: RheologyContext) -> Any:
        raise NotImplementedError("RheologyPlugin subclasses must implement effective_viscosity(ctx).")


@dataclass(frozen=True, slots=True)
class CouplingContext:
    """Inputs for porous solid-fluid drag / permeability evolution laws."""

    porosity: Any
    solid_fraction: Any
    time_s: float
    dt_s: float
    base_permeability_m2: float
    base_forchheimer_per_m: float
    viscosity_pa_s: float
    density_kg_m3: float
    params: Mapping[str, Any]
    xp: Any
    pressure_pa: Any = None


class CouplingLawPlugin:
    """Base class for custom Darcy/Forchheimer permeability evolution plugins."""

    plugin_id: str = ""
    revision: str = "1.0.0"

    def validate_parameters(self, params: dict[str, Any]) -> dict[str, Any]:
        return dict(params)

    def permeability_and_forchheimer(self, ctx: CouplingContext) -> tuple[Any, Any]:
        raise NotImplementedError(
            "CouplingLawPlugin subclasses must implement permeability_and_forchheimer(ctx)."
        )


@dataclass(frozen=True, slots=True)
class RigidControllerContext:
    """Closed-loop feedback observation for a 6-DOF rigid body at the start of a step."""

    body_id: str
    time_s: float
    dt_s: float
    step: int
    position_m: tuple[float, float, float]
    quaternion_wxyz: tuple[float, float, float, float]
    velocity_m_s: tuple[float, float, float]
    angular_velocity_rad_s: tuple[float, float, float]
    contact_force_n: tuple[float, float, float]
    contact_torque_nm: tuple[float, float, float]
    mass_kg: float
    params: Mapping[str, Any]
    state: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RigidControllerCommand:
    """Closed-loop actuator output applied to a 6-DOF dynamic rigid body."""

    applied_force_n: tuple[float, float, float] | None = None
    applied_torque_nm: tuple[float, float, float] | None = None
    target_velocity_m_s: tuple[float | None, float | None, float | None] | None = None
    target_angular_velocity_rad_s: tuple[float | None, float | None, float | None] | None = None
    state: dict[str, float] | None = None


class RigidControllerPlugin:
    """Base class for closed-loop 6-DOF rigid body force/torque/velocity controllers."""

    plugin_id: str = ""
    revision: str = "1.0.0"

    def validate_parameters(self, params: dict[str, Any]) -> dict[str, Any]:
        return dict(params)

    def compute_command(self, ctx: RigidControllerContext) -> RigidControllerCommand:
        raise NotImplementedError("RigidControllerPlugin subclasses must implement compute_command(ctx).")


def mandel_from_tensor6(tensor6: Any, xp: Any = np) -> Any:
    """Convert ``(..., 6)`` tensor-shear ``[xx, yy, zz, xy, xz, yz]`` to Mandel ``[..., sqrt(2)*shear]``."""
    arr = xp.asarray(tensor6, dtype=xp.float64)
    scale = xp.asarray((1.0, 1.0, 1.0, SQRT2, SQRT2, SQRT2), dtype=xp.float64)
    return arr * scale


def tensor6_from_mandel(mandel6: Any, xp: Any = np) -> Any:
    """Convert ``(..., 6)`` Mandel vector back to tensor-shear ``[xx, yy, zz, xy, xz, yz]``."""
    arr = xp.asarray(mandel6, dtype=xp.float64)
    scale = xp.asarray((1.0, 1.0, 1.0, INV_SQRT2, INV_SQRT2, INV_SQRT2), dtype=xp.float64)
    return arr * scale


def isotropic_elastic_mandel(E_pa: float, nu: float, xp: Any = np) -> Any:
    """Return the ``(6, 6)`` isotropic linear elastic stiffness matrix in Mandel coordinates."""
    lam = E_pa * nu / ((1.0 + nu) * (1.0 - 2.0 * nu))
    two_g = E_pa / (1.0 + nu)
    mat = xp.diag(xp.asarray([two_g] * 6, dtype=xp.float64))
    mat[:3, :3] = mat[:3, :3] + lam
    return mat


_PCBF_MAGIC = b"PCBF"
_PCBF_VERSION = 1
_PCBF_FLAGS = 0
_PCBF_HEADER_STRUCT = struct.Struct("<4sHHI")
_STREAM_CHUNK_BYTES = 4 * 1024 * 1024
_STATS_CHUNK_ELEMS = 262_144
_STEP_RE = re.compile(r"^step-(\d+)$")

_POINT_CLOUD_BINARY_FMT = {"id": "mpm.point-cloud.binary", "version": "1.0.0"}
_OCTREE_LEAVES_BINARY_FMT = {"id": "mpm.octree-leaves.binary", "version": "1.0.0"}

_FIELD_UNITS: dict[str, str] = {
    "position": "m",
    "velocity": "m/s",
    "displacement": "m",
    "stress": "Pa",
    "stress_zz": "Pa",
    "strain": "1",
    "plastic_strain": "1",
    "equiv_plastic_strain": "1",
    "pressure": "Pa",
    "mass": "kg",
    "volume": "m^3",
    "contact_normal_force": "N",
    "contact_tangent_force": "N",
    "contact_normal_traction_pa": "Pa",
    "contact_tangent_traction_pa": "Pa",
    "solid_contact_normal_force": "N",
    "solid_contact_tangent_force": "N",
    "solid_contact_normal_traction_pa": "Pa",
    "solid_contact_tangent_traction_pa": "Pa",
    "fluid_contact_normal_force": "N",
    "fluid_contact_tangent_force": "N",
    "fluid_contact_normal_traction_pa": "Pa",
    "fluid_contact_tangent_traction_pa": "Pa",
    "rigid_contact_normal_force": "N",
    "rigid_contact_tangent_force": "N",
    "rigid_contact_normal_traction_pa": "Pa",
    "rigid_contact_tangent_traction_pa": "Pa",
    "body_id": "1",
    "region_id": "1",
    "udf_history": "1",
}


@dataclass(frozen=True, slots=True)
class _NpyMemberSpec:
    shape: tuple[int, ...]
    ndim: int
    dtype: np.dtype
    fortran: bool


def _resolve_output_dir(run_dir: str | Path) -> tuple[Path, Path]:
    """Return `(job_or_run_root, output_dir)` accepting either `<job_dir>` or `<job_dir>/output`."""
    base = Path(run_dir).resolve(strict=True)
    out_cand = base / "output"
    if out_cand.is_dir():
        has_marker = (
            (out_cand / "snapshots").is_dir()
            or (out_cand / "static_topology.npz").is_file()
            or (out_cand / "rigid_contact_summary.csv").is_file()
            or (out_cand / "rigid_face_group_forces.csv").is_file()
            or (base / "result.json").is_file()
        )
        if has_marker:
            return base, out_cand
    if base.name == "output":
        return base.parent, base
    return base, base


def _list_snapshot_frames(out_dir: Path) -> list[tuple[int, Path]]:
    snap_root = out_dir / "snapshots"
    if not snap_root.is_dir():
        return []
    dirs: list[tuple[int, Path]] = []
    for d in snap_root.iterdir():
        if d.is_dir():
            m = _STEP_RE.match(d.name)
            if m:
                dirs.append((int(m.group(1)), d))
    dirs.sort(key=lambda it: it[0])
    return dirs


def _select_snapshot_frame(
    frames: list[tuple[int, Path]],
    step_or_index: int | str | None,
) -> tuple[int, Path]:
    if not frames:
        raise FileNotFoundError("No snapshots/step-* directories found.")
    if step_or_index is None:
        return frames[-1]
    if isinstance(step_or_index, str):
        raw = step_or_index.strip()
        m = _STEP_RE.match(raw)
        if m:
            target = int(m.group(1))
            for s_num, s_dir in frames:
                if s_num == target:
                    return s_num, s_dir
            return min(frames, key=lambda it: abs(it[0] - target))
        step_or_index = int(raw)
    idx_val = int(step_or_index)
    for s_num, s_dir in frames:
        if s_num == idx_val:
            return s_num, s_dir
    if -len(frames) <= idx_val < len(frames):
        return frames[idx_val]
    return min(frames, key=lambda it: abs(it[0] - idx_val))


def _read_npy_header(stream: Any) -> tuple[dict[str, Any], int]:
    """Parse an NPY v1/v2/v3 header from a binary stream without loading array data."""
    magic = stream.read(6)
    if magic != b"\x93NUMPY":
        raise ValueError("Invalid NPY magic bytes")
    ver = stream.read(2)
    if len(ver) != 2:
        raise ValueError("Truncated NPY version header")
    major, minor = ver[0], ver[1]
    if major == 1:
        raw_len = stream.read(2)
        if len(raw_len) != 2:
            raise ValueError("Truncated NPY v1 header length")
        header_len = struct.unpack("<H", raw_len)[0]
        prefix_len = 10
    elif major in (2, 3):
        raw_len = stream.read(4)
        if len(raw_len) != 4:
            raise ValueError("Truncated NPY v2/v3 header length")
        header_len = struct.unpack("<I", raw_len)[0]
        prefix_len = 12
    else:
        raise ValueError(f"Unsupported NPY format version {(major, minor)}")
    if header_len > 65536:
        raise ValueError("NPY header exceeds the metadata limit")
    raw_hdr = stream.read(header_len)
    if len(raw_hdr) != header_len:
        raise ValueError("Truncated NPY header dict")
    encoding = "utf-8" if major >= 3 else "latin1"
    header = ast.literal_eval(raw_hdr.decode(encoding))
    if not isinstance(header, dict) or "descr" not in header or "shape" not in header:
        raise ValueError("Malformed NPY header metadata")
    return header, prefix_len + header_len


def _read_npz_headers(fp: Path) -> tuple[dict[str, _NpyMemberSpec], float | None]:
    """Read `.npz` member shape/dtype metadata and scalar `time_s` without decompressing heavy arrays."""
    result: dict[str, _NpyMemberSpec] = {}
    times: dict[str, float] = {}
    with zipfile.ZipFile(fp) as archive:
        for member in archive.infolist():
            if not member.filename.endswith(".npy"):
                continue
            key = member.filename[:-4]
            if key in result:
                raise ValueError("Duplicate snapshot member")
            with archive.open(member) as stream:
                hdr, offset = _read_npy_header(stream)
                shape = hdr["shape"]
                if not isinstance(shape, tuple) or len(shape) > 32 or any(type(n) is not int or n < 0 for n in shape):
                    raise ValueError("Invalid array shape")
                dtype = np.dtype(hdr["descr"])
                if dtype.hasobject or dtype.itemsize <= 0 or type(hdr.get("fortran_order")) is not bool:
                    raise ValueError("Invalid snapshot member type")
                if offset + math.prod(shape) * dtype.itemsize != member.file_size:
                    raise ValueError("Array shape and member size differ")
                spec = _NpyMemberSpec(shape=shape, ndim=len(shape), dtype=dtype, fortran=bool(hdr["fortran_order"]))
                result[key] = spec
                if key in ("time_s", "time"):
                    if math.prod(shape) == 1 and dtype.kind in "fiu":
                        val = float(np.frombuffer(stream.read(), dtype=dtype)[0])
                        if math.isfinite(val):
                            times[key] = val
    return result, times.get("time_s", times.get("time"))


def _read_npz_member(archive: zipfile.ZipFile, key: str) -> np.ndarray:
    """Decompress and read a single requested `.npy` member from an open `.npz` archive."""
    with archive.open(key + ".npy") as stream:
        return _np_format.read_array(stream, allow_pickle=False)


def _normalize_pcbf_array(arr: Any, dtype: str) -> np.ndarray:
    """Return a C-contiguous ndarray matching allowed PCBF dtypes (`<f4` or `|u1`)."""
    if dtype not in ("<f4", "|u1"):
        raise ValueError(f"Unsupported PCBF buffer dtype: {dtype!r}")
    target = np.dtype(dtype)
    out = np.asarray(arr, dtype=target)
    if not out.flags.c_contiguous:
        out = np.ascontiguousarray(out, dtype=target)
    return out


def _finite_min_max(arr: np.ndarray) -> tuple[float | None, float | None]:
    """Compute finite scalar (min, max) directly on numeric arrays in bounded chunks."""
    if arr.size == 0 or arr.dtype.kind not in "biuf":
        return None, None
    flat = arr.reshape(-1)
    kind = arr.dtype.kind
    vmin: float | None = None
    vmax: float | None = None
    total = int(flat.size)
    for start in range(0, total, _STATS_CHUNK_ELEMS):
        chunk = flat[start : start + _STATS_CHUNK_ELEMS]
        if kind == "f":
            mask = np.isfinite(chunk)
            if not np.any(mask):
                continue
            vals = chunk[mask]
        else:
            vals = chunk
        c_min = float(np.min(vals))
        c_max = float(np.max(vals))
        if vmin is None or c_min < vmin:
            vmin = c_min
        if vmax is None or c_max > vmax:
            vmax = c_max
    return vmin, vmax


def _octree_domain_bounds(leaf_lower_m: np.ndarray, leaf_size_m: np.ndarray) -> list[float]:
    n = int(leaf_lower_m.shape[0])
    if n == 0:
        return [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    lo = np.full(3, np.inf, dtype=np.float64)
    hi = np.full(3, -np.inf, dtype=np.float64)
    step = 131_072
    for start in range(0, n, step):
        l_chunk = leaf_lower_m[start : start + step]
        s_chunk = leaf_size_m[start : start + step]
        lo = np.minimum(lo, l_chunk.min(axis=0))
        hi = np.maximum(hi, (l_chunk + s_chunk).max(axis=0))
    return [float(lo[0]), float(lo[1]), float(lo[2]), float(hi[0]), float(hi[1]), float(hi[2])]


def _octree_topology_digest(leaf_lower_m: np.ndarray, leaf_size_m: np.ndarray) -> str:
    lower_f32 = _normalize_pcbf_array(leaf_lower_m, "<f4")
    size_f32 = _normalize_pcbf_array(leaf_size_m, "<f4")
    hasher = hashlib.sha256()
    for arr in (lower_f32, size_f32):
        nbytes = int(arr.nbytes)
        if nbytes > 0:
            mv = memoryview(arr).cast("B")
            for pos in range(0, nbytes, _STREAM_CHUNK_BYTES):
                hasher.update(mv[pos : pos + _STREAM_CHUNK_BYTES])
    return hasher.hexdigest()[:16]


def _synthesize_leaves_from_axes(xs: Any, ys: Any, zs: Any) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    ax_x = np.asarray(xs, dtype=np.float64).reshape(-1)
    ax_y = np.asarray(ys, dtype=np.float64).reshape(-1)
    ax_z = np.asarray(zs, dtype=np.float64).reshape(-1)
    nx = int(ax_x.size) - 1
    ny = int(ax_y.size) - 1
    nz = int(ax_z.size) - 1
    if nx <= 0 or ny <= 0 or nz <= 0:
        return (
            np.zeros((0, 3), dtype="<f4"),
            np.zeros((0, 3), dtype="<f4"),
            np.zeros((0,), dtype="|u1"),
        )
    n_leaf = nx * ny * nz
    x0 = ax_x[:-1].astype("<f4")
    dx = np.diff(ax_x).astype("<f4")
    y0 = ax_y[:-1].astype("<f4")
    dy = np.diff(ax_y).astype("<f4")
    z0 = ax_z[:-1].astype("<f4")
    dz = np.diff(ax_z).astype("<f4")
    lower_f32 = np.empty((n_leaf, 3), dtype="<f4")
    size_f32 = np.empty((n_leaf, 3), dtype="<f4")
    lv = lower_f32.reshape(nx, ny, nz, 3)
    sv = size_f32.reshape(nx, ny, nz, 3)
    lv[:, :, :, 0] = x0[:, None, None]
    lv[:, :, :, 1] = y0[None, :, None]
    lv[:, :, :, 2] = z0[None, None, :]
    sv[:, :, :, 0] = dx[:, None, None]
    sv[:, :, :, 1] = dy[None, :, None]
    sv[:, :, :, 2] = dz[None, None, :]
    level_u8 = np.zeros((n_leaf,), dtype="|u1")
    return lower_f32, size_f32, level_u8


def _pack_pcbf(
    header_extra: dict[str, Any],
    buffers: Sequence[tuple[str, np.ndarray, str, dict[str, Any] | None]],
) -> bytes:
    """Pack a 16-byte-aligned PCBF v1 binary payload with 4-byte-aligned buffers."""
    buf_specs: list[dict[str, Any]] = []
    write_items: list[tuple[np.ndarray, int]] = []
    offset = 0
    for name, raw_arr, dtype_str, extra_meta in buffers:
        arr = _normalize_pcbf_array(raw_arr, dtype_str)
        nbytes = int(arr.nbytes)
        entry: dict[str, Any] = {
            "name": str(name),
            "dtype": dtype_str,
            "shape": [int(dim) for dim in arr.shape],
            "offset": int(offset),
            "nbytes": nbytes,
        }
        if extra_meta:
            for k, v in extra_meta.items():
                if k not in entry:
                    entry[k] = v
        buf_specs.append(entry)
        pad = (4 - (nbytes % 4)) % 4
        write_items.append((arr, pad))
        offset += nbytes + pad

    header_obj = dict(header_extra)
    header_obj["buffers"] = buf_specs
    raw_json = json.dumps(header_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    pad_len = (16 - ((12 + len(raw_json)) % 16)) % 16
    padded_json = raw_json + (b" " * pad_len)
    prefix = _PCBF_HEADER_STRUCT.pack(_PCBF_MAGIC, _PCBF_VERSION, _PCBF_FLAGS, len(padded_json)) + padded_json
    total_size = len(prefix) + offset
    out = bytearray(total_size)
    pos = len(prefix)
    out[0:pos] = prefix
    for arr, pad in write_items:
        nbytes = int(arr.nbytes)
        if nbytes > 0:
            out[pos : pos + nbytes] = memoryview(arr).cast("B")
            pos += nbytes
        if pad:
            pos += pad
    return bytes(out)


def _quats_wxyz_to_rotmats(quats: Any) -> np.ndarray:
    q = np.asarray(quats, dtype=np.float64)
    norm = np.linalg.norm(q, axis=1, keepdims=True)
    q = np.where(norm > 0.0, q / np.maximum(norm, 1.0e-30), np.array([1.0, 0.0, 0.0, 0.0]))
    qw, qx, qy, qz = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    R = np.empty((len(q), 3, 3), dtype=np.float64)
    R[:, 0, 0] = 1.0 - 2.0 * (qy * qy + qz * qz)
    R[:, 0, 1] = 2.0 * (qx * qy - qz * qw)
    R[:, 0, 2] = 2.0 * (qx * qz + qy * qw)
    R[:, 1, 0] = 2.0 * (qx * qy + qz * qw)
    R[:, 1, 1] = 1.0 - 2.0 * (qx * qx + qz * qz)
    R[:, 1, 2] = 2.0 * (qy * qz - qx * qw)
    R[:, 2, 0] = 2.0 * (qx * qz - qy * qw)
    R[:, 2, 1] = 2.0 * (qy * qz + qx * qw)
    R[:, 2, 2] = 1.0 - 2.0 * (qx * qx + qy * qy)
    return R


def _reconstruct_rigid_kinematics(
    archive: zipfile.ZipFile,
    meta: Mapping[str, _NpyMemberSpec],
    static_topo_path: Path,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    poses = np.asarray(_read_npz_member(archive, "body_poses"), dtype=np.float64)
    if "body_twists" in meta:
        twists = np.asarray(_read_npz_member(archive, "body_twists"), dtype=np.float64)
    else:
        twists = np.zeros((len(poses), 6), dtype=np.float64)
    with zipfile.ZipFile(static_topo_path) as topo_zip:
        verts_local = np.asarray(_read_npz_member(topo_zip, "rigid_vertices_local"), dtype=np.float64)
        ref_coords = np.asarray(_read_npz_member(topo_zip, "rigid_reference_coordinates"), dtype=np.float64)
        b_idx = np.asarray(_read_npz_member(topo_zip, "rigid_point_body_index"), dtype=np.int64)
    R = _quats_wxyz_to_rotmats(poses[:, 3:7])
    r_world = np.einsum("nij,nj->ni", R[b_idx], verts_local)
    pos = (r_world + poses[b_idx, :3]).astype(np.float32)
    disp = (r_world + poses[b_idx, :3] - ref_coords).astype(np.float32)
    vel = (twists[b_idx, :3] + np.cross(twists[b_idx, 3:6], r_world)).astype(np.float32)
    return pos, disp, vel


def _raw_field_keys(
    meta: Mapping[str, _NpyMemberSpec],
    *,
    static_topo: Mapping[str, _NpyMemberSpec] | None = None,
    phase: str | None = None,
) -> dict[str, str]:
    keys: dict[str, str] = {}
    pos_len: int | None = None
    for key in ("coordinates", "x"):
        if key in meta:
            keys["position"] = key
            pos_len = int(meta[key].shape[0])
            break
    if (
        "position" not in keys
        and phase == "rigid_surface"
        and "body_poses" in meta
        and static_topo is not None
        and "rigid_vertices_local" in static_topo
    ):
        keys["position"] = "__reconstructed_position__"
        keys["displacement"] = "__reconstructed_displacement__"
        keys["velocity"] = "__reconstructed_velocity__"
        pos_len = int(static_topo["rigid_vertices_local"].shape[0])
    for key in ("velocity", "v"):
        if key in meta:
            keys["velocity"] = key
            break
    for key in _FIELD_UNITS:
        if key in ("position", "velocity") or key in keys:
            continue
        if key in meta:
            spec = meta[key]
            if key == "pressure":
                if spec.ndim != 1 or "pressure_valid" in meta:
                    continue
                if pos_len is not None and int(spec.shape[0]) != pos_len:
                    continue
            elif key == "udf_history":
                if spec.ndim not in (1, 2) or spec.dtype.kind not in "fiu":
                    continue
                if spec.ndim == 2 and int(spec.shape[1]) <= 0:
                    continue
                if pos_len is not None and int(spec.shape[0]) != pos_len:
                    continue
            keys[key] = key
    if static_topo is not None and pos_len is not None:
        if "mass" not in keys:
            topo_mass_key = {"solid": "solid_mass", "water": "water_mass"}.get(phase or "")
            if topo_mass_key and topo_mass_key in static_topo and int(static_topo[topo_mass_key].shape[0]) == pos_len:
                keys["mass"] = f"__topo_{topo_mass_key}__"
        if phase == "solid":
            for fk, tk in (("body_id", "solid_body_id"), ("region_id", "solid_region_id")):
                if fk not in keys and tk in static_topo and int(static_topo[tk].shape[0]) == pos_len:
                    keys[fk] = f"__topo_{tk}__"
    return keys


def _extract_octree_leaves_from_npz(
    npz_path: Path,
    static_topo_path: Path | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    candidates = [Path(npz_path)]
    if static_topo_path is not None:
        st_path = Path(static_topo_path)
        if st_path != candidates[0] and st_path.is_file():
            candidates.append(st_path)

    for cand in candidates:
        if not cand.is_file():
            continue
        with zipfile.ZipFile(cand) as archive:
            names = {m.filename[:-4] for m in archive.infolist() if m.filename.endswith(".npy")}
            if "octree_leaf_lower_m" in names and "octree_leaf_size_m" in names:
                lower_f32 = _normalize_pcbf_array(_read_npz_member(archive, "octree_leaf_lower_m"), "<f4").reshape(-1, 3)
                size_f32 = _normalize_pcbf_array(_read_npz_member(archive, "octree_leaf_size_m"), "<f4").reshape(-1, 3)
                n_leaf = int(lower_f32.shape[0])
                if int(size_f32.shape[0]) != n_leaf:
                    raise ValueError("octree_leaf_lower_m and octree_leaf_size_m row counts differ")
                if "octree_leaf_level" in names:
                    level_u8 = _normalize_pcbf_array(_read_npz_member(archive, "octree_leaf_level"), "|u1").reshape(-1)
                    if int(level_u8.shape[0]) != n_leaf:
                        raise ValueError("octree_leaf_level length differs from octree_leaf_lower_m")
                else:
                    level_u8 = np.zeros((n_leaf,), dtype="|u1")
                return lower_f32, size_f32, level_u8
            if {"grid_axes_x_m", "grid_axes_y_m", "grid_axes_z_m"} <= names:
                return _synthesize_leaves_from_axes(
                    _read_npz_member(archive, "grid_axes_x_m"),
                    _read_npz_member(archive, "grid_axes_y_m"),
                    _read_npz_member(archive, "grid_axes_z_m"),
                )

    raise FileNotFoundError(f"Octree topology or grid axes are unavailable under {npz_path.parent}.")


def read_compact_frame(
    output_dir: Any,
    step_or_index: int | str | None = None,
    phase: str = "solid",
    fields: list[str] | tuple[str, ...] | None = None,
    as_pcbf: bool = False,
) -> dict[str, Any] | bytes:
    """Read a single snapshot frame on-demand in compact ``<f4`` arrays or PCBF v1 bytes.

    Pure Python stdlib + NumPy implementation with zero internal solver imports.
    Supports optional solid UDF state arrays (`udf_history` and `udf_history_names`).
    """
    _, out_dir = _resolve_output_dir(output_dir)
    frames = _list_snapshot_frames(out_dir)
    step_num, snap_dir = _select_snapshot_frame(frames, step_or_index)

    p_raw = str(phase or "solid").strip().lower()
    if p_raw in ("solid", "mpm"):
        norm_phase = "solid"
        fname = "solid_state.npz"
    elif p_raw in ("water", "fluid"):
        norm_phase = "water"
        fname = "water_state.npz"
    elif p_raw in ("rigid", "rigid_surface"):
        norm_phase = "rigid_surface"
        fname = "rigid_state.npz"
    else:
        raise ValueError(f"Unsupported phase {phase!r}; expected 'solid', 'water'/'fluid', or 'rigid_surface'.")

    fp = snap_dir / fname
    if not fp.is_file():
        raise FileNotFoundError(f"Phase snapshot {fname!r} not found in {snap_dir}.")

    req_fields = [str(f).strip() for f in (fields or ()) if str(f).strip()]
    want_history_names = "udf_history_names" in req_fields
    extra_fields = [f for f in req_fields if f not in ("position", "udf_history_names")]

    topo_path = out_dir / "static_topology.npz"
    topo_headers: dict[str, _NpyMemberSpec] | None = None
    if topo_path.is_file():
        topo_headers, _ = _read_npz_headers(topo_path)

    meta, time_val = _read_npz_headers(fp)
    time_s = float(time_val) if time_val is not None else 0.0
    keys = _raw_field_keys(meta, static_topo=topo_headers, phase=norm_phase)
    if "position" not in keys:
        raise ValueError(f"Snapshot {fp} lacks position/coordinates metadata.")

    available_names = sorted(keys)
    if "udf_history_names" in meta:
        available_names = sorted(set(available_names) | {"udf_history_names"})

    if want_history_names and "udf_history_names" not in meta:
        raise KeyError(f"Requested field 'udf_history_names' not available in {fp.name}; available: {available_names}.")
    for f in extra_fields:
        if f not in keys:
            raise KeyError(f"Requested field {f!r} not available in {fp.name}; available: {available_names}.")

    field_arrays: dict[str, np.ndarray] = {}
    field_ranges: dict[str, dict[str, float | None]] = {}
    udf_history_names: list[str] | None = None

    with zipfile.ZipFile(fp) as archive:
        if "udf_history_names" in meta:
            raw_names = _read_npz_member(archive, "udf_history_names")
            udf_history_names = [str(x) for x in np.asarray(raw_names).reshape(-1)]

        if norm_phase == "rigid_surface":
            if keys["position"] == "__reconstructed_position__":
                pos_r, disp_r, vel_r = _reconstruct_rigid_kinematics(archive, meta, topo_path)
                rec_map = {
                    "__reconstructed_position__": pos_r,
                    "__reconstructed_displacement__": disp_r,
                    "__reconstructed_velocity__": vel_r,
                }
                pos_f32 = _normalize_pcbf_array(pos_r, "<f4")
            else:
                rec_map = {}
                pos_f32 = _normalize_pcbf_array(_read_npz_member(archive, keys["position"]), "<f4")
            for f in extra_fields:
                rk = keys[f]
                if rk in rec_map:
                    arr = _normalize_pcbf_array(rec_map[rk], "<f4")
                elif rk.startswith("__topo_") and topo_path.is_file():
                    with zipfile.ZipFile(topo_path) as topo_zip:
                        arr = _normalize_pcbf_array(_read_npz_member(topo_zip, rk[len("__topo_"): -2]), "<f4")
                else:
                    arr = _normalize_pcbf_array(_read_npz_member(archive, rk), "<f4")
                field_arrays[f] = arr
        else:
            pos_key = keys["position"]
            pos_spec = meta[pos_key]
            size = int(pos_spec.shape[0])
            order: np.ndarray | None = None
            if "active" in meta:
                act_raw = np.asarray(_read_npz_member(archive, "active")).reshape(-1)
                if int(act_raw.size) != size:
                    raise ValueError("Active mask length mismatch")
                act_bool = act_raw.astype(bool, copy=False)
                if not bool(np.all(act_bool)):
                    order = np.flatnonzero(act_bool)

            pos_raw = _read_npz_member(archive, pos_key)
            if order is not None:
                pos_raw = pos_raw[order]
            pos_f32 = _normalize_pcbf_array(pos_raw, "<f4")

            topo_zip_obj: zipfile.ZipFile | None = None
            try:
                for f in extra_fields:
                    rk = keys[f]
                    if rk.startswith("__topo_") and topo_path.is_file():
                        if topo_zip_obj is None:
                            topo_zip_obj = zipfile.ZipFile(topo_path)
                        raw_arr = _read_npz_member(topo_zip_obj, rk[len("__topo_"): -2])
                    else:
                        raw_arr = _read_npz_member(archive, rk)
                    if order is not None:
                        raw_arr = raw_arr[order]
                    field_arrays[f] = _normalize_pcbf_array(raw_arr, "<f4")
            finally:
                if topo_zip_obj is not None:
                    topo_zip_obj.close()

    count = int(pos_f32.shape[0])
    p_min, p_max = _finite_min_max(pos_f32)
    field_ranges["positions"] = {"min": p_min, "max": p_max}
    for f, arr in field_arrays.items():
        f_min, f_max = _finite_min_max(arr)
        field_ranges[f] = {"min": f_min, "max": f_max}

    if as_pcbf:
        header_extra: dict[str, Any] = {
            "format": _POINT_CLOUD_BINARY_FMT["id"],
            "version": _POINT_CLOUD_BINARY_FMT["version"],
            "dataset_id": norm_phase,
            "step": int(step_num),
            "time_s": time_s,
            "units": "m",
            "count": count,
            "source_count": count,
            "lossy": False,
        }
        if udf_history_names is not None:
            header_extra["udf_history_names"] = udf_history_names
        buffers: list[tuple[str, np.ndarray, str, dict[str, Any] | None]] = [
            ("positions", pos_f32, "<f4", {"unit": "m", "min": p_min, "max": p_max}),
        ]
        for f, arr in field_arrays.items():
            f_unit = _FIELD_UNITS.get(f, "1")
            fr = field_ranges[f]
            extra_buf_meta: dict[str, Any] = {"unit": f_unit, "min": fr["min"], "max": fr["max"]}
            if f == "udf_history" and udf_history_names is not None:
                extra_buf_meta["components"] = udf_history_names
            buffers.append((f, arr, "<f4", extra_buf_meta))
        return _pack_pcbf(header_extra, buffers)

    if want_history_names and udf_history_names is not None:
        field_arrays["udf_history_names"] = np.asarray(udf_history_names)
        field_ranges["udf_history_names"] = {"min": None, "max": None}

    result: dict[str, Any] = {
        "step": int(step_num),
        "time_s": time_s,
        "phase": norm_phase,
        "count": count,
        "source_count": count,
        "lossy": False,
        "units": "m",
        "positions": pos_f32,
        "fields": field_arrays,
        "field_ranges": field_ranges,
    }
    if udf_history_names is not None:
        result["udf_history_names"] = udf_history_names
    return result


def read_octree_leaves(
    output_dir: Any,
    step_or_index: int | str | None = None,
    as_pcbf: bool = False,
) -> dict[str, Any] | bytes:
    """Read 100% lossless full-domain octree leaves (``<f4`` lower/size + ``|u1`` level) or PCBF v1 bytes.

    Pure Python stdlib + NumPy implementation with zero internal solver imports.
    """
    _, out_dir = _resolve_output_dir(output_dir)
    topo_path = out_dir / "static_topology.npz"
    frames = _list_snapshot_frames(out_dir)

    step_num: int | None = None
    time_s = 0.0
    source_path: Path | None = None
    if frames:
        step_num, snap_dir = _select_snapshot_frame(frames, step_or_index)
        for fname in ("water_state.npz", "solid_state.npz", "rigid_state.npz"):
            cand = snap_dir / fname
            if not cand.is_file():
                continue
            try:
                hdrs, cand_time = _read_npz_headers(cand)
            except Exception:
                hdrs, cand_time = None, None
            if time_s == 0.0 and cand_time is not None:
                time_s = float(cand_time)
            if hdrs is not None:
                has_explicit = ("octree_leaf_lower_m" in hdrs) and ("octree_leaf_size_m" in hdrs)
                has_axes = (
                    ("grid_axes_x_m" in hdrs)
                    and ("grid_axes_y_m" in hdrs)
                    and ("grid_axes_z_m" in hdrs)
                )
                if has_explicit or has_axes:
                    source_path = cand
                    break

    if source_path is None:
        if not topo_path.is_file():
            raise FileNotFoundError(f"No octree topology or static_topology.npz found under {out_dir}.")
        source_path = topo_path

    leaf_lower_m, leaf_size_m, leaf_level = _extract_octree_leaves_from_npz(
        source_path,
        topo_path if topo_path.is_file() else None,
    )
    leaf_count = int(leaf_lower_m.shape[0])
    max_level = int(np.max(leaf_level)) if leaf_count > 0 else 0
    domain_bounds_m = _octree_domain_bounds(leaf_lower_m, leaf_size_m)
    topology_digest = _octree_topology_digest(leaf_lower_m, leaf_size_m)

    if as_pcbf:
        header_extra = {
            "format": _OCTREE_LEAVES_BINARY_FMT["id"],
            "version": _OCTREE_LEAVES_BINARY_FMT["version"],
            "dataset_id": "octree_topology",
            "step": step_num,
            "time_s": time_s,
            "units": "m",
            "lossy": False,
            "leaf_count": leaf_count,
            "max_level": max_level,
            "domain_bounds_m": domain_bounds_m,
            "topology_digest": topology_digest,
        }
        buffers = [
            ("leaf_lower_m", leaf_lower_m, "<f4", {"unit": "m"}),
            ("leaf_size_m", leaf_size_m, "<f4", {"unit": "m"}),
            ("leaf_level", leaf_level, "|u1", {"unit": "1"}),
        ]
        return _pack_pcbf(header_extra, buffers)

    return {
        "step": step_num,
        "time_s": time_s,
        "units": "m",
        "lossy": False,
        "leaf_count": leaf_count,
        "max_level": max_level,
        "domain_bounds_m": domain_bounds_m,
        "topology_digest": topology_digest,
        "leaf_lower_m": leaf_lower_m,
        "leaf_size_m": leaf_size_m,
        "leaf_level": leaf_level,
    }
