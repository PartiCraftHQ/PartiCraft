import numpy as np
from tianix_solver_api.legacy_results import result_phases


def test_coupled_material_listing_never_inflates_arrays(tmp_path, monkeypatch):
    target = tmp_path / "coupled_000000.npz"
    np.savez_compressed(target, water_x=np.zeros((10000, 3)), solid_x=np.empty((0, 3)))

    def forbidden(*args, **kwargs):
        raise AssertionError("Material listing inflated a numerical array")

    monkeypatch.setattr(np, "load", forbidden)
    assert result_phases(tmp_path) == ["water"]
    assert result_phases(tmp_path) == ["water"]
    # File signature invalidates the small metadata cache.
    np.savez(target, water_x=np.zeros((5, 3)), solid_x=np.zeros((6, 3)))
    assert result_phases(tmp_path) == ["water", "solid"]
