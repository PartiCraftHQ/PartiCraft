"""Full-resolution offline host checks against explicit world-space lattices."""
from copy import deepcopy

import numpy as np
import pytest

from particraft_cad import preprocess
from particraft_cad.errors import CadError
from particraft_preprocessing import octree_preview, preview_cache
from tianix_solver_mcp import discretization, input_preview, integration_tools as tools, precision_cad
from test_hub036_preview_cache import digest, freeze, read


def grid():
    return dict(kind='orthogonal', axes_m=dict(x=[-1, -.5, 1], y=[4, 5], z=[-3, -2, -1]))


def box(a, b, **options):
    return dict(shape='box', bounds_m=[a, 4, -3, b, 5, -1], **options)


def preview(root, fluid, mesh=None):
    case = dict(grid=mesh or grid(), fluid=fluid)
    original = deepcopy(case)
    path, manifest = input_preview.build(root, case, validation_id='seed', input_path='',
                                         solver_id=input_preview.UNIFIED_SOLVER)
    assert case == original
    points = np.load(path.with_name('positions.npy'))
    assert manifest['particles']['fluid_particle_count'] == len(points)
    assert np.all(np.load(path.with_name('phase_ids.npy')) == 1)
    offset = manifest["particles"]["origin_offset_m"]
    return (points.astype(np.float64) + offset).astype("<f4")


def expected(xs):
    return np.array([[x, 4.5, z] for z in (-2.5, -1.5) for x in xs], dtype='<f4')


def test_cell_widths_and_x_fastest_inclusive_centres(tmp_path):
    axes = grid()['axes_m']
    fluid = dict(regions=[box(-.875 + 5e-13, .625 - 5e-13, npp_cell=[2, 1, 1])])
    np.testing.assert_array_equal(preview(tmp_path, fluid), expected([-.875, -.625, -.125, .625]))
    centers, widths = octree_preview.center_axis_lattice(axes['x'], 2, -.875 + 5e-13, .625 - 5e-13)
    np.testing.assert_array_equal(centers, [-.875, -.625, -.125, .625])
    np.testing.assert_array_equal(widths, [.25, .25, .75, .75])
    assert centers.dtype == widths.dtype == np.float64
    centers, widths = octree_preview.center_axis_lattice(axes['x'], 2, -.875 + 2e-12, .625 - 2e-12)
    np.testing.assert_array_equal(centers, [-.625, -.125])
    np.testing.assert_array_equal(widths, [.25, .75])


def test_uniform_retains_old_order_and_world_endpoints(tmp_path):
    mesh = dict(kind='uniform', cells=[3, 1, 2], lengths_m=[2, 1, 2], origin_m=[-1, 4, -3])
    xs = -1 + (np.arange(6) + .5) * (2 / 3 / 2)
    fluid = dict(regions=[box(xs[1] + 5e-13, xs[-1], npp_cell=[2, 1, 1])])
    np.testing.assert_array_equal(preview(tmp_path, fluid, mesh), expected(xs[1:]))


def test_later_region_owns_its_holes_and_inherits_initial_density(tmp_path):
    # Earlier centres -.125 and .625 are erased even under the later exclusion.
    first = box(-1, 1)
    later = box(-.5, 1, npp_cell=[3, 1, 1], exclusions=[box(-.5, .5)])
    fluid = dict(initial=dict(npp_cell=[2, 1, 1]), regions=[first, later])
    want = np.concatenate([expected([-.875, -.625]), expected([.75])])
    np.testing.assert_array_equal(preview(tmp_path, fluid), want)


def test_curved_region_uses_centres_and_world_coordinates(tmp_path):
    fluid = dict(regions=[dict(shape='sphere', center_m=[-.5, 4.5, -2.5],
                               radius_m=.375, npp_cell=[2, 1, 1])])
    np.testing.assert_array_equal(preview(tmp_path, fluid), expected([-.875, -.625, -.125])[:3])


