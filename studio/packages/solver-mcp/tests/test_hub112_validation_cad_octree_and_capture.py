"""HUB-112 Tasks 2, 3, and 4: validation decoupling, double-origin diagnosis, bands normalization, octree CAD seeding, and capture_view state."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import numpy as np
import pytest

from particraft_preprocessing import preview_cache
from tianix_solver_mcp import integration_tools, precision_cad, server as shared
from tianix_solver_mcp.studio_mcp import StudioAdapter


class _FakeSolverClient:
    """Minimal solver client stub for open-host tests without closed-source solver binaries."""

    def __init__(self, *, validate_reply: dict, workspace_id: str = 'ws-hub112'):
        self.workspace_id = workspace_id
        self.base_url = 'http://127.0.0.1:18788'
        self._validate_reply = validate_reply
        self._art_counter = 0

    def protocol(self):
        return {'protocol_version': '1.0.0'}

    def solvers(self):
        return {
            'solvers': [{
                'solver': {'id': 'mpm.unified.implicit', 'version': '2.0.0'},
                'revision': 'rev-hub112',
                'input_profiles': [{'id': 'mpm.unified.case', 'version': '1.1', 'schema': {'sha256': '0' * 64}}],
                'capabilities': {},
            }],
        }

    def upload_artifact(self, path, *, name=None, role='asset', media_type='application/octet-stream'):
        self._art_counter += 1
        raw = Path(path).read_bytes()
        import hashlib
        return {
            'artifact_id': f'art-{self._art_counter}',
            'name': name or Path(path).name,
            'role': role,
            'sha256': hashlib.sha256(raw).hexdigest(),
            'size_bytes': len(raw),
            'media_type': media_type,
        }

    def validate(self, envelope):
        return deepcopy(self._validate_reply)

    def download_artifact(self, artifact_id, target, sha256=None):
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_text('{}', encoding='utf-8')


@pytest.mark.parametrize('missing_mass', [False, True])
def test_import_solver_case_skips_preview_on_invalid_and_diagnoses_double_origin(tmp_path: Path, monkeypatch, missing_mass) -> None:
    root = tmp_path / 'session'
    root.mkdir()
    case_dir = tmp_path / 'external_case'
    case_dir.mkdir()

    # World-coordinate particles inside [-2..2, -2..2, -2..2], PLUS mistakenly written non-zero domain_origin_m
    pts = np.array([
        [-1.0, -1.0, -1.0],
        [0.0, 0.0, 0.0],
        [1.0, 1.0, 1.0],
    ], dtype=np.float64)
    np.savez(
        case_dir / 'soil.npz',
        version=np.int32(1),
        positions=pts,
        domain_sizes=np.full_like(pts, 0.1),
        volume=np.full(3, 0.1**3),
        **({} if missing_mass else {'mass': np.full(3, 1800.0 * 0.1**3)}),
        particle_id=np.arange(3, dtype=np.int64),
        domain_origin_m=np.array([-2.0, -2.0, -2.0], dtype=np.float64),
    )

    params = {
        'grid': {
            'kind': 'octree',
            'origin_m': [-2.0, -2.0, -2.0],
            'lengths_m': [4.0, 4.0, 4.0],
            'cells': [8, 8, 8],
            'max_level': 2,
            'refinement': [{'level': 2, 'bounds_m': [-1.0, -1.0, -1.0, 1.0, 1.0, 1.0]}],
        },
        'time': {'end_s': 0.1, 'initial_dt_s': 1.0e-3},
        'loads': {'gravity_m_s2': [0.0, 0.0, -9.81]},
        'mpm': {
            'material': {'model': 'linear_elastic', 'density_kg_m3': 1800.0, 'E_pa': 2.0e7, 'nu': 0.3},
            'initial': {'kind': 'distribution', 'file': 'soil.npz'},
        },
    }
    case_file = case_dir / 'case.json'
    case_file.write_text(json.dumps({'parameters': params}), encoding='utf-8')

    fake_client = _FakeSolverClient(validate_reply={
        'status': 'invalid',
        'code': 'PARTICLE_OUTSIDE_DOMAIN',
        'issues': [{
            'code': 'PARTICLE_OUTSIDE_DOMAIN',
            'severity': 'error',
            'message': 'Particle positions outside computational domain.',
        }],
    })
    monkeypatch.setattr(integration_tools, '_client', lambda r: (fake_client, integration_tools._load(r)))
    monkeypatch.setattr(integration_tools, 'preprocessing_only', lambda: False)
    monkeypatch.setenv('PARTICRAFT_UNIFIED_SOLVER', '1')
    monkeypatch.delenv('PARTICRAFT_SOLID_BUILD', raising=False)
    monkeypatch.delenv('PARTICRAFT_UNIFIED_BUILD', raising=False)
    monkeypatch.setattr(
        integration_tools,
        '_input_preview',
        lambda *a, **kw: pytest.fail('_input_preview must NEVER run when validate=True fails!'),
    )

    class _AllowAdapter:
        def workflow(self, *a, **kw):
            return {'allowedImports': [str(case_dir)]}

    res = integration_tools.invoke(
        root,
        'import_solver_case',
        {'case_path': str(case_file), 'validate': True},
        adapter=_AllowAdapter(),
    )
    assert res['valid'] is False
    assert res['validation_id'] is None
    assert res['input_preview'] is None
    codes = {iss.get('code') for iss in res['issues']}
    assert 'PARTICLE_OUTSIDE_DOMAIN' in codes
    assert 'NPZ_DOUBLE_ORIGIN_OFFSET' in codes
    assert ('NPZ_FIELDS' in codes) == missing_mass
    double_issue = next(iss for iss in res['issues'] if iss.get('code') == 'NPZ_DOUBLE_ORIGIN_OFFSET')
    assert '[0.0, 0.0, 0.0]' in double_issue['hint']
    assert any(fc.get('canonical_path') == 'npz.domain_origin_m = [0.0, 0.0, 0.0]' for fc in res['field_corrections'])


def test_validate_preserves_validation_id_when_preview_raises_runtime_or_memory_error(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / 'session'
    root.mkdir()
    fake_client = _FakeSolverClient(validate_reply={
        'status': 'valid',
        'validation_id': 'val-safe-123',
        'input_digest': 'a' * 64,
        'issues': [],
    })
    monkeypatch.setattr(integration_tools, '_client', lambda r: (fake_client, integration_tools._load(r)))
    monkeypatch.setattr(integration_tools, 'preprocessing_only', lambda: False)
    monkeypatch.setenv('PARTICRAFT_UNIFIED_SOLVER', '1')
    monkeypatch.delenv('PARTICRAFT_SOLID_BUILD', raising=False)
    monkeypatch.delenv('PARTICRAFT_UNIFIED_BUILD', raising=False)

    def _boom(*args, **kwargs):
        raise MemoryError('Simulated extreme octree preview OOM')

    monkeypatch.setattr(integration_tools, '_register_input_view', _boom)

    params = {
        'grid': {'kind': 'uniform', 'origin_m': [0.0, 0.0, 0.0], 'lengths_m': [1.0, 1.0, 1.0], 'cells': [4, 4, 4]},
        'time': {'end_s': 0.1},
        'mpm': {
            'material': {'model': 'linear_elastic', 'density_kg_m3': 1800.0, 'E_pa': 1.0e7, 'nu': 0.3},
            'initial': {'kind': 'box', 'bounds_m': [0.1, 0.1, 0.1, 0.9, 0.9, 0.9], 'npp_cell': [2, 2, 2]},
        },
    }
    res = integration_tools.invoke(root, 'validate_solver_input', {'parameters': params})
    assert res['ok'] is True
    assert res['validation_id'] == 'val-safe-123'
    assert res['input_preview']['ok'] is False
    assert '暂不可用' in res['input_preview']['error']


def test_compose_normalizes_unambiguous_reversed_bands_and_preserves_ambiguous() -> None:
    grid_rev = {
        'kind': 'octree',
        'max_level': 5,
        'adapt': {
            'mode': 'explicit',
            'contact_zones': [{
                'rigids': ['cutterhead'],
                'bands': [
                    {'level': 5, 'distance_m': 0.05},
                    {'level': 4, 'distance_m': 0.12},
                    {'level': 3, 'distance_m': 0.32},
                ],
            }],
        },
    }
    assert integration_tools._normalize_unambiguous_adapt_bands(grid_rev) is True
    assert grid_rev['adapt']['contact_zones'][0]['bands'] == [
        {'level': 3, 'distance_m': 0.32},
        {'level': 4, 'distance_m': 0.12},
        {'level': 5, 'distance_m': 0.05},
    ]

    # Ambiguous bands (levels reversed, but distances NOT decreasing once sorted) must stay untouched
    grid_amb = {
        'kind': 'octree',
        'max_level': 5,
        'adapt': {
            'mode': 'explicit',
            'contact_zones': [{
                'rigids': ['cutterhead'],
                'bands': [
                    {'level': 5, 'distance_m': 0.32},
                    {'level': 3, 'distance_m': 0.05},
                ],
            }],
        },
    }
    before = deepcopy(grid_amb)
    assert integration_tools._normalize_unambiguous_adapt_bands(grid_amb) is False
    assert grid_amb == before


@pytest.mark.parametrize('ref_key', ['particle_refinement', 'refinement'])
def test_compose_octree_graded_brep_particle_sampling_and_volume_conservation(tmp_path: Path, monkeypatch, ref_key: str) -> None:
    if not precision_cad.available():
        pytest.skip('OCP precision CAD runtime not available')
    fake_client = _FakeSolverClient(validate_reply={'status': 'valid', 'validation_id': 'val-unused'})
    monkeypatch.setattr(integration_tools, '_client', lambda r: (fake_client, integration_tools._load(r)))
    monkeypatch.setattr(integration_tools, 'preprocessing_only', lambda: False)

    # Build a 2-part scene: 800x400x400 mm deformable soil block + 200x200x200 mm embedded rigid cutter block
    created = precision_cad.invoke(tmp_path, 'create_precision_cad_model', {
        'features': [
            {'id': 'soil', 'kind': 'box', 'origin_mm': [-400, -200, -200], 'width_mm': 800, 'depth_mm': 400, 'height_mm': 400},
            {'id': 'cutter', 'kind': 'box', 'origin_mm': [-100, -100, -100], 'width_mm': 200, 'depth_mm': 200, 'height_mm': 200},
        ],
    })
    assert created['ok'], created

    grid_cfg = {
        'kind': 'octree',
        'origin_m': [-0.4, -0.2, -0.2],
        'lengths_m': [0.8, 0.4, 0.4],
        'cells': [4, 2, 2],  # root cell = 0.2m
        'max_level': 2,
        'adapt': {
            'mode': 'explicit',
            'every_steps': 5,
            'contact_zones': [{
                'rigids': ['cutter'],
                # Intentionally reversed bands to verify compose_solver_case auto-normalizes them end-to-end!
                'bands': [
                    {'level': 2, 'distance_m': 0.05},
                    {'level': 1, 'distance_m': 0.15},
                ],
            }],
        },
        ref_key: [{'level': 2, 'bounds_m': [-0.2, -0.2, -0.2, 0.2, 0.2, 0.2]}],
    }

    res = integration_tools.invoke(tmp_path, 'compose_solver_case', {
        'parts': [
            {'name': 'soil', 'feature_ids': ['soil'], 'role': 'deformable', 'material': {'density_kg_m3': 1900.0}},
            {'name': 'cutter', 'feature_ids': ['cutter'], 'role': 'rigid'},
        ],
        'grid': grid_cfg,
        'particles_per_axis': [2, 2, 2],
        'validate': False,
    })
    assert res['ok'] is True, res
    # Reversed bands were normalized to ascending level order
    assert res['parameters']['grid']['adapt']['contact_zones'][0]['bands'] == [
        {'level': 1, 'distance_m': 0.15},
        {'level': 2, 'distance_m': 0.05},
    ]

    soil_part = next(p for p in res['prepared_parts'] if p['role'] == 'deformable')
    assert soil_part['particle_grid_source'] == 'grid'
    assert soil_part['excluded_rigid_particles'] > 0
    npz_path = tmp_path / soil_part['asset_path']
    with np.load(npz_path, allow_pickle=False) as data:
        pos = data['positions']
        sizes = data['domain_sizes']
        vol = data['volume']
        mass = data['mass']
        np.testing.assert_allclose(data['domain_origin_m'], [0.0, 0.0, 0.0])
        assert str(data['coordinate_frame'].item()) == 'world'

        # Must contain multiple distinct octree levels (level-2 fine = 0.2/4/2 = 0.025m; level-1 = 0.05m; level-0 = 0.1m)
        uniq_dx = np.unique(np.round(sizes[:, 0], 6))
        assert len(uniq_dx) >= 2, f'Expected graded multi-level domain_sizes, got {uniq_dx}'
        assert np.min(uniq_dx) == pytest.approx(0.025, rel=1.0e-5)

        # Exact volume conservation: soil (0.8*0.4*0.4 = 0.128 m^3) minus rigid cutter (0.2^3 = 0.008 m^3) = 0.120 m^3
        expected_vol = 0.8 * 0.4 * 0.4 - 0.2 * 0.2 * 0.2
        assert float(vol.sum()) == pytest.approx(expected_vol, rel=1.0e-6)
        np.testing.assert_allclose(vol, np.prod(sizes, axis=1))
        np.testing.assert_allclose(mass, 1900.0 * vol)
        # All positions lie strictly within world grid bounds [-0.4..0.4, -0.2..0.2, -0.2..0.2]
        assert np.all(pos >= np.array([-0.4, -0.2, -0.2]) - 1e-12)
        assert np.all(pos <= np.array([0.4, 0.2, 0.2]) + 1e-12)


def test_capture_view_model_reports_discretization_preview_status(tmp_path: Path, monkeypatch) -> None:
    doc_id = '11111111-2222-3333-4444-555555555555'
    cad_dir = tmp_path / '.particraft' / 'cad'
    cad_dir.mkdir(parents=True)
    (cad_dir / 'workspace-v1.json').write_text(
        json.dumps({
            'schema_version': 1,
            'active_document_id': doc_id,
            'documents': {doc_id: {'id': doc_id, 'revision': 3}},
            'operations': {},
            'selection': None,
        }),
        encoding='utf-8',
    )
    monkeypatch.setattr(shared, '_project_root', lambda: tmp_path)

    capture = {
        'data': 'aGVsbG8=',
        'mimeType': 'image/png',
        'width': 64,
        'height': 48,
        'view': {'kind': 'model', 'geometryId': doc_id},
    }
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.workflow = lambda route='/read', **body: {'geometryId': doc_id} if route == '/read' else capture

    # 1. Before any validation/preview exists -> generated=False, validation_id=None, active_cad_revision=3
    res_none = adapter.capture_view({'kind': 'model'})
    assert res_none['ok'] is True
    dp0 = res_none['vision_context']['discretization_preview']
    assert dp0 == {'generated': False, 'validation_id': None, 'active_cad_revision': 3}

    # 2. After validation succeeds AND preview receipt + manifest exist -> generated=True
    vid = 'val-hub112-ok'
    manifest_rel = 'discretization/input-ok/manifest.json'
    manifest_file = tmp_path / manifest_rel
    manifest_file.parent.mkdir(parents=True)
    manifest_file.write_text(json.dumps({'ok': True}), encoding='utf-8')
    receipt_path = preview_cache.receipt_path(tmp_path, vid)
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(json.dumps({'ok': True, 'manifest_path': manifest_rel}), encoding='utf-8')
    state_path = tmp_path / '.solver-integration' / 'state.json'
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({'validation_id': vid}), encoding='utf-8')

    res_ready = adapter.capture_view({'kind': 'model'})
    dp1 = res_ready['vision_context']['discretization_preview']
    assert dp1 == {'generated': True, 'validation_id': vid, 'active_cad_revision': 3}

    # 3. After a subsequent failed validation clears validation_id -> generated=False again
    state_path.write_text(json.dumps({'last_validation': {'status': 'invalid'}}), encoding='utf-8')
    res_failed = adapter.capture_view({'kind': 'model'})
    dp2 = res_failed['vision_context']['discretization_preview']
    assert dp2 == {'generated': False, 'validation_id': None, 'active_cad_revision': 3}


def test_import_solver_case_preprocessing_only_builds_preview_on_prepared_and_skips_on_invalid(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / 'session_prep'
    root.mkdir()
    case_dir = tmp_path / 'offline_case'
    case_dir.mkdir()

    params_ok = {
        'schema_version': '1.1',
        'grid': {'kind': 'uniform', 'origin_m': [0.0, 0.0, 0.0], 'lengths_m': [1.0, 1.0, 1.0], 'cells': [4, 4, 4]},
        'time': {'end_s': 0.1, 'initial_dt_s': 1.0e-3},
        'loads': {'gravity_m_s2': [0.0, 0.0, -9.81]},
        'mpm': {
            'material': {'model': 'linear_elastic', 'density_kg_m3': 1800.0, 'E_pa': 1.0e7, 'nu': 0.3},
            'initial': {'kind': 'box', 'bounds_m': [0.1, 0.1, 0.1, 0.9, 0.9, 0.9], 'npp_cell': [2, 2, 2]},
        },
    }
    ok_case = case_dir / 'valid_offline.json'
    ok_case.write_text(json.dumps({'parameters': params_ok}), encoding='utf-8')

    # Use a non-unified stub descriptor so prepared_input.prepare() validates offline against public case.schema.json
    class _OfflineClient(_FakeSolverClient):
        def solvers(self):
            return {
                'solvers': [{
                    'solver': {'id': 'mpm.implicit.solid', 'version': '1.0.0'},
                    'revision': 'rev-offline',
                    'input_profiles': [{'id': 'mpm.solid.case', 'version': '1.0', 'schema': {'sha256': '0' * 64}}],
                    'capabilities': {},
                }],
            }

    fake_client = _OfflineClient(validate_reply={'status': 'invalid'})
    monkeypatch.setattr(integration_tools, '_client', lambda r: (fake_client, integration_tools._load(r)))
    monkeypatch.setattr(integration_tools, 'preprocessing_only', lambda: True)

    class _AllowAdapter:
        def workflow(self, *a, **kw):
            return {'allowedImports': [str(case_dir)]}

    res_ok = integration_tools.invoke(
        root,
        'import_solver_case',
        {'case_path': str(ok_case), 'validate': True},
        adapter=_AllowAdapter(),
    )
    assert res_ok['ok'] is True
    assert res_ok['status'] == 'prepared'
    assert res_ok['valid'] is False
    assert res_ok['validation_id'] is None
    assert isinstance(res_ok['input_preview'], dict)
    assert res_ok['input_preview']['ok'] is True
    assert Path(res_ok['input_preview']['manifest_path']).is_file()
    assert res_ok['input_preview']['cells'] == 64
    assert res_ok['input_preview']['particles'] > 0

    # When offline schema check genuinely fails, _input_preview MUST NOT be invoked!
    bad_params = deepcopy(params_ok)
    bad_params['grid']['kind'] = 'invalid_grid_kind'
    bad_case = case_dir / 'invalid_offline.json'
    bad_case.write_text(json.dumps({'parameters': bad_params}), encoding='utf-8')
    monkeypatch.setattr(
        integration_tools,
        '_input_preview',
        lambda *a, **kw: pytest.fail('_input_preview must NEVER run when offline validation fails!'),
    )
    res_bad = integration_tools.invoke(
        root,
        'import_solver_case',
        {'case_path': str(bad_case), 'validate': True},
        adapter=_AllowAdapter(),
    )
    assert res_bad['ok'] is False
    assert res_bad['valid'] is False
    assert res_bad['input_preview'] is None


def test_discretization_preview_status_marks_stale_after_cad_revision_upgrade(
    tmp_path: Path, monkeypatch
) -> None:
    from tianix_solver_mcp.studio_result_tools import discretization_preview_status

    # Part A: deterministic engineering validation + workspace-v1.json rev 1 -> 2 upgrade check
    ws_light = tmp_path / 'light_session'
    ws_light.mkdir()
    doc_id = '22222222-3333-4444-5555-666666666666'
    cad_ws_file = ws_light / '.particraft' / 'cad' / 'workspace-v1.json'
    cad_ws_file.parent.mkdir(parents=True)
    cad_ws_file.write_text(
        json.dumps({
            'schema_version': 1,
            'active_document_id': doc_id,
            'documents': {doc_id: {'id': doc_id, 'head': 1, 'revisions': {'1': {'features': [{'id': 'soil', 'kind': 'box'}]}}}},
        }),
        encoding='utf-8',
    )
    vid = 'val-rev1'
    manifest_rel = 'discretization/input-rev1/manifest.json'
    mf = ws_light / manifest_rel
    mf.parent.mkdir(parents=True)
    mf.write_text(json.dumps({'ok': True}), encoding='utf-8')
    rec_path = preview_cache.receipt_path(ws_light, vid)
    rec_path.parent.mkdir(parents=True, exist_ok=True)
    rec_path.write_text(json.dumps({'ok': True, 'manifest_path': manifest_rel}), encoding='utf-8')

    frozen_snap = ws_light / '.particraft' / 'engineering' / 'geometry' / 'snap-rev1.json'
    frozen_snap.parent.mkdir(parents=True, exist_ok=True)
    frozen_snap.write_text(json.dumps({'document_id': doc_id, 'head': 1}), encoding='utf-8')
    eng_val_file = ws_light / '.particraft' / 'engineering' / 'validations' / f'{vid}.json'
    eng_val_file.parent.mkdir(parents=True, exist_ok=True)
    eng_val_file.write_text(
        json.dumps({
            'validation_id': vid,
            'geometry': [{
                'document': doc_id,
                'document_uid': doc_id,
                'objects': ['soil'],
                'snapshot_geometry_available': True,
                'frozen_document_path': str(frozen_snap),
            }],
        }),
        encoding='utf-8',
    )
    state_file = ws_light / '.solver-integration' / 'state.json'
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps({
            'validation_id': vid,
            'validations': {vid: {'cad_source': {'document_id': doc_id, 'revision': 1}}},
        }),
        encoding='utf-8',
    )

    # Upgrade CAD revision 1 -> 2 without re-validating
    cad_ws_file.write_text(
        json.dumps({
            'schema_version': 1,
            'active_document_id': doc_id,
            'documents': {
                doc_id: {
                    'id': doc_id,
                    'head': 2,
                    'revisions': {
                        '1': {'features': [{'id': 'soil', 'kind': 'box'}]},
                        '2': {'features': [{'id': 'soil', 'kind': 'box'}, {'id': 'far_field', 'kind': 'box'}]},
                    },
                }
            },
        }),
        encoding='utf-8',
    )
    st_stale = discretization_preview_status(ws_light)
    assert st_stale == {
        'generated': False,
        'validation_id': None,
        'active_cad_revision': 2,
        'stale': True,
        'stale_validation_id': vid,
    }

    # Part B: End-to-end OCP Precision CAD rev 1 -> 2 (append feature & replace feature) + compose_solver_case
    if not precision_cad.available():
        return
    ws_e2e = tmp_path / 'cad_e2e'
    ws_e2e.mkdir()
    counter = {'n': 0}

    class _SeqClient(_FakeSolverClient):
        def validate(self, envelope):
            counter['n'] += 1
            return {
                'status': 'valid',
                'validation_id': f"val-e2e-{counter['n']}",
                'input_digest': f"{counter['n']:064x}",
                'issues': [],
            }

    fake_client = _SeqClient(validate_reply={})
    monkeypatch.setattr(integration_tools, '_client', lambda r: (fake_client, integration_tools._load(r)))
    monkeypatch.setattr(integration_tools, 'preprocessing_only', lambda: False)
    monkeypatch.setenv('PARTICRAFT_UNIFIED_SOLVER', '1')
    monkeypatch.delenv('PARTICRAFT_SOLID_BUILD', raising=False)
    monkeypatch.delenv('PARTICRAFT_UNIFIED_BUILD', raising=False)

    created = precision_cad.invoke(ws_e2e, 'create_precision_cad_model', {
        'features': [
            {'id': 'soil', 'kind': 'box', 'origin_mm': [0, 0, 0], 'width_mm': 1000, 'depth_mm': 1000, 'height_mm': 1000},
        ],
    })
    assert created['ok'] is True
    real_doc_id = created['document']['id']
    assert created['document']['revision'] == 1

    comp1 = integration_tools.invoke(ws_e2e, 'compose_solver_case', {
        'parts': [{'name': 'soil', 'feature_ids': ['soil'], 'role': 'deformable'}],
        'grid_mode': 'uniform',
        'validate': True,
    })
    assert comp1['ok'] is True
    assert comp1['validation_id'] == 'val-e2e-1'
    st1 = discretization_preview_status(ws_e2e)
    assert st1 == {'generated': True, 'validation_id': 'val-e2e-1', 'active_cad_revision': 1}

    # Upgrade CAD model rev 1 -> 2 by expanding far-field soil box (1000 -> 1500 mm)
    replaced = precision_cad.invoke(ws_e2e, 'replace_precision_cad_feature', {
        'document_id': real_doc_id,
        'expected_revision': 1,
        'feature': {'id': 'soil', 'kind': 'box', 'origin_mm': [0, 0, 0], 'width_mm': 1500, 'depth_mm': 1000, 'height_mm': 1000},
    })
    assert replaced['ok'] is True
    assert replaced['document']['revision'] == 2

    st2 = discretization_preview_status(ws_e2e)
    assert st2 == {
        'generated': False,
        'validation_id': None,
        'active_cad_revision': 2,
        'stale': True,
        'stale_validation_id': 'val-e2e-1',
    }

    # Re-composing and validating at rev 2 clears stale and marks generated=True again
    comp2 = integration_tools.invoke(ws_e2e, 'compose_solver_case', {
        'parts': [{'name': 'soil', 'feature_ids': ['soil'], 'role': 'deformable'}],
        'grid_mode': 'uniform',
        'validate': True,
    })
    assert comp2['ok'] is True
    assert comp2['validation_id'] == 'val-e2e-2'
    st3 = discretization_preview_status(ws_e2e)
    assert st3 == {'generated': True, 'validation_id': 'val-e2e-2', 'active_cad_revision': 2}


def test_diagnose_npz_double_origin_offset_ignores_zero_origin_local_overflow_and_catches_true_world_offset(
    tmp_path: Path,
) -> None:
    params_base = {
        'grid': {
            'kind': 'uniform',
            'origin_m': [-1.0, -1.0, -1.0],
            'lengths_m': [6.0, 6.0, 6.0],  # grid = [-1, 5]^3
            'cells': [12, 12, 12],
        },
        'mpm': {
            'material': {'model': 'linear_elastic', 'density_kg_m3': 1800.0, 'E_pa': 1.0e7, 'nu': 0.3},
            'initial': {'kind': 'distribution', 'file': 'particles.npz'},
        },
    }

    # 1) Zero-origin local coordinates [0..3.5] with domain_origin_m=[2, 0, 0]:
    # shifted=[2..5.5] slightly exceeds grid upper bound 5.0, raw=[0..3.5] happens to sit inside [-1, 5],
    # MUST NOT misdiagnose as NPZ_DOUBLE_ORIGIN_OFFSET!
    local_pts = np.array([[0.0, 0.0, 0.0], [1.75, 0.5, 0.5], [3.5, 1.0, 1.0]], dtype=np.float64)
    np.savez(
        tmp_path / 'particles.npz',
        positions=local_pts,
        domain_origin_m=np.array([2.0, 0.0, 0.0], dtype=np.float64),
    )
    issues_local, corr_local = integration_tools._diagnose_npz_double_origin_offset(tmp_path, params_base)
    assert issues_local == []
    assert corr_local == []

    # 2) Zero-origin local coordinates [0..3.0] even when origin=[-1.05, -1.0, -1.0] is near grid_lo=[-1, -1, -1]:
    # raw_min=[0, 0, 0] is at local zero rather than grid_lo -> MUST NOT misdiagnose!
    np.savez(
        tmp_path / 'particles.npz',
        positions=np.array([[0.0, 0.0, 0.0], [3.0, 1.0, 1.0]], dtype=np.float64),
        domain_origin_m=np.array([-1.05, -1.0, -1.0], dtype=np.float64),
    )
    issues_local2, _ = integration_tools._diagnose_npz_double_origin_offset(tmp_path, params_base)
    assert issues_local2 == []

    # 3) Strong evidence A: explicit coordinate_frame == 'world' with non-zero domain_origin_m
    np.savez(
        tmp_path / 'particles.npz',
        positions=np.array([[2.0, 0.0, 0.0], [3.5, 1.0, 1.0]], dtype=np.float64),
        domain_origin_m=np.array([2.0, 0.0, 0.0], dtype=np.float64),
        coordinate_frame=np.array('world'),
    )
    issues_world, corr_world = integration_tools._diagnose_npz_double_origin_offset(tmp_path, params_base)
    assert len(issues_world) == 1
    assert issues_world[0]['code'] == 'NPZ_DOUBLE_ORIGIN_OFFSET'
    assert len(corr_world) == 1

    # 4) Strong evidence B: reference_bounds_m matches raw [2..4] much better than shifted [4..6]
    params_with_ref = deepcopy(params_base)
    params_with_ref['mpm']['initial']['reference_bounds_m'] = [2.0, 0.0, 0.0, 4.0, 1.0, 1.0]
    np.savez(
        tmp_path / 'particles.npz',
        positions=np.array([[2.0, 0.0, 0.0], [4.0, 1.0, 1.0]], dtype=np.float64),
        domain_origin_m=np.array([2.0, 0.0, 0.0], dtype=np.float64),
    )
    issues_ref, _ = integration_tools._diagnose_npz_double_origin_offset(tmp_path, params_with_ref)
    assert len(issues_ref) == 1
    assert issues_ref[0]['code'] == 'NPZ_DOUBLE_ORIGIN_OFFSET'

    # 5) Strong evidence C: origin ≈ non-zero grid_lo AND raw_min near grid_lo (world coords starting at grid_lo)
    np.savez(
        tmp_path / 'particles.npz',
        positions=np.array([[-0.95, -0.95, -0.95], [4.5, 4.5, 4.5]], dtype=np.float64),
        domain_origin_m=np.array([-1.0, -1.0, -1.0], dtype=np.float64),
    )
    issues_echo, _ = integration_tools._diagnose_npz_double_origin_offset(tmp_path, params_base)
    assert len(issues_echo) == 1
    assert issues_echo[0]['code'] == 'NPZ_DOUBLE_ORIGIN_OFFSET'
