"""Synthetic Studio CAD → CPU validation, without a server or a solve request."""
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
from jsonschema import Draft202012Validator

from tianix_solver_mcp import integration_tools as tools, precision_cad
from test_studio_tool_inventory import studio_tool_inventory


def box(name, x=0, width=40):
    return dict(id=name, kind='box', origin_mm=[x, 0, 0], width_mm=width, depth_mm=4, height_mm=40)


@pytest.fixture
def model(tmp_path):
    pytest.importorskip('OCP')
    from particraft_cad.service import dispatch

    def create(*features):
        response = dispatch(tmp_path, dict(action='create_model', operation_id=str(uuid4()), features=list(features)))
        assert response['ok'], response
        return dict(document_id=response['result']['document']['id'], expected_revision=1)
    return create


@pytest.fixture
def compose(tmp_path, monkeypatch):
    solver_root = Path(__file__).resolve().parents[4] / 'unified-mpm-solver'
    if not (solver_root / 'agent_interface' / 'service.py').is_file():
        pytest.skip('Closed-source unified-mpm-solver source directory is not present in open-host mode')
    monkeypatch.syspath_prepend(str(solver_root))
    monkeypatch.setenv('PARTICRAFT_UNIFIED_SOLVER', '1')
    monkeypatch.delenv('PARTICRAFT_SOLID_BUILD', raising=False)
    from agent_interface.service import Service

    service = Service(tmp_path / 'validation')
    workspace = service.register(dict(display_name='CAD'))['workspace_id']

    def upload(path, name, role, media_type):
        with path.open('rb') as stream:
            return service.upload(workspace, stream, path.stat().st_size, name, role, media_type)

    def download(identity, target, digest):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(service.read_bytes_artifact(workspace, identity, expected=digest))
        return target

    client = SimpleNamespace(workspace_id=workspace, protocol=service.protocol,
                             solvers=lambda: dict(solvers=[service.descriptor]), upload_artifact=upload, download_artifact=download,
                             validate=lambda request: service.validate(workspace, request))
    tools._save(tmp_path, dict(workspace_id=workspace))
    monkeypatch.setattr(tools, '_client', lambda root: (client, tools._load(root)))

    def run(parts, **options):
        grid = options.pop('grid', dict(kind='uniform', origin_m=[0, 0, 0], lengths_m=[.08, .004, .08], cells=[20, 1, 20]))
        options.setdefault('spacing_mm', 4)
        result = tools.invoke(tmp_path, 'compose_solver_case', dict(parts=parts, grid=grid, **options))
        assert result['ok'], result.get('issues', result)
        return result
    return run


def test_thin_box_matches_analytic_and_direct_discretization(tmp_path, model, compose):
    from agent_interface.facade import SolverFacade
    from agent_interface.geometry_tools import discretize_case_preview

    doc = model(box('water'))
    xyz = [3, 1, 3]
    part = dict(name='water', role='fluid', material=dict(rho=1000))
    analytic = compose([part], particles_per_axis=xyz)
    dist = compose([dict(part, allow_analytic=False)], particles_per_axis=xyz)
    assert analytic['parameters']['fluid']['initial']['npp_cell'] == xyz
    assert dist['parameters']['fluid']['initial']['npp_cell'] == xyz
    prepared = dist['prepared_parts'][0]
    assert prepared['particles_per_axis'] == xyz
    assert prepared['particle_count'] == 900
    assert 'THIN_LAYER_LOW_RESOLUTION' in {w['code'] for w in dist['discretization_guide']['warnings']}
    with np.load(tmp_path / prepared['asset_path']) as data:
        assert [len(np.unique(axis)) for axis in data['positions'].T] == [30, 1, 30]
        np.testing.assert_allclose(data['domain_sizes'] * xyz, .004)
        assert data['mass'].sum() == pytest.approx(.0064)
    for case in (analytic, dist):
        params = case['parameters']
        assert 'bulk_modulus_pa' not in params['fluid']['material']
        if case is dist:
            params['fluid']['initial']['file'] = prepared['asset_path']
        validation = SolverFacade().validate_case(params, base_dir=tmp_path, check_geometry=True)
        assert validation['ok'], validation
        preview = discretize_case_preview(params, base_dir=tmp_path, full_resolution=True)
        assert preview['water_count'] == 900
    direct = precision_cad.invoke(tmp_path, 'discretize_precision_cad_geometry',
                                  dict(**doc, spacing_mm=4, particles_per_axis=xyz))
    assert direct['particles']['count'] == 900
    assert direct['particles']['particles_per_axis'] == xyz


def test_optional_water_bulk_modulus_in_coupled_case(model, compose):
    model(box('water'), box('soil'))
    water = dict(name='water', role='fluid', feature_ids=['water'])
    soil = dict(name='soil', role='deformable', feature_ids=['soil'])
    params = compose([water, soil])['parameters']
    assert 'bulk_modulus_pa' not in params['fluid']['material']
    assert 'water_bulk_modulus_pa' not in params['coupling']
    params = compose([dict(water, material=dict(K_pa=2e7)), soil],
                     coupling=dict(water_bulk_modulus_pa=4e7))['parameters']
    assert params['fluid']['material']['bulk_modulus_pa'] == 2e7
    assert params['coupling']['water_bulk_modulus_pa'] == 4e7