@pytest.mark.parametrize('velocity', [[0, 0, '0*t'], ['x', 't+y', 'z'], [0, 0, {'expr': '0*t'}], [0, 0, 0]])
@pytest.mark.parametrize('kind', ['orthogonal', 'octree'])
def test_all_velocity_forms_clip_main_then_additional(tmp_path, velocity, kind):
    mesh = dict(grid(), kind=kind)
    if kind == 'octree':
        mesh['max_level'] = 0
    init = dict(kind='box', bounds_m=box(-.97, -.55)['bounds_m'], npp_cell=[2, 1, 1],
                additional_bounds_m=[box(.1, .91)['bounds_m']], velocity_m_s=velocity,
                exclusions=[box(.15, .2)])
    assert octree_preview.phase_seed_mode(dict(grid=mesh, fluid=dict(initial=init)), 'fluid') == 'clip'
    np.testing.assert_array_equal(preview(tmp_path, dict(initial=init), mesh),
                                  np.concatenate([expected([-.86, -.65]), expected([.505])]))


@pytest.mark.parametrize('delta,valid', [(0., True), (1.9e-12, True), (2.1e-12, False)])
def test_overlapping_extras_use_domain_tolerance(tmp_path, delta, valid):
    init = dict(kind='box', bounds_m=box(-1, -.5)['bounds_m'], npp_cell=1,
                additional_bounds_m=[box(-.5, 0)['bounds_m'], box(-delta, 1)['bounds_m']])
    if valid:
        assert len(preview(tmp_path, dict(initial=init))) == 6
    else:
        with pytest.raises(ValueError, match='重叠|overlap'):
            preview(tmp_path, dict(initial=init))


def test_native_modes_and_external_distribution_do_not_change(tmp_path):
    spec = dict(grid=dict(grid(), kind='octree', max_level=1), fluid=dict(regions=[box(-1, 1)]))
    assert octree_preview.phase_seed_mode(spec, 'fluid') == 'aligned'
    spec['grid']['particle_refinement'] = [dict(level=1, bounds_m=box(-1, 1)['bounds_m'])]
    spec['fluid'] = dict(initial=dict(kind='box', velocity_m_s=['x', 0, 0]))
    assert octree_preview.phase_seed_mode(spec, 'fluid') == 'aligned'
    points = [[-.82, 4.23, -2.9], [.11, 4.92, -1.11]]
    np.savez(tmp_path / 'water.npz', positions=points, coordinate_frame='world')
    fluid = dict(initial=dict(kind='distribution', file='water.npz', velocity_m_s=['x', 0, 0]))
    np.testing.assert_array_equal(preview(tmp_path, fluid), np.array(points, dtype='<f4'))


@pytest.mark.parametrize('rule', ['refinement', 'particle_refinement'])
@pytest.mark.parametrize('shape', ['box', 'circle', 'cylinder_end'])
@pytest.mark.parametrize('origin,delta', [(0., 5e-13), (-1.e8, 1.e-6), (1.e8, 1.e-6)])
@pytest.mark.parametrize('side', [-1, 0, 1])
def test_fixed_open_overlap_across_graded_seam(rule, shape, origin, delta, side):
    seam = origin + .3
    axes = dict(x=[origin, seam, origin + 1.], y=[0., 1.], z=[0., 1.])
    edge = seam + side * delta
    if shape == 'box':
        region = dict(bounds_m=[origin + .15, 0., 0., edge, 1., 1.])
    elif shape == 'circle':
        region = dict(cylinder=dict(center_xy_m=[origin + .2, .5], radius_m=.1 + side * delta,
                                    z_range_m=[0., 1.]))
    else:
        axes['x'], axes['z'] = axes['z'], axes['x']
        region = dict(cylinder=dict(center_xy_m=[.5, .5], radius_m=.1, z_range_m=[origin + .15, edge]))
    spec = dict(kind='octree', axes_m=axes, max_level=1, adapt=False, **{rule: [dict(level=1, **region)]})
    live, seed = octree_preview.build_octree_from_unified_spec(spec)
    expected = [8, 8 if side > 0 else 1]
    np.testing.assert_array_equal(np.bincount((seed or live).root), expected)
    np.testing.assert_array_equal(np.bincount(live.root), expected if rule == 'refinement' else [1, 1])


