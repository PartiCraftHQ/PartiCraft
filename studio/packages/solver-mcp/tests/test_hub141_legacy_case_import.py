"""HUB-141: Universal pre-v1 legacy case migration and same-dir / assets.json disambiguation."""
from __future__ import annotations

import copy
from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import jsonschema
import numpy as np
import pytest
import yaml

from tianix_solver_mcp import integration_tools as tools
from tianix_solver_mcp.input_preview import load_case_parameters_from_path
from tianix_solver_mcp.legacy_case_migration import is_legacy_pre_v1_case, migrate_legacy_case


SCHEMA_PATH = (
    Path(__file__).resolve().parents[3]
    / 'contracts'
    / 'solver_public'
    / 'case.schema.json'
)
REAL_PRE_V1_CASES = (
    r'纯流体\圆柱绕流',
    r'纯流体\开尔文-亥姆霍兹不稳定性',
    r'纯流体\水滴振荡',
    r'流固耦合\04_三维弹塑性土球入水冲击',
    r'流固耦合\05_水下颗粒滑坡涌浪',
)


def _schema_validator() -> jsonschema.Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding='utf-8'))
    return jsonschema.Draft202012Validator(schema)


def _write_v1_particles_npz(path: Path, count: int = 4, offset: float = 0.0) -> str:
    pts = np.zeros((count, 3), dtype=np.float64)
    pts[:, 0] = np.linspace(0.2 + offset, 0.8 + offset, count)
    pts[:, 1] = 0.25
    pts[:, 2] = 0.25
    vol = np.full(count, 1.0e-3, dtype=np.float64)
    np.savez(
        path,
        version=np.int32(1),
        positions=pts,
        domain_sizes=np.full((count, 3), 0.1, dtype=np.float64),
        mass=vol * 1800.0,
        volume=vol,
        particle_id=np.arange(count, dtype=np.int64),
    )
    return sha256(path.read_bytes()).hexdigest()


def _write_legacy_particles_npz(path: Path, count: int = 4) -> str:
    pts = np.zeros((count, 3), dtype=np.float64)
    pts[:, 0] = np.linspace(0.2, 0.8, count)
    pts[:, 1] = 0.25
    pts[:, 2] = 0.25
    np.savez(
        path,
        position=pts,
        domain_size=np.full((count, 3), 0.1, dtype=np.float64),
        volume=np.full(count, 1.0e-3, dtype=np.float64),
        particle_id=np.arange(count, dtype=np.int64),
    )
    return sha256(path.read_bytes()).hexdigest()


def _write_v1_mesh_npz(path: Path, shift_x: float = 0.0) -> str:
    verts = np.array(
        [
            [0.0 + shift_x, 0.0, 0.0],
            [0.2 + shift_x, 0.0, 0.0],
            [0.2 + shift_x, 0.2, 0.0],
            [0.0 + shift_x, 0.2, 0.2],
        ],
        dtype=np.float64,
    )
    tris = np.array([[0, 1, 2], [0, 1, 3], [1, 2, 3], [2, 0, 3]], dtype=np.int32)
    np.savez(
        path,
        version=np.int32(1),
        vertices=verts,
        triangles=tris,
        face_ids=np.arange(len(tris), dtype=np.int32),
    )
    return sha256(path.read_bytes()).hexdigest()


def _write_legacy_mesh_npz(path: Path, shift_x: float = 0.0) -> str:
    verts = np.array(
        [
            [0.0 + shift_x, 0.0, 0.0],
            [0.2 + shift_x, 0.0, 0.0],
            [0.2 + shift_x, 0.2, 0.0],
            [0.0 + shift_x, 0.2, 0.2],
        ],
        dtype=np.float64,
    )
    faces = np.array([[0, 1, 2], [0, 1, 3], [1, 2, 3], [2, 0, 3]], dtype=np.int64)
    np.savez(path, vertices=verts, faces=faces)
    return sha256(path.read_bytes()).hexdigest()


def _fake_upload(path: Path, **kwargs) -> dict:
    digest = sha256(path.read_bytes()).hexdigest()
    return {'artifact_id': f'art-{digest[:12]}', 'sha256': digest, 'role': kwargs.get('role', path.stem)}


