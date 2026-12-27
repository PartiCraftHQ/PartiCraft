"""Octree root selection through Studio CAD composition and native CPU validation."""
from copy import deepcopy
import json

import numpy as np
import pytest

from test_hub035_cad_compose import box, compose, model, tools


AXES = dict(x=[-.012, -.009, 0], y=[0, .001, .004], z=[0, .008, .02, .04])


@pytest.mark.parametrize('level', [0, 2])
def test_graded_octree_frozen_preview_and_distribution(tmp_path, model, compose, level):
    grid_dimensions = pytest.importorskip('coupled_solver.case').grid_dimensions
    from particraft_cad.preprocess import preprocess

    doc = model(box('seed', x=-12, width=12))
    region = dict(level=1, bounds_m=[-.012, 0, 0, -.009, .001, .008])
    settings = dict(kind='octree', max_level=level, cut_cell_seeding=True)
    if level:
        settings.update(adapt=dict(mode='legacy', every_steps=4, wall_layers=1), refinement=[region],
                        particle_refinement=[dict(region, level=2)])
    npp = [2, 1, 3]
    result = compose([dict(name='seed', role='fluid', allow_analytic=False)],
                     grid=settings, particles_per_axis=npp,
                     overrides=dict(grid=dict(axes_m=AXES)))
    grid = result['parameters']['grid']
    assert grid == dict(settings, axes_m=AXES)
    assert grid_dimensions(deepcopy(grid)) == ([2, 2, 3], [.012, .004, .04], [-.012, 0, 0])
    frozen = next(tmp_path.rglob(result['resolved_input']['artifact_id'] + '.bin'))
    assert json.loads(frozen.read_bytes())['document']['parameters']['grid'] == grid
    manifest = json.loads((tmp_path / result['input_preview']['manifest_path']).read_bytes())
    assert manifest['grid']['root_cell_counts'] == [2, 2, 3]
    assert manifest['grid']['max_level'] == level
    path = tmp_path / result['prepared_parts'][0]['asset_path']
    with np.load(path) as data:
        np.testing.assert_allclose(data['domain_origin_m'], [0.0, 0.0, 0.0])
        assert str(data['coordinate_frame'].item()) == 'world'
        assert data['volume'].sum() == pytest.approx(0.012 * 0.004 * 0.04)
        if level == 0:
            for i, (edges, count) in enumerate(zip(AXES.values(), npp)):
                widths = np.diff(edges) / count
                expected = np.array(edges[:-1])[:, None] + widths[:, None] * (np.arange(count) + .5)
                np.testing.assert_allclose(np.unique(data['positions'][:, i]), expected.ravel())
                cells = np.searchsorted(edges, data['positions'][:, i]) - 1
                np.testing.assert_allclose(data['domain_sizes'][:, i], widths[cells])
        else:
            # Graded octree particle sampling honors particle_refinement (level=2) with non-uniform domain_sizes
            for i, (edges, count) in enumerate(zip(AXES.values(), npp)):
                fine_width = (edges[1] - edges[0]) / (4 * count)
                assert np.min(data['domain_sizes'][:, i]) == pytest.approx(fine_width)
                assert np.max(data['domain_sizes'][:, i]) > fine_width
    saved = json.loads(path.with_name('receipt.json').read_bytes())
    request = dict(saved['arguments'], **doc, operation_id=path.parent.name.removeprefix('cad-assets-'),
                   allow_analytic=False)
    assert preprocess(tmp_path, request)['result'] == saved['result']
    request['particle_grid']['axes_m']['x'][1] = -.008
    assert preprocess(tmp_path, request)['error']['code'] == 'operation_conflict'


def test_octree_uses_final_axes_for_domain_and_rejects_explicit_mixed_roots(model, tmp_path, compose):
    model(box('seed', x=-12, width=12))
    args = dict(parts=[dict(name='seed', role='fluid')], spacing_mm=4, grid_mode='octree',
                grid_override=dict(axes_m=AXES), validate=False)
    result = tools.invoke(tmp_path, 'compose_solver_case', dict(args, overrides=dict(grid=dict(axes_m=dict(z=[-1, 0])))))
    assert result['code'] == 'CAD_SEED_OUTSIDE_GRID'
    assert result['issues'][0]['grid_bounds_m'] == [-.012, 0, -1, 0, .004, 0]
    for layer in (dict(grid=dict(cells=[2, 2, 3])), dict(overrides=dict(grid=dict(origin_m=[0]*3))),
                  dict(grid_override=dict(axes_m=AXES, lengths_m=[1]*3))):
        with pytest.raises(ValueError, match='axes_m'):
            tools.invoke(tmp_path, 'compose_solver_case', dict(args, **layer))