@pytest.mark.parametrize('prior_version', ['unified-input/2', 'unified-input/3', 'unified-input/4', 'unified-input/5'])
def test_old_receipt_must_be_rebuilt_before_cad_or_mcp_read(tmp_path, monkeypatch, prior_version):
    monkeypatch.setattr(precision_cad, 'available', lambda: True)
    freeze(tmp_path, 'one', initial=dict(kind='box', bounds_m=[0, 0, 0, .39, 1, 1], npp_cell=1,
                                       additional_bounds_m=[[.55, 0, 0, .75, 1, 1]], velocity_m_s=['x', 0, 0]))
    with monkeypatch.context() as old:
        old.setattr(preview_cache, 'ALGORITHM_VERSION', prior_version)
        view = tools._register_input_view(tmp_path, 'one', input_preview.UNIFIED_SOLVER)
    prior = tmp_path / view['manifest_path']
    saved = digest(prior)
    with pytest.raises(CadError):
        preprocess._preview(tmp_path, dict(document_id=preprocess.SOLVER_INPUT_DOCUMENT_ID, manifest_path=str(prior)))
    new = discretization.view_selection(tmp_path, dict(identity='validation-one', layer='particles'))
    shown = tools.invoke(tmp_path, 'show_solver_input_preview', dict(validation_id='one'))
    path = tmp_path / new['manifest_path']
    assert digest(prior) == saved and prior != path == tmp_path / shown['manifest_path']
    assert read(path)['preview_algorithm_version'] == preview_cache.ALGORITHM_VERSION
    data = preprocess._preview(tmp_path, dict(document_id=preprocess.SOLVER_INPUT_DOCUMENT_ID, manifest_path=str(path)))
    xyz = np.asarray(data['preview']['phases']['fluid']['particles_mm']).reshape(-1, 3)
    np.testing.assert_allclose(xyz, [[195, 500, 500], [650, 500, 500]], rtol=1e-7)


def test_split_distribution_columns_preserve_origin_order_and_omissions(tmp_path):
    mesh = dict(kind='orthogonal', axes_m=dict(x=[-4, -2, 2], y=[0, 1], z=[0, 1]))
    fluid = dict(initial=dict(kind='distribution', file='water.npz'))
    source = tmp_path / 'water.npz'
    np.savez(source, px0=[.125, 3.75], py0=[.5, .5], pz0=[.5, .5], domain_origin_m=[-4, 0, 0])
    before = digest(source)
    np.testing.assert_array_equal(preview(tmp_path, fluid, mesh), [[-3.875, .5, .5], [-.25, .5, .5]])
    assert digest(source) == before
    for bad in (dict(px0=[.125], py0=[.5, .5], pz0=[.5]),
                dict(px0=[np.inf], py0=[.5], pz0=[.5]), dict(px0=[.125], py0=[.5])):
        np.savez(source, **bad)
        assert input_preview._load_distribution_positions(source) is None
    source.unlink()
    _, manifest = input_preview.build(tmp_path, dict(grid=mesh, fluid=fluid), validation_id='absent',
                                      input_path='', solver_id=input_preview.UNIFIED_SOLVER)
    assert manifest['source']['particles_omitted'] and 'fluid' in manifest['source']['omitted_phases']


def test_distribution_is_masked_only_by_later_regions_and_exclusions(tmp_path):
    np.savez(tmp_path / 'points.npz', positions=expected([-.9, -.6, .1]), coordinate_frame='world')
    old = dict(shape='distribution', file='points.npz')
    later = box(-.5, 1, npp_cell=1, exclusions=[box(-.5, 1)])
    fluid = dict(regions=[old, later], initial=dict(exclusions=[box(-.95, -.85)]))
    np.testing.assert_array_equal(preview(tmp_path, fluid), expected([-.6]))


