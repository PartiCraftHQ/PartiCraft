from __future__ import annotations

import numpy as np

from tianix_compute.rigid_display import _quat_wxyz_to_rot


def test_rigid_display_quaternion_normalization() -> None:
    rot = _quat_wxyz_to_rot([2.0, 0.0, 2.0, 0.0])
    assert rot.shape == (3, 3)
    assert np.allclose(rot @ rot.T, np.eye(3), atol=1.0e-12)
    assert np.isclose(np.linalg.det(rot), 1.0, atol=1.0e-12)

    ident = _quat_wxyz_to_rot([0.0, 0.0, 0.0, 0.0])
    assert np.allclose(ident, np.eye(3))
