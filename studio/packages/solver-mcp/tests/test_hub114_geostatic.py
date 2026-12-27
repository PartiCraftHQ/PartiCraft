"""Offline checks for geostatic starter inputs and compose normalization."""
import pytest

from tianix_solver_mcp import integration_tools as tools


@pytest.mark.parametrize("template", ["solid_geotech_geostatic", "dry_solid_geostatic"])
@pytest.mark.parametrize("override", [{}, {"rebalance_mean_velocity_tolerance": 0},
                                      {"rebalance_mean_velocity_tolerance": 1e-5}])
def test_geostatic_velocity_override(template, override):
    case = tools.UNIFIED_STARTER_TEMPLATES[template]
    geo = case["loads"]["geostatic"]
    assert "rebalance_mean_velocity_tolerance" not in geo
    controls = dict(geo, rebalance_time=0.2, rebalance_min_time=0.01, **override)
    result = tools._normalize_geostatic_controls(
        controls.copy(), has_solid="mpm" in case, has_fluid="fluid" in case, time_cfg=None
    )
    assert result == controls