@pytest.mark.parametrize('defect', ['ok', 'frame', 'nonfinite', 'digest'])
def test_frozen_split_distribution_requires_verified_bytes_and_coordinates(tmp_path, monkeypatch, defect):
    path = tmp_path / 'seed.npz'
    np.savez(path, px0=[.1, .3], py0=[.1, .2], pz0=[.4, .5],
             coordinate_frame='unknown' if defect == 'frame' else 'world',
             **(dict(domain_origin_m=[np.nan, 0, 0]) if defect == 'nonfinite' else {}))
    asset = dict(artifact_id='a', role='water', sha256=digest(path))
    freeze(tmp_path, 'one', assets=[asset], initial=dict(kind='distribution', file='asset:water'))
    copy = tmp_path / '.solver-integration/validations/one/assets' / (asset['sha256'] + '.npz')
    copy.parent.mkdir(parents=True)
    path.rename(copy)
    if defect == 'digest':
        copy.write_bytes(b'not the frozen bytes')
    monkeypatch.setattr(tools, '_client', lambda *_: (_ for _ in ()).throw(OSError('offline')))
    before = digest(copy)
    if defect == 'ok':
        view = tools._show_input_preview(tmp_path, dict(validation_id='one'), show=False)
        np.testing.assert_allclose(np.load((tmp_path / view['manifest_path']).with_name('positions.npy')),
                                   [[.1, .1, .4], [.3, .2, .5]])
    else:
        with pytest.raises(ValueError, match='重新校验'):
            tools._show_input_preview(tmp_path, dict(validation_id='one'), show=False)
        assert not tools._preview_receipt(tmp_path, 'one').is_file()
    assert digest(copy) == before


def test_explicit_local_frame_uses_grid_origin_once(tmp_path):
    source = tmp_path / 'coords.npz'
    np.savez(source, px0=[.1], py0=[.2], pz0=[.3], coordinate_frame='local')
    args = dict(grid_lo=np.full(3, .1), grid_hi=np.full(3, 1.))
    np.testing.assert_allclose(input_preview._load_distribution_positions(source, **args), [[.2, .3, .4]])


@pytest.mark.parametrize('meta,offset', [
    ({}, .25), (dict(coordinate_frame='world'), 0.),
    (dict(domain_origin_m=[.125] * 3, coordinate_frame='world'), .125),
    (dict(reference_box=[.5] * 3 + [.625] * 3), 0.),
])
def test_legacy_distribution_reference_and_frame_precedence(tmp_path, meta, offset):
    path = tmp_path / 'legacy.npz'
    pts = np.array([[.5] * 3, [.625] * 3])
    np.savez(path, positions=pts, domain_sizes=np.full_like(pts, .01), **meta)
    loaded = input_preview._load_distribution_positions(path, grid_lo=np.full(3, .25), grid_hi=np.full(3, 1.25))
    np.testing.assert_array_equal(loaded, pts + offset)


@pytest.mark.parametrize('origin', [1.e12, -1.e12, -.375])
def test_uniform_uses_declared_length_at_translated_faces(tmp_path, origin):
    length = .101
    cells, npp = 7, 2
    axis = origin + np.linspace(0, length, cells + 1)
    pitch = length / cells / npp
    expected_x = origin + (np.arange(cells * npp) + .5) * pitch
    low, high = expected_x[1], expected_x[-2]
    x, w = octree_preview.center_axis_lattice(axis, npp, low, high, length=length)
    np.testing.assert_array_equal(x, expected_x[1:-1])
    np.testing.assert_array_equal(w, np.full(len(x), pitch))
    mesh = dict(kind='uniform', origin_m=[origin, 4, -3], cells=[cells, 1, 2], lengths_m=[length, 1, 2])
    region = dict(regions=[box(low, high, npp_cell=[npp, 1, 1])])
    np.testing.assert_array_equal(preview(tmp_path, region, mesh), expected(expected_x[1:-1]))