@pytest.mark.parametrize('axes', [None, {}, dict(x=[0, 1]), dict(AXES, t=[0, 1]),
                                 *(dict(AXES, x=v) for v in ([0], [0, 0], [1, 0], [0, True], [0, '1'],
                                                            [0, np.nan], [0, np.inf]))])
def test_octree_invalid_axes_do_not_fall_back(axes):
    with pytest.raises(ValueError, match='axes_m'):
        tools._compose_grid_from_guide('octree', {}, dict(axes_m=axes))


def test_octree_guide_inherits_only_unspecified_fields():
    root = dict(origin_m=[-.05]*3, cells=[3]*3, lengths_m=[.3]*3)
    guide = dict(recommended_octree_grid=dict(root, kind='octree', max_level=3))
    partial = dict(cells=[4]*3, lengths_m=[.2]*3)
    assert tools._compose_grid_from_guide('octree', guide, partial)['origin_m'] == root['origin_m']
    assert tools._compose_grid_from_guide('octree', guide, dict(axes_m=AXES)) == dict(
        kind='octree', max_level=3, axes_m=AXES)
    assert guide['recommended_octree_grid']['cells'] == [3]*3


def test_octree_max_level_downgrade_clamps_inherited_adapt_and_strips_on_zero():
    """HUB-096: Downgrading max_level clamps inherited adapt/refinement/particle_refinement levels and deduplicates bands."""
    root = dict(origin_m=[0.0, 0.0, 0.0], cells=[8, 4, 4], lengths_m=[0.8, 0.4, 0.4])
    guide_oct = dict(
        root,
        kind='octree',
        max_level=2,
        adapt=dict(
            mode='explicit',
            every_steps=5,
            contact_zones=[dict(
                rigids=['pile'],
                near_media_only=True,
                bands=[
                    dict(level=1, distance_m=0.12),
                    dict(level=2, distance_m=0.04),
                ],
            )],
            liquid_surface=dict(level=2, steep_level=2, min_speed_m_s=0.15, bounds_m=[0.0, 0.0, 0.0, 0.8, 0.4, 0.4]),
        ),
        particle_refinement=[dict(level=2, bounds_m=[0.0, 0.0, 0.0, 0.4, 0.4, 0.4])],
    )
    guide = dict(recommended_octree_grid=guide_oct)

    # 1. Downgrade max_level=2 -> 1 clamps all inherited levels and deduplicates collapsed bands keeping wider distance.
    lvl1 = tools._compose_grid_from_guide('octree', guide, dict(max_level=1))
    assert lvl1['max_level'] == 1
    assert lvl1['adapt']['contact_zones'][0]['bands'] == [dict(level=1, distance_m=0.12)]
    assert lvl1['adapt']['liquid_surface']['level'] == 1
    assert lvl1['adapt']['liquid_surface']['steep_level'] == 1
    assert lvl1['particle_refinement'][0]['level'] == 1
    # Must not mutate original guide dictionary
    assert len(guide_oct['adapt']['contact_zones'][0]['bands']) == 2
    assert guide_oct['adapt']['liquid_surface']['level'] == 2

    # 2. Downgrade max_level=0 strips all inherited adapt, refinement, and particle_refinement.
    lvl0 = tools._compose_grid_from_guide('octree', guide, dict(max_level=0))
    assert lvl0['max_level'] == 0
    assert 'adapt' not in lvl0 and 'refinement' not in lvl0 and 'particle_refinement' not in lvl0

    # 3. Explicit user adapt is NOT silently mutated even if it conflicts with max_level (left to solver validation).
    explicit_conflict = dict(
        max_level=1,
        adapt=dict(mode='explicit', liquid_surface=dict(level=2, min_speed_m_s=0.1)),
    )
    kept = tools._compose_grid_from_guide('octree', guide, explicit_conflict)
    assert kept['adapt']['liquid_surface']['level'] == 2
