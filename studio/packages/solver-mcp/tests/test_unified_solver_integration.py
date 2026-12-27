import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tianix_solver_mcp import integration_tools as tools
from tianix_solver_mcp import prepared_input
from tianix_compute.protocol_gateway import ProtocolGateway


UNIFIED_SCHEMA_DOC = prepared_input.UNIFIED_CASE_PREPARATION_SCHEMA


class FakeUnifiedClient:
    workspace_id = 'workspace-unified'

    def __init__(self):
        self.raw_schema = json.dumps(UNIFIED_SCHEMA_DOC).encode('utf8')
        digest = hashlib.sha256(self.raw_schema).hexdigest()
        self.requests = []
        self.descriptor = {
            'solver': {'id': 'mpm.unified.implicit', 'version': '1.0.0', 'build': 'unified-1'},
            'revision': 'f' * 64,
            'input_profiles': [
                {
                    'id': 'mpm.unified.case',
                    'version': '1.0.0',
                    'schema': {'artifact_id': 'schema-unified', 'sha256': digest},
                    'parameter_catalog': {'artifact_id': 'schema-unified', 'sha256': digest},
                }
            ],
        }

    def protocol(self):
        return {'protocol_version': '1.0.0'}

    def solvers(self):
        return {'solvers': [self.descriptor]}

    def artifact_content(self, key):
        return self.raw_schema

    def validate(self, body):
        self.requests.append(body)
        return {
            'validation_id': 'val-unified-1',
            'status': 'valid',
            'solver': body['solver'],
            'profile': body['profile'],
            'operation_id': body['operation_id'],
            'issues': [],
            'estimate': {'particle_count': 8000, 'estimated_vram_mb': 120.0},
        }


def test_unified_solver_discovery_l0_overview_and_l1_slice(tmp_path, monkeypatch):
    monkeypatch.setenv('PARTICRAFT_UNIFIED_SOLVER', '1')
    client = FakeUnifiedClient()
    tools._save(tmp_path, {'workspace_id': client.workspace_id})
    monkeypatch.setattr(tools, '_client', lambda root: (client, tools._load(root)))

    caps = tools.invoke(tmp_path, 'get_solver_capabilities', {})
    assert caps['ok'] is True
    assert caps['capabilities']['solver']['id'] == 'mpm.unified.implicit'

    # L0 index call: compact section_overview without full schema dump
    l0 = tools.invoke(tmp_path, 'get_solver_profile', {})
    assert l0['ok'] is True
    assert l0['source']['profile']['id'] == 'mpm.unified.case'
    assert 'value' not in l0
    assert {'schema_version', 'grid', 'loads', 'time', 'mpm', 'fluid', 'rigids', 'coupling', 'boundary'}.issubset(l0['sections'])
    assert 'cells' in l0['section_overview']['grid']['keys']

    # L1 section slice call
    l1_sec = tools.invoke(tmp_path, 'get_solver_profile', {'section': 'grid'})
    assert l1_sec['ok'] is True
    assert 'section_overview' not in l1_sec
    assert l1_sec['value']['required'] == ['kind']

    # L1 dotted-path slice call
    l1 = tools.invoke(tmp_path, 'get_solver_profile', {'parameter_path': 'time.end_s'})
    assert l1['ok'] is True
    assert l1['value']['type'] == 'number' and l1['value']['minimum'] == 0

    # Validate real UnifiedCase
    case_params = {
        'schema_version': 1,
        'grid': {'kind': 'uniform', 'cells': [10, 10, 10], 'lengths_m': [1.0, 1.0, 1.0]},
        'loads': {'gravity_m_s2': [0.0, 0.0, -9.81]},
        'time': {'end_s': 0.1, 'initial_dt_s': 0.002},
        'mpm': {'material': {'model': 'linear_elastic', 'density_kg_m3': 1800.0, 'E_pa': 1.0e6, 'nu': 0.3}},
    }
    validated = tools.invoke(tmp_path, 'validate_solver_input', {'parameters': case_params})
    assert validated['ok'] is True
    assert validated['estimate']['particle_count'] == 8000
    assert client.requests[-1]['profile']['id'] == 'mpm.unified.case'
    assert client.requests[-1]['solver']['id'] == 'mpm.unified.implicit'


