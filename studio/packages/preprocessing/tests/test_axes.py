import math
import numpy as np
import pytest

from particraft_preprocessing import build_axis


def test_uniform_fits_both_ends_without_a_short_residual_cell():
    nodes = build_axis(-.12, .88, spacing=.3)
    assert nodes[0] == -.12 and nodes[-1] == .88
    np.testing.assert_allclose(np.diff(nodes), .25)


@pytest.mark.parametrize('length, count', [(.28, 28), (.38, 38), (.04, 4)])
@pytest.mark.parametrize('scale', [1e-6, 1e-3, 1., 1e3, 1e6])
def test_decimal_multiples_have_the_same_cell_count_across_length_scales(length, count, scale):
    spacing, upper = .01 * scale, length * scale
    axis = build_axis(0, upper, spacing=spacing)
    assert len(axis) - 1 == count
    assert axis[0] == 0 and axis[-1] == upper
    assert np.diff(axis).max() <= spacing + 4 * math.ulp(upper)


def test_uniform_roundoff_tolerance_does_not_hide_a_real_extra_interval():
    # One representational step is roundoff-sized; a real tiny excess outside
    # that budget must still add a cell rather than exceed maximum spacing.
    rounded = build_axis(0, math.nextafter(.28, math.inf), spacing=.01)
    assert len(rounded) - 1 == 28
    upper = .28 + 128 * math.ulp(.28)
    axis = build_axis(0, upper, spacing=.01)
    assert len(axis) - 1 == 29
    assert axis[-1] == upper and np.diff(axis).max() < .01


def test_large_coordinate_offsets_do_not_turn_physical_excess_into_roundoff():
    lower = float(2**40)
    upper = lower + 4
    exact = build_axis(lower, upper, spacing=.25)
    assert len(exact) - 1 == 16
    np.testing.assert_array_equal(np.diff(exact), np.full(16, .25))
    # At this offset this increment is one coordinate ULP, but is thousands of
    # quotient ULPs: it is a representable extension of the requested domain.
    upper = math.nextafter(upper, math.inf)
    axis = build_axis(lower, upper, spacing=.25)
    assert len(axis) - 1 == 17
    assert axis[0] == lower and axis[-1] == upper
    assert np.diff(axis).max() <= .25


def test_empty_grading_windows_use_the_correct_decimal_uniform_count():
    axis = build_axis(0, .28, fine_windows=[], fine_spacing=.005, coarse_spacing=.01)
    assert len(axis) - 1 == 28


def test_explicit_coordinates_are_preserved_and_not_regraded():
    original = np.array([0., .01, .7, 1.])
    nodes = build_axis(0, 1, nodes=original)
    np.testing.assert_array_equal(nodes, original)
    nodes[1] = .2
    assert original[1] == .01


@pytest.mark.parametrize("windows", [[(.4, .6)], [(0, .1)], [(.8, 1)],
                                    [(.21, .211), (.212, .213), (.7, .9)],
                                    [(.2, .8), (.4, .9)], [(0, 0), (1, 1)]])
@pytest.mark.parametrize("growth", [1., 1.05, 1.3, 2.])
def test_graded_axes_cover_domain_with_controlled_neighbor_ratios(windows, growth):
    nodes = build_axis(0, 1, fine_windows=windows, fine_spacing=.005,
                       coarse_spacing=.1, max_growth=growth)
    width = np.diff(nodes)
    assert nodes[0] == 0 and nodes[-1] == 1
    assert np.all(width > 0) and width.max() <= .1 * (1 + 1e-10)
    ratios = np.maximum(width[1:] / width[:-1], width[:-1] / width[1:])
    assert ratios.max(initial=1) <= growth * (1 + 1e-10)
    # Endpoint cells follow the same ratio rule; no leftover sliver is appended.
    for a, b in windows:
        inside = (nodes[:-1] >= a) & (nodes[1:] <= b)
        assert np.all(width[inside] <= .005 * (1 + 1e-10))


def test_grading_actually_coarsens_away_from_a_refined_window():
    axis = build_axis(0, 100, fine_windows=[(49, 51)], fine_spacing=.05, coarse_spacing=2)
    widths = np.diff(axis)
    assert widths.max() > 1.8
    assert widths.min() <= .05
    assert len(widths) < 100 / .05 / 2


@pytest.mark.parametrize('domain, window', [
    ((-.02, .02), (.009, .015)),
    ((-.015, .015), (.004, .010)),
    ((-.0100000001, .0100000001), (.004, .010)),
    ((0., .1), (.0499, .0501)),
])
def test_every_cell_covering_the_requested_fine_region_respects_its_maximum(domain, window):
    nodes = build_axis(*domain, fine_windows=[window], fine_spacing=.001,
                       coarse_spacing=.004, max_growth=1.3)
    widths = np.diff(nodes)
    covers_fine_region = (nodes[:-1] < window[1]) & (nodes[1:] > window[0])
    assert covers_fine_region.any()
    assert widths[covers_fine_region].max() <= .001 * (1 + 1e-10)
    assert widths.max() <= .004 * (1 + 1e-10)
    assert np.maximum(widths[1:] / widths[:-1], widths[:-1] / widths[1:]).max() <= 1.3 * (1 + 1e-10)
    assert nodes[0] == domain[0] and nodes[-1] == domain[1]


@pytest.mark.parametrize("kwargs", [dict(spacing=0), dict(spacing=float('nan')),
    dict(nodes=[0, .3, .3, 1]), dict(nodes=[0, 1.1]), dict(spacing=.1, nodes=[0, 1]),
    dict(fine_windows=[(-.1, .2)], fine_spacing=.01, coarse_spacing=.1),
    dict(fine_windows=[(.2, .3)], fine_spacing=.2, coarse_spacing=.1),
    dict(fine_windows=[(.2, .3)], fine_spacing=.01, coarse_spacing=.1, max_growth=.9)])
def test_invalid_specs_fail_before_returning_an_axis(kwargs):
    with pytest.raises(ValueError):
        build_axis(0, 1, **kwargs)