def test_frozen_rigid_cad_source_is_verified_at_read_time(tmp_path, model, compose):
    from particraft_cad.errors import CadError
    from particraft_cad.preprocess import SOLVER_INPUT_DOCUMENT_ID, _preview, load_discretization_layer_binary
    from particraft_cad.service import dispatch

    doc = model(box('water'), box('a', 44, 10), box('b', 54, 10))
    result = compose([dict(name='water', role='fluid', feature_ids=['water']),
                      dict(name='custom', role='rigid', feature_ids=['b', 'a'])])
    path = tmp_path / result['input_preview']['manifest_path']
    request = dict(document_id=SOLVER_INPUT_DOCUMENT_ID, manifest_path=str(path))
    expected = dict(document_id=doc['document_id'], revision=1, feature_ids=['b', 'a'])

    def check(source):
        preview = _preview(tmp_path, request)['preview']
        meta = _preview(tmp_path, dict(request, metadata_only=True))['preview']
        binary, payload = load_discretization_layer_binary(tmp_path, dict(request, layer='rigids'))
        assert payload
        for item in (preview['rigids'][0], meta['rigids_meta'][0], binary['rigids_binary_views'][0]):
            assert item['id'] == 'custom'
            assert item.get('cad_source') == source
            assert ('cad_source' in item) == bool(source)

    check(expected)
    asset = tmp_path / result['prepared_parts'][1]['asset_path']
    receipt = asset.with_name('receipt.json')
    for file in (path, receipt, asset, path.with_name('rigid_0_vertices.npy')):
        original = file.read_bytes()
        if file == path:
            forged = json.loads(original)
            forged['rigids'][0]['cad_source'] = dict(expected, feature_ids=['water'])
            file.write_text(json.dumps(forged), encoding='utf-8')
        elif file == receipt:
            forged = json.loads(original)
            forged['result']['source']['feature_ids'] = ['water']
            file.write_text(json.dumps(forged), encoding='utf-8')
        else:
            file.write_bytes(original + b'x')
        if file in (path, path.with_name('rigid_0_vertices.npy')):
            # Losing optional CAD provenance is harmless. Corrupting a
            # committed preview itself must now block both display paths.
            with pytest.raises(CadError, match='重新校验'):
                _preview(tmp_path, request)
            with pytest.raises(CadError, match='重新校验'):
                load_discretization_layer_binary(tmp_path, dict(request, layer='rigids'))
        else:
            check(None)
        file.write_bytes(original)
    saved = receipt.read_bytes()
    receipt.unlink()
    check(None)
    receipt.write_bytes(saved)
    state = tools._load(tmp_path)
    tools._save(tmp_path, dict(state, validation_id='stale'))
    check(None)
    tools._save(tmp_path, state)
    other = model(box('a'), box('b'))
    assert other['document_id'] != doc['document_id']
    check(expected)
    changed = dispatch(tmp_path, dict(action='append_feature', operation_id=str(uuid4()), **doc, feature=box('c')))
    assert changed['ok'], changed
    check(None)


@pytest.mark.parametrize(('base', 'override'), [
    (None, {}),
    ({}, dict(grain_diameter_m=.001)),
    (dict(grain_diameter_m=.001), dict(porosity=.4, grain_diameter_m=.002)),
    (dict(porosity=.38, permeability_m2=1e-10), dict(grain_diameter_m=.001, forchheimer_per_m=0)),
    (dict(impermeable=True), dict(impermeable=False, grain_diameter_m=.001)),
    (dict(porosity=0), dict(impermeable=True, permeability_m2=0)),
])
def test_coupling_preserves_only_requested_keys_after_overrides(model, compose, base, override):
    model(box('water'), box('soil'))
    parts = [dict(name='water', role='fluid', feature_ids=['water']),
             dict(name='soil', role='deformable', feature_ids=['soil'])]
    options = {} if base is None else dict(coupling=base)
    expected = {**(base or {}), **override}
    if override:
        options['overrides'] = dict(coupling=override)
    assert compose(parts, **options)['parameters']['coupling'] == expected


def test_optional_water_bulk_modulus_across_regions(model, compose):
    model(box('left'), box('right', x=40))
    left = dict(name='left', role='fluid', feature_ids=['left'])
    right = dict(name='right', role='water', feature_ids=['right'], allow_analytic=False)
    fluid = compose([left, right])['parameters']['fluid']
    assert len(fluid['regions']) == 2 and 'bulk_modulus_pa' not in fluid['material']
    explicit = dict(left, material=dict(bulk_modulus=2e7))
    for parts in ([explicit, right], [right, explicit]):
        with pytest.raises(ValueError, match='bulk_modulus_pa'):
            compose(parts)


def test_mixed_analytic_and_distribution_part_override(tmp_path, model, compose):
    model(box('left'), box('right', x=40))
    result = compose([
        dict(name='left', feature_ids=['left'], role='fluid', material=dict(rho=1100, mu=.002, K=3e7)),
        dict(name='right', feature_ids=['right'], role='water',
             material=dict(model='newtonian', density_kg_m3=1100., dynamic_viscosity_pa_s=.002,
                           bulk_modulus_pa=30000000),
             particles_per_axis=[1, 2, 3], allow_analytic=False),
    ], particles_per_axis=[3, 1, 2])
    assert result['parameters']['fluid']['material']['density_kg_m3'] == 1100
    assert result['parameters']['fluid']['material']['bulk_modulus_pa'] == 3e7
    left, right = result['parameters']['fluid']['regions']
    assert left['npp_cell'] == [3, 1, 2] and right['kind'] == 'distribution'
    assert right['npp_cell'] == [1, 2, 3]
    assert result['parameters']['fluid']['initial']['npp_cell'] == [3, 1, 2]
    prepared = result['prepared_parts'][1]
    assert prepared['particles_per_axis'] == [1, 2, 3]
    with np.load(tmp_path / prepared['asset_path']) as data:
        assert [len(np.unique(axis)) for axis in data['positions'].T] == [10, 2, 30]
        np.testing.assert_allclose(data['domain_sizes'] * [1, 2, 3], .004)
        np.testing.assert_allclose(data['mass'], data['volume'] * 1100)


def _native_fluid(tmp_path, result):
    """Resolve the frozen references for the native CPU input translator only."""
    FluidStepper = pytest.importorskip('coupled_solver.fluid').FluidStepper

    params = json.loads(Path(result['effective_parameters_path']).read_bytes())['parameters']
    phase = params['fluid']
    assert phase['initial']['npp_cell'] == result['parameters']['fluid']['initial']['npp_cell']
    files = {'asset:' + p['role_tag']: p['asset_path'] for p in result['prepared_parts']}
    for seed in phase.get('regions', [phase['initial']]):
        if seed['kind'] == 'distribution':
            seed['file'] = files[seed['file']]
    return FluidStepper.config_from_unified(params, tmp_path / 'localized.json', octree_mode=True)