@pytest.mark.parametrize('origin', [1.e12, -1.e12, -.375])
def test_explicit_axes_keep_rounded_cells_and_truncated_tail(origin):
    for end in (.101, .099):
        axis = origin + np.linspace(0, .101, 8)
        axis[-1] = origin + end
        pitch = np.diff(axis) / 2
        expected_x = (axis[:-1, None] + pitch[:, None] * np.array([.5, 1.5])).ravel()
        x, w = octree_preview.center_axis_lattice(axis, 2, expected_x[1], expected_x[-2])
        np.testing.assert_array_equal(x, expected_x[1:-1])
        np.testing.assert_array_equal(w, np.repeat(pitch, 2)[1:-1])


@pytest.mark.parametrize('kind', ['box', 'distribution', 'regions'])
@pytest.mark.parametrize('velocity', [[0., 0., 0.], ['x', 'y', 'z+t'], [0., 0., {'expr': '0*t'}]])
@pytest.mark.parametrize('gap', [0., 5.e-15, 5.e-13, 2.e-12])
def test_world_exclusion_edges_before_packing(tmp_path, kind, velocity, gap):
    mesh = dict(kind='orthogonal', axes_m=dict(x=[2, 3, 4, 5], y=[-2, -1], z=[.5, 1.5]))
    # The last point is on the high face. The middle one is just outside the
    # low face in FP64 but lies on it when the preview is packed into FP32.
    cut = dict(shape='axis_aligned_box', bounds_m=[3.5 + gap, -2, .5, 4.5, -1, 1.5])
    init = dict(kind=kind, npp_cell=1, exclusions=[cut], velocity_m_s=velocity)
    fluid = dict(initial=init)
    if kind == 'distribution':
        source = tmp_path / 'offset.npz'
        init['file'] = source.name
        cut['bounds_m'][0] = 3.5
        np.savez(source, px0=[2.5, 1.5 - gap, .5], py0=[.5] * 3, pz0=[.5] * 3,
                 domain_origin_m=[2, -2, .5], particle_id=[97, 31, 52],
                 domain_sizes=np.full((3, 3), .1), mass=np.ones(3), vol0=np.full(3, .001))
        saved = digest(source)
    elif kind == 'regions':
        init['kind'] = 'empty'
        fluid['regions'] = [dict(shape='box', bounds_m=[2, -2, .5, 5, -1, 1.5], npp_cell=1)]
    else:
        init.update(bounds_m=[2, -2, .5, 3, -1, 1.5], additional_bounds_m=[[3, -2, .5, 5, -1, 1.5]])
    xs = [2.5]
    if gap > (1.e-12 if kind == 'regions' else 1.e-14):
        xs.append(3.5)
    if kind == 'distribution':
        xs.reverse()
    np.testing.assert_array_equal(preview(tmp_path, fluid, mesh), [[x, -1.5, 1.] for x in xs])
    if kind == 'distribution':
        assert digest(source) == saved
        with np.load(source) as dist:
            np.testing.assert_array_equal(dist['particle_id'], [97, 31, 52])


@pytest.mark.parametrize('cut', [
    dict(shape='sphere', center_m=[-.5, 4.5, -2.5], radius_m=.25 - 5.e-13),
    dict(shape='capsule', center_a_m=[-.5, 4.5, -2.5], center_b_m=[-.5, 4.6, -2.5], radius_m=.25 - 5.e-13),
    dict(shape='cylinder', center_xy_m=[-.75, 4.5], z_range_m=[-2.5 + 5.e-13, -2], radius_m=.1),
    dict(shape='polygon_prism', vertices_xy_m=[[-1, 4], [-.5, 4], [-.5, 5], [-1, 5]],
         z_range_m=[-2.5 + 5.e-13, -2]),
    dict(shape='polygon_prism', vertices_xz_m=[[-1, -3], [-.5, -3], [-.5, -2], [-1, -2]],
         y_range_m=[4.5 + 5.e-13, 5]),
    dict(shape='polygon_prism', vertices_yz_m=[[4, -3], [5, -3], [5, -2], [4, -2]],
         x_range_m=[-.75 + 5.e-13, -.5]),
])
def test_nonbox_exclusion_keeps_shape_tolerance(tmp_path, cut):
    init = dict(kind='box', bounds_m=box(-1, 1)['bounds_m'], npp_cell=1, exclusions=[cut])
    np.testing.assert_array_equal(preview(tmp_path, dict(initial=init)), expected([-.75, .25])[1:])