def test_offline_preparation_accepts_unified_case_even_with_legacy_reference(tmp_path):
    legacy_client = SimpleNamespace(
        solvers=lambda: {
            'solvers': [
                {
                    'solver': {'id': 'mpm.partitioned.solid-water', 'version': '2.1.0', 'build': 'rev08'},
                    'revision': 'e' * 64,
                    'input_profiles': [
                        {
                            'id': 'mpm.explicit',
                            'version': '2.1.0',
                            'schema': {'artifact_id': 'legacy-schema', 'sha256': '0' * 64},
                        }
                    ],
                }
            ]
        },
        artifact_content=lambda _aid: pytest.fail('Should not validate UnifiedCase against legacy mpm.explicit schema'),
    )
    state = {}
    case_params = {
        'schema_version': 1,
        'grid': {'kind': 'uniform', 'cells': [20, 10, 10], 'lengths_m': [2.0, 1.0, 1.0]},
        'loads': {'gravity_m_s2': [0.0, 0.0, -9.81]},
        'time': {'end_s': 0.5, 'initial_dt_s': 0.002},
        'fluid': {'material': {'density_kg_m3': 1000.0}, 'initial': {'kind': 'empty'}},
    }
    res = prepared_input.prepare(tmp_path, legacy_client, state, {'parameters': case_params})
    assert res['ok'] is True
    assert res['status'] == 'prepared'
    saved = json.loads(Path(res['input_path']).read_text(encoding='utf8'))
    assert saved['profile']['id'] == 'mpm.unified.case'
    assert saved['solver']['id'] == 'mpm.unified.implicit'
    case_params.update(output=dict(frame_count=3), advanced=dict(coupled=dict(observations=dict(snapshot_times_s=[]))))
    offline = prepared_input.prepare(tmp_path, legacy_client, state, {'parameters': case_params})
    assert offline['ok'] and offline['warnings'][0]['code'] == 'SNAPSHOT_SCHEDULE_OVERRIDE'


def test_protocol_gateway_formats_unified_solver_display_name(tmp_path):
    gw = ProtocolGateway.__new__(ProtocolGateway)
    gw.index = {'workspaces': {'ws-1': {'local_directory': str(tmp_path)}}, 'jobs': {}}
    managed = gw._managed(
        'job-123',
        {
            'workspace_id': 'ws-1',
            'title': '流固耦合边坡渗流测试',
            'response': {
                'job_id': 'job-123',
                'status': 'running',
                'solver': {'id': 'mpm.unified.implicit', 'version': '1.0.0'},
                'progress': {'fraction': 0.4, 'phase': 'stepping', 'message': 'Step 40/100'},
            },
        },
    )
    assert managed['solver_name'] == '统一隐式流固耦合 MPM 1.0.0'


def test_offline_preparation_accepts_explicit_coupled_and_v11(tmp_path):
    legacy_client = SimpleNamespace(
        solvers=lambda: {
            'solvers': [
                {
                    'solver': {'id': 'mpm.partitioned.solid-water', 'version': '2.1.0', 'build': 'rev08'},
                    'revision': 'e' * 64,
                    'input_profiles': [
                        {'id': 'mpm.explicit', 'version': '2.1.0', 'schema': {'artifact_id': 'x', 'sha256': '0' * 64}}
                    ],
                }
            ]
        },
        artifact_content=lambda _aid: pytest.fail('Should validate UnifiedCase locally when legacy reference active'),
    )
    case_params = {
        'schema_version': '1.1',
        'solver': 'coupled',
        'grid': {'kind': 'uniform', 'cells': [8, 8, 8], 'lengths_m': [1.0, 1.0, 1.0], 'origin_m': [-0.5, -0.5, 0.0]},
        'loads': {'gravity_m_s2': [0.0, 0.0, -9.81]},
        'time': {'end_s': 0.2, 'initial_dt_s': 0.005, 'min_dt_s': 1e-5, 'max_dt_s': 0.01},
        'rigids': [{
            'id': 'pile',
            'mesh': 'asset:rigid_mesh',
            'motion': {
                'kind': 'controller',
                'controller': {'plugin_id': 'pile_ctrl', 'file': 'asset:pile_ctrl_py', 'parameters': {'kp': 10.0}},
            },
        }],
    }
    res = prepared_input.prepare(tmp_path, legacy_client, {}, {'parameters': case_params})
    assert res['ok'] is True
    assert res['issues'] == []

    # HUB-073: illegal ghost top-level 'udf' key must be rejected offline just like the real solver
    bad_params = {**case_params, 'udf': {'plugins': []}}
    bad_res = prepared_input.prepare(tmp_path, legacy_client, {}, {'parameters': bad_params})
    assert bad_res['ok'] is False
    assert bad_res['issues']