def test_distribution_preserves_native_inlet_rays_and_explicit_override(tmp_path, model, compose):
    resolve_npp_cell = pytest.importorskip('mpm.config').resolve_npp_cell

    model(box('water', width=80))
    boundary = dict(faces=[dict(plane='x_min', kind='inlet', velocity_m_s=[1., 0., 0.]),
                           dict(plane='x_max', kind='outlet', outlet_mode='pressure_zero')])
    xyz = [4, 1, 4]
    part = dict(name='water', role='fluid', allow_analytic=False)
    result = compose([part], particles_per_axis=xyz, boundary=boundary)
    assert result['parameters']['fluid']['initial']['npp_cell'] == xyz
    assert result['input_preview']['particles'] == 3200
    # The native CPU distribution reader imports CuPy but runs no kernels.
    pytest.importorskip('cupy')
    _build_emitter_rays_for_port = pytest.importorskip('coupled_solver.fluid_ports')._build_emitter_rays_for_port

    native = _native_fluid(tmp_path, result)
    try:
        cfg = native.config
        npp = resolve_npp_cell(cfg.water.npp_cell)
        assert list(npp) == xyz and len(native.distribution['coords']) == 3200
        manager = native.port_manager
        assert list(manager.npp) == xyz
        grid = result['parameters']['grid']
        cell = np.asarray(grid['lengths_m']) / grid['cells']
        rays = _build_emitter_rays_for_port(manager.inlets[0], manager.domain_bounds, manager.npp,
                                            lambda pts: np.broadcast_to(cell, pts.shape))
        # Full/rect exterior ports preserve a single nominal Y layer (min_rays=1 in fluid_ports.py).
        assert [len(np.unique(axis)) for axis in rays['points_host'].T] == [1, 1, 80]
        np.testing.assert_allclose(rays['spacings_host'], .001)
    finally:
        native.scratch.cleanup()
    override = dict(fluid=dict(initial=dict(npp_cell=[1, 1, 3])))
    changed = compose([dict(part, particles_per_axis=xyz)], particles_per_axis=2,
                      boundary=boundary, overrides=override)
    assert changed['parameters']['fluid']['initial']['npp_cell'] == [1, 1, 3]
    assert changed['assets'][0]['sha256'] == result['assets'][0]['sha256']
    assert changed['prepared_parts'][0]['particles_per_axis'] == xyz
    native = _native_fluid(tmp_path, changed)
    try:
        assert list(resolve_npp_cell(native.config.water.npp_cell)) == [1, 1, 3]
        assert list(native.port_manager.npp) == [1, 1, 3]
    finally:
        native.scratch.cleanup()


def test_region_reference_pitch_uses_consensus_or_global_in_either_order(tmp_path, model, compose):
    model(box('left'), box('right', x=40))
    left = dict(name='left', role='fluid', feature_ids=['left'], particles_per_axis=[3, 1, 2])
    right = dict(name='right', role='fluid', feature_ids=['right'], particles_per_axis=[4, 1, 4],
                 allow_analytic=False)
    for parts, global_ppc, expected in [
        ([left, right], [2, 1, 3], [2, 1, 3]), ([right, left], [2, 1, 3], [2, 1, 3]),
        ([left, right], None, [2] * 3),
        ([dict(left, particles_per_axis=[4, 1, 4]), right], 2, [4, 1, 4]),
    ]:
        options = {} if global_ppc is None else dict(particles_per_axis=global_ppc)
        result = compose(parts, **options)
        phase = result['parameters']['fluid']
        assert phase['initial'] == dict(kind='empty', npp_cell=expected)
        assert [r['npp_cell'] for r in phase['regions']] == [part['particles_per_axis'] for part in parts]
        assert result['input_preview']['particles'] == sum(100 * np.prod(p['particles_per_axis']) for p in parts)
        pytest.importorskip('cupy')
        native = _native_fluid(tmp_path, result)
        try:
            assert list(native.config.water.npp_cell) == expected
            assert len(native.distribution['coords']) == result['input_preview']['particles']
        finally:
            native.scratch.cleanup()


def test_axis_order_rigid_cut_and_saved_guide(tmp_path, model):
    from particraft_cad.preprocess import preprocess

    doc = model(box('layer', x=8, width=12), box('cut', x=8, width=4),
                dict(id='rod', kind='cylinder', radius_mm=4, height_mm=8, origin_mm=[32, 8, 0]))

    def prepare(feature, role='deformable', **kwargs):
        args = dict(action='prepare_solver_assets', operation_id=str(uuid4()), **doc, role=role,
                    feature_ids=[feature], spacing_mm=4, density_kg_m3=1750, domain_origin_m=[.004, 0, 0])
        reply = preprocess(tmp_path, {**args, **kwargs})
        assert reply['ok'], reply
        return reply['result']

    xyz = [3, 1, 2]
    analytic = prepare('layer', particles_per_axis=xyz)
    assert analytic['unified_case_snippet']['mpm']['initial']['npp_cell'] == xyz
    prepare('cut', role='rigid')
    layer = prepare('layer', particles_per_axis=xyz)
    assert 'npp_cell' not in layer['unified_case_snippet']['mpm']['initial']
    assert layer['excluded_rigid_particles'] == 60
    assert layer['particle_count'] == 120
    np.testing.assert_allclose(layer['world_bounds_m'], [.012, 0, 0, .020, .004, .04], atol=1e-15)
    np.testing.assert_allclose(layer['local_bounds_m'], [.008, 0, 0, .016, .004, .04], atol=1e-15)
    with np.load(tmp_path / layer['asset_path']) as data:
        assert data['positions'][:, 0].min() > .012
        assert [len(np.unique(a)) for a in data['positions'].T] == [6, 1, 20]
        np.testing.assert_allclose(data['domain_sizes'] * xyz, .004)
        np.testing.assert_allclose(data['mass'], data['volume'] * 1750)
        assert data['mass'].sum() == pytest.approx(.008 * .004 * .04 * 1750)
    rod = prepare('rod', role='fluid', particles_per_axis=[1, 2, 3])
    assert rod['unified_case_snippet']['fluid']['initial']['npp_cell'] == [1, 2, 3]
    with np.load(tmp_path / rod['asset_path']) as data:
        np.testing.assert_allclose(data['domain_sizes'] * [1, 2, 3], .004)
        assert np.all(np.linalg.norm(data['positions'][:, :2] - [.032, .008], axis=1) < .004)
    counts = rod['discretization_guide']['phase_particle_counts']
    assert counts['deformable'] == 120 and counts['fluid'] == rod['particle_count']