def test_native_exclusion_default_cylinder_is_not_a_sphere(tmp_path):
    cut = dict(center_m=[-.75, 4.5, -2.5], radius_m=.1)
    init = dict(kind='box', bounds_m=box(-1, 1)['bounds_m'], npp_cell=1, exclusions=[cut])
    np.testing.assert_array_equal(preview(tmp_path, dict(initial=init)), expected([.25]))


def test_preview_limit_only_samples_after_full_native_exclusion(tmp_path, monkeypatch):
    monkeypatch.setattr(precision_cad, 'available', lambda: True)
    cut = dict(bounds_m=[.125 + 5.e-13, 0, 0, .875, 1, 1])
    freeze(tmp_path, 'one', initial=dict(kind='box', bounds_m=[0, 0, 0, 1, 1, 1],
                                         npp_cell=[2, 2, 1], exclusions=[cut]))
    view = tools._register_input_view(tmp_path, 'one', input_preview.UNIFIED_SOLVER)
    path = tmp_path / view['manifest_path']
    data = preprocess._preview(tmp_path, dict(document_id=preprocess.SOLVER_INPUT_DOCUMENT_ID,
                                            manifest_path=str(path), max_points=1))
    phase = data['preview']['phases']['fluid']
    assert phase['total_particles'] == 2 and len(phase['particles_mm']) == 1
    np.testing.assert_array_equal(np.load(path.with_name('positions.npy')), [[.125, .25, .5], [.125, .75, .5]])


@pytest.mark.parametrize('origin,n,edge', [
    (-1., 3, -.84999999999999), (500., 4, 500.1125), (50000., 3, 50000.15),
    (-1., 4, -.88749999999999), (500., 2, 500.225), (-500., 2, -499.775),
    (50000., 4, 50000.1125), (-50000., 4, -49999.8875),
])
@pytest.mark.parametrize('explicit', [False, True])
def test_world_clip_before_exclusion(tmp_path, origin, n, edge, explicit):
    mesh = dict(kind='uniform', cells=[n, 1, 1], lengths_m=[.3, 1, 1], origin_m=[origin, 0, 0])
    if explicit:
        axis = np.linspace(origin, origin + .3, n + 1)
        mesh = dict(kind='orthogonal', axes_m=dict(x=axis.tolist(), y=[0, 1], z=[0, 1]))
        local = axis - origin
    else:
        local = np.linspace(0., .3, n + 1)
    bounds = [origin, 0, 0, origin + .3, 1, 1]
    initial = dict(kind='box', bounds_m=bounds, velocity_m_s=['x', 0, 0], npp_cell=1,
                   exclusions=[dict(bounds_m=[edge, 0, 0, origin + .3, 1, 1])])
    # Build the same world-plane lattice as _NativeBoxAxis._plane (aligned_particle_planes).
    planes = np.concatenate([local[:-1] + origin, [(local[-2] + origin) + (local[-1] - local[-2])]])
    a = np.maximum(planes[:-1], bounds[0])
    b = np.minimum(planes[1:], bounds[3])
    x = a + .5 * (b - a)
    keep = x < edge - 1.e-14
    assert keep.sum() >= 1
    want = np.array([[p, .5, .5] for p in x[keep]], dtype=np.float32)
    np.testing.assert_array_equal(preview(tmp_path, dict(initial=initial), mesh), want)


