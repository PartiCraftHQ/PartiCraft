"""Endpoint-preserving Cartesian axes, including smoothly graded spacing.

Grading equidistributes the metric integral dx/h(x). The positive sizing field
is piecewise linear with |dh/dx| <= log(max_growth). Therefore two consecutive
equal-metric cells have a width ratio <= max_growth. No residual tail cell is
appended and there is no iteration budget or arbitrary node-count ceiling.
"""
from __future__ import annotations

import math
import numpy as np
from .resources import check_allocation


def _finite(value, name):
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{name} must be a finite number")
    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must be a finite number") from error
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def validate_axis(nodes) -> np.ndarray:
    """Return a private float64 copy of a finite, strictly increasing axis."""
    result = np.array(nodes, dtype=np.float64, copy=True)
    if result.ndim != 1 or len(result) < 2:
        raise ValueError("An axis needs at least two coordinates")
    if not np.isfinite(result).all() or np.any(np.diff(result) <= 0):
        raise ValueError("Axis coordinates must be finite and strictly increasing")
    return result


def uniform_cell_count(lower, upper, spacing):
    """Count fitted intervals without allocating nodes (validated positive spacing)."""
    quotient = (upper - lower) / spacing
    nearest = round(quotient)
    # Decimal dimensions such as .28/.01 may divide to 28 + one float64 ULP.
    # Absorb only arithmetic roundoff, not a relative physical-size tolerance.
    # In particular a large coordinate offset must not relax the maximum
    # spacing: use its representable span, not abs(lower/upper), for this test.
    if nearest >= 1 and abs(quotient - nearest) <= 4 * math.ulp(quotient):
        quotient = nearest
    return max(1, math.ceil(quotient))


def _uniform(lower, upper, spacing):
    count = uniform_cell_count(lower, upper, spacing)
    check_allocation((count + 1) * 128)
    return validate_axis(np.linspace(lower, upper, count + 1, dtype=np.float64))


def build_axis(lower, upper, *, spacing=None, nodes=None, fine_windows=None,
               fine_spacing=None, coarse_spacing=None, max_growth=1.3, count_only=False) -> np.ndarray | int:
    """Build one SI-length axis.

    Supply explicit ``nodes``, uniform maximum ``spacing``, or a graded sizing
    field (``fine_windows=[(start,end), ...]``, fine/coarse maximum spacings).
    Uniform intervals are equally fitted to both endpoints rather than leaving
    a short tail. Fine windows may overlap or reach a domain boundary, but must
    lie within it. Every cell overlapping a fine window is no wider than
    fine_spacing; transition cells integrate the continuous sizing field.
    count_only returns the interval count without allocating generated nodes.
    Explicit nodes are preserved, not subjected to an implicit grading rule.
    """
    lower, upper = _finite(lower, "lower"), _finite(upper, "upper")
    if upper <= lower or not math.isfinite(upper - lower):
        raise ValueError("upper must be greater than lower")
    graded = fine_windows is not None or fine_spacing is not None or coarse_spacing is not None
    if sum((nodes is not None, spacing is not None, graded)) != 1:
        raise ValueError("Choose explicit nodes, uniform spacing, or graded spacing")
    if nodes is not None:
        result = validate_axis(nodes)
        tol = 8 * np.finfo(float).eps * max(abs(lower), abs(upper), upper - lower)
        if abs(result[0] - lower) > tol or abs(result[-1] - upper) > tol:
            raise ValueError("Explicit nodes must cover the requested endpoints")
        result[0], result[-1] = lower, upper
        return len(result) - 1 if count_only else validate_axis(result)
    if spacing is not None:
        spacing = _finite(spacing, "spacing")
        if spacing <= 0:
            raise ValueError("spacing must be positive")
        return uniform_cell_count(lower, upper, spacing) if count_only else _uniform(lower, upper, spacing)
    fine = _finite(fine_spacing, "fine_spacing")
    coarse = _finite(coarse_spacing, "coarse_spacing")
    growth = _finite(max_growth, "max_growth")
    if not 0 < fine <= coarse or growth < 1:
        raise ValueError("Require 0 < fine_spacing <= coarse_spacing and max_growth >= 1")
    windows = []
    for pair in fine_windows if fine_windows is not None else []:
        if len(pair) != 2:
            raise ValueError("Each fine window must be a [start, end] pair")
        a, b = (_finite(value, "fine window") for value in pair)
        if not lower <= a <= b <= upper:
            raise ValueError("Fine windows must lie inside the axis bounds")
        # Guard the requested window by one fine-cell width. Equal-metric
        # cells span at most one metric unit, so a cell reaching the original
        # window cannot start outside this constant-fine guard. This retains
        # the size limit at boundary-straddling cells as well as interior ones.
        windows.append((max(lower, a - fine), min(upper, b + fine)))
    merged = []
    for a, b in sorted(windows):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    if not merged:
        return uniform_cell_count(lower, upper, coarse) if count_only else _uniform(lower, upper, coarse)
    if growth == 1 or fine == coarse:
        return uniform_cell_count(lower, upper, fine) if count_only else _uniform(lower, upper, fine)
    slope = math.log(growth)
    reach = (coarse - fine) / slope
    breaks = {lower, upper}
    for a, b in merged:
        breaks.update((a, b, max(lower, a - reach), min(upper, b + reach)))
    for left, right in zip(merged, merged[1:]):
        breaks.add(left[1] + (right[0] - left[1]) / 2)
    x = np.array(sorted(breaks), dtype=np.float64)
    distance = np.full(len(x), np.inf)
    for a, b in merged:
        distance = np.minimum(distance, np.maximum(np.maximum(a - x, x - b), 0))
    h = np.minimum(coarse, fine + slope * distance)
    lengths = np.diff(x)
    delta = np.diff(h)
    constant = np.abs(delta) <= 1e-13 * np.minimum(h[:-1], h[1:])
    metric = np.empty_like(lengths)
    metric[constant] = lengths[constant] / h[:-1][constant]
    changing = ~constant
    metric[changing] = (lengths[changing] / delta[changing]
                        * np.log1p(delta[changing] / h[:-1][changing]))
    cumulative = np.r_[0., np.cumsum(metric)]
    total = float(cumulative[-1])
    count = max(1, math.ceil(total))
    if count_only:
        return count
    check_allocation((count + 1) * 128)
    target = np.linspace(0., total, count + 1)
    segment = np.minimum(np.searchsorted(cumulative, target, side="right") - 1, len(lengths) - 1)
    local = target - cumulative[segment]
    m = delta[segment] / lengths[segment]
    flat = constant[segment]
    offset = np.empty_like(local)
    offset[flat] = h[segment[flat]] * local[flat]
    offset[~flat] = h[segment[~flat]] * np.expm1(m[~flat] * local[~flat]) / m[~flat]
    result = x[segment] + offset
    result[0], result[-1] = lower, upper
    return validate_axis(result)