def test_wet_piston_gap_and_world_equivalence(tmp_path, model, compose):
    soil = dict(box('soil', width=600), depth_mm=600, height_mm=300)
    water = dict(soil, id='water', height_mm=310)
    piston = dict(box('tip', width=220), depth_mm=220, height_mm=140, phase='rigid')
    grid = dict(kind='uniform', origin_m=[0] * 3, lengths_m=[.6] * 3, cells=[12] * 3)
    clouds = []
    for origin, offset in [([-110, -110, 0], [.3, .3, .321]), ([190, 190, 321], [0] * 3)]:
        model(soil, water, dict(piston, origin_mm=origin))
        parts = [dict(name=n, role=k, feature_ids=[n]) for n, k in [('soil', 'solid'), ('water', 'fluid')]]
        parts.append(dict(name='ram', role='rigid', feature_ids=['tip'], initial_pose=dict(translation_m=offset),
                          motion=dict(kind='constant_velocity', velocity_m_s=[.03, 0, -.1])))
        result = compose(parts, spacing_mm=50, grid=grid, particles_per_axis=[2] * 3)
        assert result['input_preview']['particles'] == 13824
        assert [r['representation'] for r in result['prepared_parts'][:2]] == ['analytic'] * 2
        assert result['discretization_guide']['combined_tight_bounds_m'] == [0, 0, 0, .6, .6, .461]
        for part in parts[:2]:
            part['allow_analytic'] = False
        forced = compose(parts, spacing_mm=50, grid=grid)
        assert forced['discretization_guide']['excluded_rigid_particles'] == 0
        assert [r['particle_count'] for r in forced['prepared_parts'][:2]] == [6912, 7488]
        for r in forced['prepared_parts'][:2]:
            with np.load(tmp_path / r['asset_path']) as data:
                clouds.append(data['positions'])
        with np.load(tmp_path / forced['prepared_parts'][2]['asset_path']) as mesh:
            np.testing.assert_allclose(mesh['vertices'].min(0), np.array(origin) / 1000.)
        preview = tmp_path / forced['input_preview']['manifest_path']
        np.testing.assert_allclose(np.load(preview.with_name('rigid_0_vertices.npy')).min(0), [.19, .19, .321])
    for a, b in zip(clouds[:2], clouds[2:]):
        np.testing.assert_array_equal(a, b)


def test_world_cut_pose_changes_and_cache(tmp_path, model, compose):
    from particraft_cad.preprocess import preprocess
    doc = model(box('seed'), dict(box('cut', x=48, width=8), role='rigid'))
    grid = dict(kind='uniform', origin_m=[0] * 3, lengths_m=[.08, .008, .04], cells=[20, 2, 10])
    water = dict(name='seed', role='fluid', feature_ids=['seed'])
    cut = dict(name='rod', role='rigid', feature_ids=['cut'])
    def run(t, q=None, **kwargs):
        pose = dict(translation_m=t)
        if q:
            pose['quaternion_wxyz'] = q
        result = compose([water, dict(cut, initial_pose=pose)], grid=grid, **kwargs)
        assert result['parameters']['rigids'][0]['initial_pose'] == pose
        return result

    first = run([-.04, 0, 0])
    assert first['prepared_parts'][0]['excluded_rigid_particles'] == 160
    s = 2 ** -.5
    rotated = run([.008, -.048, 0], [s, 0, 0, s])
    particle, rigid = rotated['prepared_parts']
    assert particle['excluded_rigid_particles'] == 80
    with np.load(tmp_path / particle['asset_path']) as data:
        assert len(data['positions']) == 720
        assert not np.any((data['positions'][:, 0] > .004) & (data['positions'][:, 0] < .008))
    path = tmp_path / rigid['asset_path']
    saved = json.loads(path.with_name('receipt.json').read_bytes())
    np.testing.assert_allclose(saved['result']['world_bounds_m'], [.004, 0, 0, .008, .008, .04], atol=1e-15)
    assert saved['result']['mesh_frame'] == 'local'
    assert saved['result']['face_groups'][0]['part_id'] == 'cut'
    preview = tmp_path / rotated['input_preview']['manifest_path']
    np.testing.assert_allclose(np.load(preview.with_name('rigid_0_vertices.npy')).min(0), [.004, 0, 0], atol=1e-15)
    assert run([0, 0, 0])['prepared_parts'][0]['representation'] == 'analytic'
    assert compose([water, cut], grid=grid)['prepared_parts'][0]['representation'] == 'analytic'
    again = run([-.04, 0, 0])
    assert again['prepared_parts'][0]['excluded_rigid_particles'] == 160
    with np.load(tmp_path / again['prepared_parts'][0]['asset_path']) as data:
        assert len(data['positions']) == 640
    request = dict(saved['arguments'], **doc, operation_id=path.parent.name.removeprefix('cad-assets-'))
    request['initial_pose'] = dict(translation_m=[0, 0, 0])
    assert preprocess(tmp_path, request)['error']['code'] == 'operation_conflict'
    old = tmp_path / particle['asset_path']
    request = dict(json.loads(old.with_name('receipt.json').read_bytes())['arguments'], **doc,
                   operation_id=old.parent.name.removeprefix('cad-assets-'), allow_analytic=False)
    assert preprocess(tmp_path, request)['error']['code'] == 'operation_conflict'