@pytest.mark.parametrize('changes,uses_root', [
    (dict(max_level=0), True), (dict(max_level=2), False),
    (dict(max_level=2, adapt=False), True), (dict(max_level=2, adapt=None), True),
    (dict(max_level=2, adapt={'enabled': False}), True), (dict(max_level=2, adapt=True), False),
    (dict(max_level=2, adapt=False, refinement=[{}]), False),
    (dict(max_level=2, adapt=False, particle_refinement=[{}]), False),
])
def test_root_box_requires_static_grid(changes, uses_root):
    data = dict(grid=dict(grid(), kind='octree', **changes), fluid=dict(initial=dict(kind='box')))
    assert octree_preview.uses_native_box_chunks(data) is uses_root
    data['fluid']['regions'] = [box(-1, 1)]
    assert not octree_preview.uses_native_box_chunks(data)
    data['fluid'] = dict(initial=dict(kind='distribution'))
    assert not octree_preview.uses_native_box_chunks(data)


@pytest.mark.parametrize('chunk_size', [1, 5, 32768])
def test_root_chunks_order_clipped_widths_and_budget(tmp_path, chunk_size):
    mesh = grid()
    lo = np.array([-.94, 4.1, -2.93])
    hi = np.array([.8, 4.9, -1.01])
    npp = [2, 2, 3]
    bounds = [*lo, *hi]
    expected_points, widths = [], []
    for z in [-3, -2]:
        for x, dx in [(-1, .5), (-.5, 1.5)]:
            lower = np.array([x, 4, z])
            delta = np.array([dx, 1, 1]) / npp
            for idx in np.ndindex(*npp):
                a = np.maximum(lo, lower + delta * idx)
                b = np.minimum(hi, lower + delta * (np.array(idx) + 1))
                expected_points.append(a + .5 * (b - a))
                widths.append(b - a)
    parts = list(octree_preview.native_box_chunks(mesh, npp, bounds, chunk_size=chunk_size))
    assert all(len(p) <= chunk_size and p.shape == w.shape and p.dtype == w.dtype == np.float64 for p, w in parts)
    np.testing.assert_array_equal(np.vstack([p for p, w in parts]), expected_points)
    np.testing.assert_array_equal(np.vstack([w for p, w in parts]), widths)
    fluid = dict(initial=dict(kind='box', bounds_m=bounds, npp_cell=npp))
    np.testing.assert_array_equal(preview(tmp_path, fluid, mesh), np.asarray(expected_points, dtype=np.float32))


def test_strict_native_width_and_budget_do_not_expand_whole_grid(tmp_path, monkeypatch):
    huge = dict(kind='uniform', cells=[10**6] * 3, lengths_m=[1.] * 3)
    with monkeypatch.context() as guard:
        guard.setattr(np, 'linspace', lambda *_a, **_k: pytest.fail('dense root axis'))
        first, _ = next(octree_preview.native_box_chunks(huge, [1] * 3, [0.] * 3 + [1.] * 3, chunk_size=3))
        assert first.shape == (3, 3)
    mesh = dict(kind='uniform', cells=[2000] * 3, lengths_m=[1.] * 3)
    monkeypatch.setattr(np, 'meshgrid', lambda *_a, **_k: pytest.fail('full Cartesian mesh'))
    box_end = [0., 0., 0., 2.e-15, .0005, .0005]
    assert not list(octree_preview.native_box_chunks(mesh, [1] * 3, box_end))
    box_end[3] = np.nextafter(2.e-15, np.inf)
    [(points, widths)] = octree_preview.native_box_chunks(mesh, [1] * 3, box_end)
    assert len(points) == 1 and widths[0, 0] == box_end[3]
    case = dict(grid=mesh, fluid=dict(initial=dict(kind='box', npp_cell=1, bounds_m=[0., 0., 0., 1., 1., 1.])))
    path, manifest = input_preview._unified_preview(tmp_path, case, 'budget', '')
    assert 'fluid' in manifest['source']['omitted_phases'] and manifest['particles'] is None
    assert not path.with_name('positions.npy').exists()
