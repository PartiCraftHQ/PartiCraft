"""Preview of the background grid and initial particles of a validated solver input.

Built only from the exact parameters and asset files that passed validation,
so the model view always shows what was actually submitted, even when no
separate CAD preprocessing was run. It never changes the solver input; the
solver still creates its own particles.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import struct
from typing import Any
from uuid import uuid4

import numpy as np

from particraft_preprocessing import preview_cache
from particraft_preprocessing.generate import generate_discretization
from particraft_preprocessing.resources import check_allocation
from particraft_preprocessing.rigid_pose import rotation_matrix
from tianix_solver_sdk.workspace import atomic_json
from .full_results import UNIFIED_SOLVER

SOLVER_INPUT = 'solver_input'
MAX_CANDIDATES = 10_000_000


def domain(parameters):
    """Read the exact rectangular bounds from normalized solver parameters."""
    grid = parameters.get('grid')
    if not isinstance(grid, dict) or grid.get('inp') or grid.get('file'):
        return None
    if 'axes_m' in grid:
        axes = grid['axes_m']
        if not isinstance(axes, dict) or any(
            not isinstance(axes.get(key), (list, tuple)) or len(axes[key]) < 2 for key in 'xyz'
        ):
            return None
        bounds = [[axes[key][end] for key in 'xyz'] for end in (0, -1)]
        if not all(type(v) in (float, int) and math.isfinite(v) for row in bounds for v in row):
            return None
        return bounds
    if 'cells' in grid and 'lengths_m' in grid:
        lower = grid.get('origin_m', grid.get('origin', [0, 0, 0]))
        return [lower, [start + length for start, length in zip(lower, grid['lengths_m'])]]
    lower = grid.get('origin', [0, 0, 0])
    lengths = grid.get('lengths_m') if grid.get('kind') == 'uniform' else [grid.get('L' + a) for a in 'xyz']
    if not all(isinstance(point, (list, tuple)) and len(point) == 3 for point in (lower, lengths)):
        return None
    if not all(type(value) in (int, float) and math.isfinite(value) for value in [*lower, *lengths]):
        return None
    lower = list(lower)
    upper = [start + length for start, length in zip(lower, lengths)]
    for index, axis in enumerate('xyz'):
        spec = (grid.get('axes') or {}).get(axis, {})
        if spec.get('edges'):
            lower[index], upper[index] = min(spec['edges']), max(spec['edges'])
        elif spec.get('segments'):
            lower[index], upper[index] = spec['segments'][0]['start'], spec['segments'][-1]['end']
        elif 'min' in spec and 'max' in spec:
            lower[index], upper[index] = spec['min'], spec['max']
    if not all(type(value) in (int, float) and math.isfinite(value) for value in [*lower, *upper]):
        return None
    if any(lo >= hi for lo, hi in zip(lower, upper)):
        return None
    return [list(lower), list(upper)]


def supported_layers(parameters, solver_id):
    grid = parameters.get('grid') or {}
    if solver_id == UNIFIED_SOLVER:
        if grid.get('kind') not in ('uniform', 'orthogonal', 'rectilinear', 'octree'):
            return ()
        has_particles = any(_phase_initial_entries(parameters, phase) for phase in ('mpm', 'fluid'))
        if has_particles:
            return ('grid', 'particles')
        return ('grid',)
    if domain(parameters) is None or grid.get('axes') or grid.get('inp'):
        return ()
    if solver_id == 'mpm.implicit.solid':
        particles = (parameters.get('mpm') or {}).get('initial', {}).get('kind') == 'box'
    else:
        particles = (parameters.get('particles') or {}).get('enabled') or any(
            item.get('type') == 'deformable' for item in (parameters.get('contact') or {}).get('bodies', []))
    if particles:
        return ('grid', 'particles')
    return ('grid',)


def _uniform_axes(grid):
    keys = ('nx', 'ny', 'nz', 'Lx', 'Ly', 'Lz', 'origin')
    if not isinstance(grid, dict) or any(key not in grid for key in keys) or grid.get('inp') or grid.get('axes'):
        return None
    origin = [float(value) for value in grid['origin']]
    counts = [int(grid[key]) for key in ('nx', 'ny', 'nz')]
    lengths = [float(grid[key]) for key in ('Lx', 'Ly', 'Lz')]
    if any(n < 1 for n in counts) or any(not math.isfinite(v) or v <= 0 for v in lengths):
        return None
    return {axis: origin[i] + np.linspace(0.0, lengths[i], counts[i] + 1)
            for i, axis in enumerate('xyz')}


def _per_axis(npp):
    if isinstance(npp, (list, tuple)) and len(npp) == 3:
        if any(not isinstance(value, int) or isinstance(value, bool) or value < 1 for value in npp):
            raise ValueError('npp_cell 三轴值必须是正整数。')
        return tuple(npp)
    if not isinstance(npp, int) or isinstance(npp, bool) or npp < 1:
        raise ValueError('npp_cell 标量必须是正的完全立方数。')
    count = npp
    side = round(count ** (1 / 3))
    if side ** 3 != count:
        raise ValueError('npp_cell 标量表示每格总数，必须为完全立方数；三轴数量使用数组。')
    return (side, side, side)


def read_stl(path):
    """Triangles [T,3,3] from a binary or ASCII STL file."""
    data = Path(path).read_bytes()
    if len(data) >= 84:
        count = struct.unpack_from('<I', data, 80)[0]
        if 84 + 50 * count == len(data):
            records = np.frombuffer(data, dtype=np.dtype([('normal', '<f4', 3), ('v', '<f4', (3, 3)),
                                                          ('attr', '<u2')]), count=count, offset=84)
            return records['v'].astype(np.float64)
    vertices = [[float(v) for v in line.split()[1:4]]
                for line in data.decode('utf-8', 'replace').splitlines() if line.strip().startswith('vertex')]
    if not vertices or len(vertices) % 3:
        raise ValueError('无法读取 STL 三角面：' + str(path))
    return np.asarray(vertices, dtype=np.float64).reshape(-1, 3, 3)


def mesh_volume(triangles):
    return float(abs(np.einsum('ij,ij->i', triangles[:, 0], np.cross(triangles[:, 1], triangles[:, 2])).sum()) / 6)


class MeshClassifier:
    """Inside test for a closed triangle mesh by ray parity along +x.

    Candidate points lie on regular lines, so crossings are computed once per
    (y, z) line and reused for every point on it.
    """

    def __init__(self, triangles):
        self.t = triangles
        self.lo = triangles.min(axis=1)
        self.hi = triangles.max(axis=1)
        scale = float(np.ptp(triangles.reshape(-1, 3), axis=0).max()) or 1.0
        # A tiny fixed offset keeps rays off shared edges and vertices.
        self.jitter = np.array([0.0, 1.1e-9 * scale, 0.7e-9 * scale])
        self.cache = {}

    def _crossings(self, y, z):
        key = (y, z)
        if key in self.cache:
            return self.cache[key]
        mask = (self.lo[:, 1] <= y) & (self.hi[:, 1] >= y) & (self.lo[:, 2] <= z) & (self.hi[:, 2] >= z)
        t = self.t[mask]
        if not len(t):
            hits = np.empty(0)
        else:
            a, b, c = t[:, 0], t[:, 1], t[:, 2]
            d = (b[:, 1] - a[:, 1]) * (c[:, 2] - a[:, 2]) - (c[:, 1] - a[:, 1]) * (b[:, 2] - a[:, 2])
            ok = np.abs(d) > 1e-30
            a, b, c, d = a[ok], b[ok], c[ok], d[ok]
            u = ((y - a[:, 1]) * (c[:, 2] - a[:, 2]) - (c[:, 1] - a[:, 1]) * (z - a[:, 2])) / d
            v = ((b[:, 1] - a[:, 1]) * (z - a[:, 2]) - (y - a[:, 1]) * (b[:, 2] - a[:, 2])) / d
            inside = (u >= 0) & (v >= 0) & (u + v <= 1)
            hits = np.sort((a[:, 0] + u * (b[:, 0] - a[:, 0]) + v * (c[:, 0] - a[:, 0]))[inside])
        if len(self.cache) > 200_000:
            self.cache.clear()
        self.cache[key] = hits
        return hits

    def __call__(self, points):
        shifted = points + self.jitter
        result = np.zeros(len(points), dtype=bool)
        lines, inverse = np.unique(shifted[:, 1:], axis=0, return_inverse=True)
        inverse = inverse.reshape(-1)
        for index, (y, z) in enumerate(lines):
            members = np.flatnonzero(inverse == index)
            hits = self._crossings(float(y), float(z))
            if len(hits):
                result[members] = np.searchsorted(hits, shifted[members, 0]) % 2 == 1
        return result


def _box(bounds):
    lo, hi = np.asarray(bounds[:3], float), np.asarray(bounds[3:], float)
    return (lambda points: np.all((points >= lo) & (points <= hi), axis=1)), float(np.prod(hi - lo))


def _bodies(root, parameters):
    """Classifiers for the material the solver turns into particles."""
    shapes, volume = [], 0.0
    particles = parameters.get('particles') or {}
    if particles.get('enabled') and isinstance(particles.get('box'), (list, tuple)) and len(particles['box']) == 6:
        classify, size = _box(particles['box'])
        shapes.append(('particles.box', classify)); volume += size
    for body in ((parameters.get('contact') or {}).get('bodies') or []):
        if body.get('type') != 'deformable':
            continue
        geometry = body.get('geometry') or {}
        name = body.get('name') or 'body'
        if geometry.get('shape') == 'mesh' and geometry.get('file'):
            file = (root / geometry['file']).resolve()
            if not file.is_relative_to(root.resolve()) or not file.is_file():
                raise ValueError(f'找不到变形体 {name} 的网格文件：' + str(geometry['file']))
            triangles = read_stl(file)
            offset = np.asarray(body.get('translation') or [0, 0, 0], float)
            triangles = triangles + offset
            shapes.append((name, MeshClassifier(triangles))); volume += mesh_volume(triangles)
        elif geometry.get('shape') == 'box' and geometry.get('bounds'):
            classify, size = _box(geometry['bounds'])
            shapes.append((name, classify)); volume += size
        else:
            raise ValueError(f'变形体 {name} 的几何类型暂不支持预览：' + str(geometry.get('shape')))
    return shapes, volume


def _solid_box(axes, parameters):
    initial = (parameters.get('mpm') or {}).get('initial') or {}
    if initial.get('kind') != 'box':
        raise ValueError('当前可预览长方体初始化；分组及外部粒子分布需要读取原始粒子资产。')
    bounds = np.asarray(initial['bounds_m'], dtype=float)
    per_axis = _per_axis(initial.get('npp_cell', 8))
    spacing = [(axis[-1] - axis[0]) / (len(axis) - 1) / count
               for axis, count in zip(axes.values(), per_axis)]
    # CaseV1 places centres relative to the material box, not the grid origin.
    counts = [int(max(0, (hi - lo) / step + 1e-12))
              for lo, hi, step in zip(bounds[:3], bounds[3:], spacing)]
    if math.prod(counts) > MAX_CANDIDATES:
        return None, per_axis
    x, y, z = [lo + (np.arange(count, dtype=float) + .5) * step
               for lo, count, step in zip(bounds[:3], counts, spacing)]
    zz, yy, xx = np.meshgrid(z, y, x, indexing='ij')
    return np.column_stack((xx.ravel(), yy.ravel(), zz.ravel())), per_axis


def _solid_preview(root, parameters, validation_id, input_path, axes=None):
    grid = parameters.get('grid') or {}
    if axes is None and grid.get('kind') == 'uniform':
        values = dict(zip(('nx', 'ny', 'nz', 'Lx', 'Ly', 'Lz'), grid['cells'] + grid['lengths_m']))
        axes = _uniform_axes(dict(values, origin=[0, 0, 0]))
    if axes is None:
        return None
    positions, per_axis = (None, (1, 1, 1))
    if grid.get('kind') == 'uniform' and (parameters.get('mpm') or {}).get('initial', {}).get('kind') == 'box':
        positions, per_axis = _solid_box(axes, parameters)
    source = dict(kind=SOLVER_INPUT, objects=[], validation_id=validation_id, input_path=input_path,
                  input_sha256=_parameter_digest(parameters), bodies=['mpm.initial'],
                  particles_per_axis=list(per_axis), particles_omitted=positions is None)
    output = root / 'discretization' / ('input-' + uuid4().hex)
    manifest = generate_discretization(output, axes, source=source, particles_per_axis=None, prepare_preview=False)
    path = output / 'manifest.json'
    manifest['role'] = 'solver_input_preview'
    manifest['source']['solver_id'] = 'mpm.implicit.solid'
    if positions is not None and len(positions):
        pos_f32 = np.ascontiguousarray(positions, dtype='<f4')
        np.save(output / 'positions.npy', pos_f32, allow_pickle=False)
        manifest['particles'] = dict(count=len(pos_f32), particles_per_axis=list(per_axis),
                                     positions='positions.npy')
        manifest['preview']['particle_total_count'] = len(pos_f32)
        manifest['method']['particle_initialization'] = 'case_v1_box_cell_subdivision'
    atomic_json(path, manifest)
    return path, manifest


def _parameter_digest(parameters):
    return hashlib.sha256(json.dumps(parameters, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()


PREVIEW_SAMPLE_SEED = 0x50415254


def _uniform_sample_points(points_arr: np.ndarray, max_points: int | None = None) -> tuple[np.ndarray, int]:
    """Deterministic fixed-seed uniform subsample without replacement when an explicit cap is requested."""
    pts = np.asarray(points_arr)
    count = int(len(pts))
    if count == 0 or max_points is None:
        return pts[:0] if count == 0 else pts, 1
    budget = max(1, int(max_points))
    if count <= budget:
        return pts, 1
    rng = np.random.default_rng(PREVIEW_SAMPLE_SEED)
    idx = np.sort(rng.choice(count, size=budget, replace=False))
    return pts[idx], max(1, math.ceil(count / budget))


def unwrap_case_envelope(raw_doc: Any) -> tuple[dict, list[dict]]:
    """Unwrap {'document': {'parameters': ...}} or {'parameters': ...} or raw UnifiedCase dict."""
    if not isinstance(raw_doc, dict):
        raise ValueError('求解输入文件必须解析为 JSON/YAML 对象字典。')
    doc_block = raw_doc.get('document')
    if isinstance(doc_block, dict) and isinstance(doc_block.get('parameters'), dict):
        raw_assets = doc_block.get('assets')
        assets = [a for a in raw_assets if isinstance(a, dict)] if isinstance(raw_assets, list) else []
        return dict(doc_block['parameters']), assets
    if isinstance(raw_doc.get('parameters'), dict) and 'grid' not in raw_doc:
        raw_assets = raw_doc.get('assets')
        assets = [a for a in raw_assets if isinstance(a, dict)] if isinstance(raw_assets, list) else []
        return dict(raw_doc['parameters']), assets
    return dict(raw_doc), []


def load_case_parameters_from_path(path: Path | str) -> tuple[dict, list[dict], bytes]:
    """Read a .json / .yaml / .yml solver input file and unwrap any envelope."""
    from .input_yaml import load_native_yaml

    file_path = Path(path)
    if not file_path.is_file():
        raise ValueError(f'找不到求解输入文件：{file_path}')
    suffix = file_path.suffix.lower()
    if suffix not in ('.json', '.yaml', '.yml'):
        raise ValueError(f'求解输入文件仅支持 .json、.yaml 或 .yml 格式：{file_path.name}')
    raw_bytes = file_path.read_bytes()
    text = raw_bytes.decode('utf-8-sig')
    parsed: Any = None
    if suffix == '.json':
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise ValueError(f'无法解析 JSON 求解输入文件 {file_path.name}：{exc}') from exc
    else:
        stripped = text.lstrip()
        if stripped.startswith('{'):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = load_native_yaml(text)
        else:
            parsed = load_native_yaml(text)
    parameters, assets = unwrap_case_envelope(parsed)
    return parameters, assets, raw_bytes


def load_input_preview_from_path(
    root: Path | str,
    input_path: Path | str,
    *,
    validation_id: str | None = None,
    solver_id: str | None = UNIFIED_SOLVER,
    asset_sources: dict | None = None,
    document_assets: list[dict] | None = None,
) -> tuple[Path, dict]:
    """Build a discretization preview manifest directly from a .json / .yaml / .yml case file."""
    root_path = Path(root).resolve()
    cand = Path(input_path)
    target = cand.resolve() if cand.is_absolute() else (root_path / cand).resolve()
    parameters, env_assets, raw_bytes = load_case_parameters_from_path(target)
    eff_assets = document_assets if document_assets is not None else (env_assets if env_assets else None)
    eff_vid = validation_id or ('unified-input-' + hashlib.sha256(raw_bytes).hexdigest())
    built = build(
        root_path,
        parameters,
        validation_id=eff_vid,
        input_path=str(target),
        solver_id=solver_id,
        asset_sources=asset_sources,
        document_assets=eff_assets,
    )
    if built is None:
        raise ValueError(f'输入文件 {target.name} 未包含受支持的预览网格定义（octree / orthogonal / uniform）。')
    return built


_ANALYTICAL_KINDS = ('box', 'cylinder', 'sphere', 'capsule', 'polygon_prism')
_SUPPORTED_ENTRY_KINDS = (*_ANALYTICAL_KINDS, 'distribution')
_KIND_ALIASES = {
    'box': 'box',
    'axis_aligned_box': 'box',
    'aabb': 'box',
    'cylinder': 'cylinder',
    'sphere': 'sphere',
    'capsule': 'capsule',
    'polygon_prism': 'polygon_prism',
    'distribution': 'distribution',
    'particles': 'distribution',
    'npz': 'distribution',
    'file': 'distribution',
}


def _normalize_shape_entry(raw_spec: Any, *, native_liquid=False) -> dict | None:
    if not isinstance(raw_spec, dict):
        return None
    base = raw_spec.get('initial') if isinstance(raw_spec.get('initial'), dict) else raw_spec
    if not isinstance(base, dict):
        return None
    merged = dict(base)
    for nested_key in ('shape', 'geometry'):
        nested = merged.get(nested_key)
        if isinstance(nested, dict):
            outer_copy = {k: v for k, v in merged.items() if k != nested_key}
            merged = {**outer_copy, **nested}
    if 'bounds_m' not in merged and 'bounds' in merged:
        merged['bounds_m'] = merged['bounds']

    raw_kind = None
    for key in ('kind', 'shape', 'type'):
        val = merged.get(key)
        if isinstance(val, str) and val.strip():
            raw_kind = _KIND_ALIASES.get(val.strip().lower(), val.strip().lower())
            break
    if raw_kind is None:
        if merged.get('file'):
            raw_kind = 'distribution'
        elif any(k in merged for k in ('vertices_xy_m', 'vertices_xz_m', 'vertices_yz_m')):
            raw_kind = 'polygon_prism'
        elif 'radius_m' in merged and any(
            k in merged for k in ('center_a_m', 'center_b_m', 'center_xy_m', 'z_range_m', 'height_m', 'length_m', 'axis', 'base_m')
        ):
            raw_kind = 'cylinder'
        elif 'radius_m' in merged and 'center_m' in merged:
            # The native exclusion parser defaults an untagged centre to an
            # infinite cylinder. Legacy CAD shapes default to a sphere.
            raw_kind = 'cylinder' if native_liquid else 'sphere'
        elif 'bounds_m' in merged:
            raw_kind = 'box'
    if raw_kind not in _SUPPORTED_ENTRY_KINDS:
        return None

    merged['kind'] = raw_kind
    if isinstance(merged.get('shape'), str):
        merged['shape'] = raw_kind
    if 'exclusions' in raw_spec and 'exclusions' not in merged:
        merged['exclusions'] = raw_spec['exclusions']
    if 'npp_cell' in raw_spec and 'npp_cell' not in merged:
        merged['npp_cell'] = raw_spec['npp_cell']
    return merged


def _phase_initial_entries(parameters, phase):
    spec = parameters.get(phase)
    if not isinstance(spec, dict):
        return []
    entries = []
    initial = spec.get('initial')
    if isinstance(initial, dict) and not (phase == 'fluid' and spec.get('regions')):
        norm_init = _normalize_shape_entry(initial)
        if norm_init is not None:
            entries.append(norm_init)
    regions = spec.get('regions')
    if isinstance(regions, list):
        for region in regions:
            norm_reg = _normalize_shape_entry(region)
            if norm_reg is not None:
                entries.append(norm_reg)
    return entries


def _box_phase(parameters, phase):
    spec = parameters.get(phase) or {}
    initial = spec.get('initial') or {}
    if initial.get('kind') == 'box' and 'bounds_m' in initial and 'npp_cell' in initial:
        return initial
    return None


def _resolve_distribution_file(root: Path, file_ref: str, *, asset_sources=None,
                               document_assets=None, input_path=None) -> Path | None:
    if not isinstance(file_ref, str) or not file_ref.strip():
        return None
    ref = file_ref.strip()
    if ref.startswith('asset:'):
        role = ref[len('asset:'):].strip()
        if not role:
            return None
        if not isinstance(asset_sources, dict):
            return None
        if isinstance(document_assets, list):
            matches = [a for a in document_assets if isinstance(a, dict) and a.get('role') == role]
            if len(matches) != 1:
                return None
            asset = matches[0]
            source = asset_sources.get(asset.get('artifact_id'))
            digest = asset.get('sha256')
            if (not asset.get('artifact_id') or not digest or not isinstance(source, dict) or not source.get('path')
                    or source.get('role', role) != role or source.get('sha256', digest) != digest):
                return None
            path = Path(source['path'])
            try:
                with path.open('rb') as handle:
                    return path if hashlib.file_digest(handle, 'sha256').hexdigest() == digest else None
            except OSError:
                return None
        # Unfrozen offline inputs can supply an explicit role-to-path map.
        direct = asset_sources.get(role)
        if isinstance(direct, dict):
            direct = direct.get('path')
        return Path(direct) if isinstance(direct, str) and Path(direct).is_file() else None
    candidate = Path(ref)
    if candidate.is_absolute():
        return candidate if candidate.is_file() else None
    for base in ([root] + ([Path(input_path).resolve().parent] if input_path else [])):
        resolved = (base / candidate).resolve()
        if resolved.is_file():
            return resolved
    return None


def _load_distribution_positions(
    npz_path: Path,
    *,
    grid_lo: np.ndarray | None = None,
    grid_hi: np.ndarray | None = None,
    reference_bounds_m: Any = None,
) -> np.ndarray | None:
    try:
        with np.load(npz_path, allow_pickle=False) as data:
            columns = ('px0', 'py0', 'pz0')
            if set(columns).intersection(data.files):
                if not set(columns).issubset(data.files):
                    return None
                values = [data[key] for key in columns]
                if any(col.dtype.kind not in 'iuf' or col.ndim not in (1, 2)
                       or (col.ndim == 2 and col.shape[1] != 1) for col in values):
                    return None
                pts = np.column_stack(values).astype(np.float64, copy=False)
            else:
                names = ('positions', 'pos', 'coordinates', 'coords', 'positions_m', 'points', 'x')
                name = next((key for key in names if key in data.files), None)
                if not name:
                    return None
                raw = data[name]
                if raw.dtype.kind not in 'iuf' or raw.ndim != 2 or raw.shape[1] != 3:
                    return None
                pts = raw.astype(np.float64, copy=False)
            if not len(pts) or not np.isfinite(pts).all():
                return None
            target = np.zeros(3) if grid_lo is None else np.asarray(grid_lo, dtype=np.float64)
            if 'domain_origin_m' in data.files:
                origin = data['domain_origin_m']
                if origin.shape != (3,) or origin.dtype.kind not in 'iuf' or not np.isfinite(origin).all():
                    return None
                return pts + origin - target + target
            if 'coordinate_frame' in data.files:
                frame = data['coordinate_frame']
                if frame.shape != () or frame.dtype.kind not in 'US':
                    return None
                name = str(frame.item()).strip().lower()
                if name == 'world':
                    return pts - target + target
                if name != 'local':
                    return None
            if grid_hi is None or not np.any(target):
                return pts
            # Legacy files may lack a world origin. Match the public reader's
            # file-wide domain test, including particle half widths if present.
            lengths = grid_hi - target
            tol = 64 * np.finfo(float).eps * max(float(max(lengths)), float(max(abs(target))), 1.)
            sizes = None
            if 'domain_sizes' in data.files:
                sizes = data['domain_sizes']
            elif {'size_x', 'size_y', 'size_z'} <= set(data.files):
                sizes = np.column_stack([data['size_' + k] for k in 'xyz'])
            elif 'width' in data.files:
                sizes = data['width']
            elif 'volume' in data.files:
                sizes = np.cbrt(data['volume'])
            half = 0.
            if sizes is not None:
                if sizes.ndim == 1:
                    sizes = sizes[:, None]
                if (sizes.shape not in (pts.shape, (len(pts), 1)) or sizes.dtype.kind not in 'iuf'
                        or not np.isfinite(sizes).all() or np.any(sizes <= 0)):
                    return None
                half = .5 * sizes.astype(np.float64, copy=False)
            shifted = pts - target
            world_ok = np.all(shifted - half >= -tol) and np.all(shifted + half <= lengths + tol)
            local_ok = np.all(pts - half >= -tol) and np.all(pts + half <= lengths + tol)
            if not local_ok:
                return shifted + target if world_ok else None
            if reference_bounds_m is None and 'reference_box' in data.files:
                reference_bounds_m = data['reference_box']
            if world_ok and reference_bounds_m is not None:
                ref = np.asarray(reference_bounds_m, dtype=np.float64).reshape(-1)
                if ref.size == 6 and np.isfinite(ref).all():
                    bounds = np.concatenate((pts.min(axis=0), pts.max(axis=0)))
                    if max(abs(bounds - ref)) + tol < max(abs(bounds + np.tile(target, 2) - ref)):
                        return shifted + target
            return pts + target
    except (OSError, ValueError, KeyError):
        return None


def _point_in_polygon_2d(u: np.ndarray, v: np.ndarray, poly: np.ndarray) -> np.ndarray:
    n = len(poly)
    inside = np.zeros(len(u), dtype=bool)
    j = n - 1
    for i in range(n):
        ui, vi = poly[i, 0], poly[i, 1]
        uj, vj = poly[j, 0], poly[j, 1]
        cond = ((vi > v) != (vj > v)) & (u < (uj - ui) * (v - vi) / np.where(np.abs(vj - vi) > 1e-30, vj - vi, 1e-30) + ui)
        inside ^= cond
        j = i
    return inside


def _parse_axis_unit_vec(axis_raw: Any) -> np.ndarray:
    if isinstance(axis_raw, str):
        token = axis_raw.strip().lower()
        vec = {'x': [1.0, 0.0, 0.0], 'y': [0.0, 1.0, 0.0], 'z': [0.0, 0.0, 1.0]}.get(token.lstrip('+-'), [0.0, 0.0, 1.0])
        if token.startswith('-'):
            vec = [-v for v in vec]
    else:
        vec = axis_raw
    d = np.asarray(vec, dtype=np.float64)
    dn = float(np.linalg.norm(d)) or 1.0
    return d / dn


def _cylinder_endpoints(
    spec: dict,
    domain_lo: np.ndarray | None = None,
    domain_hi: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, float] | None:
    if 'radius_m' not in spec:
        return None
    r = float(spec['radius_m'])
    if 'center_a_m' in spec and 'center_b_m' in spec:
        return np.asarray(spec['center_a_m'], dtype=np.float64), np.asarray(spec['center_b_m'], dtype=np.float64), r
    if 'center_xy_m' in spec:
        cx, cy = float(spec['center_xy_m'][0]), float(spec['center_xy_m'][1])
        if 'z_range_m' in spec:
            z0, z1 = float(spec['z_range_m'][0]), float(spec['z_range_m'][1])
            return np.array([cx, cy, z0], dtype=np.float64), np.array([cx, cy, z1], dtype=np.float64), r
        if domain_lo is not None and domain_hi is not None:
            return (
                np.array([cx, cy, float(domain_lo[2])], dtype=np.float64),
                np.array([cx, cy, float(domain_hi[2])], dtype=np.float64),
                r,
            )
    if 'center_m' in spec and 'z_range_m' in spec:
        cx, cy = float(spec['center_m'][0]), float(spec['center_m'][1])
        z0, z1 = float(spec['z_range_m'][0]), float(spec['z_range_m'][1])
        return np.array([cx, cy, z0], dtype=np.float64), np.array([cx, cy, z1], dtype=np.float64), r
    if ('base_m' in spec or 'center_m' in spec) and ('height_m' in spec or 'length_m' in spec):
        d = _parse_axis_unit_vec(spec.get('axis', [0.0, 0.0, 1.0]))
        length = float(spec.get('height_m', spec.get('length_m', 0.0)))
        if 'base_m' in spec:
            a = np.asarray(spec['base_m'], dtype=np.float64)
            return a, a + d * length, r
        c = np.asarray(spec['center_m'], dtype=np.float64)
        return c - 0.5 * d * length, c + 0.5 * d * length, r
    if 'center_m' in spec and domain_lo is not None and domain_hi is not None:
        c = np.asarray(spec['center_m'], dtype=np.float64)
        d = _parse_axis_unit_vec(spec.get('axis', [0.0, 0.0, 1.0]))
        corners = np.array(
            [[domain_lo[0] if (i & 1) == 0 else domain_hi[0],
              domain_lo[1] if (i & 2) == 0 else domain_hi[1],
              domain_lo[2] if (i & 4) == 0 else domain_hi[2]] for i in range(8)],
            dtype=np.float64,
        )
        proj = (corners - c[None, :]) @ d
        return c + float(proj.min()) * d, c + float(proj.max()) * d, r
    return None


def _shape_inside_mask(
    pts: np.ndarray,
    raw_spec: dict,
    *,
    domain_lo: np.ndarray | None = None,
    domain_hi: np.ndarray | None = None,
    tol: float = 0.,
    native_liquid: bool = False,
) -> np.ndarray:
    spec = _normalize_shape_entry(raw_spec, native_liquid=native_liquid) or raw_spec
    kind = _KIND_ALIASES.get(
        str(spec.get('kind') or spec.get('shape') or spec.get('type') or 'box').strip().lower(),
        'box',
    )
    bounds_val = spec.get('bounds_m') if 'bounds_m' in spec else spec.get('bounds')
    if kind == 'box' and bounds_val is not None:
        # Match particle_planes.native_box_exclusion_mask on world FP64
        # centres. Region ownership and curved shapes keep their own tolerance.
        if native_liquid:
            tol = 1.e-14
        b = np.asarray(bounds_val, dtype=np.float64)
        mask = np.all((pts >= b[None, :3] - tol) & (pts <= b[None, 3:] + tol), axis=1)
        for extra in spec.get('additional_bounds_m') or ():
            eb = np.asarray(extra, dtype=np.float64)
            if eb.size == 6:
                mask |= np.all((pts >= eb[None, :3] - tol) & (pts <= eb[None, 3:] + tol), axis=1)
        return mask
    if kind == 'sphere' and 'center_m' in spec and 'radius_m' in spec:
        c = np.asarray(spec['center_m'], dtype=np.float64)
        r = float(spec['radius_m']) + tol
        return np.sum((pts - c[None, :]) ** 2, axis=1) <= r * r
    if native_liquid and kind == 'cylinder' and 'center_m' in spec and 'radius_m' in spec:
        # Project about the supplied centre, even for an unbounded axis.
        axis = _parse_axis_unit_vec(spec.get('axis', [0., 0., 1.]))
        offset = pts - np.asarray(spec['center_m'], dtype=np.float64)
        axial = np.sum(offset * axis, axis=1)
        radial = offset - axial[:, None] * axis
        inside = np.sum(radial ** 2, axis=1) <= (float(spec['radius_m']) + tol) ** 2
        if spec.get('length_m') is not None:
            inside &= np.abs(axial) <= .5 * float(spec['length_m']) + tol
        return inside
    if kind in ('cylinder', 'capsule'):
        if domain_lo is None and len(pts):
            domain_lo = pts.min(axis=0)
            domain_hi = pts.max(axis=0)
        ep = _cylinder_endpoints(spec, domain_lo=domain_lo, domain_hi=domain_hi)
        if ep is None:
            return np.zeros(len(pts), dtype=bool)
        a, b, r = ep
        r += tol
        ab = b - a
        ab2 = float(np.dot(ab, ab))
        if ab2 <= 1e-30:
            return np.sum((pts - a[None, :]) ** 2, axis=1) <= r * r
        t = np.dot(pts - a[None, :], ab) / ab2
        if kind == 'cylinder':
            margin = tol / np.sqrt(ab2)
            in_axial = (t >= -margin) & (t <= 1.0 + margin)
            proj = a[None, :] + t[:, None] * ab[None, :]
            return in_axial & (np.sum((pts - proj) ** 2, axis=1) <= r * r)
        tc = np.clip(t, 0.0, 1.0)
        proj = a[None, :] + tc[:, None] * ab[None, :]
        return np.sum((pts - proj) ** 2, axis=1) <= r * r
    if kind == 'polygon_prism':
        if 'vertices_xy_m' in spec:
            poly = np.asarray(spec['vertices_xy_m'], dtype=np.float64)
            if 'z_range_m' in spec:
                z0, z1 = float(spec['z_range_m'][0]), float(spec['z_range_m'][1])
                in_z = (pts[:, 2] >= z0 - tol) & (pts[:, 2] <= z1 + tol)
            else:
                in_z = np.ones(len(pts), dtype=bool)
            return in_z & _point_in_polygon_2d(pts[:, 0], pts[:, 1], poly)
        if 'vertices_xz_m' in spec:
            poly = np.asarray(spec['vertices_xz_m'], dtype=np.float64)
            if 'y_range_m' in spec:
                y0, y1 = float(spec['y_range_m'][0]), float(spec['y_range_m'][1])
                in_y = (pts[:, 1] >= y0 - tol) & (pts[:, 1] <= y1 + tol)
            else:
                in_y = np.ones(len(pts), dtype=bool)
            return in_y & _point_in_polygon_2d(pts[:, 0], pts[:, 2], poly)
        if 'vertices_yz_m' in spec:
            poly = np.asarray(spec['vertices_yz_m'], dtype=np.float64)
            if 'x_range_m' in spec:
                x0, x1 = float(spec['x_range_m'][0]), float(spec['x_range_m'][1])
                in_x = (pts[:, 0] >= x0 - tol) & (pts[:, 0] <= x1 + tol)
            else:
                in_x = np.ones(len(pts), dtype=bool)
            return in_x & _point_in_polygon_2d(pts[:, 1], pts[:, 2], poly)
    return np.zeros(len(pts), dtype=bool)


def _analytical_aabb(
    entry: dict,
    *,
    domain_lo: np.ndarray | None = None,
    domain_hi: np.ndarray | None = None,
) -> np.ndarray | None:
    kind = entry.get('kind', 'box')
    bounds_val = entry.get('bounds_m') if 'bounds_m' in entry else entry.get('bounds')
    if kind == 'box' and bounds_val is not None:
        b = np.asarray(bounds_val, dtype=np.float64).copy()
        for extra in entry.get('additional_bounds_m') or ():
            eb = np.asarray(extra, dtype=np.float64)
            if eb.size == 6:
                b[:3] = np.minimum(b[:3], eb[:3])
                b[3:] = np.maximum(b[3:], eb[3:])
        return b
    if kind == 'sphere' and 'center_m' in entry and 'radius_m' in entry:
        c = np.asarray(entry['center_m'], dtype=np.float64)
        r = float(entry['radius_m'])
        return np.array([*(c - r).tolist(), *(c + r).tolist()], dtype=np.float64)
    if kind in ('cylinder', 'capsule'):
        ep = _cylinder_endpoints(entry, domain_lo=domain_lo, domain_hi=domain_hi)
        if ep is None:
            return None
        a, b, r = ep
        lo = np.minimum(a, b) - r
        hi = np.maximum(a, b) + r
        if domain_lo is not None and domain_hi is not None:
            lo = np.maximum(lo, domain_lo)
            hi = np.minimum(hi, domain_hi)
        return np.array([*lo.tolist(), *hi.tolist()], dtype=np.float64)
    if kind == 'polygon_prism':
        if 'vertices_xy_m' in entry and ('z_range_m' in entry or (domain_lo is not None and domain_hi is not None)):
            p = np.asarray(entry['vertices_xy_m'], dtype=np.float64)
            z0 = float(entry['z_range_m'][0]) if 'z_range_m' in entry else float(domain_lo[2])
            z1 = float(entry['z_range_m'][1]) if 'z_range_m' in entry else float(domain_hi[2])
            return np.array([p[:, 0].min(), p[:, 1].min(), z0, p[:, 0].max(), p[:, 1].max(), z1], dtype=np.float64)
        if 'vertices_xz_m' in entry and ('y_range_m' in entry or (domain_lo is not None and domain_hi is not None)):
            p = np.asarray(entry['vertices_xz_m'], dtype=np.float64)
            y0 = float(entry['y_range_m'][0]) if 'y_range_m' in entry else float(domain_lo[1])
            y1 = float(entry['y_range_m'][1]) if 'y_range_m' in entry else float(domain_hi[1])
            return np.array([p[:, 0].min(), y0, p[:, 1].min(), p[:, 0].max(), y1, p[:, 1].max()], dtype=np.float64)
        if 'vertices_yz_m' in entry and ('x_range_m' in entry or (domain_lo is not None and domain_hi is not None)):
            p = np.asarray(entry['vertices_yz_m'], dtype=np.float64)
            x0 = float(entry['x_range_m'][0]) if 'x_range_m' in entry else float(domain_lo[0])
            x1 = float(entry['x_range_m'][1]) if 'x_range_m' in entry else float(domain_hi[0])
            return np.array([x0, p[:, 0].min(), p[:, 1].min(), x1, p[:, 0].max(), p[:, 1].max()], dtype=np.float64)
    return None


def _apply_exclusions(
    pts: np.ndarray,
    exclusions: Any,
    *,
    domain_lo: np.ndarray | None = None,
    domain_hi: np.ndarray | None = None,
    tol: float = 0.,
    native_liquid: bool = False,
) -> np.ndarray:
    if not isinstance(exclusions, list) or not exclusions or not len(pts):
        return pts
    keep = np.ones(len(pts), dtype=bool)
    for exc in exclusions:
        if isinstance(exc, dict):
            keep &= ~_shape_inside_mask(pts, exc, domain_lo=domain_lo, domain_hi=domain_hi,
                                        tol=tol, native_liquid=native_liquid)
    return pts[keep]


def _box_mesh(lo: np.ndarray, hi: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    x0, y0, z0 = float(lo[0]), float(lo[1]), float(lo[2])
    x1, y1, z1 = float(hi[0]), float(hi[1]), float(hi[2])
    verts = np.array([
        [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
        [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
    ], dtype=np.float64)
    tris = np.array([
        [0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7],
        [0, 1, 5], [0, 5, 4], [2, 3, 7], [2, 7, 6],
        [1, 2, 6], [1, 6, 5], [3, 0, 4], [3, 4, 7],
    ], dtype=np.int32)
    return verts, tris


def _quat_wxyz_to_rotation_matrix(raw_quat) -> np.ndarray:
    if not isinstance(raw_quat, (list, tuple)) or len(raw_quat) != 4:
        return np.eye(3, dtype=np.float64)
    try:
        q = np.asarray([float(v) for v in raw_quat], dtype=np.float64)
    except (TypeError, ValueError):
        return np.eye(3, dtype=np.float64)
    if not np.isfinite(q).all():
        return np.eye(3, dtype=np.float64)
    norm = float(np.linalg.norm(q))
    if norm <= 1e-12:
        return np.eye(3, dtype=np.float64)
    return rotation_matrix(q)


def _rigid_file(body):
    geom = body.get('geometry') if isinstance(body.get('geometry'), dict) else body
    return geom.get('file') or geom.get('mesh') or body.get('mesh') or body.get('file')


def _rigid_world_meshes(root, parameters, warnings, *, asset_sources, document_assets, input_path):
    """Resolve each frozen instance once for both the display and refinement layers."""
    rigids = parameters.get('rigids')
    if not isinstance(rigids, list) or not rigids:
        return {}
    meshes = {}
    for idx, body in enumerate(rigids):
        if not isinstance(body, dict):
            continue
        geom = body.get('geometry') if isinstance(body.get('geometry'), dict) else body
        pose = body.get('initial_pose') if isinstance(body.get('initial_pose'), dict) else {}
        raw_offset = pose.get('translation_m')
        if raw_offset is None:
            raw_offset = body.get('position_m') or body.get('translation_m') or [0.0, 0.0, 0.0]
        try:
            offset = np.asarray([float(v) for v in raw_offset], dtype=np.float64)
            if offset.shape != (3,) or not np.isfinite(offset).all():
                offset = np.zeros(3, dtype=np.float64)
        except (TypeError, ValueError):
            offset = np.zeros(3, dtype=np.float64)
        raw_quat = (
            pose.get('quaternion_wxyz')
            or pose.get('rotation_quat_wxyz')
            or body.get('quaternion_wxyz')
            or body.get('rotation_quat_wxyz')
        )
        rot = _quat_wxyz_to_rotation_matrix(raw_quat)
        scale_raw = body.get('mesh_scale')
        if scale_raw is None:
            scale_raw = geom.get('scale', 1.0)
        scale = float(scale_raw)
        vertices = None
        tris_i32 = None
        file_ref = _rigid_file(body)
        if isinstance(file_ref, str) and file_ref.strip():
            resolved = _resolve_distribution_file(
                root, file_ref, asset_sources=asset_sources,
                document_assets=document_assets, input_path=input_path,
            )
            if resolved is not None and resolved.is_file():
                try:
                    if resolved.suffix.lower() == '.npz':
                        with np.load(resolved, allow_pickle=False) as rdata:
                            vk = next((k for k in ('vertices', 'vertices_m', 'positions', 'position_m', 'points', 'coordinates') if k in rdata.files), None)
                            tk = next((k for k in ('triangles', 'faces') if k in rdata.files), None)
                            if vk and tk:
                                v_raw = np.asarray(rdata[vk], dtype=np.float64)
                                t = np.asarray(rdata[tk], dtype=np.int32)
                                if v_raw.ndim == 2 and v_raw.shape[1] == 3 and t.ndim == 2 and t.shape[1] == 3 and len(t):
                                    vertices = (v_raw * scale) @ rot.T + offset[None, :]
                                    tris_i32 = t
                    elif resolved.suffix.lower() == '.stl':
                        tri_soup = read_stl(resolved).reshape(-1, 3)
                        vertices = (tri_soup * scale) @ rot.T + offset[None, :]
                        tris_i32 = np.arange(len(vertices), dtype=np.int32).reshape(-1, 3)
                    elif resolved.suffix.lower() == '.obj':
                        from particraft_cad.surface_import import _read_obj
                        v_raw, t = _read_obj(resolved)
                        if v_raw.ndim == 2 and v_raw.shape[1] == 3 and t.ndim == 2 and t.shape[1] == 3 and len(t):
                            vertices = (v_raw * scale) @ rot.T + offset[None, :]
                            tris_i32 = np.asarray(t, dtype=np.int32)
                except Exception:
                    vertices = None
        elif (geom.get('kind') or geom.get('shape')) in ('box', 'axis_aligned_box'):
            raw_b = geom.get('bounds_m') or geom.get('bounds')
            if isinstance(raw_b, (list, tuple)) and len(raw_b) == 6:
                blo = np.asarray(raw_b[:3], dtype=np.float64) * scale
                bhi = np.asarray(raw_b[3:], dtype=np.float64) * scale
                box_verts, tris_i32 = _box_mesh(blo, bhi)
                vertices = box_verts.astype(np.float64) @ rot.T + offset[None, :]
        if (vertices is not None and tris_i32 is not None and len(tris_i32)
                and np.isfinite(vertices).all() and tris_i32.min() >= 0 and tris_i32.max() < len(vertices)):
            meshes[idx] = (vertices, tris_i32)
        elif file_ref:
            name = body.get('id') or body.get('name') or idx + 1
            warnings.append(f'刚体 {name} 的网格缺失、无效或与冻结摘要不符，已省略该刚体及其表面加密。')
    return meshes


def _closed_rigids(parameters, meshes):
    from particraft_preprocessing.octree_preview import _FastSurfaceDistance

    for idx, (vertices, triangles) in meshes.items():
        body = parameters["rigids"][idx]
        geom = body.get("geometry") or {}
        mode = body.get("surface_mode", geom.get("surface_mode", "auto"))
        if mode in ("auto", "solid", "closed"):
            surface = _FastSurfaceDistance(vertices, triangles)
            if surface.is_closed:
                yield surface


def _outside_rigids(points, surfaces):
    for surface in surfaces:
        if not len(points):
            break
        points = points[~surface._inside_closed_mesh(points)]
    return points


def _write_rigid_meshes(parameters, meshes, output, manifest, *, origin):
    out_meta = []
    for idx, (vertices, tris_i32) in meshes.items():
        body = parameters['rigids'][idx]
        verts_f32 = np.ascontiguousarray(vertices - origin, dtype='<f4')
        v_file = f'rigid_{idx}_vertices.npy'
        t_file = f'rigid_{idx}_triangles.npy'
        np.save(output / v_file, verts_f32, allow_pickle=False)
        np.save(output / t_file, tris_i32, allow_pickle=False)
        _record_npy_identity(manifest, output, v_file)
        _record_npy_identity(manifest, output, t_file)
        out_meta.append({
            'id': str(body.get('id') or body.get('name') or f'rigid_{idx + 1}'),
            'label': str(body.get('label') or body.get('name') or body.get('id') or f'刚体 {idx + 1}'),
            'vertices': v_file,
            'origin_offset_m': origin.tolist(),
            'triangles': t_file,
            'triangle_count': int(len(tris_i32)),
        })
    return out_meta


def _sample_box_positions(axes, initial, remaining_budget, mode, phase, *, lengths=None):
    from particraft_preprocessing.octree_preview import particle_axis_centres

    bounds = np.asarray(initial['bounds_m'], dtype=float)
    if bounds.shape != (6,) or not np.isfinite(bounds).all() or np.any(bounds[:3] >= bounds[3:]):
        raise ValueError('初始长方体须提供六个有效且按各轴递增的边界坐标。')
    per_axis = _per_axis(initial['npp_cell'])
    margin = 1.e-12 if mode == 'center' else 0.
    candidates = [int(np.count_nonzero((edges[:-1] < upper + margin) & (edges[1:] > lower - margin))) * npp
                  for edges, lower, upper, npp in zip(axes.values(), bounds[:3], bounds[3:], per_axis)]
    if not all(candidates):
        return None, per_axis, '该相的初始区域与背景网格没有有效交集。'
    if math.prod(candidates) > remaining_budget or max(candidates) > MAX_CANDIDATES:
        return None, per_axis, '该相超出本地初始粒子预览的容量。'
    check_allocation(math.prod(candidates) * 3 * 8)
    xyz = [particle_axis_centres(edges, lo, hi, npp, mode, phase, length=length)
           for edges, lo, hi, npp, length in zip(axes.values(), bounds[:3], bounds[3:], per_axis,
                                                  lengths if lengths is not None else (None,) * 3)]
    xyz = [coords[keep] for coords, keep in xyz]
    if not all(len(coords) for coords in xyz):
        return None, per_axis, '该相的初始区域与背景网格没有有效交集。'
    z, y, x = np.meshgrid(*reversed(xyz), indexing='ij')
    return np.column_stack((x.ravel(), y.ravel(), z.ravel())), per_axis, None


def _record_npy_identity(manifest, output_dir: Path, filename: str) -> None:
    identities = manifest.get('artifact_identity')
    if isinstance(identities, dict):
        path = output_dir / filename
        with path.open('rb') as handle:
            digest = hashlib.file_digest(handle, 'sha256').hexdigest()
        identities[filename] = {'sha256': digest, 'bytes': int(path.stat().st_size)}


def _unified_preview(root, parameters, validation_id, input_path, *, asset_sources=None, document_assets=None,
                     preview_binding=None, output=None, validation_warnings=(), cad_diagnostics=None):
    grid = parameters['grid']
    grid_kind = grid.get('kind')
    lengths = None
    warnings = []
    if preview_binding:
        references = [_rigid_file(body) for body in parameters.get('rigids', [])]
        references.extend(entry.get('file') for phase in ('mpm', 'fluid')
                          for entry in _phase_initial_entries(parameters, phase) if entry['kind'] == 'distribution')
        if any(ref and not str(ref).startswith('asset:') for ref in references):
            raise ValueError('预览引用了未冻结的外部文件，请登记资产并重新校验。')
    meshes = _rigid_world_meshes(root, parameters, warnings, asset_sources=asset_sources,
                                 document_assets=document_assets, input_path=input_path)
    if preview_binding and warnings:
        raise ValueError('刚体网格无法核实，请重新校验。')
    live_tree = None
    seed_tree = None
    if grid_kind == 'uniform':
        counts, lengths = grid['cells'], grid['lengths_m']
        if len(counts) != 3 or any(type(n) is not int or n < 1 or n > MAX_CANDIDATES for n in counts):
            raise ValueError('统一 MPM 背景网格三轴数量须为有效正整数。')
        values = dict(zip(('nx', 'ny', 'nz', 'Lx', 'Ly', 'Lz'), [*counts, *lengths]))
        axes = _uniform_axes(dict(values, origin=grid.get('origin_m', [0, 0, 0])))
    elif grid_kind in ('orthogonal', 'rectilinear'):
        from particraft_preprocessing.axes import validate_axis
        axes = {axis: validate_axis(grid['axes_m'][axis]) for axis in 'xyz'}
    elif grid_kind == 'octree':
        from particraft_preprocessing.octree_preview import build_octree_from_unified_spec
        live_tree, seed_tree = build_octree_from_unified_spec(
            grid, parameters, root_dir=root, input_path=input_path, rigid_meshes=meshes, warnings=warnings,
        )
        axes = live_tree.axes_m
        # Static particle inspection uses fixed and particle refinements only.
        # Live wall, rigid and free-surface markers belong to the display grid.
        if not grid.get('refinement') and not grid.get('particle_refinement'):
            seed_tree = None
        elif np.any(live_tree.level) and grid.get('adapt'):
            fixed, particles = build_octree_from_unified_spec(dict(grid, adapt=False))
            seed_tree = particles or fixed
        else:
            seed_tree = seed_tree or live_tree
    else:
        return None
    if axes is None:
        return None
    from particraft_preprocessing.boundary_ports import build_boundary_ports_preview

    grid_lo = np.array([float(axes[a][0]) for a in 'xyz'], dtype=np.float64)
    grid_hi = np.array([float(axes[a][-1]) for a in 'xyz'], dtype=np.float64)
    origin = grid_lo if max(abs(grid_lo).max(), abs(grid_hi).max()) >= 1024 else np.zeros(3)
    surfaces = list(_closed_rigids(parameters, meshes)) if parameters.get("fluid") else []
    dom_bounds = [*grid_lo.tolist(), *grid_hi.tolist()]
    root_dx = [float(np.mean(np.diff(axes[a]))) for a in 'xyz']
    oct_max_lvl = int(live_tree.max_level) if live_tree is not None else 0
    finest_dx = [d / float(1 << oct_max_lvl) for d in root_dx]
    boundary_ports = build_boundary_ports_preview(
        parameters,
        dom_bounds,
        root_cell_size_m=root_dx,
        finest_cell_size_m=finest_dx,
        max_level=oct_max_lvl,
    )
    has_inlet_ports = any(p.get('role') == 'inlet' for p in boundary_ports)

    from particraft_preprocessing.octree_preview import (
        native_box_chunks, phase_seed_mode, sample_octree_box_positions, uses_native_box_chunks, validate_fluid_boxes,
    )

    sets, positions, phase_id_chunks, omitted = [], [], [], {}
    total_stored = 0
    total_true = 0
    seed_counts = {}
    phase_true_counts = {'solid': 0, 'fluid': 0}
    for key, phase, phase_code in (('mpm', 'solid', 0), ('fluid', 'fluid', 1)):
        if key not in parameters:
            continue
        entries = _phase_initial_entries(parameters, key)
        if not entries:
            raw_sec = parameters.get(key)
            if (
                key == 'fluid'
                and has_inlet_ports
                and isinstance(raw_sec, dict)
                and not raw_sec.get('initial')
                and not raw_sec.get('regions')
            ):
                continue
            omitted[phase] = '该相的初始化需要求解器提供原生粒子预览。'
            continue
        mode = phase_seed_mode(parameters, key)
        phase_chunks = []
        phase_per_axis = None
        phase_true = 0
        default_npp = (parameters.get(key) or {}).get('npp_cell', [2, 2, 2])
        fluid_regions = key == 'fluid' and bool(parameters[key].get('regions'))
        initial = parameters[key].get('initial') or {}
        if fluid_regions:
            default_npp = initial.get('npp_cell', 8)
        tolerance = 1.e-12 if key == 'fluid' else 0.
        seed_counts[key] = [0] * len(entries)
        for entry_idx, entry in enumerate(entries):
            kind = entry.get('kind')
            if kind in _ANALYTICAL_KINDS:
                aabb = _analytical_aabb(entry, domain_lo=grid_lo, domain_hi=grid_hi)
                npp_val = entry.get('npp_cell', default_npp)
                if aabb is None or npp_val is None:
                    omitted[phase] = '该相的解析区域缺少完整边界或 npp_cell 参数。'
                    continue
                boxes = [aabb.tolist()]
                if kind == 'box' and entry.get('additional_bounds_m'):
                    boxes = [entry['bounds_m'], *entry['additional_bounds_m']]
                    if key == 'fluid' and not fluid_regions:
                        spans = grid_hi - grid_lo if 'axes_m' in grid else grid['lengths_m']
                        validate_fluid_boxes(boxes, spans)
                per_axis = _per_axis(npp_val)
                remaining = MAX_CANDIDATES - total_true - phase_true
                chunks = []
                if key == 'fluid' and kind == 'box' and uses_native_box_chunks(parameters):
                    try:
                        for bounds in boxes:
                            for pts, _ in native_box_chunks(grid, per_axis, bounds, max_candidates=remaining):
                                remaining -= len(pts)
                                pts = _apply_exclusions(pts, entry.get('exclusions'), domain_lo=grid_lo,
                                                        domain_hi=grid_hi, tol=tolerance, native_liquid=True)
                                pts = _outside_rigids(pts, surfaces)
                                if len(pts):
                                    chunks.append(pts)
                    except OverflowError:
                        omitted[phase] = '候选粒子数量超出单次预览上限。'
                        continue
                    phase_per_axis = list(per_axis)
                    seed_counts[key][entry_idx] = sum(map(len, chunks))
                    phase_true += seed_counts[key][entry_idx]
                    phase_chunks.extend(chunks)
                    continue
                for bounds in boxes:
                    box_entry = dict(bounds_m=bounds, npp_cell=npp_val)
                    if seed_tree is not None:
                        pts, reason = sample_octree_box_positions(
                            seed_tree, box_entry, per_axis, remaining, mode=mode, phase=key,
                        )
                    else:
                        pts, _, reason = _sample_box_positions(axes, box_entry, remaining, mode, key, lengths=lengths)
                    if reason:
                        omitted[phase] = reason
                        continue
                    remaining -= len(pts)
                    chunks.append(pts)
                if not chunks:
                    continue
                pts = np.concatenate(chunks) if len(chunks) > 1 else chunks[0]
                if kind != 'box':
                    pts = pts[_shape_inside_mask(pts, entry, domain_lo=grid_lo, domain_hi=grid_hi, tol=tolerance)]
                if key == 'mpm' and len(entries) > 1 and len(pts):
                    for later in entries[entry_idx + 1:]:
                        if later.get('kind') in _ANALYTICAL_KINDS:
                            later_mask = _shape_inside_mask(pts, later, domain_lo=grid_lo, domain_hi=grid_hi)
                            if later.get('exclusions'):
                                exc_keep = np.ones(len(pts), dtype=bool)
                                for exc in later['exclusions']:
                                    if isinstance(exc, dict):
                                        exc_keep &= ~_shape_inside_mask(pts, exc, domain_lo=grid_lo, domain_hi=grid_hi)
                                later_mask &= exc_keep
                            pts = pts[~later_mask]
                phase_per_axis = list(per_axis)
            elif kind == 'distribution' and entry.get('file'):
                npz_path = _resolve_distribution_file(
                    root, entry['file'], asset_sources=asset_sources,
                    document_assets=document_assets, input_path=input_path,
                )
                if npz_path is None:
                    if preview_binding:
                        raise ValueError('粒子分布资产无法核实，请重新校验。')
                    omitted[phase] = '未找到该相引用的粒子分布资产文件。'
                    continue
                pts = _load_distribution_positions(
                    npz_path,
                    grid_lo=grid_lo,
                    grid_hi=grid_hi,
                    reference_bounds_m=None if fluid_regions else entry.get('reference_bounds_m'),
                )
                if pts is None or not len(pts):
                    if preview_binding:
                        raise ValueError('粒子分布资产缺少有效三维坐标，请重新校验。')
                    omitted[phase] = '该相的粒子分布资产不含有效三维坐标。'
                    continue
            else:
                continue
            excluded = list(entry.get('exclusions') or ())
            if fluid_regions:
                # Later regions erase earlier material even where the new
                # region subsequently excludes centres of its own.
                excluded.extend(initial.get('exclusions') or ())
                excluded.extend(e for e in entries[entry_idx + 1:] if e['kind'] in _ANALYTICAL_KINDS)
            native_liquid = key == 'fluid' and not fluid_regions and kind in ('box', 'distribution')
            pts = _apply_exclusions(pts, excluded, domain_lo=grid_lo, domain_hi=grid_hi,
                                    tol=tolerance, native_liquid=native_liquid)
            if key == "fluid" and kind == "box":
                pts = _outside_rigids(pts, surfaces)
            if len(pts):
                seed_counts[key][entry_idx] = len(pts)
                phase_true += len(pts)
                phase_chunks.append(pts)
        if not phase_chunks:
            continue
        check_allocation(phase_true * 3 * 4)
        combined_raw = np.concatenate(phase_chunks, axis=0) if len(phase_chunks) > 1 else phase_chunks[0]
        combined = np.ascontiguousarray(combined_raw - origin, dtype='<f4')
        sets.append(dict(
            phase=phase,
            start=total_stored,
            count=len(combined),
            true_count=phase_true,
            **({'particles_per_axis': phase_per_axis} if phase_per_axis else {}),
        ))
        positions.append(combined)
        phase_id_chunks.append(np.full(len(combined), phase_code, dtype=np.uint8))
        total_stored += len(combined)
        total_true += phase_true
        phase_true_counts[phase] = phase_true
    source = dict(kind=SOLVER_INPUT, objects=[], validation_id=validation_id, input_path=input_path,
                  input_sha256=_parameter_digest(parameters), particles_omitted=bool(omitted), omitted_phases=omitted)
    output = output or root / 'discretization' / ('input-' + uuid4().hex)
    manifest = generate_discretization(output, axes, source=source, particles_per_axis=None, prepare_preview=False)
    manifest.update(role='solver_input_preview', dataset_role='solver_input_preview')
    manifest["origin_offset_m"] = manifest["grid"]["origin_offset_m"] = origin.tolist()
    if live_tree is not None:
        lo_f32 = np.ascontiguousarray(live_tree.lower_m - origin, dtype='<f4')
        sz_f32 = np.ascontiguousarray(live_tree.size_m, dtype='<f4')
        lvl_u8 = np.ascontiguousarray(live_tree.level, dtype=np.uint8)
        digest_h = hashlib.sha256()
        digest_h.update(lo_f32.tobytes())
        digest_h.update(sz_f32.tobytes())
        topo_digest = digest_h.hexdigest()[:16]
        np.save(output / 'octree_leaf_lower.npy', lo_f32, allow_pickle=False)
        np.save(output / 'octree_leaf_size.npy', sz_f32, allow_pickle=False)
        np.save(output / 'octree_leaf_level.npy', lvl_u8, allow_pickle=False)
        for fname in (
            'octree_leaf_lower.npy',
            'octree_leaf_size.npy',
            'octree_leaf_level.npy',
        ):
            _record_npy_identity(manifest, output, fname)
        manifest['grid'].update(
            kind='octree',
            root_cell_counts=list(manifest['grid']['cell_counts']),
            cell_count=int(live_tree.nleaf),
            leaf_count=int(live_tree.nleaf),
            max_level=int(live_tree.max_level),
            leaf_lower='octree_leaf_lower.npy',
            leaf_size='octree_leaf_size.npy',
            leaf_level='octree_leaf_level.npy',
            topology_digest=topo_digest,
        )
        manifest['method']['grid_discretization'] = 'morton_octree_balanced_26n'
    else:
        manifest['grid']['kind'] = 'uniform' if grid_kind == 'uniform' else 'orthogonal'
    if total_stored:
        check_allocation(total_stored * (3 * 4 + 1))
        all_positions_f32 = np.ascontiguousarray(
            np.concatenate(positions, axis=0) if len(positions) > 1 else positions[0],
            dtype='<f4',
        )
        all_phase_ids_u8 = np.ascontiguousarray(
            np.concatenate(phase_id_chunks, axis=0) if len(phase_id_chunks) > 1 else phase_id_chunks[0],
            dtype=np.uint8,
        )
        np.save(output / 'positions.npy', all_positions_f32, allow_pickle=False)
        np.save(output / 'phase_ids.npy', all_phase_ids_u8, allow_pickle=False)
        _record_npy_identity(manifest, output, 'positions.npy')
        _record_npy_identity(manifest, output, 'phase_ids.npy')
        manifest['particles'] = dict(
            origin_offset_m=origin.tolist(),
            seed_counts=seed_counts,
            count=total_true,
            stored_count=total_stored,
            positions='positions.npy',
            phase_ids='phase_ids.npy',
            phase_sets=sets,
            solid_particle_count=phase_true_counts['solid'],
            fluid_particle_count=phase_true_counts['fluid'],
        )
        manifest['preview']['particle_total_count'] = total_true
        manifest['method']['particle_initialization'] = 'unified_solver_input_preview'
    if cad_diagnostics:
        manifest['cad_diagnostics'] = cad_diagnostics
    warnings.extend(validation_warnings)
    if warnings:
        manifest['warnings'] = warnings
    rigids_meta = _write_rigid_meshes(parameters, meshes, output, manifest, origin=origin)
    if rigids_meta:
        manifest['rigids'] = rigids_meta
    manifest['boundary_ports'] = boundary_ports
    preview_cache.seal(manifest, preview_binding)
    path = output / 'manifest.json'
    atomic_json(path, manifest)
    return path, manifest


def build(root: Path, parameters: dict, *, validation_id: str, input_path: str, solver_id=None,
          grid_axes=None, asset_sources=None, document_assets=None, preview_binding=None,
          output=None, validation_warnings=(), cad_diagnostics=None) -> tuple[Path, dict] | None:
    """Write a preview dataset for octree/orthogonal/uniform unified or solid/legacy inputs."""
    root = root.resolve()
    if solver_id == UNIFIED_SOLVER:
        return _unified_preview(
            root, parameters, validation_id, input_path,
            asset_sources=asset_sources, document_assets=document_assets,
            preview_binding=preview_binding, output=output, validation_warnings=validation_warnings,
            cad_diagnostics=cad_diagnostics,
        )
    if solver_id == 'mpm.implicit.solid':
        axes = {name: np.asarray(axis, dtype=float) for name, axis in zip('xyz', grid_axes)} if grid_axes else None
        return _solid_preview(root, parameters, validation_id, input_path, axes)
    axes = _uniform_axes(parameters.get('grid'))
    if axes is None:
        return None
    shapes, volume = _bodies(root, parameters)
    per_axis = _per_axis((parameters.get('particles') or {}).get('npp_cell', 8))
    cells = math.prod(len(axes[a]) - 1 for a in 'xyz')
    with_particles = bool(shapes) and cells * math.prod(per_axis) <= MAX_CANDIDATES
    digest = _parameter_digest(parameters)
    source = dict(kind=SOLVER_INPUT, objects=[], validation_id=validation_id, input_path=input_path,
                  input_sha256=digest, bodies=[name for name, _ in shapes],
                  particles_per_axis=list(per_axis), particles_omitted=bool(shapes) and not with_particles)
    output = root / 'discretization' / ('input-' + uuid4().hex)

    def classifier(points):
        mask = np.zeros(len(points), dtype=bool)
        for _, classify in shapes:
            mask |= classify(points)
        return mask

    manifest = generate_discretization(
        output, axes, classifier if with_particles else None, source=source,
        particles_per_axis=per_axis if with_particles else None,
        exact_volume=volume if with_particles else None, prepare_preview=False,
        method=dict(containment='solver_input_preview', mesh_test='ray_parity_x') if with_particles else None)
    return output / 'manifest.json', manifest