def test_repeated_rigid_surface_instances_use_exact_world_mesh(tmp_path, model, compose):
    model(box('seed'), dict(box('cut', width=8), role='rigid'))
    parts = [dict(name='water', role='fluid', feature_ids=['seed']),
             dict(name='rod', role='rigid', feature_ids=['cut'])]
    grid = dict(kind='uniform', origin_m=[0] * 3, lengths_m=[.08, .012, .04], cells=[20, 3, 10])
    angle = np.pi / 4
    c, s = np.cos(angle), np.sin(angle)
    spin = dict(translation_m=[.0162, 0, 0], quaternion_wxyz=[float(np.cos(angle/2)), 0, 0, float(np.sin(angle/2))])
    bodies = [dict(id=name, mesh='asset:rigid_rod_surface', motion=dict(kind='fixed'), initial_pose=pose)
              for name, pose in [('oblique', spin), ('second', dict(translation_m=[.036, 0, 0]))]]
    result = compose(parts, grid=grid, overrides=dict(rigids=bodies))
    assert result['discretization_guide']['rigid_part_count'] == 2
    points = np.stack(np.meshgrid(np.arange(1, 40, 2), [1, 3], np.arange(1, 40, 2), indexing='ij'), -1).reshape(-1, 3)
    x, y = points[:, 0] - 16.2, points[:, 1]
    u, v = c*x + s*y, -s*x + c*y
    inside = ((u > 0) & (u < 8) & (v > 0) & (v < 4)) | (points[:, 0] > 36)
    part = result['prepared_parts'][0]
    assert part['excluded_rigid_particles'] == int(inside.sum())
    with np.load(tmp_path / part['asset_path']) as data:
        np.testing.assert_allclose(data['positions'], points[~inside] / 1000.)
    from particraft_cad.preprocess import _preview, SOLVER_INPUT_DOCUMENT_ID
    meta = _preview(tmp_path, dict(document_id=SOLVER_INPUT_DOCUMENT_ID, metadata_only=True,
                                   manifest_path=result['input_preview']['manifest_path']))['preview']
    assert len(meta['rigids_meta']) == 2 and all('cad_source' not in r for r in meta['rigids_meta'])
    assert compose(parts, grid=grid, overrides=dict(rigids=[]))['prepared_parts'][0]['representation'] == 'analytic'


@pytest.mark.parametrize('pose', [dict(translation_m=[0, True, 0]), dict(translation_m=[0, np.nan, 0]),
                                  dict(quaternion_wxyz=[0] * 4), dict(quaternion_wxyz=[2, 0, 0, 0]),
                                  dict(rotation_center_m=[.02, 0, 0])])
def test_reject_invalid_pose_before_any_particle_write(tmp_path, model, compose, pose):
    model(box('seed'), box('cut', width=8))
    with pytest.raises(ValueError, match='initial_pose'):
        compose([dict(name='seed', role='water', feature_ids=['seed']),
                 dict(name='rod', role='rigid', feature_ids=['cut'], initial_pose=pose)])
    assert not list((tmp_path / 'inputs').glob('*/initial_particles.npz'))


def test_solver_asset_cache_identity_and_invalid_values(tmp_path, model):
    from particraft_cad.preprocess import preprocess

    request = dict(action='prepare_solver_assets', operation_id=str(uuid4()), role='fluid',
                   **model(box('water')), spacing_mm=4, allow_analytic=False)

    def run(value, **options):
        return preprocess(tmp_path, dict(request, particles_per_axis=value, **options))

    scalar = run(2)['result']
    assert run([2, 2, 2])['result'] == scalar
    assert run([2, 2, 2], operation_id=str(uuid4()))['result']['sha256'] == scalar['sha256']
    request['operation_id'] = str(uuid4())
    first = run([1, 2, 3])['result']
    assert run([1, 2, 3])['result'] == first
    assert run([3, 2, 1])['error']['code'] == 'operation_conflict'
    other = run([3, 2, 1], operation_id=str(uuid4()))['result']
    assert other['particle_count'] == first['particle_count'] and other['sha256'] != first['sha256']
    for value in ([0, 1, 2], [2, True, 2], [2, 3], [1, 9, 1], [2.1, 1, 3]):
        assert run(value, allow_analytic=True)['error']['code'] == 'invalid_parameter'


def test_vector_schema_on_all_public_paths():
    inventory = {tool['name']: tool['inputSchema']['properties'] for tool in studio_tool_inventory()}
    inventory.update({name: schema['properties'] for name, _, schema in precision_cad.TOOL_DEFINITIONS})
    schemas = [inventory[name]['particles_per_axis'] for name in
               ('compose_solver_case', 'prepare_precision_cad_solver_assets', 'discretize_precision_cad_geometry')]
    schemas.append(inventory['compose_solver_case']['parts']['items']['properties']['particles_per_axis'])
    from particraft_agent.model_protocol import sanitize_tool_schema_for_provider
    for schema in schemas:
        for protocol in ('chat', 'anthropic', 'gemini'):
            sanitized = json.dumps(sanitize_tool_schema_for_provider(schema, protocol))
            assert not any(keyword in sanitized for keyword in ('oneOf', 'anyOf', 'allOf'))
        validator = Draft202012Validator(schema)
        assert validator.is_valid(2) and validator.is_valid([3, 1, 2])
        for invalid in ([2, 1], [1, False, 2], [1, 0, 2], [1, 2.5, 3]):
            assert not validator.is_valid(invalid)