def test_unified_results_float32_topology_tangent_traction_and_worker_decode(tmp_path):
    import numpy as np
    from tianix_solver_mcp import full_result_worker, unified_results

    run_dir = tmp_path / 'runs' / 'coupled_demo'
    out_dir = run_dir / 'output'
    step_dir = out_dir / 'snapshots' / 'step-000010'
    step_dir.mkdir(parents=True)

    np.savez_compressed(
        out_dir / 'static_topology.npz',
        rigid_triangles=np.array([[0, 1, 2]], dtype=np.int32),
        rigid_face_ids=np.array([7], dtype=np.int32),
        rigid_vertices_local=np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32),
        rigid_reference_coordinates=np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32),
        rigid_point_body_index=np.array([0, 0, 0], dtype=np.int32),
        rigid_triangle_body_index=np.array([0], dtype=np.int32),
        rigid_body_names=np.array(['pile']),
        solid_mass=np.array([1.2, 1.2], dtype=np.float32),
        water_mass=np.array([0.8, 0.8], dtype=np.float32),
    )
    (out_dir / 'rigid_contact_summary.csv').write_text(
        'step,time_s,body_index,body_name,phase,fn_x_n,fn_y_n,fn_z_n,fn_mag_n,fn_surface_integral_n,'
        'ft_x_n,ft_y_n,ft_z_n,ft_mag_n,ft_surface_integral_n,mn_x_nm,mn_y_nm,mn_z_nm,mt_x_nm,mt_y_nm,mt_z_nm,contact_area_m2\n'
        '10,0.25,0,pile,total,0,0,-100,100,100,15,0,0,15,15,0,0,0,0,0,0,0.5\n',
        encoding='utf-8',
    )
    np.savez_compressed(
        step_dir / 'solid_state.npz',
        time=np.asarray(0.25, dtype=np.float64),
        step=np.asarray(10, dtype=np.int64),
        coordinates=np.array([[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]], dtype=np.float32),
        displacement=np.array([[0.0, 0.0, -0.01], [0.0, 0.0, -0.02]], dtype=np.float32),
        velocity=np.array([[0.0, 0.0, -0.1], [0.0, 0.0, -0.2]], dtype=np.float32),
        stress=np.zeros((2, 6), dtype=np.float32),
        strain=np.zeros((2, 6), dtype=np.float32),
        plastic_strain=np.zeros((2, 6), dtype=np.float32),
        equiv_plastic_strain=np.array([0.01, 0.02], dtype=np.float32),
    )
    np.savez_compressed(
        step_dir / 'water_state.npz',
        time=np.asarray(0.25, dtype=np.float64),
        step=np.asarray(10, dtype=np.int64),
        coordinates=np.array([[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]], dtype=np.float32),
        displacement=np.array([[0.01, 0.0, 0.0], [0.02, 0.0, 0.0]], dtype=np.float32),
        velocity=np.array([[0.1, 0.0, 0.0], [0.2, 0.0, 0.0]], dtype=np.float32),
        pressure=np.array([1000.0, 2000.0], dtype=np.float32),
    )
    np.savez_compressed(
        step_dir / 'rigid_state.npz',
        time=np.asarray(0.25, dtype=np.float64),
        step=np.asarray(10, dtype=np.int64),
        body_poses=np.array([[0.0, 0.0, -0.1, 1.0, 0.0, 0.0, 0.0]], dtype=np.float64),
        body_twists=np.array([[0.0, 0.0, -0.5, 0.0, 0.0, 0.0]], dtype=np.float64),
        contact_normal_force=np.array([[0.0, 0.0, -100.0]], dtype=np.float32),
        contact_tangent_force=np.array([[15.0, 0.0, 0.0]], dtype=np.float32),
        contact_normal_traction_pa=np.array([200.0], dtype=np.float32),
        contact_tangent_traction_pa=np.array([[30.0, 0.0, 0.0]], dtype=np.float32),
    )
    (run_dir / 'result.json').write_text(
        json.dumps(
            {
                'schema_version': '1.1',
                'solver': 'coupled',
                'name': 'demo',
                'state': 'completed',
                'files': {
                    'snapshots': [
                        'output/snapshots/step-000010/solid_state.npz',
                        'output/snapshots/step-000010/water_state.npz',
                        'output/snapshots/step-000010/rigid_state.npz',
                    ],
                    'metadata': ['output/static_topology.npz', 'output/rigid_contact_summary.csv'],
                },
            }
        ),
        encoding='utf-8',
    )

    local_run = unified_results.open_run(tmp_path, 'runs/coupled_demo/result.json')
    manifest = local_run.manifest
    ds_map = {d['id']: d for d in manifest['datasets']}
    assert set(ds_map) == {'solid', 'water', 'rigid_surface'}

    rigid_fields = {f['id']: f for f in ds_map['rigid_surface']['fields']}
    assert rigid_fields['contact_normal_traction_pa']['shape'] == []
    assert rigid_fields['contact_tangent_traction_pa']['shape'] == [3]
    assert rigid_fields['contact_tangent_traction_pa']['components'] == ['x', 'y', 'z']
    assert rigid_fields['contact_tangent_traction_pa']['data_type'] == 'float32'

    solid_fields = {f['id']: f for f in ds_map['solid']['fields']}
    assert {'strain', 'plastic_strain', 'equiv_plastic_strain'}.issubset(solid_fields)
    assert solid_fields['stress']['data_type'] == 'float32'

    water_fields = {f['id']: f for f in ds_map['water']['fields']}
    assert water_fields['pressure']['shape'] == []
    assert water_fields['displacement']['shape'] == [3]

    # Verify full_result_worker decodes rigid body_poses + face traction cleanly
    rigid_sample = ds_map['rigid_surface']['sample_index']['inline'][0]
    pos, vals, _ = full_result_worker.load_unified_snapshot(
        step_dir / 'rigid_state.npz',
        ds_map['rigid_surface'],
        rigid_sample,
        'contact_tangent_traction_pa',
        topology_source={'source_path': str(out_dir / 'static_topology.npz')},
    )
    assert pos.shape == (1, 3)
    assert vals.shape == (1, 3)
    assert abs(float(vals[0, 0]) - 30.0) < 1e-5