# ---------------------------------------------------------------------------
# 1. Pure unit tests for legacy_case_migration.py
# ---------------------------------------------------------------------------

def test_standard_v1_and_v11_cases_are_zero_touch_passthrough(tmp_path):
    v1_case = copy.deepcopy(tools.UNIFIED_STARTER_TEMPLATES['coupled_fsi_octree'])
    assert is_legacy_pre_v1_case(v1_case) is False
    v1_int = copy.deepcopy(v1_case)
    v1_int['schema_version'] = 1
    assert is_legacy_pre_v1_case(v1_int) is False

    # Even without schema_version, a minimal v1-style dict with mpm/fluid/rigids must not trigger legacy migration
    assert is_legacy_pre_v1_case({'mpm': {'regions': []}}) is False
    assert is_legacy_pre_v1_case({'files': ['asset:seed']}) is False

    # Importing a standard v1 case reports legacy_migrated=False and preserves parameters
    root = tmp_path / 'ws'
    root.mkdir()
    case_path = root / 'case.json'
    standard_case = copy.deepcopy(tools.UNIFIED_STARTER_TEMPLATES['dry_solid_geostatic'])
    case_path.write_text(json.dumps(standard_case), encoding='utf-8')
    with patch.object(tools.engineering, 'reconcile'):
        res = tools._import_solver_case(
            root,
            SimpleNamespace(upload_artifact=_fake_upload),
            {},
            {'case_path': 'case.json', 'validate': False},
        )
    assert res['legacy_migrated'] is False
    assert 'legacy_migration' not in res
    assert res['parameters']['schema_version'] == '1.1'


def test_migrate_pure_fluid_periodic_and_inviscid_central_potential():
    validator = _schema_validator()

    # Periodic pure fluid with dummy disabled particles/material
    raw_periodic = {
        'case': {'name': 'periodic-shear'},
        'grid': {'adaptivity': 'none', 'nx': 64, 'ny': 1, 'nz': 64, 'Lx': 1.0, 'Ly': 0.02, 'Lz': 1.0},
        'particles': {'enabled': False},
        'material': {'model': 'linear_elastic', 'E': 1e5, 'nu': 0.3, 'density': 1800.0},
        'water': {
            'enabled': True,
            'box': [0, 0, 0, 1.0, 0.02, 1.0],
            'npp_cell': [2, 1, 2],
            'density': 1.0,
            'flow': {'periodic_x': True, 'initial_profile': 'ngsolve_kh'},
        },
        'coupling': {'dynamic_viscosity': 1.0e-5},
        'loads': {'body_acceleration': [0, 0, 0]},
        'boundary': {
            'fixed_planes': [
                {'plane': 'xmin', 'axes': ['x']},
                {'plane': 'xmax', 'axes': ['x']},
                {'plane': 'ymin', 'axes': ['y']},
                {'plane': 'ymax', 'axes': ['y']},
                {'plane': 'zmin', 'axes': ['z']},
                {'plane': 'zmax', 'axes': ['z']},
            ],
        },
        'solver': {'total_time': 2.0, 'damping': 0.0, 'verbose': False},
        'output': {'dir': 'D:/old/out', 'frame_count': 41, 'write_npz': True, 'write_vtu': False, 'csv_history': True},
    }
    raw_snapshot = copy.deepcopy(raw_periodic)
    assert is_legacy_pre_v1_case(raw_periodic) is True
    migrated, report = migrate_legacy_case(raw_periodic)
    assert raw_periodic == raw_snapshot  # input must never be mutated
    assert report['migrated'] is True
    assert list(validator.iter_errors(migrated)) == []
    assert 'mpm' not in migrated and 'coupling' not in migrated
    assert migrated['loads']['gravity_m_s2'] == [0.0, 0.0, 0.0]
    assert migrated['boundary']['periodic'] == ['x']
    planes = [f['plane'] for f in migrated['boundary']['faces']]
    assert 'x_min' not in planes and 'x_max' not in planes
    assert set(planes) == {'y_min', 'y_max', 'z_min', 'z_max'}
    assert 'dir' not in migrated['output'] and 'write_npz' not in migrated['output']

    # Inviscid droplet with negative origin & central_potential
    raw_droplet = {
        'case': {'name': 'oscillating-drop'},
        'grid': {'nx': 40, 'ny': 1, 'nz': 40, 'Lx': 5.0, 'Ly': 0.05, 'Lz': 5.0, 'origin': [-2.5, 0.0, -2.5]},
        'particles': {'enabled': False},
        'water': {
            'enabled': True,
            'box': [-1.0, 0.0, -1.0, 1.0, 0.05, 1.0],
            'npp_cell': [4, 1, 4],
            'density': 1.0,
            'bulk_modulus': 2.0e6,
            'free_surface_z': 1.0,
            'flow': {
                'rigid_no_slip': True,  # must NOT emit rigid_boundary='no_slip' when viscosity==0 or no rigid
                'initial_shape': 'circle_xz',
                'initial_center': [0.0, 0.025, 0.0],
                'initial_radius': 1.0,
                'initial_velocity_gradient': [1, 0, 0, 0, 0, 0, 0, 0, -1],
                'potential_axes': ['x', 'z'],
            },
        },
        'coupling': {'dynamic_viscosity': 0.0, 'permeability': 1.0e-6},
        'loads': {
            'body_acceleration': [0.0, 0.0, 0.0],
            'central_potential': {'W': 1.0, 'center': [0.0, 0.025, 0.0]},
        },
        'solver': {'total_time': 10.0, 'initial_dt': 0.01, 'max_dt': 0.02},
        'output': {'frame_count': 21, 'time_interval': 0.5, 'engineering_render_mode': 'none'},
    }
    mig_drop, _ = migrate_legacy_case(raw_droplet)
    assert list(validator.iter_errors(mig_drop)) == []
    assert mig_drop['grid']['origin_m'] == [-2.5, 0.0, -2.5]
    assert mig_drop['fluid']['material']['dynamic_viscosity_pa_s'] == 0.0
    assert mig_drop['fluid']['material']['bulk_modulus_pa'] == 2.0e6
    assert 'rigid_boundary' not in mig_drop['fluid']
    assert mig_drop['loads']['central_potential'] == {'W': 1.0, 'center': [0.0, 0.025, 0.0]}
    assert mig_drop['time'] == {'end_s': 10.0, 'initial_dt_s': 0.01, 'max_dt_s': 0.02}
    # frame_count and time_interval are mutually exclusive in schema
    assert mig_drop['output'] == {'frame_count': 21}


