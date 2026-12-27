import json
import hashlib
from pathlib import Path
import numpy as np
import pytest

from particraft_preprocessing import build_axis, generate_discretization, GenerationCancelled
from particraft_preprocessing.generate import uniform_indices


def axes():
    return dict(x=[0, 1, 3], y=[0, 2], z=[0, 1, 4])


def test_millimetre_cube_arrays_and_volume_errors_keep_explicit_si_dimensions(tmp_path):
    native_source = dict(native_length_units='mm', native_volume_mm3=1.)
    result = generate_discretization(tmp_path, dict(x=[0, .001], y=[0, .001], z=[0, .001]),
        lambda p: np.ones(len(p), dtype=bool), source=native_source, exact_volume=1.e-9)
    units = result['field_units']
    assert units['grid.axes.*'] == units['particles.positions'] == units['particles.sizes'] == 'm'
    assert units['particles.volumes'] == units['validation.volume_absolute_error'] == 'm3'
    assert units['validation.volume_relative_error'] == '1'
    assert result['source'] == native_source
    assert result['validation']['represented_volume'] == pytest.approx(1.e-9)
    np.testing.assert_allclose(np.load(tmp_path / 'volumes.npy', allow_pickle=False), 1.e-9 / 8)
    np.testing.assert_allclose(np.load(tmp_path / 'positions.npy', allow_pickle=False).max(axis=0), .00075)
    assert json.loads((tmp_path / 'manifest.json').read_text())['field_units'] == units


def load(directory, filename):
    return np.load(directory / filename, mmap_mode="r", allow_pickle=False)


def test_identity_and_diagnostics_describe_complete_arrays_without_claiming_consumption(tmp_path):
    calls = []
    def classify(points):
        calls.append(len(points))
        return points[:, 0] < 2
    manifest = generate_discretization(tmp_path, axes(), classify, source={'sha256': 'native-source'},
        chunk_size=7, preview_points=2, classifier_statistics=lambda: {'checked': sum(calls)})
    assert manifest['dataset_role'] == 'independent_discretization'
    assert manifest['timings']['classifier']['checked'] == manifest['particles']['candidate_count']
    assert manifest['timings']['generation_before_publish_s'] >= manifest['timings']['classification_s'] >= 0
    assert set(manifest['artifact_identity']) == {p.name for p in tmp_path.glob('*.npy')}
    for name, record in manifest['artifact_identity'].items():
        payload = (tmp_path / name).read_bytes()
        assert record == {'sha256': hashlib.sha256(payload).hexdigest(), 'bytes': len(payload)}
    assert 'effective_parameters' not in manifest


def test_default_preview_is_complete_and_explicit_budgets_remain_optional(tmp_path):
    result = generate_discretization(tmp_path / 'full', axes(), lambda p: np.ones(len(p), dtype=bool), source={})
    assert result['preview']['grid_display_edge_count'] == result['preview']['grid_total_edge_count']
    assert result['preview']['particle_display_count'] == result['particles']['count']
    assert result['preview']['sampling'] == 'all'
    np.testing.assert_array_equal(load(tmp_path / 'full', 'preview/particle_positions.npy'),
                                  load(tmp_path / 'full', 'positions.npy'))
    limited = generate_discretization(tmp_path / 'limited', axes(), lambda p: np.ones(len(p), dtype=bool),
        source={}, preview_points=3, preview_edges=5)
    assert limited['preview']['grid_display_edge_count'] == 5
    assert limited['preview']['particle_display_count'] == 3
    assert limited['particles']['count'] == result['particles']['count']


