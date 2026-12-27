"""Compare full host point multisets with native static CPU seeding, independent of traversal order."""
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest

from tianix_solver_mcp import input_preview


def compare(tmp_path, monkeypatch, case):
    solver_root = Path(__file__).resolve().parents[4] / 'unified-mpm-solver'
    if not (solver_root / 'agent_interface' / 'geometry_tools.py').is_file():
        pytest.skip('Closed-source unified-mpm-solver source directory is not present in open-host mode')
    monkeypatch.syspath_prepend(str(solver_root))
    from agent_interface.geometry_tools import discretize_case_preview

    native = discretize_case_preview(deepcopy(case), base_dir=tmp_path, full_resolution=True)
    path, manifest = input_preview._unified_preview(tmp_path, case, 'planes', '')
    points = np.load(path.parent / 'positions.npy')
    phases = np.load(path.parent / 'phase_ids.npy')
    for i, name in enumerate(('solid_positions_m', 'water_positions_m')):
        actual, expected = points[phases == i], native[name]
        np.testing.assert_array_equal(actual[np.lexsort(actual.T)], expected[np.lexsort(expected.T)])
    return manifest


def two_phase(grid, bounds):
    initial = dict(kind='box', bounds_m=bounds, npp_cell=[3, 1, 2])
    return dict(grid=grid, mpm=dict(initial=initial), fluid=dict(initial=deepcopy(initial)))


@pytest.mark.parametrize('offset', [-3.25, 0, 5.5])
@pytest.mark.parametrize('level', [0, 1, 2])
def test_clipped_and_aligned_graded_seams(tmp_path, monkeypatch, offset, level):
    axes = dict(x=[offset, offset + .5, offset + 2], y=[-1, -.25, 1], z=[0, .5, 1.5, 3])
    grid = dict(kind='octree', axes_m=axes, max_level=level)
    if level:
        grid['refinement'] = [dict(level=1, bounds_m=[offset, -1, 0, offset+.5, -.25, .5])]
    if level == 2:
        grid['particle_refinement'] = [dict(level=2, bounds_m=[offset+.5, -.25, .5, offset+2, 1, 1.5])]
    case = two_phase(grid, [offset+.0625, -.8, .04, offset+1.68, .625, 1.5000000000000002])
    manifest = compare(tmp_path, monkeypatch, case)
    assert manifest['grid']['max_level'] == level


@pytest.mark.parametrize('end', [.01, .12499999999999999, .125, .12500000000000003, .375, .75, .9])
def test_thin_box_and_strict_half_slot(tmp_path, monkeypatch, end):
    grid = dict(kind='octree', cells=[1]*3, lengths_m=[1]*3, max_level=1,
                particle_refinement=[dict(level=1, bounds_m=[0, 0, 0, 1, 1, 1])])
    compare(tmp_path, monkeypatch, two_phase(grid, [.01, 0, 0, .99, 1, end]))


@pytest.mark.parametrize('kind', ['uniform', 'orthogonal', 'octree'])
def test_phase_dependent_regions_and_exclusions(tmp_path, monkeypatch, kind):
    grid = dict(kind=kind, axes_m=dict(x=[-1, -.8, .5, 1], y=[0, 1], z=[0, 1]))
    if kind == 'uniform':
        grid = dict(kind=kind, origin_m=[-1, 0, 0], lengths_m=[2, 1, 1], cells=[3, 1, 1])
    if kind == 'octree':
        grid.update(max_level=1, adapt=dict(wall_layers=1))
    region = dict(shape='box', bounds_m=[-.93, 0, 0, .91, 1, .89], npp_cell=[2, 2, 2],
                  exclusions=[dict(shape='box', bounds_m=[-.3, 0, 0, .3, .5, .6])])
    compare(tmp_path, monkeypatch, dict(grid=grid, mpm=dict(regions=[region]), fluid=dict(regions=[region])))


def test_distribution_is_not_reseeded_and_additional_boxes_clip_separately(tmp_path, monkeypatch):
    np.savez(tmp_path / 'water.npz', positions=[[.09, .2, .5], [.1, .8, .1]], coordinate_frame='world')
    case = two_phase(dict(kind='octree', cells=[1]*3, lengths_m=[1]*3, max_level=0),
                     [0, 0, 0, .04, 1, 1])
    case['mpm']['initial']['additional_bounds_m'] = [[.78, 0, 0, .85, 1, 1]]
    case['fluid']['initial'] = dict(kind='distribution', file='water.npz')
    compare(tmp_path, monkeypatch, case)


@pytest.mark.parametrize('kind', ['uniform', 'orthogonal', 'octree'])
def test_explicit_initial_fields_select_per_phase_lattice(tmp_path, monkeypatch, kind):
    grid = dict(kind=kind, cells=[2, 1, 2], lengths_m=[1]*3, origin_m=[.2, -.7, -.3])
    if kind == 'orthogonal':
        grid = dict(kind=kind, axes_m=dict(x=[.2, .4, 1.2], y=[-.7, .3], z=[-.3, .4, .7]))
    if kind == 'octree':
        grid.update(max_level=1, adapt=dict(wall_layers=1))
    case = two_phase(grid, [.21, -.68, -.25, 1.15, .27, .59])
    case['fluid']['initial']['velocity_m_s'] = [0, 'x', 0]
    case['mpm']['initial']['velocity_m_s'] = [0, 0, 0]
    compare(tmp_path, monkeypatch, case)