def test_migrate_coupled_fsi_with_deformable_and_rigid_contact():
    validator = _schema_validator()
    raw_fsi = {
        'case': {'name': 'fsi-slope-mc'},
        'grid': {'nx': 40, 'ny': 1, 'nz': 20, 'Lx': 4.0, 'Ly': 0.1, 'Lz': 2.0},
        'particles': {'enabled': True, 'npp_cell': [2, 1, 2]},
        'water': {
            'enabled': True,
            'box': [0, 0, 0, 4.0, 0.1, 1.5],
            'npp_cell': [2, 1, 2],
            'density': 1000.0,
            'bulk_modulus': 2.0e9,
            'free_surface_z': 1.5,
            'particle_shifting_strength': 0.005,
        },
        'material': {
            'model': 'mohr_coulomb',
            'E': 5.0e6,
            'nu': 0.3,
            'density': 1650.0,
            'porosity': 0.38,
            'frictional': {'phi_deg': 25.0, 'cohesion': 1000.0, 'psi_deg': 2.0, 'tensile_strength': 100.0},
        },
        'coupling': {
            'permeability': 1.0e-8,
            'dynamic_viscosity': 0.001,
            'inertial_drag_coefficient': 120.0,
            'porosity_dependent_permeability': False,
        },
        'loads': {
            'geostatic': {'enable': True, 'discrete_balance': False, 'top_z': 1.2, 'k0': 0.6},
        },
        'contact': {
            'enabled': True,
            'friction': 0.15,
            'bodies': [
                {'name': 'soil', 'type': 'deformable', 'geometry': {'shape': 'particles', 'file': r'F:\old\soil.npz'}},
                {
                    'name': 'chute',
                    'type': 'rigid',
                    'motion': 'fixed',
                    'geometry': {'shape': 'mesh', 'file': r'F:\old\chute.npz', 'topology': 'open'},
                },
            ],
        },
        'solver': {'total_time': 1.2},
        'output': {'frame_count': 25, 'csv_history': True},
    }
    mig, _ = migrate_legacy_case(raw_fsi)
    assert list(validator.iter_errors(mig)) == []
    assert mig['loads']['gravity_m_s2'] == [0.0, 0.0, -9.81]
    assert mig['loads']['geostatic'] == {'enable': True, 'surface_z': 1.2, 'k0': 0.6}
    assert mig['mpm']['material']['mohr_coulomb'] == {
        'phi_deg': 25.0,
        'psi_deg': 2.0,
        'cohesion_pa': 1000.0,
        'tensile_strength_pa': 100.0,
    }
    assert mig['mpm']['initial'] == {'kind': 'distribution', 'file': r'F:\old\soil.npz'}
    assert mig['coupling'] == {
        'porosity': 0.38,
        'permeability_m2': 1.0e-8,
        'forchheimer_per_m': 120.0,
        'water_bulk_modulus_pa': 2.0e9,
    }
    assert mig['rigids'] == [{
        'id': 'chute',
        'mesh': r'F:\old\chute.npz',
        'surface_mode': 'open',
        'friction_coefficient': 0.15,
        'motion': {'kind': 'fixed'},
    }]