def test_nonuniform_cells_have_correct_ids_sizes_volumes_and_chunk_independent_occupancy(tmp_path):
    generated = []
    for chunk in (1, 5, 17, 100):
        out = tmp_path / str(chunk)
        calls = []
        def classifier(p):
            calls.append(len(p))
            return p[:, 0] < 2
        result = generate_discretization(out, axes(), classifier, source={"shape": "exact-callback"},
                                         chunk_size=chunk, exact_volume=24, preview_points=5)
        assert max(calls) <= chunk
        np.testing.assert_array_equal(load(out, 'active_cell_ids.npy'), [0, 1, 2, 3])
        np.testing.assert_array_equal(load(out, 'occupancy_counts.npy'), [8, 4, 8, 4])
        assert result['particles']['count'] == 24
        assert result['particles']['candidate_count'] == 32
        assert result['particles']['represented_volume'] == pytest.approx(16)
        ids = load(out, 'cell_ids.npy')
        sizes = load(out, 'sizes.npy')
        np.testing.assert_allclose(load(out, 'volumes.npy'), np.prod(sizes, axis=1))
        np.testing.assert_allclose(sizes[ids == 0], np.tile([.5, 1, .5], (8, 1)))
        np.testing.assert_allclose(sizes[ids == 3], np.tile([1, 1, 1.5], (4, 1)))
        assert result['validation']['volume_relative_error'] == pytest.approx(1 / 3)
        generated.append({name: np.array(load(out, name)) for name in (
            'positions.npy', 'sizes.npy', 'volumes.npy', 'cell_ids.npy',
            'active_cell_ids.npy', 'occupancy_counts.npy')})
    for value in generated[1:]:
        for key in value:
            np.testing.assert_array_equal(value[key], generated[0][key])


def test_hollow_region_keeps_only_real_inside_centers_and_preserves_quadrature_weights(tmp_path):
    a = {name: np.linspace(0, 1, 5) for name in 'xyz'}
    def shell(p):
        return ~np.all((p > .25) & (p < .75), axis=1)
    result = generate_discretization(tmp_path / 'shell', a, shell, source={}, chunk_size=7,
                                     particles_per_axis=[2, 2, 2], exact_volume=.875)
    out = tmp_path / 'shell'
    p = load(out, 'positions.npy')
    assert np.all(shell(p))
    assert np.all((p > 0) & (p < 1))
    assert result['particles']['count'] == 448
    assert result['validation']['represented_volume'] == .875
    assert result['validation']['volume_relative_error'] == 0
    assert load(out, 'active_cell_ids.npy').size == 56


def test_previews_are_global_uniform_samples_of_full_data_not_a_local_prefix(tmp_path):
    out = tmp_path / 'sample'
    result = generate_discretization(out, dict(x=np.arange(21), y=[0, 1], z=[0, 1]),
                                     lambda p: np.ones(len(p), dtype=bool), source={},
                                     particles_per_axis=[1, 1, 1], preview_points=5, preview_edges=9)
    ids = load(out, 'preview/particle_ids.npy')
    np.testing.assert_array_equal(ids, [0, 4, 9, 14, 19])
    np.testing.assert_array_equal(load(out, 'preview/particle_positions.npy'), load(out, 'positions.npy')[ids])
    points, edges = load(out, 'preview/grid_points.npy'), load(out, 'preview/grid_edges.npy')
    assert len(edges) == 9 and result['preview']['grid_total_edge_count'] > 9
    assert points[:, 0].min() == 0 and points[:, 0].max() == 20
    segments = points[edges[:, 1]] - points[edges[:, 0]]
    assert np.all(np.count_nonzero(segments, axis=1) == 1)
    assert np.all(segments.sum(axis=1) > 0)


def test_grid_only_never_claims_inside_occupancy_or_requires_classification(tmp_path):
    out = tmp_path / 'grid'
    result = generate_discretization(out, axes(), source={'units': 'mm', 'custom': [1]},
                                     particles_per_axis=None, preview_edges=0)
    assert result['schema_version'] == 'particraft-discretization/v1'
    assert result['units'] == 'm' and result['source']['units'] == 'mm'
    assert result['particles'] is None
    assert result['grid']['cell_counts'] == [2, 1, 2]
    assert result['grid']['cell_count'] == 4 and result['grid']['node_count'] == 18
    assert result['preview']['particle_positions'] is None
    assert result['validation']['represented_volume'] is None
    assert load(out, 'preview/grid_edges.npy').shape == (0, 2)
    assert not (out / 'active_cell_ids.npy').exists()
    assert json.loads((out / 'manifest.json').read_text(encoding='utf8')) == result


