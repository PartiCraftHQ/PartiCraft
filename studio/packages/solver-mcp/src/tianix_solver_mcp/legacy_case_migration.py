"""Schema-driven migration for pre-v1 legacy case YAML/JSON dictionaries into UnifiedCase v1.

Pure open-host implementation: depends only on the Python standard library and
the public UnifiedCase v1 schema contract (zero imports from private solver
internals). Never mutates caller input dicts or files on disk.
"""
from __future__ import annotations

import copy
import math
from typing import Any


_LEGACY_TOP_MARKERS = frozenset({
    'case',
    'water',
    'particles',
    'contact',
    'material',
    'pressure',
})
_UNIFIED_PHASE_KEYS = frozenset({'mpm', 'fluid', 'rigids'})
_LEGACY_GRID_KEYS = frozenset({'nx', 'ny', 'nz', 'Lx', 'Ly', 'Lz'})

_PLANE_ALIASES: dict[str, str] = {
    'xmin': 'x_min',
    'x_min': 'x_min',
    'xmax': 'x_max',
    'x_max': 'x_max',
    'ymin': 'y_min',
    'y_min': 'y_min',
    'ymax': 'y_max',
    'y_max': 'y_max',
    'zmin': 'z_min',
    'z_min': 'z_min',
    'zmax': 'z_max',
    'z_max': 'z_max',
}

_PLANE_NORMAL_AXIS: dict[str, str] = {
    'x_min': 'x',
    'x_max': 'x',
    'y_min': 'y',
    'y_max': 'y',
    'z_min': 'z',
    'z_max': 'z',
}

_ALLOWED_GEOSTATIC_KEYS = frozenset({
    'enable',
    'k0',
    'surface_z',
    'surface_z_m',
    'surface_effective_pressure_pa',
    'rebalance_time',
    'rebalance_min_time',
    'rebalance_damping',
    'rebalance_mean_velocity_tolerance',
    'rebalance_consecutive_checks',
    'mode',
    'steps',
    'gravity_ramp',
})

_ALLOWED_FLUID_FLOW_KEYS = frozenset({
    'initial_profile',
    'initial_shape',
    'initial_radius',
    'initial_center',
    'initial_velocity_gradient',
    'potential_axes',
})

_ALLOWED_BOUNDARY_FACE_KEYS = frozenset({
    'name',
    'id',
    'kind',
    'shape',
    'normal',
    'bounds_m',
    'center_m',
    'center_a_m',
    'center_b_m',
    'center_xy_m',
    'radius_m',
    'span_m',
    'length_m',
    'axis',
    'polygon_2d_m',
    'x_range_m',
    'y_range_m',
    'z_range_m',
    'vertices_xy_m',
    'vertices_xz_m',
    'vertices_yz_m',
    'velocity_m_s',
    'flow_rate_m3_s',
    'active_time_s',
    'profile',
    'profile_axis',
    'profile_axes',
    'keyframes',
    'outlet_mode',
    'mode',
    'pressure_pa',
    'unidirectional',
    'allow_backflow',
})

_ALLOWED_COUPLING_PASSTHROUGH_KEYS = frozenset({
    'drag_model',
    'biot_alpha',
    'porous_interface_width_cells',
    'fixed_skeleton',
    'initial_pressure',
    'impermeable',
    'grain_diameter_m',
})

_ALLOWED_CONSTITUTIVE_BLOCKS = frozenset({
    'drucker_prager',
    'dp',
    'mohr_coulomb',
    'mc',
    'j2',
    'mcc',
    'saniclay',
    'saniclay_rh',
    'custom',
})

_ALLOWED_OUTPUT_KEYS = frozenset({
    'frame_count',
    'time_interval',
    'csv_history',
    'write_vtu',
    'contact_csv_stride',
})

_MOTION_KIND_ALIASES: dict[str, str] = {
    'fixed': 'fixed',
    'static': 'fixed',
    'constant_velocity': 'constant_velocity',
    'translation_path': 'translation_path',
    'pose_table': 'pose_table',
    'dynamic': 'dynamic',
    'free_6dof': 'dynamic',
    '6dof': 'dynamic',
    'controller': 'controller',
}