# ---------------------------------------------------------------------------
# 2. Cross-machine stale path & <asset> + assets.json disambiguation tests
# ---------------------------------------------------------------------------

def test_stale_path_recovery_same_dir_and_v1_twin_upgrade(tmp_path):
    root = tmp_path / 'ws'
    root.mkdir()
    case_dir = root / 'pkg'
    case_dir.mkdir()

    # Ship BOTH legacy soil.npz (missing positions/mass) and v1 asset-000.npz in assets.json
    _write_legacy_particles_npz(case_dir / 'soil.npz', count=6)
    v1_sha = _write_v1_particles_npz(case_dir / 'asset-000.npz', count=6)
    _write_legacy_mesh_npz(case_dir / 'slope.npz')
    mesh_sha = _write_v1_mesh_npz(case_dir / 'asset-001.npz')
    (case_dir / 'assets.json').write_text(
        json.dumps({
            'asset-000.npz': {'original': r'E:\old\asset-000.npz', 'sha256': v1_sha},
            'asset-001.npz': {'original': r'E:\old\asset-001.npz', 'sha256': mesh_sha},
        }),
        encoding='utf-8',
    )
    legacy_case = {
        'case': {'name': 'stale-twin'},
        'grid': {'nx': 10, 'ny': 10, 'nz': 10, 'Lx': 1.0, 'Ly': 1.0, 'Lz': 1.0},
        'particles': {'enabled': True, 'file': r'F:\nonexistent_machine\dir\soil.npz'},
        'water': {'enabled': True, 'box': [0, 0, 0, 1, 1, 0.5], 'density': 1000.0},
        'material': {'model': 'linear_elastic', 'E': 1e6, 'nu': 0.3, 'density': 1800.0, 'porosity': 0.35},
        'coupling': {'permeability': 1e-9, 'dynamic_viscosity': 0.001},
        'contact': {
            'enabled': True,
            'bodies': [{'name': 'base', 'type': 'rigid', 'motion': 'fixed',
                        'geometry': {'shape': 'mesh', 'file': r'F:\nonexistent_machine\dir\slope.npz'}}],
        },
        'loads': {'body_acceleration': [0, 0, -9.81]},
        'solver': {'total_time': 0.1},
    }
    (case_dir / 'case.yaml').write_text(yaml.safe_dump(legacy_case), encoding='utf-8')

    with patch.object(tools.engineering, 'reconcile'):
        res = tools._import_solver_case(
            root,
            SimpleNamespace(upload_artifact=_fake_upload),
            {},
            {'case_path': 'pkg', 'validate': False},
        )
    assert res['legacy_migrated'] is True
    by_role = {a['role']: a['sha256'] for a in res['assets']}
    p_role = res['parameters']['mpm']['initial']['file'].removeprefix('asset:')
    m_role = res['parameters']['rigids'][0]['mesh'].removeprefix('asset:')
    assert by_role[p_role] == v1_sha
    assert by_role[m_role] == mesh_sha