def test_dam_domain_decimal_axes_publish_exact_requested_grid_dimensions(tmp_path):
    # The real 0.38 x 0.04 x 0.28 m domain must not gain a 29th Z cell solely
    # because .28/.01 rounded above an integer.
    domain = {name: build_axis(0, extent, spacing=.01)
              for name, extent in zip('xyz', (.38, .04, .28))}
    out = tmp_path / 'requested-domain'
    result = generate_discretization(out, domain, source={}, particles_per_axis=None,
                                     preview_edges=0)
    assert result['grid']['cell_counts'] == [38, 4, 28]
    assert result['grid']['cell_count'] == 4256
    assert result['grid']['node_count'] == 5655
    stored = json.loads((out / 'manifest.json').read_text(encoding='utf8'))
    assert stored['grid']['cell_counts'] == [38, 4, 28]
    for name, count in zip('xyz', (38, 4, 28)):
        assert len(load(out, stored['grid']['axes'][name])) == count + 1


def test_fitted_and_graded_spacing_receipts_match_the_complete_published_axes(tmp_path):
    # A maximum of 0.3 over one meter is fitted to 0.25; the explicit Y/Z
    # coordinates include grading and a single cell. Never report all as 0.3.
    domain = dict(x=build_axis(0, 1, spacing=.3), y=[0, .1, .3, .7], z=[-2, 3])
    out = tmp_path / 'actual-spacing'
    result = generate_discretization(out, domain, source={}, particles_per_axis=None,
                                     preview_edges=0)
    expected = dict(x=dict(minimum=.25, maximum=.25),
                    y=dict(minimum=.1, maximum=.4),
                    z=dict(minimum=5., maximum=5.))
    for name, values in expected.items():
        assert result['grid']['axis_spacing_m'][name] == pytest.approx(values)
        stored_axis = load(out, result['grid']['axes'][name])
        for index in range(len(stored_axis) - 1):
            width = stored_axis[index + 1] - stored_axis[index]
            assert result['grid']['axis_spacing_m'][name]['minimum'] <= width
            assert width <= result['grid']['axis_spacing_m'][name]['maximum']
    assert json.loads((out / 'manifest.json').read_text(encoding='utf8')) == result


def test_empty_classification_is_a_valid_empty_dataset(tmp_path):
    out = tmp_path / 'empty'
    result = generate_discretization(out, axes(), lambda p: np.zeros(len(p), dtype=bool), source={})
    assert result['particles']['count'] == 0
    assert load(out, 'positions.npy').shape == (0, 3)
    assert load(out, 'active_cell_ids.npy').shape == (0,)
    assert load(out, 'preview/particle_positions.npy').shape == (0, 3)


def test_cancel_during_classification_never_publishes_a_manifest(tmp_path):
    out = tmp_path / 'cancel'
    state = {'cancel': False}
    def progress(value):
        if value['phase'] == 'classify':
            state['cancel'] = True
    with pytest.raises(GenerationCancelled):
        generate_discretization(out, axes(), lambda p: np.ones(len(p), dtype=bool), source={},
                                 chunk_size=3, progress=progress, cancelled=lambda: state['cancel'])
    assert not (out / 'manifest.json').exists()
    assert list(out.iterdir()) == []