@pytest.mark.parametrize(('material', 'field'), [
    ({'rho': 1200}, 'density_kg_m3'), ({'mu': .002}, 'dynamic_viscosity_pa_s'),
    ({'K': 3e7}, 'bulk_modulus_pa'), ({'model': 'custom'}, 'model'),
    ({'bulk_modulus': 2e7, 'K': 3e7}, 'bulk_modulus_pa'),
    ({'cavitation_pressure_pa': None}, 'cavitation_pressure_pa'),
    ({'rho': 1200, 'density_kg_m3': 1000}, 'density_kg_m3'),
])
def test_fluid_conflict_before_workspace_registration_or_rigid_export(tmp_path, monkeypatch, material, field):
    monkeypatch.setattr(tools, '_client', lambda *a: pytest.fail('registered workspace'))
    monkeypatch.setattr(precision_cad, 'invoke', lambda *a: pytest.fail('accessed CAD'))
    parts = [dict(name='wall', role='rigid'), dict(name='left', role='fluid'),
             dict(name='right', role='water', material=material, allow_analytic=False)]
    with pytest.raises(ValueError, match=field):
        tools.invoke(tmp_path, 'compose_solver_case', dict(parts=parts))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(('base', 'override', 'expected'), [
    ({}, {}, {'frame_count': 25}),
    ({'time_interval': .1}, {}, {'time_interval': .1}),
    ({}, {'time_interval': .2}, {'time_interval': .2}),
    ({'time_interval': .1}, {'time_interval': .2}, {'time_interval': .2}),
    ({'frame_count': 9}, {'time_interval': .2}, {'time_interval': .2}),
    ({'time_interval': .1}, {'frame_count': 10}, {'frame_count': 10}),
    ({'frame_count': 9}, {'frame_count': 12}, {'frame_count': 12}),
])
def test_output_policy_precedence(base, override, expected):
    args = dict(output=dict(base, csv_history=True), overrides=dict(output=dict(override, write_vtu=False)))
    assert tools._compose_output(args) == dict(expected, csv_history=True, write_vtu=False)


@pytest.mark.parametrize('path', ['output', 'overrides.output'])
def test_output_conflict_explained_before_cad(tmp_path, path):
    args = dict(output=dict(frame_count=9, time_interval=.2))
    if path == 'overrides.output':
        args = dict(overrides=args)
    with pytest.raises(ValueError, match=rf'{path}.frame_count.*{path}.time_interval'):
        tools.invoke(tmp_path, 'compose_solver_case', dict(parts=[dict(name='water', role='fluid')], **args))
    assert not list(tmp_path.iterdir())


def test_interval_only_passes_real_validation(model, compose):
    model(box('water'))
    result = compose([dict(name='water', role='fluid')], output=dict(time_interval=.05, write_vtu=False),
                     overrides=dict(output=dict(csv_history=True)))
    assert result['parameters']['output'] == dict(time_interval=.05, write_vtu=False, csv_history=True)


@pytest.mark.parametrize(('kind', 'axis', 'role', 'analytic'), [
    ('uniform', 1, 'fluid', True), ('orthogonal', 0, 'solid', False), ('octree', 2, 'fluid', False),
])
def test_no_volume_intersection_stops_before_registration(tmp_path, model, monkeypatch, kind, axis, role, analytic):
    monkeypatch.setattr(tools, '_client', lambda root: pytest.fail('registered outside seed'))
    dims = [40, 40, 40]
    dims[axis] = 4
    model(dict(id='seed', kind='box', origin_mm=[0, 0, 0] if kind == 'uniform' else [20, -16, 32],
               width_mm=dims[0], depth_mm=dims[1], height_mm=dims[2]))
    lengths = [.08] * 3
    lengths[axis] = .004 if kind == 'uniform' else .002
    cells = [20] * 3
    cells[axis] = 1
    args = dict(parts=[dict(name='seed', role=role, allow_analytic=analytic)], particles_per_axis=[3, 1, 3],
                spacing_mm=4, grid=dict(kind=kind, lengths_m=lengths, cells=cells))
    result = tools.invoke(tmp_path, 'compose_solver_case', args)
    assert not result['ok'] and not result['composed'] and 'validation_id' not in result
    issue, = result['issues']
    assert issue['code'] == 'CAD_SEED_OUTSIDE_GRID' and issue['part_id'] == 'seed'
    assert issue['axes'] == ['xyz'[axis]]
    assert issue['grid_bounds_m'][axis+3] <= issue['seed_bounds_m'][axis]
    assert ('axes_m' if kind == 'orthogonal' else 'origin_m') in issue['hint']
    assert not list((tmp_path / 'inputs').glob('composed-case-*'))


def test_contact_refinement_prunes_only_on_live_grid(tmp_path, model, compose):
    model(box('base', width=160), box('fin', x=170, width=10), dict(box('plate'), origin_mm=[150,0,45], height_mm=5))
    zone = dict(rigids=['plate'], bands=[dict(level=1, distance_m=.05)])
    grid = dict(kind='octree', cells=[10,1,3], origin_m=[0,0,0], lengths_m=[.2,.004,.06], max_level=1,
                adapt=dict(mode='explicit', contact_zones=[zone]))
    case = compose([dict(name='part', role='deformable', feature_ids=['base', 'fin']),
                    dict(name='plate', role='rigid', feature_ids=['plate'])], grid=grid, particles_per_axis=2)
    assert case['pruned_floating_islands'][0]['solid_names'] == ['fin']
    assert case['assets'] == case['frozen_input']['assets']
    assert case['preview_request']['input_sha256'] == case['composed_input_sha256']
    tools._verify_composition(tmp_path, case, tools._load(tmp_path))
    part = case['prepared_parts'][0]
    preview = tools.invoke(tmp_path, 'show_solver_input_preview', case['preview_request'])
    assert preview['ok'] and preview['particles'] == part['particle_count']
    with np.load(tmp_path / part['asset_path']) as data:
        assert len(data['positions']) == part['particle_count'] == case['per_part_particle_counts']['part']
        assert data['positions'][:, 0].max() < .16
    for bad_grid in (dict(Lx=.2, nx=10), dict(kind='uniform', lengths_m=[.01]*3, cells=[1]*3)):
        result = tools.invoke(tmp_path, 'validate_solver_input',
                              dict(parameters=dict(case['parameters'], grid=bad_grid), assets=case['assets']))
        assert not result['ok'] and result['issues']