def test_placeholder_disambiguation_by_npz_kind_and_ambiguity_rejection(tmp_path):
    root = tmp_path / 'ws'
    root.mkdir()
    case_dir = root / 'mixed'
    case_dir.mkdir()

    p_sha = _write_v1_particles_npz(case_dir / 'asset-000.npz', count=5)
    m_sha = _write_v1_mesh_npz(case_dir / 'asset-001.npz')
    (case_dir / 'assets.json').write_text(
        json.dumps({
            'asset-000.npz': {'original': r'E:\old\p.npz', 'sha256': p_sha},
            'asset-001.npz': {'original': r'E:\old\m.npz', 'sha256': m_sha},
        }),
        encoding='utf-8',
    )
    case_doc = {
        'schema_version': 1,
        'solver': 'coupled',
        'name': 'placeholder-disambig',
        'grid': {'kind': 'uniform', 'cells': [8, 8, 8], 'lengths_m': [1.0, 1.0, 1.0]},
        'loads': {'gravity_m_s2': [0.0, 0.0, -9.81]},
        'time': {'end_s': 0.1},
        'mpm': {
            'material': {'model': 'linear_elastic', 'density_kg_m3': 1800.0, 'E_pa': 1e6, 'nu': 0.3},
            'initial': {'kind': 'distribution', 'file': '<asset>'},
        },
        'rigids': [{'id': 'body', 'mesh': '<asset>', 'surface_mode': 'closed', 'motion': {'kind': 'fixed'}}],
    }
    (case_dir / 'case.yaml').write_text(yaml.safe_dump(case_doc), encoding='utf-8')

    with patch.object(tools.engineering, 'reconcile'):
        res = tools._import_solver_case(
            root,
            SimpleNamespace(upload_artifact=_fake_upload),
            {},
            {'case_path': 'mixed/case.yaml', 'validate': False},
        )
    by_role = {a['role']: a['sha256'] for a in res['assets']}
    assert by_role[res['parameters']['mpm']['initial']['file'].removeprefix('asset:')] == p_sha
    assert by_role[res['parameters']['rigids'][0]['mesh'].removeprefix('asset:')] == m_sha

    # Now add a SECOND distinct rigid mesh to assets.json -> <asset> MUST raise ambiguity error!
    ambig_dir = root / 'ambig'
    ambig_dir.mkdir()
    m1_sha = _write_v1_mesh_npz(ambig_dir / 'asset-000.npz', shift_x=0.0)
    m2_sha = _write_v1_mesh_npz(ambig_dir / 'asset-001.npz', shift_x=0.5)
    assert m1_sha != m2_sha
    (ambig_dir / 'assets.json').write_text(
        json.dumps({
            'asset-000.npz': {'original': r'E:\old\m1.npz', 'sha256': m1_sha},
            'asset-001.npz': {'original': r'E:\old\m2.npz', 'sha256': m2_sha},
        }),
        encoding='utf-8',
    )
    ambig_case = {
        'schema_version': 1,
        'solver': 'coupled',
        'grid': {'kind': 'uniform', 'cells': [8, 8, 8], 'lengths_m': [1.0, 1.0, 1.0]},
        'loads': {'gravity_m_s2': [0.0, 0.0, -9.81]},
        'time': {'end_s': 0.1},
        'rigids': [{'id': 'body', 'mesh': '<asset>', 'surface_mode': 'closed', 'motion': {'kind': 'fixed'}}],
    }
    (ambig_dir / 'case.yaml').write_text(yaml.safe_dump(ambig_case), encoding='utf-8')
    with pytest.raises(ValueError, match='无法唯一消歧'):
        tools._import_solver_case(
            root,
            SimpleNamespace(upload_artifact=_fake_upload),
            {},
            {'case_path': 'ambig/case.yaml', 'validate': False},
        )

    # Tampered sha256 in assets.json MUST raise conflict error!
    tamper_dir = root / 'tamper'
    tamper_dir.mkdir()
    _write_v1_mesh_npz(tamper_dir / 'asset-000.npz')
    (tamper_dir / 'assets.json').write_text(
        json.dumps({'asset-000.npz': {'original': r'E:\old\m1.npz', 'sha256': '0' * 64}}),
        encoding='utf-8',
    )
    (tamper_dir / 'case.yaml').write_text(yaml.safe_dump(ambig_case), encoding='utf-8')
    with pytest.raises(ValueError, match='SHA-256 冲突'):
        tools._import_solver_case(
            root,
            SimpleNamespace(upload_artifact=_fake_upload),
            {},
            {'case_path': 'tamper/case.yaml', 'validate': False},
        )

    # Single remaining unconsumed mesh binds deterministically after first mesh matched by original basename!
    two_rigids = {
        'schema_version': 1,
        'solver': 'coupled',
        'grid': {'kind': 'uniform', 'cells': [8, 8, 8], 'lengths_m': [2.0, 1.0, 1.0]},
        'loads': {'gravity_m_s2': [0.0, 0.0, -9.81]},
        'time': {'end_s': 0.1},
        'rigids': [
            {'id': 'first', 'mesh': r'F:\legacy\m1.npz', 'surface_mode': 'closed', 'motion': {'kind': 'fixed'}},
            {'id': 'second', 'mesh': '<asset>', 'surface_mode': 'closed', 'motion': {'kind': 'fixed'}},
        ],
    }
    (ambig_dir / 'two.yaml').write_text(yaml.safe_dump(two_rigids), encoding='utf-8')
    with patch.object(tools.engineering, 'reconcile'):
        res2 = tools._import_solver_case(
            root,
            SimpleNamespace(upload_artifact=_fake_upload),
            {},
            {'case_path': 'ambig/two.yaml', 'validate': False},
        )
    by_role2 = {a['role']: a['sha256'] for a in res2['assets']}
    assert by_role2[res2['parameters']['rigids'][0]['mesh'].removeprefix('asset:')] == m1_sha
    assert by_role2[res2['parameters']['rigids'][1]['mesh'].removeprefix('asset:')] == m2_sha