@pytest.mark.parametrize('per_axis', [[0, 1, 1], [1., 2, 2], [True, 1, 1], [1, 2]])
def test_invalid_particle_counts_are_not_silently_rounded(tmp_path, per_axis):
    with pytest.raises(ValueError):
        generate_discretization(tmp_path, axes(), lambda p: np.ones(len(p), dtype=bool),
                                 source={}, particles_per_axis=per_axis)
    assert not (tmp_path / 'manifest.json').exists()


def test_classifier_failure_does_not_publish_or_overwrite_prior_version(tmp_path):
    out = tmp_path / 'bad'
    with pytest.raises(ValueError, match='boolean mask'):
        generate_discretization(out, axes(), lambda p: np.ones(len(p)), source={})
    assert not (out / 'manifest.json').exists()
    out = tmp_path / 'published'
    generate_discretization(out, axes(), source={}, particles_per_axis=None)
    before = (out / 'manifest.json').read_bytes()
    with pytest.raises(FileExistsError):
        generate_discretization(out, axes(), source={}, particles_per_axis=None)
    assert (out / 'manifest.json').read_bytes() == before


def test_uniform_indices_handles_empty_single_and_large_exact_integer_ranges():
    np.testing.assert_array_equal(uniform_indices(0, 100), [])
    np.testing.assert_array_equal(uniform_indices(10, 1), [5])
    value = uniform_indices(10**12, 100000)
    assert value[0] == 0 and value[-1] == 10**12 - 1
    assert np.all(np.diff(value) > 0)
    assert np.ptp(np.diff(value)) <= 1


def test_method_and_source_identity_are_recorded_without_inventing_precision(tmp_path):
    source = {'document': 'ActualDoc', 'shape_fingerprints': {'ActualSolid': 'frozen-brep-digest'}}
    method = {'containment': 'native_brep_exact', 'boundary_tolerance_m': 1e-9, 'strict_inside': True}
    result = generate_discretization(tmp_path, axes(), lambda p: np.ones(len(p), dtype=bool),
                                     source=source, method=method)
    assert result['source'] == source
    assert all(result['method'][k] == v for k, v in method.items())
    assert result['method']['volume_renormalized'] is False
    assert 'volume_quadrature' not in method
    source['document'] = 'LaterEdit'
    method['strict_inside'] = False
    assert result['source']['document'] == 'ActualDoc'
    assert result['method']['strict_inside'] is True


def test_enormous_candidate_domain_can_be_cancelled_after_one_bounded_chunk(tmp_path, monkeypatch):
    # This separate streaming contract assumes sufficient storage. Real resource
    # rejection before classification is covered by test_resources.py.
    import particraft_preprocessing.generate as module
    monkeypatch.setattr(module, 'check_generation_resources', lambda estimate, output: estimate)
    a = {name: np.linspace(0, 1, 2001) for name in 'xyz'}
    state = {'cancel': False, 'candidates': None}
    calls = []
    def classifier(p):
        calls.append(len(p))
        return np.ones(len(p), dtype=bool)
    def progress(p):
        if p['phase'] == 'classify':
            state.update(cancel=True, candidates=p['candidate_count'])
    with pytest.raises(GenerationCancelled):
        generate_discretization(tmp_path, a, classifier, source={}, chunk_size=257,
                                 preview_edges=0, progress=progress, cancelled=lambda: state['cancel'])
    assert calls == [257]
    assert state['candidates'] == 64_000_000_000
    assert not (tmp_path / 'manifest.json').exists()


@pytest.mark.parametrize('a', [dict(x=[1e16, 1e16 + 2], y=[0, 1], z=[0, 1]),
                              dict(x=[0, 1e-200], y=[0, 1e-200], z=[0, 1e-200])])
def test_nonrepresentable_particle_centers_or_volumes_fail_without_publishing(tmp_path, a):
    with pytest.raises(ValueError, match='float64'):
        generate_discretization(tmp_path, a, lambda p: np.ones(len(p), dtype=bool), source={})
    assert not (tmp_path / 'manifest.json').exists()