def _is_number(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(float(value))


def _as_float_list(value: object, expected_len: int | None = None) -> list[float] | None:
    if not isinstance(value, (list, tuple)):
        return None
    if expected_len is not None and len(value) != expected_len:
        return None
    if not all(_is_number(v) for v in value):
        return None
    return [float(v) for v in value]


def _normalize_plane(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    return _PLANE_ALIASES.get(raw.strip().lower())


def is_legacy_pre_v1_case(parameters: object) -> bool:
    """Return True iff *parameters* is a pre-v1 legacy case lacking ``schema_version``."""
    if not isinstance(parameters, dict):
        return False
    if parameters.get('schema_version') is not None:
        return False
    if any(key in parameters for key in _UNIFIED_PHASE_KEYS):
        return False
    if any(key in parameters for key in _LEGACY_TOP_MARKERS):
        return True
    if isinstance(parameters.get('solver'), dict):
        return True
    grid = parameters.get('grid')
    if isinstance(grid, dict) and any(key in grid for key in _LEGACY_GRID_KEYS):
        return True
    return False


def _migrate_grid(raw_grid: Any, dropped: list[str]) -> dict[str, Any]:
    if not isinstance(raw_grid, dict):
        return {}
    out: dict[str, Any] = {}
    if isinstance(raw_grid.get('axes_m'), dict):
        out['kind'] = str(raw_grid.get('kind') or 'orthogonal')
        out['axes_m'] = copy.deepcopy(raw_grid['axes_m'])
    elif all(k in raw_grid for k in ('nx', 'ny', 'nz', 'Lx', 'Ly', 'Lz')):
        out['kind'] = 'uniform'
        out['cells'] = [int(raw_grid['nx']), int(raw_grid['ny']), int(raw_grid['nz'])]
        out['lengths_m'] = [float(raw_grid['Lx']), float(raw_grid['Ly']), float(raw_grid['Lz'])]
    else:
        if isinstance(raw_grid.get('kind'), str):
            out['kind'] = raw_grid['kind']
        if isinstance(raw_grid.get('cells'), (list, tuple)):
            out['cells'] = [int(v) for v in raw_grid['cells']]
        if isinstance(raw_grid.get('lengths_m'), (list, tuple)):
            out['lengths_m'] = [float(v) for v in raw_grid['lengths_m']]

    raw_origin = raw_grid.get('origin_m') if raw_grid.get('origin_m') is not None else raw_grid.get('origin')
    origin_vec = _as_float_list(raw_origin, 3)
    if origin_vec is not None:
        out['origin_m'] = origin_vec

    for passthrough in ('max_level', 'cut_cell_seeding', 'refinement', 'adapt'):
        if passthrough in raw_grid:
            out[passthrough] = copy.deepcopy(raw_grid[passthrough])

    for legacy_key in ('adaptivity', 'nx', 'ny', 'nz', 'Lx', 'Ly', 'Lz', 'origin'):
        if legacy_key in raw_grid and legacy_key not in out:
            dropped.append(f'grid.{legacy_key}')
    return out


def _migrate_loads(raw: dict[str, Any], dropped: list[str]) -> dict[str, Any]:
    raw_loads = raw.get('loads') if isinstance(raw.get('loads'), dict) else {}
    gravity_src = None
    for candidate in (
        raw_loads.get('gravity_m_s2'),
        raw_loads.get('body_acceleration'),
        raw_loads.get('gravity'),
        raw.get('gravity_m_s2'),
        raw.get('body_acceleration'),
    ):
        if candidate is not None:
            gravity_src = candidate
            break
    gravity_vec = _as_float_list(gravity_src, 3)
    if gravity_vec is None:
        gravity_vec = [0.0, 0.0, -9.81]
    out: dict[str, Any] = {'gravity_m_s2': gravity_vec}

    if isinstance(raw_loads.get('central_potential'), dict):
        out['central_potential'] = copy.deepcopy(raw_loads['central_potential'])
    for scalar_key in ('body_ramp_time', 'gravity_ramp_s'):
        if raw_loads.get(scalar_key) is not None and _is_number(raw_loads[scalar_key]):
            out[scalar_key] = float(raw_loads[scalar_key])
    if isinstance(raw_loads.get('surface_pressures'), list):
        out['surface_pressures'] = copy.deepcopy(raw_loads['surface_pressures'])

    raw_geo = raw_loads.get('geostatic')
    if isinstance(raw_geo, dict):
        geo: dict[str, Any] = {}
        if 'enable' in raw_geo:
            geo['enable'] = bool(raw_geo['enable'])
        elif 'enabled' in raw_geo:
            geo['enable'] = bool(raw_geo['enabled'])
        if 'surface_z' in raw_geo and _is_number(raw_geo['surface_z']):
            geo['surface_z'] = float(raw_geo['surface_z'])
        elif 'surface_z_m' in raw_geo and _is_number(raw_geo['surface_z_m']):
            geo['surface_z_m'] = float(raw_geo['surface_z_m'])
        elif 'top_z' in raw_geo and _is_number(raw_geo['top_z']):
            geo['surface_z'] = float(raw_geo['top_z'])
        for key, val in raw_geo.items():
            if key in geo or key in ('enabled', 'top_z'):
                continue
            if key in _ALLOWED_GEOSTATIC_KEYS and val is not None:
                geo[key] = copy.deepcopy(val)
            else:
                dropped.append(f'loads.geostatic.{key}')
        if geo:
            out['geostatic'] = geo
    return out


def _migrate_time(raw: dict[str, Any], dropped: list[str]) -> dict[str, Any]:
    raw_time = raw.get('time') if isinstance(raw.get('time'), dict) else {}
    raw_solver = raw.get('solver') if isinstance(raw.get('solver'), dict) else {}
    out: dict[str, Any] = {}

    for key in ('end_s', 'total_time', 'end_time', 'end_time_s', 'duration_s', 'duration'):
        val = raw_time.get(key) if raw_time.get(key) is not None else raw_solver.get(key)
        if val is not None and _is_number(val):
            out['end_s'] = float(val)
            break

    for target_key, aliases in (
        ('initial_dt_s', ('initial_dt_s', 'initial_dt', 'dt_s', 'dt')),
        ('min_dt_s', ('min_dt_s', 'min_dt')),
        ('max_dt_s', ('max_dt_s', 'max_dt')),
    ):
        for alias in aliases:
            val = raw_time.get(alias) if raw_time.get(alias) is not None else raw_solver.get(alias)
            if val is not None and _is_number(val) and float(val) > 0.0:
                out[target_key] = float(val)
                break

    for key in raw_solver:
        if key not in ('total_time', 'end_time', 'end_time_s', 'end_s', 'duration_s', 'duration',
                       'dt', 'dt_s', 'initial_dt', 'initial_dt_s', 'min_dt', 'min_dt_s', 'max_dt', 'max_dt_s'):
            dropped.append(f'solver.{key}')
    return out


def _migrate_rigids(
    rigid_bodies: list[dict[str, Any]],
    pair_friction: dict[str, float],
    default_friction: float | None,
) -> list[dict[str, Any]]:
    rigids: list[dict[str, Any]] = []
    for idx, body in enumerate(rigid_bodies):
        rid = str(body.get('id') or body.get('name') or f'rigid_{idx}').strip() or f'rigid_{idx}'
        geom = body.get('geometry') if isinstance(body.get('geometry'), dict) else {}

        mesh_ref = None
        for candidate in (geom.get('file'), body.get('mesh'), body.get('file')):
            if isinstance(candidate, str) and candidate.strip():
                mesh_ref = candidate.strip()
                break
        if mesh_ref is None:
            mesh_ref = '<asset>'

        topology = str(geom.get('topology') or body.get('surface_mode') or '').strip().lower()
        surface_mode = 'open' if topology == 'open' else 'closed'

        entry: dict[str, Any] = {
            'id': rid,
            'mesh': mesh_ref,
            'surface_mode': surface_mode,
        }

        friction = None
        for cand in (body.get('friction_coefficient'), body.get('friction'), pair_friction.get(rid), default_friction):
            if cand is not None and _is_number(cand):
                friction = float(cand)
                break
        if friction is not None and friction >= 0.0:
            entry['friction_coefficient'] = friction

        if isinstance(body.get('water_permeable'), bool):
            entry['water_permeable'] = body['water_permeable']

        # Optional initial pose
        pose: dict[str, Any] = {}
        raw_pose = body.get('initial_pose') if isinstance(body.get('initial_pose'), dict) else {}
        trans = _as_float_list(
            raw_pose.get('translation_m')
            if raw_pose.get('translation_m') is not None
            else (raw_pose.get('translation') if raw_pose.get('translation') is not None else body.get('translation')),
            3,
        )
        if trans is not None:
            pose['translation_m'] = trans
        quat = _as_float_list(
            raw_pose.get('quaternion_wxyz')
            if raw_pose.get('quaternion_wxyz') is not None
            else body.get('quaternion_wxyz'),
            4,
        )
        if quat is not None:
            pose['quaternion_wxyz'] = quat
        if pose:
            entry['initial_pose'] = pose

        # Motion block
        raw_motion = body.get('motion')
        motion: dict[str, Any] = {'kind': 'fixed'}
        if isinstance(raw_motion, str) and raw_motion.strip():
            token = raw_motion.strip().lower()
            motion['kind'] = _MOTION_KIND_ALIASES.get(token, token)
            if body.get('velocity') is not None:
                vel = _as_float_list(body['velocity'], 3)
                if vel is not None:
                    motion['velocity_m_s'] = vel
        elif isinstance(raw_motion, dict):
            motion = copy.deepcopy(raw_motion)
            raw_kind = str(motion.get('kind') or 'fixed').strip().lower()
            motion['kind'] = _MOTION_KIND_ALIASES.get(raw_kind, raw_kind)
            if 'velocity' in motion and 'velocity_m_s' not in motion:
                motion['velocity_m_s'] = motion.pop('velocity')
            if 'pose_table' in motion and 'file' not in motion:
                pt = motion.pop('pose_table')
                if isinstance(pt, dict):
                    pt = pt.get('file') or pt.get('path') or pt.get('csv')
                if isinstance(pt, str) and pt.strip():
                    motion['file'] = pt.strip()
        entry['motion'] = motion
        rigids.append(entry)
    return rigids


def _migrate_solid_material(mat_raw: dict[str, Any]) -> dict[str, Any]:
    model = str(mat_raw.get('model') or 'linear_elastic').strip().lower()
    density = mat_raw.get('density_kg_m3') if mat_raw.get('density_kg_m3') is not None else mat_raw.get('density')
    out: dict[str, Any] = {
        'model': model,
        'density_kg_m3': float(density) if _is_number(density) else 1800.0,
    }
    e_val = mat_raw.get('E_pa') if mat_raw.get('E_pa') is not None else mat_raw.get('E')
    if e_val is not None and _is_number(e_val):
        out['E_pa'] = float(e_val)
    nu_val = mat_raw.get('nu')
    if nu_val is not None and _is_number(nu_val):
        out['nu'] = float(nu_val)

    frictional = mat_raw.get('frictional')
    if isinstance(frictional, dict):
        if model in ('drucker_prager', 'dp'):
            target = 'drucker_prager'
            sub: dict[str, Any] = {}
            for k in ('phi_deg', 'psi_deg', 'cohesion', 'cohesion_pa', 'tensile_strength', 'tensile_strength_pa',
                      'hardening_modulus', 'lode_match', 'k0'):
                if k in frictional and frictional[k] is not None:
                    sub[k] = float(frictional[k]) if _is_number(frictional[k]) else copy.deepcopy(frictional[k])
            if sub:
                out[target] = sub
        elif model in ('mohr_coulomb', 'mc'):
            target = 'mohr_coulomb'
            sub = {}
            if frictional.get('phi_deg') is not None and _is_number(frictional['phi_deg']):
                sub['phi_deg'] = float(frictional['phi_deg'])
            if frictional.get('psi_deg') is not None and _is_number(frictional['psi_deg']):
                sub['psi_deg'] = float(frictional['psi_deg'])
            coh = frictional.get('cohesion_pa') if frictional.get('cohesion_pa') is not None else frictional.get('cohesion')
            if coh is not None and _is_number(coh):
                sub['cohesion_pa'] = float(coh)
            ts = frictional.get('tensile_strength_pa') if frictional.get('tensile_strength_pa') is not None else frictional.get('tensile_strength')
            if ts is not None and _is_number(ts):
                sub['tensile_strength_pa'] = float(ts)
            if sub:
                out[target] = sub

    for block_key in _ALLOWED_CONSTITUTIVE_BLOCKS:
        if isinstance(mat_raw.get(block_key), dict) and block_key not in out:
            out[block_key] = copy.deepcopy(mat_raw[block_key])
    return out


def _migrate_boundary(
    raw_boundary: Any,
    water_flow: dict[str, Any],
    *,
    water_enabled: bool,
    solid_enabled: bool,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    periodic_x = bool(water_enabled and water_flow.get('periodic_x'))
    periodic_planes: set[str] = set()
    if periodic_x:
        out['periodic'] = ['x']
        periodic_planes = {'x_min', 'x_max'}

    faces_by_plane: dict[str, dict[str, Any]] = {}
    walls: list[dict[str, Any]] = []

    raw_flow_bounds = water_flow.get('boundaries') if water_enabled else None
    if isinstance(raw_flow_bounds, list):
        for item in raw_flow_bounds:
            if not isinstance(item, dict):
                continue
            plane = _normalize_plane(item.get('plane'))
            if not plane or plane in periodic_planes:
                continue
            face: dict[str, Any] = {'plane': plane}
            for k, v in item.items():
                if k == 'plane' or v is None:
                    continue
                if k == 'velocity':
                    face['velocity_m_s'] = copy.deepcopy(v)
                elif k in _ALLOWED_BOUNDARY_FACE_KEYS:
                    face[k] = copy.deepcopy(v)
            faces_by_plane[plane] = face

    fixed_planes = raw_boundary.get('fixed_planes') if isinstance(raw_boundary, dict) else None
    if isinstance(fixed_planes, list):
        for item in fixed_planes:
            if not isinstance(item, dict):
                continue
            plane = _normalize_plane(item.get('plane'))
            if not plane or plane in periodic_planes:
                continue
            raw_axes = item.get('axes')
            axes = [str(a).strip().lower() for a in raw_axes if isinstance(a, str) and str(a).strip().lower() in ('x', 'y', 'z')] if isinstance(raw_axes, (list, tuple)) else []
            if water_enabled:
                if plane in faces_by_plane:
                    continue
                normal_axis = _PLANE_NORMAL_AXIS.get(plane)
                axes_set = set(axes)
                kind = 'wall' if (len(axes_set) >= 3 or (axes_set and normal_axis and axes_set != {normal_axis})) else 'slip'
                faces_by_plane[plane] = {'plane': plane, 'kind': kind}
            elif solid_enabled:
                walls.append({'plane': plane, 'axes': axes or [_PLANE_NORMAL_AXIS[plane]]})

    if periodic_x and not faces_by_plane:
        for plane in ('y_min', 'y_max', 'z_min', 'z_max'):
            faces_by_plane[plane] = {'plane': plane, 'kind': 'slip'}

    if faces_by_plane:
        out['faces'] = list(faces_by_plane.values())
    if walls:
        out['walls'] = walls

    if isinstance(raw_boundary, dict):
        for passthrough in ('inlets', 'outlets', 'planes', 'tractions', 'seepage_faces', 'fluxes', 'wave_zones', 'viscous_absorbing'):
            if passthrough in raw_boundary and raw_boundary[passthrough] is not None:
                out[passthrough] = copy.deepcopy(raw_boundary[passthrough])
    return out


def _migrate_output(raw_output: Any, dropped: list[str]) -> dict[str, Any]:
    if not isinstance(raw_output, dict):
        return {}
    out: dict[str, Any] = {}
    for key, val in raw_output.items():
        if key in _ALLOWED_OUTPUT_KEYS and val is not None:
            if key == 'frame_count':
                if not isinstance(val, bool) and isinstance(val, (int, float)) and int(val) >= 2:
                    out['frame_count'] = int(val)
            elif key == 'time_interval':
                if _is_number(val) and float(val) > 0.0:
                    out['time_interval'] = float(val)
            elif key == 'contact_csv_stride':
                if not isinstance(val, bool) and isinstance(val, (int, float)) and int(val) >= 1:
                    out['contact_csv_stride'] = int(val)
            elif key in ('csv_history', 'write_vtu'):
                out[key] = bool(val)
        else:
            dropped.append(f'output.{key}')
    if 'frame_count' in out and 'time_interval' in out:
        out.pop('time_interval', None)
        dropped.append('output.time_interval')
    return out


def initial_geometry_filter(parameters: dict) -> dict | None:
    """The seed's enclosing box is distinct from the filter applied to that box."""
    fluid = parameters.get('fluid')
    flow = fluid.get('flow') if isinstance(fluid, dict) else None
    if not isinstance(flow, dict) or not flow.get('initial_shape'):
        return None
    result = {'shape': flow['initial_shape']}
    for key in ('radius', 'center'):
        if 'initial_' + key in flow:
            result[key + '_m'] = copy.deepcopy(flow['initial_' + key])
    return result


def migrate_legacy_case(
    raw_params: dict[str, Any],
    *,
    fallback_name: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Convert a pre-v1 legacy case dictionary to a schema-compliant UnifiedCase v1 dict.

    Returns ``(migrated_parameters, report)``. Does not mutate *raw_params*.
    """
    if not isinstance(raw_params, dict):
        raise ValueError('旧版算例迁移需要对象字典输入。')

    dropped: list[str] = []
    mapped_sections: list[str] = []
    notes: list[str] = []

    out: dict[str, Any] = {
        'schema_version': 1,
        'solver': 'coupled',
    }

    case_meta = raw_params.get('case') if isinstance(raw_params.get('case'), dict) else {}
    case_name = case_meta.get('name') or raw_params.get('name') or fallback_name
    if isinstance(case_name, str) and case_name.strip():
        out['name'] = case_name.strip()

    # Grid, loads, time
    grid_out = _migrate_grid(raw_params.get('grid'), dropped)
    if grid_out:
        out['grid'] = grid_out
        mapped_sections.append('grid')

    out['loads'] = _migrate_loads(raw_params, dropped)
    mapped_sections.append('loads')

    time_out = _migrate_time(raw_params, dropped)
    if time_out:
        out['time'] = time_out
        mapped_sections.append('time')

    # Inspect phases & contact bodies
    water_raw = raw_params.get('water') if isinstance(raw_params.get('water'), dict) else None
    water_enabled = bool(water_raw is not None and water_raw.get('enabled', True))
    particles_raw = raw_params.get('particles') if isinstance(raw_params.get('particles'), dict) else None
    contact_raw = raw_params.get('contact') if isinstance(raw_params.get('contact'), dict) else None
    contact_enabled = bool(contact_raw is not None and contact_raw.get('enabled', True))
    coupling_raw = raw_params.get('coupling') if isinstance(raw_params.get('coupling'), dict) else {}

    deformable_bodies: list[dict[str, Any]] = []
    rigid_bodies: list[dict[str, Any]] = []
    pair_friction: dict[str, float] = {}
    default_friction: float | None = None
    if contact_enabled and contact_raw is not None:
        if _is_number(contact_raw.get('friction')):
            default_friction = float(contact_raw['friction'])
        raw_pairs = contact_raw.get('pairs')
        if isinstance(raw_pairs, list):
            for pair in raw_pairs:
                if not isinstance(pair, dict) or not _is_number(pair.get('friction')):
                    continue
                pf = float(pair['friction'])
                for end_key in ('body_a', 'body_b'):
                    bname = pair.get(end_key)
                    if isinstance(bname, str) and bname.strip():
                        pair_friction.setdefault(bname.strip(), pf)
        raw_bodies = contact_raw.get('bodies')
        if isinstance(raw_bodies, list):
            for body in raw_bodies:
                if not isinstance(body, dict):
                    continue
                btype = str(body.get('type') or 'rigid').strip().lower()
                if btype == 'deformable':
                    deformable_bodies.append(body)
                else:
                    rigid_bodies.append(body)

    solid_enabled = bool((particles_raw is not None and particles_raw.get('enabled', False)) or deformable_bodies)

    # Rigids
    rigids_out = _migrate_rigids(rigid_bodies, pair_friction, default_friction) if rigid_bodies else []
    if rigids_out:
        out['rigids'] = rigids_out
        mapped_sections.append('rigids')

    # Fluid
    water_flow = water_raw.get('flow') if (water_enabled and isinstance(water_raw, dict) and isinstance(water_raw.get('flow'), dict)) else {}
    if water_enabled and water_raw is not None:
        mu: float
        if 'dynamic_viscosity' in coupling_raw and _is_number(coupling_raw['dynamic_viscosity']):
            mu = float(coupling_raw['dynamic_viscosity'])
        elif 'dynamic_viscosity' in water_raw and _is_number(water_raw['dynamic_viscosity']):
            mu = float(water_raw['dynamic_viscosity'])
        elif 'viscosity' in water_raw and _is_number(water_raw['viscosity']):
            mu = float(water_raw['viscosity'])
        else:
            mu = 0.001

        fluid_mat: dict[str, Any] = {
            'model': str(water_raw.get('model') or 'newtonian'),
            'density_kg_m3': float(water_raw['density']) if _is_number(water_raw.get('density')) else 1000.0,
            'dynamic_viscosity_pa_s': mu,
        }
        if not solid_enabled and _is_number(water_raw.get('bulk_modulus')):
            fluid_mat['bulk_modulus_pa'] = float(water_raw['bulk_modulus'])

        fluid_out: dict[str, Any] = {'material': fluid_mat}

        if isinstance(water_raw.get('file'), str) and water_raw['file'].strip():
            fluid_init: dict[str, Any] = {'kind': 'distribution', 'file': water_raw['file'].strip()}
        elif water_raw.get('box') is not None:
            box_vec = _as_float_list(water_raw.get('box'), 6)
            if box_vec is not None:
                fluid_init = {
                    'kind': 'box',
                    'bounds_m': box_vec,
                    'npp_cell': copy.deepcopy(water_raw.get('npp_cell', [2, 2, 2])),
                }
            else:
                fluid_init = {}
        else:
            fluid_init = {}
        raw_vel = water_raw.get('velocity_m_s') if water_raw.get('velocity_m_s') is not None else water_raw.get('velocity')
        if fluid_init and raw_vel is not None:
            fluid_init['velocity_m_s'] = copy.deepcopy(raw_vel)
        if fluid_init:
            fluid_out['initial'] = fluid_init

        fs_out: dict[str, Any] = {}
        if _is_number(water_raw.get('free_surface_z')):
            fs_out['z_m'] = float(water_raw['free_surface_z'])
        if _is_number(water_raw.get('particle_shifting_strength')):
            fs_out['particle_shifting_strength'] = float(water_raw['particle_shifting_strength'])
        if fs_out:
            fluid_out['free_surface'] = fs_out

        flow_out: dict[str, Any] = {}
        for fkey in _ALLOWED_FLUID_FLOW_KEYS:
            if fkey in water_flow and water_flow[fkey] is not None:
                flow_out[fkey] = copy.deepcopy(water_flow[fkey])
        if flow_out:
            fluid_out['flow'] = flow_out

        rigid_no_slip = water_flow.get('rigid_no_slip')
        has_impermeable_rigid = any(not r.get('water_permeable', False) for r in rigids_out)
        if rigid_no_slip is True and mu > 0.0 and has_impermeable_rigid:
            fluid_out['rigid_boundary'] = 'no_slip'
        elif rigid_no_slip is False and has_impermeable_rigid:
            fluid_out['rigid_boundary'] = 'slip'

        out['fluid'] = fluid_out
        mapped_sections.append('fluid')

    # Solid MPM (strictly gated on solid_enabled so pure-fluid cases never emit mpm/coupling)
    if solid_enabled:
        mat_raw = raw_params.get('material') if isinstance(raw_params.get('material'), dict) else {}
        mpm_out: dict[str, Any] = {'material': _migrate_solid_material(mat_raw)}

        mpm_init: dict[str, Any] = {}
        if particles_raw and isinstance(particles_raw.get('file'), str) and particles_raw['file'].strip():
            mpm_init = {'kind': 'distribution', 'file': particles_raw['file'].strip()}
        elif particles_raw and _as_float_list(particles_raw.get('box'), 6) is not None:
            mpm_init = {
                'kind': 'box',
                'bounds_m': _as_float_list(particles_raw['box'], 6),
                'npp_cell': copy.deepcopy(particles_raw.get('npp_cell', [2, 2, 2])),
            }
        elif deformable_bodies:
            first_geom = deformable_bodies[0].get('geometry') if isinstance(deformable_bodies[0].get('geometry'), dict) else {}
            shape = str(first_geom.get('shape') or '').strip().lower()
            if isinstance(first_geom.get('file'), str) and first_geom['file'].strip():
                mpm_init = {'kind': 'distribution', 'file': first_geom['file'].strip()}
            elif shape == 'box' and _as_float_list(first_geom.get('bounds'), 6) is not None:
                mpm_init = {
                    'kind': 'box',
                    'bounds_m': _as_float_list(first_geom['bounds'], 6),
                    'npp_cell': copy.deepcopy((particles_raw or {}).get('npp_cell', [2, 2, 2])),
                }
        if not mpm_init:
            mpm_init = {'kind': 'distribution', 'file': '<asset>'}
            notes.append('particles 已启用但未提供显式 file/box，已置占位符 <asset> 交由目录资产消歧绑定。')

        if particles_raw:
            raw_svel = particles_raw.get('velocity_m_s') if particles_raw.get('velocity_m_s') is not None else particles_raw.get('velocity')
            if raw_svel is not None:
                mpm_init['velocity_m_s'] = copy.deepcopy(raw_svel)
        mpm_out['initial'] = mpm_init
        out['mpm'] = mpm_out
        mapped_sections.append('mpm')

        # Coupling only when both solid and fluid are active
        if water_enabled and water_raw is not None:
            coupling_out: dict[str, Any] = {}
            porosity = mat_raw.get('porosity') if mat_raw.get('porosity') is not None else coupling_raw.get('porosity')
            if _is_number(porosity):
                coupling_out['porosity'] = float(porosity)
            perm = coupling_raw.get('permeability_m2') if coupling_raw.get('permeability_m2') is not None else coupling_raw.get('permeability')
            if _is_number(perm):
                coupling_out['permeability_m2'] = float(perm)
            forch = coupling_raw.get('forchheimer_per_m') if coupling_raw.get('forchheimer_per_m') is not None else coupling_raw.get('inertial_drag_coefficient')
            if _is_number(forch) and float(forch) > 0.0:
                coupling_out['forchheimer_per_m'] = float(forch)
            if _is_number(water_raw.get('bulk_modulus')):
                coupling_out['water_bulk_modulus_pa'] = float(water_raw['bulk_modulus'])
            for ckey in _ALLOWED_COUPLING_PASSTHROUGH_KEYS:
                if ckey in coupling_raw and coupling_raw[ckey] is not None:
                    coupling_out[ckey] = copy.deepcopy(coupling_raw[ckey])
            for ckey in coupling_raw:
                if ckey not in ('porosity', 'permeability', 'permeability_m2', 'forchheimer_per_m',
                                'inertial_drag_coefficient', 'dynamic_viscosity', *_ALLOWED_COUPLING_PASSTHROUGH_KEYS):
                    dropped.append(f'coupling.{ckey}')
            if coupling_out:
                out['coupling'] = coupling_out
                mapped_sections.append('coupling')

    # Boundary
    boundary_out = _migrate_boundary(
        raw_params.get('boundary'),
        water_flow,
        water_enabled=water_enabled,
        solid_enabled=solid_enabled,
    )
    if boundary_out:
        out['boundary'] = boundary_out
        mapped_sections.append('boundary')

    # Output
    output_out = _migrate_output(raw_params.get('output'), dropped)
    if output_out:
        out['output'] = output_out
        mapped_sections.append('output')

    for obsolete_top in ('pressure', 'diagnostics'):
        if obsolete_top in raw_params:
            dropped.append(obsolete_top)
    if not solid_enabled:
        for ignored_solid in ('material', 'particles'):
            if ignored_solid in raw_params:
                dropped.append(ignored_solid)

    report: dict[str, Any] = {
        'migrated': True,
        'source_format': 'pre-v1',
        'target_schema_version': 1,
        'mapped_sections': mapped_sections,
        'dropped_legacy_keys': dropped,
        'notes': notes,
    }
    if geometry := initial_geometry_filter(out):
        report['fluid_geometry_filter'] = geometry
    return out, report