def test_parent_traversal_path_is_never_recovered_from_case_dir(tmp_path):
    root = tmp_path / 'ws'
    root.mkdir()
    case_dir = root / 'sub'
    case_dir.mkdir()
    _write_v1_mesh_npz(case_dir / 'mesh.npz')
    case_doc = {
        'schema_version': 1,
        'solver': 'coupled',
        'grid': {'kind': 'uniform', 'cells': [4, 4, 4], 'lengths_m': [1.0, 1.0, 1.0]},
        'loads': {'gravity_m_s2': [0.0, 0.0, -9.81]},
        'time': {'end_s': 0.1},
        'rigids': [{'id': 'b', 'mesh': '../missing_dir/mesh.npz', 'motion': {'kind': 'fixed'}}],
    }
    (case_dir / 'case.yaml').write_text(yaml.safe_dump(case_doc), encoding='utf-8')
    with patch.object(tools.engineering, 'reconcile'):
        res = tools._import_solver_case(
            root,
            SimpleNamespace(upload_artifact=_fake_upload),
            {},
            {'case_path': 'sub/case.yaml', 'validate': False},
        )
    assert res['parameters']['rigids'][0]['mesh'] == '../missing_dir/mesh.npz'
    assert res['imported_assets'] == []


# ---------------------------------------------------------------------------
# 3. End-to-end validation of the 5 real pre-v1 user-doc cases (CPU-only)
# ---------------------------------------------------------------------------

def _benchmark_input(rel_case):
    root = os.environ.get("PARTICRAFT_BENCHMARK_DOCS_ROOT")
    if not root:
        pytest.skip("Set PARTICRAFT_BENCHMARK_DOCS_ROOT to run external benchmark cases")
    return Path(root).joinpath(*rel_case.split('\\'), 'input')