def test_final_grid_and_active_cad_regions(tmp_path, model, compose):
    model(box('left'), box('right', x=40))
    parts = [dict(name=k, role='fluid', feature_ids=[k]) for k in ('left', 'right')]
    valid = compose(parts, grid=dict(kind='uniform', lengths_m=[.08, .004, .08], cells=[20, 1, 20]),
                    overrides=dict(grid=dict(origin_m=[0, 0, 0])))
    assert valid['status'] == 'valid'
    result = tools.invoke(tmp_path, 'compose_solver_case', dict(parts=parts, grid=valid['parameters']['grid'],
                          overrides=dict(grid=dict(lengths_m=[.04, .004, .08])), validate=False))
    assert [i['part_id'] for i in result['issues']] == ['right']
    state = tools._load(tmp_path)
    assert 'validation_id' not in state and valid['validation_id'] in state['validations']


def test_positive_clip_and_empty_phase_are_not_outside(model, compose):
    model(box('seed'))
    parts = [dict(name='seed', role='fluid')]
    grid = dict(kind='orthogonal', axes_m=dict(x=[.03999, .05], y=[-.004, 0], z=[0, .01, .08]))
    clipped = compose(parts, grid=grid, overrides=dict(grid=dict(axes_m=dict(y=[0, .002]))), validate=False)
    assert clipped['parameters']['grid']['axes_m']['x'] == [.03999, .05]
    empty = compose(parts, grid=grid, overrides=dict(fluid=dict(initial=dict(kind='empty'))),
                    boundary=dict(faces=[dict(plane='x_min', kind='inlet')]), validate=False)
    assert empty['parameters']['fluid']['initial']['kind'] == 'empty'


@pytest.mark.parametrize(('role', 'axis', 'kind'), [('fluid', 1, 'uniform'), ('solid', 0, 'octree'),
                                                    ('fluid', 2, 'orthogonal')])
def test_background_grid_sets_npz_layers_after_rigid_cut(tmp_path, model, compose, role, axis, kind):
    origin = np.array([-15, 10, 25])
    cells = np.array([4, 4, 4])
    cells[axis] = 1
    pitch = np.array([5, 5, 5])
    pitch[axis] = 10
    ppc = [4, 4, 4]
    ppc[axis] = 1

    def block(name, lengths):
        return dict(id=name, kind='box', origin_mm=origin.tolist(), width_mm=int(lengths[0]),
                    depth_mm=int(lengths[1]), height_mm=int(lengths[2]))

    model(block('seed', cells * pitch), block('cut', pitch))
    part = dict(name='seed', feature_ids=['seed'], role=role, material=dict(density_kg_m3=1200))
    grid = dict(kind=kind, origin_m=(origin / 1000).tolist(), lengths_m=(cells * pitch / 1000).tolist(),
                cells=[4, 4, 4])
    options = dict(grid=grid, spacing_mm=5, particles_per_axis=ppc, validate=False)
    if kind == 'orthogonal':
        options['grid_override'] = dict(cells=cells.tolist())
    else:
        options['overrides'] = dict(grid=dict(cells=cells.tolist()))
    analytic = compose([part], **options)
    phase = 'fluid' if role == 'fluid' else 'mpm'
    assert analytic['parameters'][phase]['initial']['npp_cell'] == ppc
    dist = compose([part, dict(name='cut', role='rigid', feature_ids=['cut'])], **options)
    if kind == 'octree':
        # Root octree coordinates match; adding rigid 'cut' switches explicit criteria from static deformable refinement to rigid contact_zones.
        assert {k: v for k, v in dist['parameters']['grid'].items() if k not in ('adapt', 'refinement')} == {
            k: v for k, v in analytic['parameters']['grid'].items() if k not in ('adapt', 'refinement')
        }
        assert dist['parameters']['grid']['adapt']['contact_zones'][0]['rigids'] == ['cut']
        assert analytic['parameters']['grid'].get('refinement')
    else:
        assert dist['parameters']['grid'] == analytic['parameters']['grid']
    record = dist['prepared_parts'][0]
    if phase == 'fluid':
        assert dist['parameters'][phase]['initial']['npp_cell'] == ppc
    else:
        assert 'npp_cell' not in dist['parameters'][phase]['initial']
    assert record['particle_grid_source'] == 'grid'
    assert record['excluded_rigid_particles'] == 16 and record['particle_count'] == 240
    assert 'THIN_LAYER_LOW_RESOLUTION' in {w['code'] for w in dist['discretization_guide']['warnings']}
    with np.load(tmp_path / record['asset_path']) as data:
        assert [len(np.unique(a)) for a in data['positions'].T] == (cells * ppc).tolist()
        np.testing.assert_allclose(data['domain_sizes'] * ppc / (pitch * .001), 1)
        np.testing.assert_allclose(data['positions'][:, axis], (origin[axis] + 5) / 1000)
        assert data['mass'].sum() == pytest.approx(15 * np.prod(pitch * .001) * 1200)


def test_graded_grid_clips_subcells_and_keys_receipt(tmp_path, model, compose):
    from particraft_cad.preprocess import preprocess

    doc = model(box('seed', x=1, width=12))
    axes = dict(x=[0, .004, .014], y=[.001, .004], z=[0, .04])
    result = compose([dict(name='seed', role='fluid', allow_analytic=False)], grid=dict(kind='orthogonal', axes_m=axes),
                     particles_per_axis=[2, 1, 1], validate=False)
    path = tmp_path / result['prepared_parts'][0]['asset_path']
    with np.load(path) as data:
        np.testing.assert_allclose(data['positions'][:, 0], [.0015, .003, .0065, .011])
        np.testing.assert_allclose(data['domain_sizes'][:, 0], [.001, .002, .005, .004])
        assert data['volume'].sum() == pytest.approx(.012 * .003 * .04)
    saved = json.loads((path.parent / 'receipt.json').read_text(encoding='utf-8'))
    request = dict(saved['arguments'], **doc, operation_id=path.parent.name.removeprefix('cad-assets-'),
                   allow_analytic=False)
    assert preprocess(tmp_path, request)['result'] == saved['result']
    request['particle_grid']['axes_m']['x'][1] = .005
    assert preprocess(tmp_path, request)['error']['code'] == 'operation_conflict'