def test_http_contact_source_materialization_and_query(tmp_path, monkeypatch):
    import numpy as np
    from particraft_cad.contact_analysis import query_contact_forces
    from tianix_solver_mcp import precision_cad

    topo_path = tmp_path / 'upstream_topo.npz'
    rigid_path = tmp_path / 'upstream_rigid.npz'
    csv_path = tmp_path / 'upstream_summary.csv'

    np.savez_compressed(
        topo_path,
        rigid_triangles=np.array([[0, 1, 2]], dtype=np.int32),
        rigid_face_ids=np.array([0], dtype=np.int32),
        rigid_vertices_local=np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32),
        rigid_reference_coordinates=np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32),
        rigid_point_body_index=np.array([0, 0, 0], dtype=np.int32),
        rigid_triangle_body_index=np.array([0], dtype=np.int32),
        rigid_body_names=np.array(['footing']),
    )
    np.savez_compressed(
        rigid_path,
        time=np.asarray(0.5, dtype=np.float64),
        step=np.asarray(5, dtype=np.int64),
        body_poses=np.array([[0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]], dtype=np.float64),
        body_twists=np.array([[0.0, 0.0, 0.0, 0.0, 0.0, 0.0]], dtype=np.float64),
        contact_normal_force=np.array([[0.0, 0.0, -50.0]], dtype=np.float32),
        contact_tangent_force=np.array([[10.0, 0.0, 0.0]], dtype=np.float32),
    )
    csv_path.write_text(
        'step,time_s,body_index,body_name,phase,fn_x_n,fn_y_n,fn_z_n,fn_mag_n,fn_surface_integral_n,'
        'ft_x_n,ft_y_n,ft_z_n,ft_mag_n,ft_surface_integral_n,mn_x_nm,mn_y_nm,mn_z_nm,mt_x_nm,mt_y_nm,mt_z_nm,contact_area_m2\n'
        '5,0.5,0,footing,total,0,0,-50,50,50,10,0,0,10,10,0,0,0,0,0,0,0.5\n',
        encoding='utf-8',
    )

    blobs = {
        'art-topo': topo_path.read_bytes(),
        'art-rigid-5': rigid_path.read_bytes(),
        'art-csv': csv_path.read_bytes(),
    }
    shas = {k: hashlib.sha256(v).hexdigest() for k, v in blobs.items()}
    manifest = {
        'job_id': 'job-http-1',
        'revision': 'a' * 64,
        'artifacts': [
            {'artifact_id': 'art-topo', 'sha256': shas['art-topo'], 'role': 'static-topology', 'display_name': 'output/static_topology.npz'},
            {'artifact_id': 'art-csv', 'sha256': shas['art-csv'], 'role': 'contact-summary', 'display_name': 'output/rigid_contact_summary.csv'},
            {'artifact_id': 'art-rigid-5', 'sha256': shas['art-rigid-5'], 'role': 'native-output', 'display_name': 'output/snapshots/step-000005/rigid_state.npz'},
        ],
        'datasets': [
            {
                'id': 'rigid_surface',
                'sample_index': {
                    'count': 1,
                    'inline': [
                        {
                            'id': 'art-rigid-5',
                            'coordinates': {'time': 0.5},
                            'representations': [{'lossy': False, 'artifact': {'artifact_id': 'art-rigid-5', 'sha256': shas['art-rigid-5']}}],
                        }
                    ],
                },
            }
        ],
    }

    class FakeHttpClient:
        def results(self, jid):
            assert jid == 'job-http-1'
            return manifest

        def artifact_content(self, aid):
            return blobs[aid]

    tools._save(tmp_path, {'workspace_id': 'ws-1', 'job_id': 'job-http-1', 'jobs': {'job-http-1': {}}})
    monkeypatch.setattr(tools, '_result_context', lambda root, args: (FakeHttpClient(), {}, 'job-http-1', None))

    rel_source = precision_cad._materialize_http_contact_source(tmp_path, {})
    assert rel_source is not None
    res = query_contact_forces(tmp_path, {'source_path': rel_source, 'mode': 'summary_time_series'})
    assert res['mode'] == 'summary_time_series'
    assert res['frame_count'] == 1
    assert len(res['groups']) == 1
    assert res['groups'][0]['body_name'] == 'footing'
    assert abs(res['groups'][0]['final_fn_vec_n'][2] - (-50.0)) < 1e-4
    assert abs(res['groups'][0]['final_ft_vec_n'][0] - 10.0) < 1e-4

    every_step = query_contact_forces(tmp_path, {'source_path': rel_source, 'mode': 'summary_time_series', 'resolution': 'every_step'})
    assert every_step['source'] == 'rigid_contact_summary_csv'
    assert every_step['row_count'] == 1
    assert abs(float(every_step['preview_rows'][0]['fn_z_n']) - (-50.0)) < 1e-4
    assert abs(float(every_step['preview_rows'][0]['ft_x_n']) - 10.0) < 1e-4



def test_unified_solver_discovery_via_gateway_solver_api_url_only(tmp_path, monkeypatch):
    """Ensure Studio compute-service gateway mode (SOLVER_API_URL without PARTICRAFT_UNIFIED_SOLVER) discovers Unified Solver."""
    monkeypatch.delenv('PARTICRAFT_UNIFIED_SOLVER', raising=False)
    monkeypatch.delenv('PARTICRAFT_LOCAL_SOLVER', raising=False)
    monkeypatch.delenv('TIANIX_SOLVER_URL', raising=False)
    monkeypatch.setenv('SOLVER_API_URL', 'http://127.0.0.1:18788')
    client = FakeUnifiedClient()
    tools._save(tmp_path, {'workspace_id': client.workspace_id})
    monkeypatch.setattr(tools, '_client', lambda root: (client, tools._load(root)))

    caps = tools.invoke(tmp_path, 'get_solver_capabilities', {})
    assert caps['ok'] is True
    assert caps['capabilities']['solver']['id'] == 'mpm.unified.implicit'
    l0 = tools.invoke(tmp_path, 'get_solver_profile', {})
    assert l0['ok'] is True
    assert l0['source']['profile']['id'] == 'mpm.unified.case'