def test_minimal_legacy_yaml_import(tmp_path):
    case_dir = tmp_path / 'portable' / 'input'
    case_dir.mkdir(parents=True)
    legacy = {
        'grid': {'nx': 8, 'ny': 8, 'nz': 8, 'Lx': 1., 'Ly': 1., 'Lz': 1.},
        'particles': {'enabled': False},
        'water': {'enabled': True, 'box': [0, 0, 0, 1, 1, 0.5], 'density': 1000.},
        'solver': {'total_time': 0.25},
    }
    (case_dir / 'case.yaml').write_text(yaml.safe_dump(legacy), encoding='utf-8')
    imported = _check_legacy_import(case_dir, tmp_path)
    assert imported['time']['end_s'] == 0.25
    assert imported['grid']['cells'] == [8, 8, 8]


@pytest.mark.parametrize('rel_case', REAL_PRE_V1_CASES)
def test_real_user_doc_pre_v1_case_schema_and_import(rel_case, tmp_path):
    case_dir = _benchmark_input(rel_case)
    case_yaml = case_dir / 'case.yaml'
    if not case_yaml.is_file():
        pytest.skip(f'User doc case not present on this machine: {case_yaml}')

    _check_legacy_import(case_dir, tmp_path)


def _check_legacy_import(case_dir, tmp_path):
    case_yaml = case_dir / 'case.yaml'
    raw_bytes_before = case_yaml.read_bytes()
    raw_params, _, _ = load_case_parameters_from_path(case_yaml)
    assert is_legacy_pre_v1_case(raw_params) is True

    migrated, report = migrate_legacy_case(raw_params, fallback_name=case_dir.parent.name)
    assert report['migrated'] is True

    # 1. Strict JSON Schema validation against public contracts/solver_public/case.schema.json
    validator = _schema_validator()
    schema_errors = [f'{list(err.path)}: {err.message}' for err in validator.iter_errors(migrated)]
    assert schema_errors == [], f'Schema errors for {case_dir}: {schema_errors}'

    # 2. Full _import_solver_case execution (offline staging + asset disambiguation)
    root = tmp_path / 'conversation'
    root.mkdir()
    adapter = SimpleNamespace(workflow=lambda: {'allowedImports': [str(case_dir)]})
    with patch.object(tools.engineering, 'reconcile'):
        imported = tools._import_solver_case(
            root,
            SimpleNamespace(upload_artifact=_fake_upload),
            {},
            {'case_path': str(case_dir), 'validate': False},
            adapter=adapter,
        )
    assert imported['ok'] is True
    assert imported['legacy_migrated'] is True
    # Every imported parameter dict must still pass JSON Schema cleanly with zero unresolved <asset>
    imported_params = imported['parameters']
    assert '<asset>' not in json.dumps(imported_params, ensure_ascii=False)
    post_errors = [f'{list(err.path)}: {err.message}' for err in validator.iter_errors(imported_params)]
    assert post_errors == [], f'Post-import schema errors for {case_dir}: {post_errors}'

    # Verify original input file was never touched
    assert case_yaml.read_bytes() == raw_bytes_before
    return imported_params


@pytest.mark.parametrize('rel_case', REAL_PRE_V1_CASES)
def test_real_user_doc_pre_v1_case_rest_preflight_cpu(rel_case, tmp_path, monkeypatch):
    case_dir = _benchmark_input(rel_case)
    if not (case_dir / 'case.yaml').is_file():
        pytest.skip(f'User doc case not present on this machine: {case_dir}')
    endpoint = os.environ.get('PARTICRAFT_BENCHMARK_SOLVER_URL')
    if not endpoint:
        pytest.skip('Set PARTICRAFT_BENCHMARK_SOLVER_URL to a CPU preflight service')
    monkeypatch.setenv('SOLVER_API_URL', endpoint)
    monkeypatch.delenv('PARTICRAFT_SOLID_BUILD', raising=False)
    root = tmp_path / 'conversation'
    root.mkdir()
    adapter = SimpleNamespace(workflow=lambda: {'allowedImports': [str(case_dir)]})
    with patch.object(tools.engineering, 'reconcile'):
        result = tools.invoke(
            root,
            'import_solver_case',
            {'case_path': str(case_dir), 'validate': True},
            adapter=adapter,
        )

    assert result['legacy_migrated'] is True
    assert result['valid'] is True, f'{rel_case} failed preflight validation: {result.get("issues")}'
    assert result['validation_id']