def test_explicit_snapshot_schedule_beats_requested_output(tmp_path, model, compose):
    model(box('water'))
    parts = [dict(name='water', role='fluid')]
    advanced = dict(coupled=dict(observations=dict(snapshot_times_s=[])))
    case = compose(parts, advanced=advanced, output=dict(frame_count=3))
    assert case['estimate']['planned_frames'] == 0 and case['status'] == 'valid'
    assert case['parameters']['output'] == {'frame_count': 3}
    assert '0 帧' in case['summary'] and '移除 snapshot_times_s' in case['summary']
    assert [w['code'] for w in case['warnings']].count('SNAPSHOT_SCHEDULE_OVERRIDE') == 1
    params = case['parameters']
    params['advanced']['coupled']['observations'].pop('snapshot_times_s')
    direct = tools.invoke(tmp_path, 'validate_solver_input', dict(parameters=params))
    assert direct['ok'] and direct['estimate']['planned_frames'] == 3
    assert 'SNAPSHOT_SCHEDULE_OVERRIDE' not in {w['code'] for w in direct.get('warnings', [])}

    overrides = dict(advanced=dict(coupled=dict(observations=dict(snapshot_times_s=[.1, .4]))))
    preview = compose(parts, overrides=overrides, output=dict(time_interval=.3), validate=False)
    assert 'output.time_interval' in preview['warnings'][0]['message'] and '禁用' not in preview['summary']
    default = compose(parts, overrides=overrides)
    assert default['parameters']['output'] == {'frame_count': 25}
    assert default['estimate']['planned_frames'] == 2
    assert 'SNAPSHOT_SCHEDULE_OVERRIDE' not in {w['code'] for w in default.get('warnings', [])}


def test_part_name_or_id_required():
    schema = next(t["inputSchema"] for t in studio_tool_inventory() if t["name"] == "compose_solver_case")
    valid = Draft202012Validator(schema["properties"]["parts"]["items"]).is_valid
    assert not valid(dict(role="fluid")) and not valid(dict(role="fluid", name=" "))
    assert all(valid(dict(role="fluid", **part)) for part in [dict(id="a"), dict(name="b"), dict(id="a", name="b")])
    from particraft_agent.model_protocol import sanitize_tool_schema_for_provider
    for protocol in ("chat", "anthropic", "gemini"):
        item = sanitize_tool_schema_for_provider(schema, protocol)["properties"]["parts"]["items"]
        check = Draft202012Validator(item).is_valid
        assert check(dict(role="fluid", name="a")) and not check(dict(role="fluid"))
        assert not check(dict(role="fluid", name="  ")) and "x-model-required" not in json.dumps(item)

@pytest.mark.parametrize('kind', ['uniform', 'orthogonal', 'octree'])
@pytest.mark.parametrize('switch', [False, True])
def test_final_grid_layer_matches_direct_grid(tmp_path, model, compose, kind, switch):
    model(box('seed'))
    parts = [dict(name='seed', role='fluid', allow_analytic=False)]
    grid = dict(kind=kind, cells=[10, 1, 10], lengths_m=[.04, .004, .04], origin_m=[0]*3)
    if kind == 'orthogonal':
        grid = dict(kind=kind, axes_m=dict(x=[0, .02, .04], y=[0, .004], z=[0, .04]))
    if kind == 'octree':
        grid.update(max_level=0)
    direct = compose(parts, grid=grid)
    options = dict(grid_mode='uniform' if kind == 'octree' else 'octree') if switch else {}
    result = compose(parts, grid=None, overrides=dict(grid=grid), **options)
    assert result['parameters']['grid'] == direct['parameters']['grid'] == grid
    assert result['prepared_parts'][0]['particle_count'] == direct['prepared_parts'][0]['particle_count']
    def preview(r):
        return json.loads((tmp_path / r['input_preview']['manifest_path']).read_bytes())['grid']
    assert preview(result) == preview(direct)


def test_grid_layers_partial_and_explicit_invalid_fields(model, compose):
    model(box('seed'))
    parts = [dict(name='seed', role='fluid')]
    result = compose(parts, grid=dict(kind='octree', cells=[2]*3), grid_kind='uniform',
                     grid_override=dict(cells=[4]*3), overrides=dict(grid=dict(lengths_m=[.1]*3)))
    grid = result['parameters']['grid']
    assert grid['kind'] == 'uniform' and grid['cells'] == [4]*3
    assert grid['origin_m'] == result['discretization_guide']['recommended_uniform_grid']['origin_m']
    for kind in ('uniform', 'orthogonal'):
        assert tools._compose_grid_from_guide(kind, {}, dict(max_level=3))['max_level'] == 3
    axes = tools._compose_grid_from_guide('orthogonal', {}, dict(axes_m=dict(x=[0], bad=[1])))
    assert axes['axes_m']['x'] == [0] and axes['axes_m']['bad'] == [1]


def test_thin_part_receipt_is_advisory_only(model, compose):
    model(box('thin', width=.5), box('bulk', x=8))
    parts = [dict(name=n, role='deformable', feature_ids=[n], allow_analytic=False) for n in ('thin', 'bulk')]
    result = compose(parts, particles_per_axis=1)
    assert result['status'] == 'valid' and result['validation_id']
    counts = result['per_part_particle_counts']
    assert counts['bulk'] > 0
    warning = next(w for w in result['warnings'] if w.get('code') == 'THIN_PART_UNDER_RESOLVED')
    assert warning['severity'] == 'warning' and warning['part_id'] == 'thin'
    assert warning['particle_count'] == counts['thin']


def test_zero_particle_part_does_not_block_other_media(model, compose):
    model(box('obstacle', width=4), box('thin', x=1, width=.5), box('bulk', x=8))
    parts = [dict(name='obstacle', role='rigid', feature_ids=['obstacle'])]
    parts.extend(dict(name=n, role='deformable', feature_ids=[n], allow_analytic=False)
                 for n in ('thin', 'bulk'))
    result = compose(parts, particles_per_axis=1)
    counts = result['per_part_particle_counts']
    assert counts['thin'] == 0 and counts['bulk'] > 0
    assert result['status'] == 'valid' and result['validation_id']
    assert any(w.get('code') == 'THIN_PART_UNDER_RESOLVED' and w['particle_count'] == 0
               for w in result['warnings'])
