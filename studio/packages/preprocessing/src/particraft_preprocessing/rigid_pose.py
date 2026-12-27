"""Mesh-local metres to initial world metres, using native WXYZ order."""
import numpy as np


def rotation_matrix(quaternion):
    q = np.asarray(quaternion, dtype=np.float64)
    norm = float(np.linalg.norm(q))
    if q.shape != (4,) or not np.isfinite(norm) or norm <= 0.0:
        raise ValueError("initial_pose.quaternion_wxyz must contain four finite, nonzero-norm components.")
    w, x, y, z = q / norm
    return np.array([
        [1 - 2 * (y*y + z*z), 2 * (x*y - w*z), 2 * (x*z + w*y)],
        [2 * (x*y + w*z), 1 - 2 * (x*x + z*z), 2 * (y*z - w*x)],
        [2 * (x*z - w*y), 2 * (y*z + w*x), 1 - 2 * (x*x + y*y)],
    ])


def world_vertices_m(vertices, pose):
    # The initial translation locates the mesh origin, not the centre of
    # mass. CAD instance placement has already been applied in the local NPZ.
    if not pose:
        return vertices
    offset = np.asarray(pose.get("translation_m", [0, 0, 0]), dtype=np.float64)
    if offset.shape != (3,) or not np.isfinite(offset).all():
        raise ValueError("initial_pose.translation_m must be a finite XYZ vector in metres.")
    q = pose.get("quaternion_wxyz", [1, 0, 0, 0])
    if not np.isclose(np.linalg.norm(q), 1., atol=1.e-10, rtol=0.):
        raise ValueError("initial_pose.quaternion_wxyz must be a unit quaternion (w,x,y,z).")
    return vertices @ rotation_matrix(q).T + offset
