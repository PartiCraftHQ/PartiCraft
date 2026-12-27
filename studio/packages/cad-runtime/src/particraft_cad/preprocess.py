"""Create engineering grids, particles and volume meshes from saved precise CAD."""
from __future__ import annotations

from functools import lru_cache
from hashlib import file_digest, sha256
import json
import math
from math import ceil
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from uuid import UUID

from .errors import CadError, check_cad_wait
from .plate import finite_number
from .rigid_source import verified_rigid_fields

PREPROCESS_ACTIONS = {
    "discretize_model",
    "mesh_model",
    "get_discretization_preview",
    "get_discretization_layer",
    "prepare_solver_assets",
}
MAX_DISCRETIZATION_PACKET_BYTES = 268_435_456
PREVIEW_SAMPLE_SEED = 0x50415254


def _file_sha256(path: Path) -> str:
    with Path(path).open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def _uniform_sample_points(points_arr, max_points: int | None = None):
    """Deterministic anti-aliasing uniform subsample without replacement when an explicit cap is provided."""
    import numpy as np

    pts = np.asarray(points_arr)
    count = int(len(pts))
    if count == 0:
        return pts[:0], 1
    if max_points is None:
        return pts, 1
    budget = max(1, int(max_points))
    if count <= budget:
        return pts, 1
    rng = np.random.default_rng(PREVIEW_SAMPLE_SEED)
    idx = np.sort(rng.choice(count, size=budget, replace=False))
    eff_stride = max(1, ceil(count / budget))
    return pts[idx], eff_stride


def _check_spacing_mm_unit_guard(spacing_mm: float, max_span_mm: float) -> None:
    if spacing_mm < 1.0e-2 and max_span_mm > 10.0:
        raise CadError(
            "invalid_parameter",
            (
                f"spacing_mm={spacing_mm} 过小（当前几何外包盒跨度为 {max_span_mm:.2f} mm）："
                f"spacing_mm 的单位是毫米 mm 而非米 m（若期望 {spacing_mm} m，请改为 spacing_mm={spacing_mm * 1000.0:g}）。"
            ),
        )


def _volume(shape):
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    properties = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, properties, True)
    return properties.Mass()


def _orient_positive_solid(solid):
    if _volume(solid) < 0.0:
        return solid.Reversed()
    return solid


def _closed_union(shape):
    import numpy as np
    from OCP.BRep import BRep_Builder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.Precision import Precision
    from OCP.TopoDS import TopoDS_Compound
    from .assembly_particles import _batch_fuse, _solids, WorldSelection

    selected = WorldSelection(shape if isinstance(shape, list) else [shape], measure_union=False)
    tol = Precision.Confusion_s()
    lo, hi = np.asarray(selected.boxes).transpose(1, 0, 2)
    remaining = np.ones(len(lo), dtype=bool)
    result = []
    for i in range(len(lo)):
        if not remaining[i]:
            continue
        remaining[i] = False
        cluster = [i]
        for j in cluster:
            check_cad_wait()
            hit = remaining & np.all((lo <= hi[j] + 4 * tol) & (hi >= lo[j] - 4 * tol), axis=1)
            cluster.extend(np.flatnonzero(hit))
            remaining[hit] = False
        parts = [selected.parts[j] for j in cluster]
        if len(parts) == 1:
            result.extend(parts)
            continue
        try:
            united = _batch_fuse(parts)
        except Exception as error:
            if getattr(error, "code", None) != "invalid_geometry" and not type(error).__module__.startswith("OCP."):
                raise
            united = parts[0]
            for part in parts[1:]:
                check_cad_wait()
                fuse = BRepAlgoAPI_Fuse(united, part)
                if not fuse.IsDone() or fuse.Shape().IsNull():
                    raise error
                united = fuse.Shape()
            if not BRepCheck_Analyzer(united).IsValid():
                raise error
        if not _volume(united) > 0:
            raise CadError("invalid_geometry", "Preprocessing requires a positive solid volume.")
        result.extend(_solids(united))
    if len(result) == 1:
        return result[0]
    builder, compound = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(compound)
    for solid in result:
        builder.Add(compound, solid)
    return compound


def _subdivide_watertight_mesh(
    vertices,
    triangles,
    face_ids,
    *,
    max_edge_m: float,
    max_triangles: int = 8000,
    max_passes: int = 12,
):
    """Watertight conforming midpoint edge-split subdivision preserving closure, orientation, and face_ids.

    Every selected undirected edge is split synchronously at its midpoint across both incident triangles
    (1-to-2, 1-to-3, or 1-to-4 conforming split), guaranteeing zero T-junctions, preserved outward normals,
    exact face_group areas, and bounded total triangle count <= max_triangles.
    """
    import numpy as np

    verts = np.ascontiguousarray(vertices, dtype=np.float64)
    tris = np.ascontiguousarray(triangles, dtype=np.int32)
    fids = np.ascontiguousarray(face_ids, dtype=np.int32)

    if (
        not np.isfinite(max_edge_m)
        or max_edge_m <= 0.0
        or len(tris) == 0
        or len(tris) >= max_triangles
    ):
        return verts, tris, fids

    for _ in range(max_passes):
        n_tris = int(len(tris))
        allowed = (int(max_triangles) - n_tris) // 2
        if allowed <= 0:
            break

        n_verts = int(len(verts))
        edges_raw = tris[:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2)
        edges_sorted = np.sort(edges_raw, axis=1)
        edge_keys = (
            edges_sorted[:, 0].astype(np.int64) * n_verts + edges_sorted[:, 1].astype(np.int64)
        )
        uniq_keys, first_idx, inv = np.unique(edge_keys, return_index=True, return_inverse=True)
        uniq_edges = edges_sorted[first_idx]
        edge_lens = np.linalg.norm(verts[uniq_edges[:, 1]] - verts[uniq_edges[:, 0]], axis=1)

        long_idx = np.flatnonzero(edge_lens > max_edge_m)
        if len(long_idx) == 0:
            break
        if len(long_idx) > allowed:
            top_order = np.argsort(edge_lens[long_idx])[::-1][:allowed]
            long_idx = long_idx[top_order]

        mids = 0.5 * (verts[uniq_edges[long_idx, 0]] + verts[uniq_edges[long_idx, 1]])
        edge_mid = np.full(len(uniq_keys), -1, dtype=np.int32)
        edge_mid[long_idx] = np.arange(n_verts, n_verts + len(long_idx), dtype=np.int32)
        verts = np.vstack((verts, mids))

        tri_mids = edge_mid[inv].reshape(n_tris, 3)  # columns: m01, m12, m20
        split_count = (tri_mids >= 0).sum(axis=1)

        out_tris: list = []
        out_fids: list = []

        # k == 0: keep untouched
        m0 = split_count == 0
        if np.any(m0):
            out_tris.append(tris[m0])
            out_fids.append(fids[m0])

        # k == 1: 1-to-2 split on the single marked edge
        m1 = split_count == 1
        if np.any(m1):
            t1 = tris[m1]
            tm1 = tri_mids[m1]
            f1 = fids[m1]
            for edge_pos in range(3):
                sub = tm1[:, edge_pos] >= 0
                if not np.any(sub):
                    continue
                a = t1[sub, edge_pos]
                b = t1[sub, (edge_pos + 1) % 3]
                c = t1[sub, (edge_pos + 2) % 3]
                mid = tm1[sub, edge_pos]
                sf = f1[sub]
                out_tris.append(np.column_stack((a, mid, c)))
                out_tris.append(np.column_stack((mid, b, c)))
                out_fids.append(sf)
                out_fids.append(sf)

        # k == 2: 1-to-3 split (corner triangle + trapezoid split along shorter diagonal)
        m2 = split_count == 2
        if np.any(m2):
            t2 = tris[m2]
            tm2 = tri_mids[m2]
            f2 = fids[m2]
            for unsplit_pos in range(3):
                # unsplit edge is (c, a) where a = (unsplit_pos + 1) % 3, b = (unsplit_pos + 2) % 3, c = unsplit_pos
                # Wait: edge 0=(v0,v1), edge 1=(v1,v2), edge 2=(v2,v0).
                # If unsplit_pos == 2 (v2,v0): split edges are 0=(v0,v1) & 1=(v1,v2) -> a=v0, b=v1, c=v2, mab=tm[:,0], mbc=tm[:,1]
                # If unsplit_pos == 0 (v0,v1): split edges are 1=(v1,v2) & 2=(v2,v0) -> a=v1, b=v2, c=v0, mab=tm[:,1], mbc=tm[:,2]
                # If unsplit_pos == 1 (v1,v2): split edges are 2=(v2,v0) & 0=(v0,v1) -> a=v2, b=v0, c=v1, mab=tm[:,2], mbc=tm[:,0]
                sub = tm2[:, unsplit_pos] < 0
                if not np.any(sub):
                    continue
                ia = (unsplit_pos + 1) % 3
                ib = (unsplit_pos + 2) % 3
                ic = unsplit_pos
                a = t2[sub, ia]
                b = t2[sub, ib]
                c = t2[sub, ic]
                mab = tm2[sub, ia]
                mbc = tm2[sub, ib]
                sf = f2[sub]
                # Corner triangle at shared vertex b
                out_tris.append(np.column_stack((mab, b, mbc)))
                out_fids.append(sf)
                # Split trapezoid (a, mab, mbc, c) along shorter diagonal
                d_a_mbc = np.sum((verts[a] - verts[mbc]) ** 2, axis=1)
                d_c_mab = np.sum((verts[c] - verts[mab]) ** 2, axis=1)
                diag_a = d_a_mbc <= d_c_mab
                if np.any(diag_a):
                    out_tris.append(np.column_stack((a[diag_a], mab[diag_a], mbc[diag_a])))
                    out_tris.append(np.column_stack((a[diag_a], mbc[diag_a], c[diag_a])))
                    out_fids.append(sf[diag_a])
                    out_fids.append(sf[diag_a])
                diag_c = ~diag_a
                if np.any(diag_c):
                    out_tris.append(np.column_stack((a[diag_c], mab[diag_c], c[diag_c])))
                    out_tris.append(np.column_stack((mab[diag_c], mbc[diag_c], c[diag_c])))
                    out_fids.append(sf[diag_c])
                    out_fids.append(sf[diag_c])

        # k == 3: 1-to-4 uniform midpoint split
        m3 = split_count == 3
        if np.any(m3):
            t3 = tris[m3]
            tm3 = tri_mids[m3]
            f3 = fids[m3]
            v0, v1, v2 = t3[:, 0], t3[:, 1], t3[:, 2]
            m01, m12, m20 = tm3[:, 0], tm3[:, 1], tm3[:, 2]
            out_tris.append(np.column_stack((v0, m01, m20)))
            out_tris.append(np.column_stack((m01, v1, m12)))
            out_tris.append(np.column_stack((m20, m12, v2)))
            out_tris.append(np.column_stack((m01, m12, m20)))
            out_fids.extend((f3, f3, f3, f3))

        tris = np.ascontiguousarray(np.vstack(out_tris), dtype=np.int32)
        fids = np.ascontiguousarray(np.concatenate(out_fids), dtype=np.int32)

    return np.ascontiguousarray(verts, dtype=np.float64), tris, fids


def _tessellate_solid_m(
    shape,
    deflection_mm: float | None = None,
    *,
    max_edge_m: float | None = None,
    max_triangles: int = 8000,
) -> dict:
    """Triangulate an OCCT shape in meters, weld vertices, orient faces, and check manifold closure."""
    import numpy as np
    from OCP.Bnd import Bnd_Box
    from OCP.BRep import BRep_Tool
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    if deflection_mm is None:
        # Mesh in world coordinates, but measure the original unplaced geometry.
        bounds = Bnd_Box()
        BRepBndLib.AddOptimal_s(shape.Located(TopLoc_Location()), bounds, False, False)
        diag_mm = math.sqrt(bounds.SquareExtent())
        deflection_mm = max(0.02, min(2.5, diag_mm * 0.004)) if diag_mm > 0 else 0.1
    BRepMesh_IncrementalMesh(shape, float(deflection_mm), False, 0.25, True)

    vert_chunks = []
    tri_chunks = []
    face_id_chunks = []
    vert_offset = 0
    face_group = 0

    explorer = TopExp_Explorer(shape, TopAbs_FACE)
    while explorer.More():
        check_cad_wait()
        face = TopoDS.Face(explorer.Current())
        explorer.Next()
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None or tri.NbTriangles() < 1 or tri.NbNodes() < 3:
            continue
        trsf = loc.Transformation()
        nb_nodes = tri.NbNodes()
        nodes = np.empty((nb_nodes, 3), dtype=np.float64)
        for idx in range(1, nb_nodes + 1):
            pnt = tri.Node(idx).Transformed(trsf)
            nodes[idx - 1] = (pnt.X() * 1e-3, pnt.Y() * 1e-3, pnt.Z() * 1e-3)
        nb_tris = tri.NbTriangles()
        tris = np.empty((nb_tris, 3), dtype=np.int32)
        reversed_face = face.Orientation() == TopAbs_REVERSED
        for idx in range(1, nb_tris + 1):
            n1, n2, n3 = tri.Triangle(idx).Get()
            if reversed_face:
                tris[idx - 1] = (n1 - 1 + vert_offset, n3 - 1 + vert_offset, n2 - 1 + vert_offset)
            else:
                tris[idx - 1] = (n1 - 1 + vert_offset, n2 - 1 + vert_offset, n3 - 1 + vert_offset)
        vert_chunks.append(nodes)
        tri_chunks.append(tris)
        face_id_chunks.append(np.full(nb_tris, face_group, dtype=np.int32))
        vert_offset += nb_nodes
        face_group += 1

    if not vert_chunks or not tri_chunks:
        raise CadError("mesh_failed", "The CAD solid produced no surface triangles.")

    raw_v = np.vstack(vert_chunks)
    raw_f = np.vstack(tri_chunks)
    raw_ids = np.concatenate(face_id_chunks)

    scale = float(np.ptp(raw_v, axis=0).max())
    if not np.isfinite(scale) or scale <= 0:
        raise CadError("invalid_geometry", "Degenerate CAD surface bounding box.")

    # Boundary-safe 8-shift epsilon vertex welding (immune to .5 rounding splits across B-Rep seams)
    weld_tol = max(1e-10, scale * 1e-7)
    cell_w = 4.0 * weld_tol
    parent = np.arange(len(raw_v), dtype=np.int32)
    for sx in (0.0, 2.0 * weld_tol):
        for sy in (0.0, 2.0 * weld_tol):
            for sz in (0.0, 2.0 * weld_tol):
                shifted = np.floor((raw_v + np.array([sx, sy, sz])) / cell_w).astype(np.int64)
                _, first_idx, bucket_inv = np.unique(shifted.view("V24").ravel(), return_index=True, return_inverse=True)
                reps = first_idx[bucket_inv]
                close = np.max(np.abs(raw_v - raw_v[reps]), axis=1) <= weld_tol
                for i in np.flatnonzero(close & (reps != np.arange(len(raw_v)))):
                    a, b = int(i), int(reps[i])
                    while parent[a] != a:
                        parent[a] = parent[parent[a]]
                        a = parent[a]
                    while parent[b] != b:
                        parent[b] = parent[parent[b]]
                        b = parent[b]
                    if a != b:
                        if a < b:
                            parent[b] = a
                        else:
                            parent[a] = b
    for i in range(len(parent)):
        r = i
        while parent[r] != r:
            r = parent[r]
        parent[i] = r
    uniq_roots, inv = np.unique(parent, return_inverse=True)
    welded_v = raw_v[uniq_roots]
    welded_f = inv[raw_f].astype(np.int32)

    # Drop degenerate triangles (repeated vertex or near-zero area) and duplicate connectivity
    non_repeat = (
        (welded_f[:, 0] != welded_f[:, 1])
        & (welded_f[:, 1] != welded_f[:, 2])
        & (welded_f[:, 2] != welded_f[:, 0])
    )
    welded_f = welded_f[non_repeat]
    welded_ids = raw_ids[non_repeat]
    if len(welded_f) == 0:
        raise CadError("mesh_failed", "All CAD triangles collapsed after vertex welding.")

    area_tol = 128.0 * np.finfo(np.float64).eps * (scale ** 2)
    for _ in range(4):
        p = welded_v[welded_f]
        area2 = np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
        bad_idx = np.flatnonzero(area2 <= area_tol)
        if len(bad_idx) == 0:
            break
        he_map: dict[tuple[int, int], int] = {}
        for f_i in range(len(welded_f)):
            a0, a1, a2 = int(welded_f[f_i, 0]), int(welded_f[f_i, 1]), int(welded_f[f_i, 2])
            he_map[(a0, a1)] = f_i
            he_map[(a1, a2)] = f_i
            he_map[(a2, a0)] = f_i
        removed = np.zeros(len(welded_f), dtype=bool)
        extra_f: list[tuple[int, int, int]] = []
        extra_ids: list[int] = []
        split_any = False
        for b_i in bad_idx:
            if removed[b_i]:
                continue
            t0, t1, t2 = int(welded_f[b_i, 0]), int(welded_f[b_i, 1]), int(welded_f[b_i, 2])
            pts3 = welded_v[[t0, t1, t2]]
            d01 = float(np.sum((pts3[1] - pts3[0]) ** 2))
            d12 = float(np.sum((pts3[2] - pts3[1]) ** 2))
            d20 = float(np.sum((pts3[0] - pts3[2]) ** 2))
            if d20 >= d01 and d20 >= d12:
                va, vm, vc = t0, t1, t2
            elif d01 >= d12:
                va, vm, vc = t1, t2, t0
            else:
                va, vm, vc = t2, t0, t1
            nbr = he_map.get((va, vc))
            if nbr is not None and nbr != b_i and not removed[nbr]:
                nf = welded_f[nbr]
                if int(nf[0]) == va and int(nf[1]) == vc:
                    vd = int(nf[2])
                elif int(nf[1]) == va and int(nf[2]) == vc:
                    vd = int(nf[0])
                else:
                    vd = int(nf[1])
                if vd not in (va, vm, vc):
                    removed[b_i] = True
                    removed[nbr] = True
                    nid = int(welded_ids[nbr])
                    extra_f.append((va, vm, vd))
                    extra_f.append((vm, vc, vd))
                    extra_ids.append(nid)
                    extra_ids.append(nid)
                    split_any = True
        if not split_any:
            break
        kept_f = welded_f[~removed]
        kept_ids = welded_ids[~removed]
        welded_f = np.vstack((kept_f, np.asarray(extra_f, dtype=np.int32)))
        welded_ids = np.concatenate((kept_ids, np.asarray(extra_ids, dtype=welded_ids.dtype)))

    p = welded_v[welded_f]
    area2 = np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
    area_keep = area2 > area_tol
    welded_f = welded_f[area_keep]
    welded_ids = welded_ids[area_keep]

    _, uniq_tri_idx = np.unique(np.sort(welded_f, axis=1).view("V12"), return_index=True)
    uniq_tri_idx.sort()
    welded_f = welded_f[uniq_tri_idx]
    welded_ids = welded_ids[uniq_tri_idx]

    # Compact unused vertices and renumber face_ids contiguously 0..K-1
    used_v, compact_f = np.unique(welded_f, return_inverse=True)
    final_v = np.ascontiguousarray(welded_v[used_v], dtype=np.float64)
    final_f = np.ascontiguousarray(compact_f.reshape(-1, 3), dtype=np.int32)
    _, compact_ids = np.unique(welded_ids, return_inverse=True)
    final_ids = np.ascontiguousarray(compact_ids, dtype=np.int32)

    edges = final_f[:, [[1, 2], [2, 0], [0, 1]]].reshape(-1, 2)
    _, edge_inv, counts = np.unique(np.sort(edges, axis=1).view(np.uint64).ravel(), return_inverse=True, return_counts=True)
    is_manifold = bool(np.all(counts <= 2))
    is_closed = bool(is_manifold and len(counts) > 0 and np.all(counts == 2))
    if is_manifold:
        orient = np.where(edges[:, 0] < edges[:, 1], 1, -1)
        oriented_sum = np.bincount(edge_inv, weights=orient, minlength=len(counts))
        consistent_orientation = bool(np.all(oriented_sum[counts == 2] == 0))
    else:
        consistent_orientation = False

    if is_closed and consistent_orientation and len(final_f) > 0:
        tri_pts = final_v[final_f]
        signed_vol6 = float(np.einsum("ij,ij->i", tri_pts[:, 0], np.cross(tri_pts[:, 1], tri_pts[:, 2])).sum())
        if signed_vol6 < 0.0:
            final_f = np.ascontiguousarray(final_f[:, [0, 2, 1]], dtype=np.int32)
        if max_edge_m is not None and max_edge_m > 0.0 and len(final_f) < max_triangles:
            final_v, final_f, final_ids = _subdivide_watertight_mesh(
                final_v,
                final_f,
                final_ids,
                max_edge_m=float(max_edge_m),
                max_triangles=int(max_triangles),
            )
            sub_edges = final_f[:, [[1, 2], [2, 0], [0, 1]]].reshape(-1, 2)
            _, sub_inv, sub_counts = np.unique(
                np.sort(sub_edges, axis=1), axis=0, return_inverse=True, return_counts=True
            )
            is_manifold = bool(np.all(sub_counts <= 2))
            is_closed = bool(is_manifold and len(sub_counts) > 0 and np.all(sub_counts == 2))
            if is_manifold:
                sub_orient = np.where(sub_edges[:, 0] < sub_edges[:, 1], 1, -1)
                sub_os = np.bincount(sub_inv, weights=sub_orient, minlength=len(sub_counts))
                consistent_orientation = bool(np.all(sub_os[sub_counts == 2] == 0))
            else:
                consistent_orientation = False

    return {
        "vertices": final_v,
        "triangles": final_f,
        "face_ids": final_ids,
        "is_manifold": is_manifold,
        "is_closed": is_closed and consistent_orientation,
        "bounds_m": [*final_v.min(axis=0).tolist(), *final_v.max(axis=0).tolist()],
    }


def _ray_index(vertices, triangles, *, closed=False):
    from particraft_preprocessing.octree_preview import _FastSurfaceDistance

    return _FastSurfaceDistance(vertices, triangles, closed=closed)


def _fast_contains_watertight(vertices: object, triangles: object, positions: object, *, index=None):
    """Reuse the octree ray buckets for surfaces already checked by the CAD tessellator."""
    import numpy as np

    surface = index or _ray_index(vertices, triangles)
    pts = np.asarray(positions, dtype=np.float64)
    inside = np.empty(len(pts), dtype=bool)
    for start in range(0, len(pts), 65536):
        check_cad_wait()
        block = slice(start, start + 65536)
        inside[block] = surface._inside_closed_mesh(pts[block], assume_closed=True)
    return inside


def _brep_classify_points_m(shape, positions_m):
    import numpy as np
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.Precision import Precision
    from OCP.TopAbs import TopAbs_IN, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    solids = TopExp_Explorer(shape, TopAbs_SOLID)
    classifiers = []
    while solids.More():
        classifiers.append(BRepClass3d_SolidClassifier(solids.Current()))
        solids.Next()

    def inside(point):
        for i, classifier in enumerate(classifiers):
            if i % 64 == 0:
                check_cad_wait()
            classifier.Perform(gp_Pnt(*point), Precision.Confusion_s())
            if classifier.State() == TopAbs_IN:
                return True
        return False

    return np.fromiter((inside(point) for point in np.asarray(positions_m) * 1000.0), bool, count=len(positions_m))


def _classify_solid_points_m(shape, positions_m):
    from .assembly_particles import WorldSelection

    selection = WorldSelection([shape])
    return selection.particle_mask(positions_m), selection.method


def _particle_counts(value, *, maximum=None) -> list[int]:
    values = value if isinstance(value, (list, tuple)) else [value] * 3
    if len(values) != 3 or any(
        type(n) not in (int, float) or (type(n) is float and not n.is_integer())
        or n < 1 or (maximum is not None and n > maximum) for n in values
    ):
        limit = f"1..{maximum}" if maximum is not None else "positive"
        raise CadError("invalid_parameter", f"particles_per_axis requires one or three {limit} integers (X, Y, Z).")
    return [int(n) for n in values]


def _particle_setting(counts):
    # Keep legacy scalar receipts reusable for an equivalent isotropic triple.
    return counts[0] if counts[0] == counts[1] == counts[2] else counts


def _root_bricks(marked, axes, limit):
    """Extend only across complete, same-level faces. No unmarked cells enter a box."""
    from itertools import product

    bricks = []
    for start in sorted(marked):
        if start not in marked:
            continue
        level, weight = marked.pop(start)
        end = [i + 1 for i in start]
        for d in range(3):
            while True:
                face = list(product(*([end[k]] if k == d else range(start[k], end[k]) for k in range(3))))
                if any(marked.get(p, (0,))[0] != level for p in face):
                    break
                weight += sum(marked.pop(p)[1] for p in face)
                end[d] += 1
        bounds = [float(a[i]) for corner in (start, end) for a, i in zip(axes, corner)]
        bricks.append((level, weight, bounds))
    return [dict(level=l, bounds_m=b) for l, _, b in sorted(bricks, reverse=True)[:limit]]


def cad_refinement(workspace, document_id, revision, grid, options):
    """Compile placed display geometry to native static boxes in world metres."""
    import numpy as np
    from particraft_preprocessing.octree_preview import resolve_root_axes_m
    from .service import document_packet

    boxes = list(grid.get("refinement", []))
    depth = grid["max_level"]
    if not isinstance(options, (dict, bool)):
        raise ValueError("octree_refinement must be a boolean or object.")
    if not options or not depth or (isinstance(options, dict) and not options.get("enable", True)):
        return boxes
    config = {} if options is True else options
    limit, angle = config.get("max_boxes", 64), config.get("curvature_angle_deg", 25.)
    cells, ratio = config.get("min_cells_per_feature", 2.), config.get("small_feature_ratio", .85)
    if (type(limit) is not int or limit < 1 or
            not all(type(x) in (float, int) and math.isfinite(x) and x > 0 for x in (angle, cells, ratio)) or angle > 180):
        raise ValueError("Expected positive octree thresholds and curvature_angle_deg <= 180.")
    axes = list(resolve_root_axes_m(grid).values())
    lo, hi = np.array([[a[i] for a in axes] for i in (0, -1)])
    h = np.mean((hi - lo) / [len(a) - 1 for a in axes])
    reply, payload = document_packet(workspace, dict(document_id=document_id, revision=revision))
    if not reply["ok"]:
        raise CadError(**reply["error"])
    data = reply["result"]
    if payload:
        views = data["mesh_binary_views"]
        def read(name, dtype="<u4"):
            v = views[name]
            return np.frombuffer(payload, dtype, v["count"], v["byte_offset"])

        vertices = read("vertices_f64", "<f8").reshape(-1, 3) * .001
        tris = read("triangles_u32").reshape(-1, 3)
        ids = read("triangle_instance_indices_u32") if "instance_id_table" in views else None
    else:
        mesh = data["mesh"]
        vertices, tris = np.asarray(mesh["vertices"]) * .001, np.asarray(mesh["triangles"])
        ids = np.asarray(mesh.get("instance_ids", []))
    cuts = np.flatnonzero(ids[1:] != ids[:-1]) + 1 if ids is not None else []
    marked = {}

    def mark(points, level, minimum=1):
        points = points[np.all((lo <= points) & (points <= hi), axis=1)]
        indices = np.column_stack([a[1:-1].searchsorted(p, "right") for a, p in zip(axes, points.T)])
        unique, counts = np.unique(indices, axis=0, return_counts=True)
        for key, n in zip(map(tuple, unique), counts):
            if n >= minimum:
                old, weight = marked.get(key, (0, 0))
                marked[key] = max(old, level), weight + int(n)

    entities = data.get("entities", [])
    for i, (start, end) in enumerate(zip([0, *cuts], [*cuts, len(tris)])):
        check_cad_wait()
        if len(entities) == len(cuts) + 1:
            bounds = entities[i]["bounds_mm"]
            lower, upper = np.asarray([bounds["min"], bounds["max"]]) * .001
        else:
            points = vertices[tris[start:end].ravel()]
            lower, upper = points.min(0), points.max(0)
        width = sorted(upper - lower)[1]
        if width <= ratio * h:
            level = ceil(math.log2(cells * h / max(width, 1e-4)))
            mark(((lower + upper) / 2)[None, :], min(depth, max(1, level)))
            continue
        # Weld duplicated display seams within each instance before matching edges.
        indices, inv = np.unique(tris[start:end].ravel(), return_inverse=True)
        points = vertices[indices]
        verts, weld = np.unique(points.round(10), axis=0, return_inverse=True)
        faces = points[inv.reshape(-1, 3)]
        edges = np.sort(weld[inv].reshape(-1, 3)[:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2), axis=1)
        keys = edges[:, 0] * len(verts) + edges[:, 1]
        order = keys.argsort()
        pairs = np.flatnonzero(np.diff(keys[order]) == 0)
        left, right = order[pairs] // 3, order[pairs + 1] // 3
        normals = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
        normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-30)
        bend = np.arccos(np.clip((normals[left] * normals[right]).sum(1), -1, 1))
        centres = faces.mean(1)
        span = np.linalg.norm(centres[left] - centres[right], axis=1)
        turn = np.maximum(bend, np.minimum(bend / np.maximum(span, .005), 40.) * h * .35)
        sharp = (bend >= np.deg2rad(min(8., .35 * angle))) & (turn >= np.deg2rad(angle))
        if sharp.any():
            mark(verts[edges[order[pairs[sharp]]]].mean(1), 1, minimum=3)
    return boxes + _root_bricks(marked, axes, max(0, limit - len(boxes)))


def _octree_dataset(folder, selection, axes, counts, source, workspace, options):
    import numpy as np
    from particraft_preprocessing.generate import generate_discretization
    from particraft_preprocessing.octree_preview import build_octree_from_unified_spec
    from particraft_preprocessing.resources import check_generation_resources
    from time import perf_counter

    start = perf_counter()
    spec = dict(kind="octree", axes_m={k: v.tolist() for k, v in axes.items()},
                max_level=options["max_level"], refinement=options["refinement"])
    spec["refinement"] = cad_refinement(workspace, source["document_id"], source["revision"], spec,
                                      options["octree_refinement"])
    if not spec["refinement"]:
        spec["max_level"] = 0
    tree, _ = build_octree_from_unified_spec(spec)
    n = tree.nleaf * math.prod(counts)
    estimate = check_generation_resources(dict(candidate_count=n, grid_cell_count=tree.nleaf, warnings=[],
        estimated_peak_memory_bytes=n * 320, estimated_disk_bytes=n * 80 + tree.nleaf * 64,
        estimate_basis="octree_subcells_before_classification"), folder)
    bounds = [[a[i] for a in axes.values()] for i in (0, -1)]
    pts, sizes, pitch, _, _ = _octree_particle_candidates(spec, *bounds, counts, tree=tree)
    prepared = perf_counter()
    inside = selection.particle_mask(pts, sizes, fitted_pitch_m=pitch)
    classified = perf_counter()
    ids = np.flatnonzero(inside) // math.prod(counts)
    active, occupancy = np.unique(ids, return_counts=True)
    volumes = sizes[inside].prod(1)
    volume = float(volumes.sum())
    exact = None if selection.volume is None else selection.volume * 1e-9
    manifest = generate_discretization(folder, axes, source=source, particles_per_axis=None,
                                       prepare_preview=False, exact_volume=exact)
    def save(name, arr):
        check_cad_wait()
        path = folder / (name + ".npy")
        np.save(path, arr, allow_pickle=False)
        manifest["artifact_identity"][path.name] = dict(sha256=_file_sha256(path), bytes=path.stat().st_size)
        return path.name

    manifest.update(resource_estimate=estimate, method=dict(volume_quadrature="cell_subdivision_center_rule",
                                                          volume_renormalized=False))
    manifest["preview"].pop("grid_total_edge_count", None)
    manifest["grid"].update(kind="octree", max_level=spec["max_level"], refinement=spec["refinement"],
                            cell_count=tree.nleaf, leaf_count=tree.nleaf, index_order="leaf",
                            leaf_lower=save("leaf_lower", tree.lower_m), leaf_size=save("leaf_size", tree.size_m),
                            leaf_level=save("leaf_level", tree.level))
    manifest["particles"] = dict(count=len(ids), candidate_count=len(pts), particles_per_axis=counts,
        positions=save("positions", pts[inside]), volumes=save("volumes", volumes), sizes=save("sizes", sizes[inside]),
        cell_ids=save("cell_ids", ids), active_cell_ids=save("active_cell_ids", active), active_cell_count=len(active),
        occupancy_counts=save("occupancy_counts", occupancy), represented_volume=volume)
    manifest["timings"].update(grid_preparation_s=prepared-start, classification_s=classified-prepared,
                               generation_before_publish_s=perf_counter()-start)
    manifest["preview"]["particle_total_count"] = len(ids)
    manifest["validation"]["represented_volume"] = volume
    if exact:
        manifest["validation"].update(volume_absolute_error=abs(volume-exact), volume_relative_error=abs(volume-exact)/exact)
    return manifest, tree, selection.owners[inside]


def _prune_dataset(folder, manifest, keep):
    import numpy as np
    from particraft_preprocessing.generate import uniform_indices, DEFAULT_DISPLAY_BUDGET

    particles, preview, stats = (manifest[k] for k in ("particles", "preview", "validation"))
    arrays = {k: np.load(folder/particles[k], "r")[keep] for k in ("positions", "volumes", "sizes", "cell_ids")}
    arrays["active_cell_ids"], arrays["occupancy_counts"] = np.unique(arrays["cell_ids"], return_counts=True)
    for key, data in arrays.items():
        path = folder/particles[key]
        np.save(path, data)
        manifest["artifact_identity"][path.name] = dict(sha256=_file_sha256(path), bytes=path.stat().st_size)
    n, volume = len(arrays["positions"]), float(arrays["volumes"].sum())
    particles.update(count=n, active_cell_count=len(arrays["active_cell_ids"]), represented_volume=volume)
    stats.update(represented_volume=volume)
    if exact := stats["source_exact_volume"]:
        stats.update(volume_absolute_error=abs(volume-exact), volume_relative_error=abs(volume-exact)/exact)
    preview.update(particle_total_count=n)
    if preview["particle_ids"]:
        ids = uniform_indices(n, DEFAULT_DISPLAY_BUDGET)
        np.save(folder/preview["particle_ids"], ids)
        np.save(folder/preview["particle_positions"], arrays["positions"][ids])
        preview.update(particle_display_count=len(ids))


def _discretize(folder, selection, spacing, per_axis, source, workspace=None, options=None, request=None):
    import numpy as np
    from particraft_preprocessing.axes import build_axis
    from particraft_preprocessing.generate import generate_discretization
    from particraft_preprocessing.octree_preview import CpuOctreeForest
    from .support import support

    bounds, volume = selection.bounds, selection.volume
    spacing = options["root_spacing_mm"] if options else spacing
    axes = {axis: build_axis(lo * .001, hi * .001, spacing=spacing * .001)
            for axis, lo, hi in zip("xyz", bounds.CornerMin().Coord(), bounds.CornerMax().Coord())}
    if options:
        # Pad equally at both ends so the specified pitch survives endpoint fitting.
        for axis, nodes in axes.items():
            n = len(nodes) - 1
            if n > 1:
                axes[axis] = (nodes[0] + nodes[-1]) / 2 + (np.arange(n + 1) - n / 2) * (spacing * .001)
        manifest, tree, owners = _octree_dataset(folder, selection, axes, per_axis, source, workspace, options)
    else:
        owner_chunks = []
        def classify(points, widths):
            mask = selection.particle_mask(points, widths)
            owner_chunks.append(selection.owners[mask])
            return mask
        manifest = generate_discretization(folder, axes, classify if per_axis else None, source=source,
            classifier_uses_sizes=True, particles_per_axis=per_axis, exact_volume=None if volume is None else volume / 1e9)
    stats = manifest["validation"]
    if per_axis is not None:
        if manifest["particles"]["count"] and (request or {}).get("role", "deformable") == "deformable":
            if not options:
                tree, owners = CpuOctreeForest(axes, 0), np.concatenate(owner_chunks)
            info, keep = support(tree, np.load(folder/"cell_ids.npy"), np.load(folder/"positions.npy"),
                                 owners, selection.solid_names, np.load(folder/"volumes.npy"), request or {})
            stats.update(info)
            if keep is not None:
                _prune_dataset(folder, manifest, keep)
                manifest["pruned_floating_islands"] = info["pruned_floating_islands"]
        manifest["method"]["containment"] = selection.method
        stats.update(selection.particle_diagnostics(), **selection.diagnostics())
        warnings = selection.sampling_warnings(manifest["particles"]["count"], stats["volume_relative_error"], complete=True)
        if warnings:
            stats["warnings"] = warnings
        # The dataset is still private until _generate publishes the staged directory.
        (folder / "manifest.json").write_text(json.dumps(manifest, allow_nan=False, indent=2), "utf-8")
    return dict(manifest="manifest.json", grid=manifest["grid"], particles=manifest["particles"], validation=stats,
                floating_island_components=stats.get("floating_island_components", []),
                pruned_floating_islands=stats.get("pruned_floating_islands"))


def _mesh(folder, shape, spacing):
    import gmsh
    from .exchange import serialize_shape

    folder.mkdir()
    with TemporaryDirectory(prefix="particraft-cad-") as temporary:
        boundary = Path(temporary, "source.brep")
        boundary.write_text(serialize_shape(shape), encoding="ascii")
        gmsh.initialize(interruptible=False)
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.model.add("particraft")
            gmsh.model.occ.importShapes(str(boundary), format="brep")
            gmsh.model.occ.synchronize()
            if not gmsh.model.getEntities(3):
                raise CadError("invalid_geometry", "Volume meshing requires an exact closed solid.")
            gmsh.option.setNumber("Mesh.MeshSizeMin", spacing)
            gmsh.option.setNumber("Mesh.MeshSizeMax", spacing)
            gmsh.model.mesh.generate(3)
            elements = sum(len(tags) for tags in gmsh.model.mesh.getElements(3)[1])
            nodes = len(gmsh.model.mesh.getNodes()[0])
            if not elements or not nodes:
                raise CadError("mesh_failed", "The exact solid did not produce a volume mesh.")
            mesh_path = Path(temporary, "model.msh")
            gmsh.write(str(mesh_path))
            shutil.copyfile(mesh_path, folder / "model.msh")
        finally:
            gmsh.finalize()
    return {"mesh_path": "model.msh", "node_count": nodes, "element_count": elements,
            "unit": "mm", "sha256": _file_sha256(folder / "model.msh")}


def _asset_parameters(request):
    """Resolve stable defaults before both replay and execution. Analytic selection
    depends on whether the caller explicitly opted in when bodies overlap.
    """
    request = dict(request)
    request["particles_per_axis"] = _particle_setting(
        _particle_counts(request.get("particles_per_axis", 2), maximum=8)
    )
    request.setdefault("exclude_rigid_overlap", True)
    if type(request["exclude_rigid_overlap"]) is not bool:
        raise CadError("invalid_parameter", "exclude_rigid_overlap must be boolean.")
    origin = request.get("domain_origin_m", [0.0, 0.0, 0.0])
    if not isinstance(origin, list) or len(origin) != 3 or any(type(v) not in (int, float) for v in origin):
        raise CadError("invalid_parameter", "domain_origin_m must be [ox, oy, oz] in meters.")
    request["domain_origin_m"] = [finite_number(v, "domain_origin_m") for v in origin]
    if request.get("role") == "rigid":
        request.setdefault("recenter_to_centroid", False)
        if type(request.get("allow_analytic")) is bool:
            del request["allow_analytic"]  # Rigid export always tessellates.
        if "linear_deflection_mm" in request:
            request.setdefault("deflection_mm", request.pop("linear_deflection_mm"))
    else:
        request.setdefault("defer_particles", False)
        request.setdefault("density_kg_m3", request.pop("density", 1000.0))
    for field in ("feature_ids", "exclude_feature_ids"):
        ids = request.get(field)
        if isinstance(ids, list) and all(isinstance(fid, str) for fid in ids):
            request[field] = list(dict.fromkeys(ids))
    return request


def _asset_revision(request):
    revision = request.get("revision", request.get("expected_revision"))
    if "revision" in request and "expected_revision" in request and (
        type(revision) is not int or revision != request["expected_revision"]
    ):
        raise CadError("operation_conflict", "Conflicting CAD revisions.")
    return revision


def _publication_key(request):
    # Freeze before assembly exclusions enrich the input dictionaries in place.
    if request.get("action") == "prepare_solver_assets":
        request = dict(request)
        for field in ("document_id", "operation_id"):
            request[field] = str(UUID(request[field]))
        if "particles_per_axis" in request:
            request["particles_per_axis"] = _particle_setting(_particle_counts(request["particles_per_axis"], maximum=8))
        for field in ("spacing_mm", "max_edge_mm", "deflection_mm", "density_kg_m3"):
            if type(request.get(field)) is int:
                request[field] = float(request[field])
    canonical = json.dumps(request, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(canonical.encode()).hexdigest()


def _matches_asset_receipt(arguments, operation, key):
    # Only compare the complete resolved arguments after private proof verification.
    # Derived spacing and grid are replayable. Exclusion digests alone cannot
    # reconstruct the assembly's posed cutters, so require the original key.
    if arguments.get("action") != "prepare_solver_assets" or arguments.get("rigid_exclusion_keys"):
        return False
    replay = _asset_parameters(dict(arguments, operation_id=operation, expected_revision=arguments["revision"]))
    if _publication_key(replay) == key:
        return True
    # Older NPZ receipts omitted the explicit request to disable analytic boxes.
    return (replay["role"] != "rigid" and "allow_analytic" not in replay
            and _publication_key(dict(replay, allow_analytic=False)) == key)


def _proof_path(root, operation, digest):
    return root / ".particraft" / "cad" / f"publication-{operation}-{digest}.json"


def _published(root, destination, operation, key, *, repair=False, arguments=None, legacy_key=None):
    """Read-only unless an explicit retry can finish a privately attested pin."""
    from .storage import _plain_path, save_state

    _plain_path(destination.parent, directory=True, may_be_missing=True)
    _plain_path(destination, directory=True, may_be_missing=True)
    if not destination.exists():
        return None
    receipt = destination / "receipt.json"
    _plain_path(receipt, directory=False)
    raw = receipt.read_bytes()
    record = json.loads(raw)
    result = record["result"]
    if not isinstance(result, dict):
        raise CadError("publication_incomplete", "Invalid CAD receipt.")
    digest = sha256(raw).hexdigest()
    proof = _proof_path(root, operation, digest)
    for directory in (proof.parent.parent, proof.parent):
        _plain_path(directory, directory=True, may_be_missing=True)
    _plain_path(proof, directory=False, may_be_missing=True)
    if not proof.exists():
        if ("publication_key" in record or result.get("role") == "rigid"
                or any(proof.parent.glob(f"publication-{operation}-*.json"))):
            raise CadError("publication_incomplete", "No private evidence for this CAD publication.")
        # Legacy receipts have no private evidence. Preserve their original
        # synchronous argument check, never infer a commit after a lost reply.
        if arguments is None:
            return None
        if record["arguments"] != arguments:
            raise CadError("operation_conflict", "This operation ID has different parameters.")
        if "asset_path" in result or "mesh_path" in result:
            path = root / (result.get("asset_path") or result["mesh_path"])
            if path.parent != destination or path.resolve() != path or _file_sha256(path) != result["sha256"]:
                raise CadError("publication_incomplete", "Invalid legacy CAD asset.")
        else:
            path = destination / "manifest.json"
            if (path.resolve() != path or result["manifest"] != path.relative_to(root).as_posix()
                    or json.loads(path.read_bytes())["source"] != result["source"]):
                raise CadError("publication_incomplete", "Invalid legacy CAD manifest.")
        return result
    evidence = json.loads(proof.read_bytes())
    if evidence["sha256"] != digest or evidence["destination"] != destination.relative_to(root).as_posix():
        raise CadError("publication_incomplete", "Invalid CAD publication evidence.")
    if (record["publication_key"] != key and (legacy_key is None or record["publication_key"] != legacy_key)
            and not _matches_asset_receipt(record["arguments"], operation, key)):
        raise CadError("operation_conflict", "This operation ID has different parameters.")
    if not isinstance(evidence["files"], dict) or not evidence["files"]:
        raise CadError("publication_incomplete", "No CAD artifacts recorded.")
    for name, expected in evidence["files"].items():
        if repair or arguments is not None:
            check_cad_wait()
        path = destination / name
        if not path.is_relative_to(destination) or path.resolve() != path or _file_sha256(path) != expected:
            raise CadError("publication_incomplete", "CAD artifact differs from the published version.")
    if result.get("role") == "rigid" and result["source"].get("feature_ids"):
        pin = proof.parent / f"rigid-{operation}.json"
        _plain_path(pin, directory=False, may_be_missing=True)
        if pin.exists():
            if json.loads(pin.read_bytes())["sha256"] != digest:
                raise CadError("publication_incomplete", "Rigid CAD pin does not match.")
        elif repair:
            check_cad_wait()
            save_state(pin, {"sha256": digest})
        else:
            raise CadError("publication_incomplete", "Rigid CAD pin pending. Retry with the same operation ID.")
    return result


def _publish(root, stage, destination, operation, key, arguments, result):
    import os
    from .storage import _storage_directory, save_state

    check_cad_wait()
    files = {}

    def fail_scan(error):
        raise error

    for directory, _, names in os.walk(stage, onerror=fail_scan):
        for filename in names:
            path = Path(directory) / filename
            check_cad_wait()
            name = path.relative_to(stage).as_posix()
            files[name] = _file_sha256(path) if path.suffix not in (".npz", ".msh") else result["sha256"]
    if not files:
        raise CadError("publication_incomplete", "Empty CAD publication.")
    raw = json.dumps({"arguments": arguments, "result": result, "publication_key": key}, allow_nan=False)
    (stage / "receipt.json").write_text(raw, "utf-8")
    digest = sha256(raw.encode()).hexdigest()
    check_cad_wait()
    _storage_directory(root)
    # Different contenders never overwrite one another's evidence.
    save_state(_proof_path(root, operation, digest), {
        "destination": destination.relative_to(root).as_posix(), "sha256": digest, "files": files,
    })
    check_cad_wait()
    import errno
    import time
    from .storage import _CAD_RETRY_DELAYS_S, _is_transient_cad_io

    for attempt in range(len(_CAD_RETRY_DELAYS_S) + 1):
        check_cad_wait()
        try:
            stage.rename(destination)
            break
        except OSError as error:
            if isinstance(error, FileExistsError) or error.errno == errno.ENOTEMPTY:
                saved = _published(root, destination, operation, key, repair=True, arguments=arguments)
                if saved is not None:
                    return saved
            if not _is_transient_cad_io(error) or attempt == len(_CAD_RETRY_DELAYS_S):
                raise
            time.sleep(_CAD_RETRY_DELAYS_S[attempt])
    if result.get("role") == "rigid" and result["source"].get("feature_ids"):
        try:
            save_state(_storage_directory(root) / f"rigid-{operation}.json", {"sha256": digest})
        except OSError as exc:
            raise CadError("publication_incomplete", "Rigid CAD pin pending. Retry with the same operation ID.",
                           {"operation_id": operation, "outcome": "unknown",
                            "io_error": getattr(exc, "winerror", None) or exc.errno}) from exc
    return result


def publication_receipt(root, request):
    """Reconcile without creating directories, opening shapes, or completing a pin."""
    if request["action"] in ("mesh_model", "discretize_model"):
        return _generate(root, request, receipt_only=True)
    if request["action"] == "prepare_solver_assets":
        operation = str(UUID(request["operation_id"]))
        request = dict(request, expected_revision=_asset_revision(request))
        return _published(root, root / "inputs" / f"cad-assets-{operation}", operation,
                          _publication_key(_asset_parameters(request)), legacy_key=_publication_key(request))
    return None


def _document_selection(shapes, info, shape_map):
    from .assembly_particles import WorldSelection, _solids

    measurements = []
    for f in info["parameters"].get("features", []):
        if f["kind"] == "brep" and "bounds_mm" in f:
            solids = list(_solids(shape_map[f["id"]]))
            if len(solids) == 1 and solids[0].Location().IsIdentity():
                measurements.append((solids[0], f))
    selection = WorldSelection(shapes, trusted=True, measurements=measurements)
    selection.solid_names = info.get("solid_names") or [info.get("leaf_shape_ids", ["solid"])[-1]] * len(selection.parts)
    return selection


def _reuse_octree(workspace, stage, key, pointer):
    try:
        previous = str(UUID(pointer.read_text("ascii")))
        folder = workspace / "models" / f"discretization-{previous}"
        result = _published(workspace, folder, previous, key)
    except (ValueError, OSError, CadError):
        return None
    if result:
        stage.mkdir()
        manifest = json.loads((folder / "manifest.json").read_bytes())
        for name in ("manifest.json", *manifest["artifact_identity"]):
            check_cad_wait()
            if Path(name).name != name or (folder / name).resolve() != folder / name:
                raise CadError("invalid_workspace_state", "Invalid octree artifact.")
            shutil.copyfile(folder / name, stage / name)
        result["manifest"] = "manifest.json"
    return result


def _clear_view_request(workspace: Path) -> None:
    from .storage import _plain_path

    directory = workspace / ".particraft" / "precision-cad"
    _plain_path(directory, directory=True, may_be_missing=True)
    (directory / "view-request.json").unlink(missing_ok=True)


def _generate(workspace: Path, request: dict, *, receipt_only=False):
    from .service import _write_cache, document_snapshot

    operation = str(UUID(request["operation_id"]))
    action = request["action"]
    spacing = finite_number(request.get("spacing_mm"), "spacing_mm")
    if spacing <= 0:
        raise CadError("invalid_parameter", "Spacing must be greater than zero.")
    per_axis = request.get("particles_per_axis")
    if per_axis is not None:
        per_axis = _particle_counts(per_axis)
    requested_revision = request.get("expected_revision")
    if type(requested_revision) is not int or requested_revision < 1:
        raise CadError("invalid_parameter", "A positive expected document revision is required.")
    document_id = str(UUID(request["document_id"]))
    arguments = {"action": action, "document_id": document_id, "revision": requested_revision,
                 "spacing_mm": spacing, "particles_per_axis": _particle_setting(per_axis) if per_axis else None}
    arguments.update({k: request[k] for k in ("shape_ids", "boundary", "fixed", "role") if k in request})
    options = None
    if request.get("grid_mode", "uniform") == "octree":
        from particraft_preprocessing.octree_preview import _parse_octree_max_level
        depth = _parse_octree_max_level(request.get("max_level"), 2)
        options = dict(grid_mode="octree", max_level=depth, refinement=request.get("refinement", []),
                       root_spacing_mm=request.get("root_spacing_mm") or spacing * (1 << depth),
                       octree_refinement=request.get("octree_refinement", "refinement" not in request))
        per_axis = per_axis or [2, 2, 2]
        arguments.update(options, particles_per_axis=_particle_setting(per_axis))
    elif request.get("grid_mode", "uniform") != "uniform":
        raise CadError("invalid_parameter", "Expected uniform or octree grid_mode.")
    output = workspace / "models"
    if not receipt_only:
        output.mkdir(exist_ok=True)
    if output.resolve() != output:
        raise CadError("invalid_parameter", "The models output directory must belong to the current workspace.")
    destination = output / f"discretization-{operation}"

    key = _publication_key(arguments)
    saved = _published(workspace, destination, operation, key, arguments=None if receipt_only else arguments)
    if receipt_only:
        return saved
    if saved is not None:
        _clear_view_request(workspace)
        return saved
    check_cad_wait()
    info, shape, shape_map = document_snapshot(workspace, document_id, requested_revision)
    check_cad_wait()
    if action == "mesh_model":
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib

        shape = _closed_union(shape)
        gen_box = Bnd_Box()
        BRepBndLib.Add_s(shape, gen_box)
    else:
        ids = request.get("shape_ids")
        if ids and any(i not in shape_map for i in ids):
            raise CadError("invalid_parameter", "Unknown shape_ids.")
        selection = _document_selection([shape_map[i] for i in ids] if ids else [shape], info, shape_map)
        if ids:
            selection.solid_names = [ids[i] for i in selection.source_indices]
        gen_box = selection.bounds
    if not gen_box.IsVoid():
        g_lo, g_hi = gen_box.CornerMin().Coord(), gen_box.CornerMax().Coord()
        _check_spacing_mm_unit_guard(spacing, max(float(g_hi[i] - g_lo[i]) for i in range(3)))
    source = {"provider": "particraft", "document_id": document_id, "revision": requested_revision}
    with TemporaryDirectory(prefix=".precision-cad-", dir=output) as temporary:
        stage = Path(temporary) / "dataset"
        pointer = workspace / ".particraft" / "cad" / f"octree-v4-{key}.ref"
        result = _reuse_octree(workspace, stage, key, pointer) if options else None
        if result is None:
            result = _mesh(stage, shape, spacing) if action == "mesh_model" else _discretize(
                stage, selection, spacing, per_axis, source, workspace, options, request)
        for property_name in ("manifest", "mesh_path"):
            if property_name in result:
                result[property_name] = (destination / result[property_name]).relative_to(workspace).as_posix()
        result["source"] = source
        published = _publish(workspace, stage, destination, operation, key, arguments, result)
        if options:
            try:
                _write_cache(pointer, operation.encode("ascii"))
            except OSError:
                pass
        _clear_view_request(workspace)
        return published


SOLVER_INPUT_DOCUMENT_ID = "__solver_input__"


def _resolve_preview_source(workspace: Path, request: dict):
    from .service import document_shape

    raw_doc_id = request.get("document_id")
    raw_manifest_path = request.get("manifest_path")
    if not isinstance(raw_manifest_path, str) or not raw_manifest_path.strip():
        raise CadError("invalid_parameter", "A manifest_path is required.")
    manifest_path = (workspace / raw_manifest_path).resolve()
    if raw_doc_id == SOLVER_INPUT_DOCUMENT_ID:
        disc_dir = (workspace / "discretization").resolve()
        if (
            not disc_dir.is_dir()
            or not manifest_path.is_relative_to(disc_dir)
            or manifest_path.name != "manifest.json"
            or manifest_path.parent.parent != disc_dir
            or not manifest_path.parent.name.startswith("input-")
        ):
            raise CadError(
                "invalid_parameter",
                "The preview must refer to a saved solver input discretization from this workspace.",
            )
        from particraft_preprocessing import preview_cache
        try:
            manifest = json.loads(manifest_path.read_bytes())
            if manifest.get("role") != "solver_input_preview" and manifest.get("dataset_role") != "solver_input_preview":
                raise ValueError(preview_cache.INVALID)
            preview_cache.check_display(workspace, manifest_path, manifest)
        except preview_cache.CACHE_ERRORS as exc:
            raise CadError("invalid_parameter", preview_cache.INVALID) from exc
        return ("manifest", manifest_path, manifest)

    identity = str(UUID(raw_doc_id))
    revision = request.get("expected_revision")
    if type(revision) is not int or revision < 1:
        raise CadError("invalid_parameter", "A positive expected document revision is required.")
    document_shape(workspace, identity, revision)
    inputs_dir = (workspace / "inputs").resolve()
    if (
        inputs_dir.is_dir()
        and manifest_path.is_relative_to(inputs_dir)
        and manifest_path.name == "receipt.json"
        and manifest_path.parent.parent == inputs_dir
        and manifest_path.parent.name.startswith(("cad-assets-", "solver-assets-"))
    ):
        return ("cad_assets", manifest_path, (identity, revision))

    models = workspace / "models"
    if (
        models.resolve() != models
        or not manifest_path.is_relative_to(models)
        or manifest_path.name != "manifest.json"
        or manifest_path.parent.parent != models
        or not manifest_path.parent.name.startswith("discretization-")
    ):
        raise CadError("invalid_parameter", "The preview must refer to a saved discretization from this workspace.")
    manifest = json.loads(manifest_path.read_text("utf-8"))
    if manifest["source"] != {"provider": "particraft", "document_id": identity, "revision": revision}:
        raise CadError("revision_conflict", "The discretization belongs to a different document or revision.")
    return ("manifest", manifest_path, manifest)


def _manifest_array(manifest_path: Path, name: str):
    import numpy as np

    path = (manifest_path.parent / name).resolve()
    if path.parent != manifest_path.parent or path.suffix != ".npy":
        raise CadError("invalid_parameter", "A discretization artifact points outside its saved folder.")
    return np.load(path, mmap_mode="r", allow_pickle=False)


def _infer_grid_kind(grid_meta: dict, axis_arrays: dict) -> str:
    import numpy as np

    raw_kind = str(grid_meta.get("kind") or "").strip().lower()
    if raw_kind in ("octree", "orthogonal", "rectilinear", "uniform"):
        return "orthogonal" if raw_kind == "rectilinear" else raw_kind
    for lines in axis_arrays.values():
        if len(lines) >= 3:
            diffs = np.diff(lines)
            if not np.allclose(diffs, diffs[0], rtol=1e-4, atol=1e-9):
                return "orthogonal"
    return "uniform"


def _compute_bounds_mm_from_axes(axis_arrays: dict) -> list[list[float]] | None:
    if all(len(axis_arrays.get(a, ())) >= 2 for a in "xyz"):
        return [
            [float(axis_arrays[a][0]) * 1000.0 for a in "xyz"],
            [float(axis_arrays[a][-1]) * 1000.0 for a in "xyz"],
        ]
    return None


_CAD_ASSETS_LARGE_COORD_THRESHOLD_MM = 1e7


def _particle_positions(path: Path):
    import numpy as np

    with np.load(path, allow_pickle=False) as data:
        points = np.ascontiguousarray(data["positions"], dtype=np.float64)
        if points.ndim != 2 or points.shape[1] != 3 or not len(points):
            raise ValueError("Invalid particle data")
        if "domain_origin_m" in data.files:
            origin = np.asarray(data["domain_origin_m"], dtype=np.float64).reshape(1, 3)
            if not np.all(np.isfinite(origin)):
                raise ValueError("Invalid particle origin")
            if np.any(origin != 0.0):
                points += origin
        return points


def _cad_assets_origin_offset_m(bounds_mm) -> list[float]:
    import numpy as np

    if (
        isinstance(bounds_mm, list)
        and len(bounds_mm) == 2
        and len(bounds_mm[0]) == 3
        and len(bounds_mm[1]) == 3
    ):
        lo_mm = np.asarray(bounds_mm[0], dtype=np.float64)
        hi_mm = np.asarray(bounds_mm[1], dtype=np.float64)
        if np.all(np.isfinite(lo_mm)) and np.all(np.isfinite(hi_mm)):
            if float(max(np.max(np.abs(lo_mm)), np.max(np.abs(hi_mm)))) > _CAD_ASSETS_LARGE_COORD_THRESHOLD_MM:
                off = np.round(0.5 * (lo_mm + hi_mm) / 1000.0)
                return [float(off[0]), float(off[1]), float(off[2])]
            return [0.0, 0.0, 0.0]
    return [0.0, 0.0, 0.0]


def _particle_summary(points):
    bounds = (*[float(col.min()) for col in points.T], *[float(col.max()) for col in points.T])
    if not all(math.isfinite(v) for v in bounds):
        raise ValueError("Invalid particle coordinates")
    return len(points), bounds


@lru_cache(maxsize=256)
def _validated_particle_summary(path: Path, inode: int, size: int, mtime_ns: int):
    # Include the NPZ domain origin before reduction. Retain only the count and six SI bounds.
    return _particle_summary(_particle_positions(path))


def _collect_cad_asset_phases(receipt: Path, identity: str, revision: int, *, load_positions: bool,
                              phase: str = "all"):
    phases_out: dict[str, dict] = {}
    bounds_lo: list[float] | None = None
    bounds_hi: list[float] | None = None
    inputs_dir = receipt.parent.parent
    selected = {}
    for folder in [*inputs_dir.glob("cad-assets-*"), *inputs_dir.glob("solver-assets-*")]:
        rec_file = folder / "receipt.json"
        npz_file = folder / "initial_particles.npz"
        try:
            if not rec_file.is_file() or rec_file.resolve() != rec_file:
                continue
            res = json.loads(rec_file.read_bytes())["result"]
            src = res["source"]
            if (res.get("representation") != "particle_distribution_npz"
                    or src.get("document_id") != identity or src.get("revision") != revision
                    or ("asset_path" in res and inputs_dir.parent / res["asset_path"] != npz_file)):
                continue
            p_key = "fluid" if res.get("role") == "fluid" else "solid"
            rank = (rec_file == receipt, rec_file.stat().st_mtime_ns, folder.name)
            if p_key not in selected or rank > selected[p_key][0]:
                selected[p_key] = (rank, res, npz_file)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    if not any(rank[0] for rank, _, _ in selected.values()):
        raise CadError("invalid_parameter", "The selected particle receipt is unavailable or does not match this revision.")
    for p_key, (rank, res, npz_file) in selected.items():
        requested = phase in ("all", p_key)
        try:
            if not npz_file.is_file() or npz_file.resolve() != npz_file:
                raise ValueError("Unavailable particle data")
            if load_positions and requested:
                points = _particle_positions(npz_file)
                count, particle_bounds = _particle_summary(points)
                phases_out[p_key] = {"positions_m": points, "total_particles": count}
            else:
                stat = npz_file.stat()
                count, particle_bounds = _validated_particle_summary(npz_file, stat.st_ino, stat.st_size, stat.st_mtime_ns)
                phases_out[p_key] = {"total_particles": count}
        except Exception as exc:
            if requested:
                raise CadError("invalid_parameter", f"The {p_key} particle asset is invalid: {npz_file.parent.name}") from exc
            continue
        # Older receipts omit world_bounds_m. Include *all* phases even for a single-phase layer.
        wb = res.get("world_bounds_m")
        try:
            bounds = tuple(float(v) for v in wb) if isinstance(wb, list) and len(wb) == 6 else particle_bounds
        except (ValueError, TypeError, OverflowError):
            bounds = particle_bounds
        if not all(math.isfinite(v) for v in bounds) or any(bounds[i] > bounds[i + 3] for i in range(3)):
            bounds = particle_bounds
        lo_cand = [v * 1000.0 for v in bounds[:3]]
        hi_cand = [v * 1000.0 for v in bounds[3:]]
        if bounds_lo is None or bounds_hi is None:
            bounds_lo, bounds_hi = lo_cand, hi_cand
        else:
            bounds_lo = [min(bounds_lo[i], lo_cand[i]) for i in range(3)]
            bounds_hi = [max(bounds_hi[i], hi_cand[i]) for i in range(3)]
    bounds_mm = [bounds_lo, bounds_hi] if (bounds_lo is not None and bounds_hi is not None) else None
    return phases_out, bounds_mm


def _extract_manifest_phase_counts(manifest_path: Path, manifest: dict) -> tuple[int, dict[str, dict]]:
    particle_meta = manifest.get("particles")
    phases_meta_only: dict[str, dict] = {}
    manifest_phases = manifest.get("phases")
    if isinstance(manifest_phases, dict):
        for raw_key, target_key in (("solid", "solid"), ("fluid", "fluid"), ("water", "fluid")):
            entry = manifest_phases.get(raw_key)
            if not isinstance(entry, dict) or not entry.get("positions"):
                continue
            cnt = entry.get("count")
            if not isinstance(cnt, int) or cnt < 0:
                cnt = int(len(_manifest_array(manifest_path, entry["positions"])))
            if cnt > 0:
                item: dict = {"total_particles": int(cnt)}
                if isinstance(entry.get("label"), str) and entry["label"]:
                    item["label"] = entry["label"]
                phases_meta_only[target_key] = item
    elif isinstance(particle_meta, dict):
        solid_cnt = particle_meta.get("solid_particle_count")
        fluid_cnt = particle_meta.get("fluid_particle_count")
        if isinstance(solid_cnt, int) or isinstance(fluid_cnt, int):
            if isinstance(solid_cnt, int) and solid_cnt > 0:
                phases_meta_only["solid"] = {"total_particles": int(solid_cnt)}
            if isinstance(fluid_cnt, int) and fluid_cnt > 0:
                phases_meta_only["fluid"] = {"total_particles": int(fluid_cnt)}
        elif isinstance(particle_meta.get("phase_sets"), list):
            for entry in particle_meta["phase_sets"]:
                if not isinstance(entry, dict):
                    continue
                raw_p = entry.get("phase")
                if raw_p in ("fluid", "water"):
                    phase_name = "fluid"
                elif raw_p == "solid":
                    phase_name = "solid"
                else:
                    phase_name = None
                cnt = entry.get("true_count") if isinstance(entry.get("true_count"), int) else entry.get("count")
                if phase_name and isinstance(cnt, int) and cnt > 0:
                    phases_meta_only[phase_name] = {"total_particles": int(cnt)}
        elif particle_meta.get("phase_ids") and particle_meta.get("positions"):
            phase_ids = _manifest_array(manifest_path, particle_meta["phase_ids"])
            solid_n = int((phase_ids == 0).sum())
            fluid_n = int((phase_ids == 1).sum())
            if solid_n > 0:
                phases_meta_only["solid"] = {"total_particles": solid_n}
            if fluid_n > 0:
                phases_meta_only["fluid"] = {"total_particles": fluid_n}

    total = 0
    if isinstance(particle_meta, dict):
        mcnt = particle_meta.get("count")
        if isinstance(mcnt, int) and mcnt >= 0:
            total = int(mcnt)
        elif particle_meta.get("positions"):
            total = int(len(_manifest_array(manifest_path, particle_meta["positions"])))
    if total == 0 and phases_meta_only:
        total = sum(int(item["total_particles"]) for item in phases_meta_only.values())
    return total, phases_meta_only


def _extract_manifest_rigids_meta(manifest: dict, rigid_fields: dict) -> list[dict]:
    manifest_rigids = manifest.get("rigids")
    if not isinstance(manifest_rigids, list):
        return []
    rigids_meta: list[dict] = []
    for idx, r_item in enumerate(manifest_rigids):
        if not isinstance(r_item, dict):
            continue
        if not isinstance(r_item.get("vertices"), str) or not isinstance(r_item.get("triangles"), str):
            continue
        meta_item: dict = {
            **rigid_fields.get(r_item["vertices"], {}),
            "id": str(r_item.get("id") or f"rigid_{idx + 1}"),
            "label": str(r_item.get("label") or r_item.get("id") or f"刚体 {idx + 1}"),
        }
        if isinstance(r_item.get("triangle_count"), int):
            meta_item["triangle_count"] = int(r_item["triangle_count"])
        rigids_meta.append(meta_item)
    return rigids_meta


def _preview(workspace: Path, request: dict):
    import numpy as np

    metadata_only = bool(request.get("metadata_only", False))
    raw_max_points = request.get("max_points")
    max_points: int | None = None
    if raw_max_points is not None:
        if type(raw_max_points) is not int or raw_max_points < 1:
            raise CadError("invalid_parameter", "max_points must be a positive integer.")
        max_points = raw_max_points

    source_kind, source_path, source_data = _resolve_preview_source(workspace, request)
    if source_kind == "cad_assets":
        identity, revision = source_data
        phases_raw, bounds_mm = _collect_cad_asset_phases(
            source_path, identity, revision, load_positions=not metadata_only
        )
        origin_offset_m = _cad_assets_origin_offset_m(bounds_mm)
        total_all = sum(int(item["total_particles"]) for item in phases_raw.values())
        if metadata_only:
            payload: dict = {
                "unit": "mm",
                "metadata_only": True,
                "origin_offset_m": origin_offset_m,
                "grid_kind": "uniform",
                "bounds_mm": bounds_mm,
                "axes_mm": {"x": [], "y": [], "z": []},
                "cell_count": 0,
                "leaf_count": 0,
                "octree_max_level": 0,
                "total_particles": total_all,
                "phases": phases_raw,
                "boundary_ports": [],
                "rigids_meta": [],
            }
            return {"preview": payload}

        phases_preview: dict[str, dict] = {}
        all_chunks: list[np.ndarray] = []
        for p_key, p_info in phases_raw.items():
            pts_m = p_info["positions_m"]
            sampled_pts_m, step = _uniform_sample_points(pts_m, max_points)
            all_chunks.append(sampled_pts_m)
            phases_preview[p_key] = {
                "particles_mm": (np.asarray(sampled_pts_m, dtype=np.float64) * 1000.0).tolist(),
                "total_particles": int(p_info["total_particles"]),
                "particle_stride": step,
            }
        if all_chunks:
            combined_arr = np.concatenate(all_chunks, axis=0) if len(all_chunks) > 1 else all_chunks[0]
            sampled_all, all_stride = _uniform_sample_points(combined_arr, max_points)
            combined_mm = (np.asarray(sampled_all, dtype=np.float64) * 1000.0).tolist()
        else:
            combined_mm = []
            all_stride = 1
        return {
            "preview": {
                "unit": "mm",
                "origin_offset_m": origin_offset_m,
                "grid_kind": "uniform",
                "bounds_mm": bounds_mm,
                "axes_mm": {"x": [], "y": [], "z": []},
                "particles_mm": combined_mm,
                "total_particles": total_all,
                "particle_stride": all_stride,
                **({"phases": phases_preview} if phases_preview else {}),
            }
        }

    manifest_path = source_path
    manifest = source_data
    grid_meta = manifest["grid"]
    axes = {}
    axis_arrays = {}
    for axis in "xyz":
        lines = np.asarray(_manifest_array(manifest_path, grid_meta["axes"][axis]), dtype=np.float64)
        axis_arrays[axis] = lines
        axes[axis] = (lines * 1000.0).tolist()

    grid_kind = _infer_grid_kind(grid_meta, axis_arrays)
    bounds_mm = _compute_bounds_mm_from_axes(axis_arrays)
    if isinstance(grid_meta.get("cell_count"), int):
        cell_count = int(grid_meta["cell_count"])
    else:
        cell_count = int(max(len(axis_arrays["x"]) - 1, 0) * max(len(axis_arrays["y"]) - 1, 0) * max(len(axis_arrays["z"]) - 1, 0))
    leaf_count = int(grid_meta["leaf_count"]) if isinstance(grid_meta.get("leaf_count"), int) else cell_count
    octree_max_level = int(grid_meta.get("max_level", 0)) if grid_kind == "octree" else 0
    topology_digest = grid_meta.get("topology_digest")
    rigid_fields = verified_rigid_fields(workspace, manifest_path, manifest)
    rigids_meta = _extract_manifest_rigids_meta(manifest, rigid_fields)
    manifest_ports = manifest.get("boundary_ports")
    from particraft_preprocessing import preview_cache
    notices = preview_cache.seed_warnings(manifest) if manifest.get("preview_binding") else []

    if metadata_only:
        total_particles, phases_meta_only = _extract_manifest_phase_counts(manifest_path, manifest)
        preview_meta: dict = {
            "unit": "mm",
            "metadata_only": True,
            "origin_offset_m": manifest.get("origin_offset_m", [0., 0., 0.]),
            "grid_kind": grid_kind,
            "bounds_mm": bounds_mm,
            "axes_mm": axes,
            "cell_count": cell_count,
            "leaf_count": leaf_count,
            "octree_max_level": octree_max_level,
            "total_particles": total_particles,
            "phases": phases_meta_only,
            "boundary_ports": manifest_ports if isinstance(manifest_ports, list) else [],
            "rigids_meta": rigids_meta,
        }
        if isinstance(topology_digest, str) and topology_digest:
            preview_meta["topology_digest"] = topology_digest
        if manifest.get("cad_diagnostics") and manifest.get("role") == "solver_input_preview":
            preview_meta["cad_diagnostics"] = manifest["cad_diagnostics"]
        if notices:
            preview_meta["warnings"] = notices
        return {"preview": preview_meta}

    octree_edges_mm = None
    octree_total_edges = 0
    octree_displayed_edges = 0
    if grid_kind == "octree":
        pts_m = None
        edges_idx = None
        pts_ref = grid_meta.get("points") or grid_meta.get("octree_points")
        edges_ref = grid_meta.get("edges") or grid_meta.get("octree_edges")
        leaf_lo_ref = grid_meta.get("leaf_lower") or grid_meta.get("octree_leaf_lower")
        leaf_sz_ref = grid_meta.get("leaf_size") or grid_meta.get("octree_leaf_size")
        if pts_ref and edges_ref:
            pts_m = np.asarray(_manifest_array(manifest_path, pts_ref), dtype=np.float64)
            edges_idx = np.asarray(_manifest_array(manifest_path, edges_ref), dtype=np.int64)
            octree_total_edges = int(
                grid_meta.get("total_wireframe_edges")
                or (manifest.get("preview") or {}).get("grid_total_edge_count")
                or len(edges_idx)
            )
        elif leaf_lo_ref and leaf_sz_ref:
            from particraft_preprocessing.octree_preview import octree_leaf_wireframe

            leaf_lo = np.asarray(_manifest_array(manifest_path, leaf_lo_ref), dtype=np.float64)
            leaf_sz = np.asarray(_manifest_array(manifest_path, leaf_sz_ref), dtype=np.float64)
            pts_f32, edges_i32, octree_total_edges = octree_leaf_wireframe(
                leaf_lo, leaf_sz, max_edges=None
            )
            pts_m = np.asarray(pts_f32, dtype=np.float64)
            edges_idx = np.asarray(edges_i32, dtype=np.int64)
        if pts_m is not None and edges_idx is not None and len(edges_idx) > 0:
            octree_displayed_edges = int(len(edges_idx))
            octree_edges_mm = (pts_m[edges_idx] * 1000.0).reshape(-1).tolist()

    particle_meta = manifest.get("particles")
    positions, total, stride = [], 0, 1
    if particle_meta:
        points = _manifest_array(manifest_path, particle_meta["positions"])
        stored_total = int(len(points))
        manifest_count = particle_meta.get("count")
        total = manifest_count if isinstance(manifest_count, int) and manifest_count >= stored_total else stored_total
        if stored_total:
            sampled_pts, step = _uniform_sample_points(points, max_points)
            stride = step if max_points is not None else 1
            positions = (np.asarray(sampled_pts, dtype=np.float64) * 1000.0).tolist()
        else:
            stride = 1
            positions = []

    def sample_points(points_arr):
        count = int(len(points_arr))
        if count:
            sampled_arr, step = _uniform_sample_points(points_arr, max_points)
            pts_mm = (np.asarray(sampled_arr, dtype=np.float64) * 1000.0).tolist()
        else:
            step = 1
            pts_mm = []
        return {
            "particles_mm": pts_mm,
            "total_particles": count,
            "particle_stride": step,
        }

    phases_preview = {}
    manifest_phases = manifest.get("phases")
    if isinstance(manifest_phases, dict):
        for raw_key, target_key in (("solid", "solid"), ("fluid", "fluid"), ("water", "fluid")):
            entry = manifest_phases.get(raw_key)
            if not isinstance(entry, dict) or not entry.get("positions"):
                continue
            pts = _manifest_array(manifest_path, entry["positions"])
            sampled = sample_points(pts)
            if isinstance(entry.get("label"), str) and entry["label"]:
                sampled["label"] = entry["label"]
            phases_preview[target_key] = sampled
    elif isinstance(particle_meta, dict) and particle_meta.get("phase_ids"):
        pts = _manifest_array(manifest_path, particle_meta["positions"])
        phase_ids = _manifest_array(manifest_path, particle_meta["phase_ids"])
        if len(phase_ids) == len(pts):
            solid_pts = pts[phase_ids == 0]
            fluid_pts = pts[phase_ids == 1]
            if len(solid_pts):
                sampled_solid = sample_points(solid_pts)
                true_solid = particle_meta.get("solid_particle_count")
                if isinstance(true_solid, int) and true_solid > 0:
                    sampled_solid["total_particles"] = true_solid
                phases_preview["solid"] = sampled_solid
            if len(fluid_pts):
                sampled_fluid = sample_points(fluid_pts)
                true_fluid = particle_meta.get("fluid_particle_count")
                if isinstance(true_fluid, int) and true_fluid > 0:
                    sampled_fluid["total_particles"] = true_fluid
                phases_preview["fluid"] = sampled_fluid
    elif isinstance(particle_meta, dict) and isinstance(particle_meta.get("phase_sets"), list):
        pts = _manifest_array(manifest_path, particle_meta["positions"])
        for entry in particle_meta["phase_sets"]:
            if not isinstance(entry, dict):
                continue
            raw_p = entry.get("phase")
            if raw_p in ("fluid", "water"):
                phase_name = "fluid"
            elif raw_p == "solid":
                phase_name = "solid"
            else:
                phase_name = None
            start = entry.get("start")
            cnt = entry.get("count")
            if phase_name and isinstance(start, int) and isinstance(cnt, int) and cnt > 0:
                slice_pts = pts[start:start + cnt]
                if len(slice_pts):
                    sampled = sample_points(slice_pts)
                    if isinstance(entry.get("true_count"), int) and entry["true_count"] > 0:
                        sampled["total_particles"] = entry["true_count"]
                    phases_preview[phase_name] = sampled

    if not positions and phases_preview:
        combined = []
        for phase_data in phases_preview.values():
            combined.extend(phase_data["particles_mm"])
        total = sum(phase_data["total_particles"] for phase_data in phases_preview.values())
        if combined:
            sampled_comb, step_comb = _uniform_sample_points(
                np.asarray(combined, dtype=np.float64),
                max_points,
            )
            stride = step_comb
            positions = sampled_comb.tolist()
        else:
            stride = 1
            positions = []

    preview_payload = {
        "unit": "mm",
        "origin_offset_m": manifest.get("origin_offset_m", [0., 0., 0.]),
        "grid_kind": grid_kind,
        "bounds_mm": bounds_mm,
        "axes_mm": axes,
        "particles_mm": positions,
        "total_particles": total,
        "sampled_particles": len(positions),
        "particle_stride": stride,
        "cell_count": cell_count,
        "leaf_count": leaf_count,
        "octree_max_level": octree_max_level,
        "rigids_meta": rigids_meta,
    }
    if isinstance(topology_digest, str) and topology_digest:
        preview_payload["topology_digest"] = topology_digest
    if manifest.get("cad_diagnostics") and manifest.get("role") == "solver_input_preview":
        preview_payload["cad_diagnostics"] = manifest["cad_diagnostics"]
    if notices:
        preview_payload["warnings"] = notices
    if octree_edges_mm is not None:
        preview_payload["grid_edges_mm"] = octree_edges_mm
        preview_payload["grid_total_edges"] = octree_total_edges
        preview_payload["grid_displayed_edges"] = octree_displayed_edges
    if phases_preview:
        preview_payload["phases"] = phases_preview
    manifest_rigids = manifest.get("rigids")
    if isinstance(manifest_rigids, list) and manifest_rigids:
        rigids_out = []
        for idx, r_item in enumerate(manifest_rigids):
            if not isinstance(r_item, dict):
                continue
            v_ref = r_item.get("vertices")
            t_ref = r_item.get("triangles")
            if not isinstance(v_ref, str) or not isinstance(t_ref, str):
                continue
            try:
                verts_m = np.asarray(_manifest_array(manifest_path, v_ref), dtype=np.float64)
                tris_i = np.asarray(_manifest_array(manifest_path, t_ref), dtype=np.int64)
                if verts_m.ndim == 2 and verts_m.shape[1] == 3 and tris_i.ndim == 2 and tris_i.shape[1] == 3 and len(tris_i):
                    rigids_out.append({
                        **rigid_fields.get(v_ref, {}),
                        "id": str(r_item.get("id") or f"rigid_{idx + 1}"),
                        "label": str(r_item.get("label") or r_item.get("id") or f"刚体 {idx + 1}"),
                        "vertices_mm": (verts_m * 1000.0).reshape(-1).tolist(),
                        "triangles": tris_i.reshape(-1).tolist(),
                    })
            except Exception:
                continue
        if rigids_out:
            preview_payload["rigids"] = rigids_out
    if isinstance(manifest_ports, list):
        preview_payload["boundary_ports"] = manifest_ports
    return {"preview": preview_payload}


def _check_layer_budget(required_bytes: int, limit: int) -> None:
    if required_bytes > limit:
        raise CadError(
            "result_too_large",
            "Discretization binary layer exceeds packet byte budget.",
            {"required_bytes": int(required_bytes), "budget_bytes": int(limit)},
        )


def load_discretization_layer_binary(workspace: str | Path, request: dict, *, parts: bool = False):
    """Load 100% full-fidelity discretization layer ('grid' | 'particles' | 'rigids') as MPB1 aligned buffers."""
    import numpy as np
    from particraft_preprocessing.octree_preview import (
        octree_leaf_boxes_digest,
        pack_axes_leaf_boxes_f32,
        pack_octree_leaf_boxes_f32,
    )

    workspace_path = Path(workspace).resolve()
    layer = str(request.get("layer") or "").strip().lower()
    if layer not in ("grid", "particles", "rigids"):
        raise CadError("invalid_parameter", "layer must be one of 'grid', 'particles', or 'rigids'.")

    limit = MAX_DISCRETIZATION_PACKET_BYTES
    if "max_packet_bytes" in request and request["max_packet_bytes"] is not None:
        raw_limit = request["max_packet_bytes"]
        if type(raw_limit) is not int or raw_limit < 1:
            raise CadError("invalid_parameter", "max_packet_bytes must be a positive integer.")
        limit = min(limit, raw_limit)

    source_kind, source_path, source_data = _resolve_preview_source(workspace_path, request)
    chunks: list[memoryview] = []
    byte_offset = 0

    def _pack_view(arr, dtype_str: str, shape: list[int], unit: str | None = None) -> dict:
        nonlocal byte_offset
        pad = (4 - (byte_offset % 4)) % 4
        if pad:
            chunks.append(memoryview(b"\x00" * pad))
            byte_offset += pad
        contiguous_arr = np.ascontiguousarray(arr, dtype=dtype_str)
        raw = memoryview(contiguous_arr.reshape(-1)).cast("B")
        off = byte_offset
        nbytes = len(raw)
        byte_offset += nbytes
        _check_layer_budget(12 + byte_offset, limit)
        chunks.append(raw)
        view: dict = {
            "offset": off,
            "length": int(contiguous_arr.size),
            "nbytes": nbytes,
            "dtype": dtype_str,
            "shape": [int(d) for d in shape],
        }
        if unit is not None:
            view["unit"] = unit
        return view

    result: dict
    if layer == "grid":
        if source_kind == "cad_assets":
            empty_boxes = np.empty((0, 6), dtype="<f4")
            view = _pack_view(empty_boxes, "<f4", [0, 6], unit="m")
            result = {
                "layer": "grid",
                "grid_kind": "uniform",
                "leaf_count": 0,
                "cell_count": 0,
                "octree_max_level": 0,
                "bounds_mm": None,
                "axes_mm": {"x": [], "y": [], "z": []},
                "topology_digest": octree_leaf_boxes_digest(empty_boxes),
                "unit": "m",
                "leaf_boxes_binary_view": view,
            }
        else:
            manifest_path = source_path
            manifest = source_data
            grid_meta = manifest["grid"]
            axis_arrays = {}
            axes_mm = {}
            for axis in "xyz":
                lines = np.asarray(_manifest_array(manifest_path, grid_meta["axes"][axis]), dtype=np.float64)
                axis_arrays[axis] = lines
                axes_mm[axis] = (lines * 1000.0).tolist()
            grid_kind = _infer_grid_kind(grid_meta, axis_arrays)
            bounds_mm = _compute_bounds_mm_from_axes(axis_arrays)
            octree_max_level = int(grid_meta.get("max_level", 0)) if grid_kind == "octree" else 0
            leaf_lo_ref = grid_meta.get("leaf_lower") or grid_meta.get("octree_leaf_lower")
            leaf_sz_ref = grid_meta.get("leaf_size") or grid_meta.get("octree_leaf_size")
            if grid_kind == "octree" and leaf_lo_ref and leaf_sz_ref:
                leaf_lo = _manifest_array(manifest_path, leaf_lo_ref)
                leaf_sz = _manifest_array(manifest_path, leaf_sz_ref)
                _check_layer_budget(12 + int(len(leaf_lo)) * 6 * 4, limit)
                leaf_boxes_m = pack_octree_leaf_boxes_f32(leaf_lo, leaf_sz)
            else:
                n_cells = (
                    max(len(axis_arrays["x"]) - 1, 0)
                    * max(len(axis_arrays["y"]) - 1, 0)
                    * max(len(axis_arrays["z"]) - 1, 0)
                )
                _check_layer_budget(12 + n_cells * 6 * 4, limit)
                offset = manifest.get("origin_offset_m", [0., 0., 0.])
                leaf_boxes_m = pack_axes_leaf_boxes_f32(
                    *(axis_arrays[axis] - offset[i] for i, axis in enumerate("xyz"))
                )
            topo_digest = octree_leaf_boxes_digest(leaf_boxes_m)
            view = _pack_view(leaf_boxes_m, "<f4", [int(leaf_boxes_m.shape[0]), 6], unit="m")
            result = {
                "layer": "grid",
                "grid_kind": grid_kind,
                "leaf_count": int(leaf_boxes_m.shape[0]),
                "cell_count": int(leaf_boxes_m.shape[0]),
                "octree_max_level": octree_max_level,
                "bounds_mm": bounds_mm,
                "axes_mm": axes_mm,
                "topology_digest": topo_digest,
                "unit": "m",
                "leaf_boxes_binary_view": view,
            }
    elif layer == "particles":
        raw_phase = str(request.get("phase") or "all").strip().lower()
        if raw_phase == "water":
            phase = "fluid"
        else:
            phase = raw_phase
        if phase not in ("solid", "fluid", "all"):
            raise CadError("invalid_parameter", "phase must be 'solid', 'fluid', or 'all'.")

        solid_pts_m = np.empty((0, 3), dtype="<f4")
        fluid_pts_m = np.empty((0, 3), dtype="<f4")
        cad_assets_origin_offset_m: list[float] | None = None
        if source_kind == "cad_assets":
            identity, revision = source_data
            phases_raw, cad_bounds_mm = _collect_cad_asset_phases(
                source_path, identity, revision, load_positions=True, phase=phase
            )
            cad_assets_origin_offset_m = _cad_assets_origin_offset_m(cad_bounds_mm)
            has_offset = any(v != 0.0 for v in cad_assets_origin_offset_m)
            offset_arr = np.asarray(cad_assets_origin_offset_m, dtype=np.float64).reshape(1, 3) if has_offset else None
            if phase != "fluid" and "solid" in phases_raw:
                pts_s = np.asarray(phases_raw["solid"]["positions_m"], dtype=np.float64)
                if offset_arr is not None:
                    pts_s = pts_s - offset_arr
                solid_pts_m = np.ascontiguousarray(pts_s, dtype="<f4")
            if phase != "solid" and "fluid" in phases_raw:
                pts_f = np.asarray(phases_raw["fluid"]["positions_m"], dtype=np.float64)
                if offset_arr is not None:
                    pts_f = pts_f - offset_arr
                fluid_pts_m = np.ascontiguousarray(pts_f, dtype="<f4")
        else:
            manifest_path = source_path
            manifest = source_data
            manifest_phases = manifest.get("phases")
            particle_meta = manifest.get("particles")
            if isinstance(manifest_phases, dict):
                if isinstance(manifest_phases.get("solid"), dict) and manifest_phases["solid"].get("positions"):
                    solid_pts_m = np.ascontiguousarray(
                        _manifest_array(manifest_path, manifest_phases["solid"]["positions"]), dtype="<f4"
                    )
                fluid_entry = manifest_phases.get("fluid") or manifest_phases.get("water")
                if isinstance(fluid_entry, dict) and fluid_entry.get("positions"):
                    fluid_pts_m = np.ascontiguousarray(
                        _manifest_array(manifest_path, fluid_entry["positions"]), dtype="<f4"
                    )
            elif isinstance(particle_meta, dict) and particle_meta.get("positions"):
                all_pts = _manifest_array(manifest_path, particle_meta["positions"])
                if particle_meta.get("phase_ids"):
                    pids = np.asarray(_manifest_array(manifest_path, particle_meta["phase_ids"]), dtype=np.uint8)
                    if len(pids) == len(all_pts):
                        if phase in ("solid", "all"):
                            solid_pts_m = np.ascontiguousarray(all_pts[pids == 0], dtype="<f4")
                        if phase in ("fluid", "all"):
                            fluid_pts_m = np.ascontiguousarray(all_pts[pids == 1], dtype="<f4")
                    else:
                        solid_pts_m = np.ascontiguousarray(all_pts, dtype="<f4")
                elif isinstance(particle_meta.get("phase_sets"), list):
                    solid_chunks = []
                    fluid_chunks = []
                    for entry in particle_meta["phase_sets"]:
                        if not isinstance(entry, dict):
                            continue
                        start = entry.get("start")
                        cnt = entry.get("count")
                        if not (isinstance(start, int) and isinstance(cnt, int) and cnt > 0):
                            continue
                        p_name = entry.get("phase")
                        if p_name == "solid":
                            solid_chunks.append(np.asarray(all_pts[start:start + cnt], dtype="<f4"))
                        elif p_name in ("fluid", "water"):
                            fluid_chunks.append(np.asarray(all_pts[start:start + cnt], dtype="<f4"))
                    if solid_chunks:
                        solid_pts_m = np.ascontiguousarray(
                            np.concatenate(solid_chunks, axis=0) if len(solid_chunks) > 1 else solid_chunks[0],
                            dtype="<f4",
                        )
                    if fluid_chunks:
                        fluid_pts_m = np.ascontiguousarray(
                            np.concatenate(fluid_chunks, axis=0) if len(fluid_chunks) > 1 else fluid_chunks[0],
                            dtype="<f4",
                        )
                else:
                    solid_pts_m = np.ascontiguousarray(all_pts, dtype="<f4")

        phase_ids_u8 = None
        if phase == "solid":
            selected_pts = solid_pts_m
        elif phase == "fluid":
            selected_pts = fluid_pts_m
        else:
            if len(solid_pts_m) and len(fluid_pts_m):
                _check_layer_budget(12 + (len(solid_pts_m) + len(fluid_pts_m)) * 13, limit)
                selected_pts = np.ascontiguousarray(np.concatenate([solid_pts_m, fluid_pts_m], axis=0), dtype="<f4")
                phase_ids_u8 = np.concatenate([
                    np.zeros(len(solid_pts_m), dtype=np.uint8),
                    np.ones(len(fluid_pts_m), dtype=np.uint8),
                ])
            elif len(solid_pts_m):
                selected_pts = solid_pts_m
                phase_ids_u8 = np.zeros(len(solid_pts_m), dtype=np.uint8)
            elif len(fluid_pts_m):
                selected_pts = fluid_pts_m
                phase_ids_u8 = np.ones(len(fluid_pts_m), dtype=np.uint8)
            else:
                selected_pts = np.empty((0, 3), dtype="<f4")
                phase_ids_u8 = np.empty(0, dtype=np.uint8)

        pos_view = _pack_view(selected_pts, "<f4", [int(len(selected_pts)), 3], unit="m")
        result = {
            "layer": "particles",
            "phase": phase,
            "total_particles": int(len(selected_pts)),
            "unit": "m",
            "phase_counts": {
                key: phases_raw.get(key, {}).get("total_particles", 0) for key in ("solid", "fluid")
            } if source_kind == "cad_assets" else {
                "solid": int(len(solid_pts_m)),
                "fluid": int(len(fluid_pts_m)),
            },
            "positions_binary_view": pos_view,
        }
        if phase == "all" and phase_ids_u8 is not None:
            result["phase_ids_binary_view"] = _pack_view(phase_ids_u8, "|u1", [int(len(phase_ids_u8))])
    else:
        rigids_views: list[dict] = []
        if source_kind == "manifest":
            manifest_path = source_path
            manifest = source_data
            manifest_rigids = manifest.get("rigids")
            rigid_fields = verified_rigid_fields(workspace_path, manifest_path, manifest)
            if isinstance(manifest_rigids, list):
                for idx, r_item in enumerate(manifest_rigids):
                    if not isinstance(r_item, dict):
                        continue
                    v_ref = r_item.get("vertices")
                    t_ref = r_item.get("triangles")
                    if not isinstance(v_ref, str) or not isinstance(t_ref, str):
                        continue
                    verts_m = np.ascontiguousarray(_manifest_array(manifest_path, v_ref), dtype="<f4")
                    tris_u32 = np.ascontiguousarray(_manifest_array(manifest_path, t_ref), dtype="<u4")
                    if verts_m.ndim != 2 or verts_m.shape[1] != 3 or tris_u32.ndim != 2 or tris_u32.shape[1] != 3:
                        continue
                    if len(tris_u32) == 0:
                        continue
                    v_view = _pack_view(verts_m, "<f4", [int(verts_m.shape[0]), 3], unit="m")
                    t_view = _pack_view(tris_u32, "<u4", [int(tris_u32.shape[0]), 3])
                    rigids_views.append({
                        **rigid_fields.get(v_ref, {}),
                        "id": str(r_item.get("id") or f"rigid_{idx + 1}"),
                        "label": str(r_item.get("label") or r_item.get("id") or f"刚体 {idx + 1}"),
                        "vertex_count": int(verts_m.shape[0]),
                        "triangle_count": int(tris_u32.shape[0]),
                        "vertices_m": v_view,
                        "triangles": t_view,
                    })
        result = {
            "layer": "rigids",
            "unit": "m",
            "rigids_binary_views": rigids_views,
        }

    if layer in ("particles", "grid", "rigids"):
        if source_kind == "manifest" and "origin_offset_m" in source_data:
            result["origin_offset_m"] = source_data["origin_offset_m"]
        elif source_kind == "cad_assets":
            if layer == "particles" and cad_assets_origin_offset_m is not None:
                result["origin_offset_m"] = cad_assets_origin_offset_m
            else:
                identity, revision = source_data
                _, cad_bounds_mm = _collect_cad_asset_phases(source_path, identity, revision, load_positions=False)
                result["origin_offset_m"] = _cad_assets_origin_offset_m(cad_bounds_mm)
    meta_bytes = json.dumps(
        {"ok": True, "result": {"discretization_layer": result}},
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    _check_layer_budget(12 + len(meta_bytes) + byte_offset, limit)
    payload = chunks if parts else b"".join(bytes(c) for c in chunks)
    return result, payload


def published_datasets(workspace: Path, documents: dict, *, grid_request=None) -> list[dict]:
    """List current CAD products and individually committed input previews."""
    workspace = Path(workspace).resolve()
    latest = {}
    models = workspace / "models"
    if models.is_dir() and models.resolve() == models:
        for folder in models.glob("discretization-*"):
            try:
                if not folder.is_dir() or folder.resolve() != folder:
                    continue
                receipt = folder / "receipt.json"
                if receipt.resolve() != receipt or receipt.stat().st_size > 128 * 1024:
                    continue
                record = json.loads(receipt.read_text("utf-8"))
                result, arguments = record["result"], record["arguments"]
                identity, revision = arguments["document_id"], arguments["revision"]
                if type(revision) is not int or documents.get(identity, {}).get("head") != revision:
                    continue
                if grid_request and (arguments.get("spacing_mm") != grid_request["spacing_mm"]
                                     or arguments.get("shape_ids") != grid_request["feature_ids"]):
                    continue
                if result["source"] != {"provider": "particraft", "document_id": identity, "revision": revision}:
                    continue
                extra_fields = {}
                if arguments["action"] == "mesh_model":
                    kind, name, field, saved_field = "mesh", "model.msh", "mesh_path", "mesh_path"
                    counts = {"node_count": result["node_count"], "element_count": result["element_count"]}
                elif arguments["action"] == "discretize_model":
                    kind, name, field, saved_field = "discretization", "manifest.json", "manifest_path", "manifest"
                    counts = {"cell_count": result["grid"]["cell_count"],
                              "particle_count": result["particles"]["count"] if result.get("particles") else 0}
                    gk = result.get("grid", {}).get("kind")
                    if isinstance(gk, str) and gk:
                        extra_fields["grid_kind"] = gk
                    phases_meta = result.get("phases")
                    if isinstance(phases_meta, dict):
                        solid_count = phases_meta.get("solid", {}).get("count")
                        fluid_count = phases_meta.get("fluid", {}).get("count") or phases_meta.get("water", {}).get("count")
                        if type(solid_count) is int and solid_count >= 0:
                            counts["solid_particle_count"] = solid_count
                        if type(fluid_count) is int and fluid_count >= 0:
                            counts["fluid_particle_count"] = fluid_count
                        if counts["particle_count"] == 0 and (solid_count or fluid_count):
                            counts["particle_count"] = (solid_count or 0) + (fluid_count or 0)
                else:
                    continue
                entry = folder / name
                relative = entry.relative_to(workspace).as_posix()
                key = (identity, kind)
                version = (receipt.stat().st_mtime_ns, folder.name)
                if (latest.get(key, ((0, ""), None))[0] >= version
                        or not entry.is_file() or entry.resolve() != entry or result[saved_field] != relative
                        or any(type(value) is not int or value < 0 for value in counts.values())):
                    continue
                latest[key] = (version, {"kind": kind, "document_id": identity, "revision": revision,
                                         field: relative, **counts, **extra_fields})
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue

    if grid_request:
        return [item for _, item in latest.values() if item["kind"] == "discretization"]
    # Validation receipts publish immutable results. A direct file preview
    # has no validation and is listed only when explicitly requested.
    from particraft_preprocessing import preview_cache
    from .service import read_view_request

    request = read_view_request(workspace) or {}
    selected = request.get("manifest_path")
    candidates = {}
    try:
        state = json.loads((workspace / ".solver-integration/state.json").read_bytes())
        for vid, record in state.get("validations", {}).items():
            try:
                view = json.loads(preview_cache.receipt_path(workspace, vid).read_bytes())
                if not view.get("preview_algorithm_version"):
                    continue
                _, binding = preview_cache.frozen_source(workspace, vid, record, workspace_id=state.get("workspace_id"))
                _, manifest = preview_cache.committed(workspace, view, binding, full=False)
                candidates[view["manifest_path"]] = manifest
            except preview_cache.CACHE_ERRORS:
                continue
    except preview_cache.CACHE_ERRORS:
        pass
    if isinstance(selected, str) and selected and selected not in candidates:
        try:
            _, path, manifest = _resolve_preview_source(
                workspace, dict(document_id=SOLVER_INPUT_DOCUMENT_ID, manifest_path=selected))
            candidates[path.relative_to(workspace).as_posix()] = manifest
        except CadError:
            pass
        except preview_cache.CACHE_ERRORS:
            pass
    for relative, manifest in candidates.items():
        grid = manifest["grid"]
        particles = manifest.get("particles") or {}
        info = dict(kind="discretization", document_id=SOLVER_INPUT_DOCUMENT_ID, revision=0,
                    manifest_path=relative, validation_id=manifest["source"]["validation_id"],
                    cell_count=grid["cell_count"], particle_count=particles.get("count", 0))
        if grid.get("kind"):
            info["grid_kind"] = grid["kind"]
        for key in ("solid_particle_count", "fluid_particle_count"):
            if key in particles:
                info[key] = particles[key]
        latest[(SOLVER_INPUT_DOCUMENT_ID, relative)] = ((int(relative == selected), relative), info)

    inputs_dir = workspace / "inputs"
    if inputs_dir.is_dir() and inputs_dir.resolve() == inputs_dir:
        grouped_assets: dict[tuple[str, int], dict] = {}
        for folder in [*inputs_dir.glob("cad-assets-*"), *inputs_dir.glob("solver-assets-*")]:
            try:
                if not folder.is_dir() or folder.resolve() != folder:
                    continue
                receipt = folder / "receipt.json"
                npz_entry = folder / "initial_particles.npz"
                if not receipt.is_file() or not npz_entry.is_file():
                    continue
                if receipt.stat().st_size > 128 * 1024:
                    continue
                rec = json.loads(receipt.read_text("utf-8"))
                res = rec.get("result") or {}
                if res.get("representation") != "particle_distribution_npz":
                    continue
                src = res.get("source") or {}
                identity = src.get("document_id")
                revision = src.get("revision")
                if not isinstance(identity, str) or type(revision) is not int:
                    continue
                if documents.get(identity, {}).get("head") != revision:
                    continue
                p_cnt = res.get("particle_count")
                if type(p_cnt) is not int or p_cnt <= 0:
                    continue
                mtime = int(receipt.stat().st_mtime_ns)
                bucket = grouped_assets.setdefault(
                    (identity, revision),
                    {"mtime": mtime, "folder": folder.name, "receipt": receipt, "solid": 0, "fluid": 0},
                )
                if (mtime, folder.name) >= (bucket["mtime"], bucket["folder"]):
                    bucket["mtime"] = mtime
                    bucket["folder"] = folder.name
                    bucket["receipt"] = receipt
                phase = "fluid" if res.get("role") == "fluid" else "solid"
                if (mtime, folder.name) >= bucket.get(phase + "_version", (-1, "")):
                    bucket[phase + "_version"] = (mtime, folder.name)
                    bucket[phase] = p_cnt
            except Exception:
                continue
        for (identity, revision), bucket in grouped_assets.items():
            key = (identity, "discretization")
            version = (bucket["mtime"], bucket["folder"])
            if key in latest and latest[key][0] >= version:
                continue
            total_p = int(bucket["solid"] + bucket["fluid"])
            entry_dict = {
                "kind": "discretization",
                "document_id": identity,
                "revision": revision,
                "manifest_path": bucket["receipt"].relative_to(workspace).as_posix(),
                "cell_count": 0,
                "particle_count": total_p,
            }
            if bucket["solid"] > 0:
                entry_dict["solid_particle_count"] = int(bucket["solid"])
            if bucket["fluid"] > 0:
                entry_dict["fluid_particle_count"] = int(bucket["fluid"])
            latest[key] = (version, entry_dict)

    ordered = sorted(
        latest.values(),
        key=lambda item: (
            0 if item[1].get("kind") == "discretization" else 1,
            0 if (item[1].get("particle_count") or 0) > 0 else 1,
            -int(item[0][0]),
            item[0][1],
        ),
    )
    return [entry for _, entry in ordered]

def _build_rigid_face_groups(
    *,
    surf: dict,
    world_vertices,
    info: dict,
    selected_feature_dicts: list[dict],
    shape_map: dict,
) -> list[dict]:
    import numpy as np
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt
    from OCP.TopLoc import TopLoc_Location
    from .model import placement_transform
    from .parameters import bind_parameters, resolve_parameters

    verts = world_vertices
    tris = surf["triangles"]
    face_ids = surf["face_ids"]
    tri_pts = verts[tris]  # (T, 3, 3)
    cross_vec = np.cross(tri_pts[:, 1] - tri_pts[:, 0], tri_pts[:, 2] - tri_pts[:, 0])
    tri_areas = 0.5 * np.linalg.norm(cross_vec, axis=1)
    tri_normals = cross_vec / np.maximum(2.0 * tri_areas[:, None], 1e-30)
    tri_centroids = tri_pts.mean(axis=1)

    features_all = info.get("parameters", {}).get("features", []) if isinstance(info.get("parameters"), dict) else []
    feat_by_id = {f["id"]: f for f in features_all if isinstance(f, dict) and isinstance(f.get("id"), str)}
    resolved_vars = resolve_parameters(
        (info.get("parameters", {}).get("variables") if isinstance(info.get("parameters"), dict) else None) or {}
    )

    candidate_parts: list[tuple[str, str, object, tuple[float, float, float, float, float, float]]] = []

    def _add_part(part_id: str, part_label: str, part_shape: object) -> None:
        if part_shape is None:
            return
        try:
            box = Bnd_Box()
            BRepBndLib.AddOptimal_s(part_shape, box, False, False)
            cmin, cmax = box.CornerMin().Coord(), box.CornerMax().Coord()
            candidate_parts.append((
                part_id,
                part_label,
                part_shape,
                (cmin[0], cmin[1], cmin[2], cmax[0], cmax[1], cmax[2]),
            ))
        except Exception:
            pass

    def _collect_fuse_leaves(feat: dict) -> list[dict]:
        if feat.get("kind") == "boolean" and feat.get("operation") == "fuse":
            left_f = feat_by_id.get(feat.get("left"))
            right_f = feat_by_id.get(feat.get("right"))
            out: list[dict] = []
            if left_f is not None:
                out.extend(_collect_fuse_leaves(left_f))
            if right_f is not None:
                out.extend(_collect_fuse_leaves(right_f))
            if out:
                return out
        return [feat]

    if len(selected_feature_dicts) > 1:
        for feat in selected_feature_dicts:
            fid = feat["id"]
            _add_part(fid, str(feat.get("label") or fid), shape_map.get(fid))
    elif len(selected_feature_dicts) == 1:
        root_feat = selected_feature_dicts[0]
        if root_feat.get("kind") == "assembly" and isinstance(root_feat.get("instances"), list):
            for inst in root_feat["instances"]:
                if not isinstance(inst, dict):
                    continue
                inst_id = str(inst.get("id") or "")
                src_id = str(inst.get("source") or "")
                src_shape = shape_map.get(src_id)
                if not inst_id or src_shape is None:
                    continue
                bound_inst = bind_parameters(inst, resolved_vars)
                moved = src_shape.Moved(TopLoc_Location(placement_transform(bound_inst)))
                src_feat = feat_by_id.get(src_id, {})
                label = str(inst.get("label") or src_feat.get("label") or inst_id)
                _add_part(inst_id, label, moved)
        elif root_feat.get("kind") == "boolean" and root_feat.get("operation") == "fuse":
            leaves = _collect_fuse_leaves(root_feat)
            for leaf in leaves:
                lid = leaf["id"]
                _add_part(lid, str(leaf.get("label") or lid), shape_map.get(lid))
        else:
            fid = root_feat["id"]
            _add_part(fid, str(root_feat.get("label") or fid), shape_map.get(fid))

    boxes = np.asarray([part[3] for part in candidate_parts])
    axis_tags = (("+x", (1.0, 0.0, 0.0)), ("-x", (-1.0, 0.0, 0.0)), ("+y", (0.0, 1.0, 0.0)),
                 ("-y", (0.0, -1.0, 0.0)), ("+z", (0.0, 0.0, 1.0)), ("-z", (0.0, 0.0, -1.0)))
    groups: list[dict] = []

    offsets = np.cumsum(np.bincount(face_ids))[:-1]
    for gid, rows in enumerate(np.split(np.argsort(face_ids, kind="stable"), offsets)):
        check_cad_wait()
        if not len(rows):
            continue
        g_areas = tri_areas[rows]
        total_area = float(g_areas.sum())
        weights = g_areas / max(total_area, 1e-30)
        centroid = (tri_centroids[rows] * weights[:, None]).sum(axis=0)
        weighted_normal = (tri_normals[rows] * weights[:, None]).sum(axis=0)
        normal_mag = float(np.linalg.norm(weighted_normal))
        mean_normal = (weighted_normal / normal_mag) if normal_mag > 1e-12 else np.array([0.0, 0.0, 1.0])

        normal_tag = "curved_or_oblique"
        if normal_mag > 0.96:
            for tag, ax in axis_tags:
                if float(np.dot(mean_normal, ax)) > 0.985:
                    normal_tag = tag
                    break

        g_pts = tri_pts[rows].reshape(-1, 3)
        g_bounds = [*g_pts.min(axis=0).tolist(), *g_pts.max(axis=0).tolist()]

        part_id = candidate_parts[0][0] if len(candidate_parts) == 1 else None
        part_label = candidate_parts[0][1] if len(candidate_parts) == 1 else None
        if len(candidate_parts) > 1:
            rep_local = int(np.argmax(g_areas))
            # CAD membership is defined in mesh-local millimetres. Report
            # normals, centroids and bounds in the initial world frame.
            rep_pt_mm = surf["vertices"][tris[rows][rep_local]].mean(axis=0) * 1000.0
            eligible = np.flatnonzero(((boxes[:, :3] - 2 <= rep_pt_mm) & (rep_pt_mm <= boxes[:, 3:] + 2)).all(1))
            if len(eligible) == 1:
                part_id, part_label = candidate_parts[eligible[0]][:2]
            elif len(eligible):
                vtx = BRepBuilderAPI_MakeVertex(gp_Pnt(*rep_pt_mm)).Vertex()
                best_dist = float("inf")
                for index in eligible:
                    cid, clabel, cshape, _ = candidate_parts[index]
                    try:
                        ext = BRepExtrema_DistShapeShape(vtx, cshape)
                        if ext.IsDone() and ext.Value() < best_dist:
                            best_dist, part_id, part_label = ext.Value(), cid, clabel
                            if not best_dist:
                                break
                    except Exception:
                        continue

        entry: dict = {
            "face_id": gid,
            "triangle_count": len(rows),
            "area_m2": total_area,
            "centroid_m": [float(v) for v in centroid],
            "bounds_m": [float(v) for v in g_bounds],
            "mean_normal": [float(v) for v in mean_normal],
            "normal_tag": normal_tag,
        }
        if part_id is not None:
            entry["part_id"] = part_id
        if part_label is not None:
            entry["part_label"] = part_label
        groups.append(entry)
    return groups


def _rigid_exclusion(workspace: Path, entry: dict) -> dict:
    import numpy as np
    from particraft_preprocessing.rigid_pose import world_vertices_m

    mesh = workspace / entry["asset_path"]
    if (mesh.resolve() != mesh or mesh.name != "rigid_surface.npz"
            or mesh.parent.parent != workspace / "inputs" or _file_sha256(mesh) != entry["sha256"]):
        raise CadError("invalid_geometry", "Rigid mesh path or digest changed during preparation.")
    with np.load(mesh, allow_pickle=False) as data:
        vertices = np.asarray(data["vertices"], dtype=np.float64)
        triangles = np.asarray(data["triangles"], dtype=np.int32)
    frame = entry.get("mesh_frame", "local")
    if frame == "local":
        vertices = world_vertices_m(vertices, entry.get("initial_pose"))
    elif frame != "world":
        raise CadError("invalid_geometry", "Unknown rigid mesh coordinate frame.")
    if (vertices.ndim != 2 or vertices.shape[1] != 3 or not np.isfinite(vertices).all()
            or triangles.ndim != 2 or triangles.shape[1] != 3 or not len(triangles)):
        raise CadError("invalid_geometry", "Invalid rigid surface.")
    # The NPZ stays local. Equal mesh digests alone cannot identify a world cut.
    world_hash = sha256(np.ascontiguousarray(vertices, dtype="<f8")).hexdigest()
    return dict(key=f"mesh:{entry['sha256']}:{world_hash}", vertices=vertices, triangles=triangles,
                bounds_m=[*vertices.min(0).tolist(), *vertices.max(0).tolist()], is_closed=True)


def _collect_scene_rigid_exclusions(
    *,
    workspace: Path,
    document_id: str,
    revision: int,
    info: dict,
    shape_map: dict,
    selected_feature_ids: list[str] | None,
    explicit_exclude_ids: list[str] | None,
) -> list[dict]:
    """Gather rigid meshes/shapes in the same CAD document revision to purify overlapping deformable/fluid particles."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.TopLoc import TopLoc_Location
    from .model import placement_transform
    from .parameters import bind_parameters, resolve_parameters

    selected_set = set(selected_feature_ids or ())
    exported_ids: set[str] = set()
    exclusions: list[dict] = []
    seen_keys: set[str] = set()

    def _add_shape_exclusion(key: str, label: str, shape_obj: object) -> None:
        if shape_obj is None or key in seen_keys:
            return
        try:
            closed_sh = _closed_union(shape_obj)
            surf = _tessellate_solid_m(closed_sh)
            seen_keys.add(key)
            exclusions.append({
                "key": key,
                "label": label,
                "bounds_m": [float(v) for v in surf["bounds_m"]],
                "vertices": surf["vertices"],
                "triangles": surf["triangles"],
                "is_closed": bool(surf["is_closed"]),
                "shape": closed_sh,
            })
        except Exception:
            try:
                box = Bnd_Box()
                BRepBndLib.AddOptimal_s(shape_obj, box, False, False)
                lo, hi = box.CornerMin().Coord(), box.CornerMax().Coord()
                seen_keys.add(key)
                exclusions.append({
                    "key": key,
                    "label": label,
                    "bounds_m": [lo[0] * 1e-3, lo[1] * 1e-3, lo[2] * 1e-3, hi[0] * 1e-3, hi[1] * 1e-3, hi[2] * 1e-3],
                    "vertices": None,
                    "triangles": None,
                    "is_closed": False,
                    "shape": shape_obj,
                })
            except Exception:
                pass

    inputs_dir = workspace / "inputs"
    if inputs_dir.is_dir():
        rigid_folders = sorted(
            [*inputs_dir.glob("cad-assets-*"), *inputs_dir.glob("solver-assets-*")],
            key=lambda p: p.stat().st_mtime_ns if p.exists() else 0,
            reverse=True,
        )
        for folder in rigid_folders:
            rec_file = folder / "receipt.json"
            npz_file = folder / "rigid_surface.npz"
            if not rec_file.is_file() or not npz_file.is_file():
                continue
            try:
                rec = json.loads(rec_file.read_text("utf-8"))
                res = rec.get("result") or {}
                src = res.get("source") or {}
                if (
                    res.get("role") != "rigid"
                    or src.get("document_id") != document_id
                    or src.get("revision") != revision
                ):
                    continue
                r_fids = src.get("feature_ids")
                if selected_set and isinstance(r_fids, list) and set(r_fids) & selected_set:
                    continue
                if not selected_set and r_fids is None:
                    continue
                sig_key = f"fids:{','.join(sorted(r_fids))}" if isinstance(r_fids, list) and r_fids else f"asset:{res.get('sha256', folder.name)}"
                if sig_key in seen_keys:
                    continue
                if workspace / res["asset_path"] != npz_file:
                    continue
                exclusions.append(_rigid_exclusion(workspace, res))
                seen_keys.add(sig_key)
                exported_ids.update(r_fids or ())
            except Exception:
                continue

    # A tagged source feature must not also cut at its unposed CAD location.
    selected_set.update(exported_ids)
    if explicit_exclude_ids:
        missing_ex = [fid for fid in explicit_exclude_ids if fid not in shape_map]
        if missing_ex:
            raise CadError("invalid_parameter", f"Unknown exclude_feature_ids: {missing_ex}")
        for fid in explicit_exclude_ids:
            if fid not in selected_set:
                _add_shape_exclusion(f"feat:{fid}", fid, shape_map[fid])

    params = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}
    features_all = params.get("features") if isinstance(params.get("features"), list) else []
    resolved_vars = resolve_parameters(params.get("variables") or {})
    for feat in features_all:
        if not isinstance(feat, dict):
            continue
        fid = feat.get("id")
        if fid in exported_ids:
            continue
        if feat.get("kind") == "assembly" and isinstance(feat.get("instances"), list):
            for inst in feat["instances"]:
                if not isinstance(inst, dict):
                    continue
                inst_id = inst.get("id")
                src_id = inst.get("source")
                if inst.get("role") == "rigid" and isinstance(src_id, str) and src_id in shape_map:
                    if inst_id not in selected_set and src_id not in selected_set:
                        bound_inst = bind_parameters(inst, resolved_vars)
                        moved = shape_map[src_id].Moved(TopLoc_Location(placement_transform(bound_inst)))
                        _add_shape_exclusion(f"inst:{inst_id or src_id}", str(inst.get("label") or inst_id or src_id), moved)
        elif feat.get("role") == "rigid" and isinstance(fid, str) and fid in shape_map and fid not in selected_set:
            _add_shape_exclusion(f"feat:{fid}", str(feat.get("label") or fid), shape_map[fid])

    return exclusions


def _points_inside_rigid_exclusions(points_m, exclusions: list[dict]):
    """Classify particle centers against watertight rigid surfaces or exact solids."""
    import numpy as np

    points = np.asarray(points_m, dtype=np.float64)
    excluded = np.zeros(len(points), dtype=bool)
    for item in exclusions:
        low, high = np.asarray(item["bounds_m"]).reshape(2, 3)
        candidates = np.flatnonzero(~excluded & np.all((points >= low) & (points <= high), axis=1))
        if not len(candidates):
            continue
        if item["is_closed"]:
            excluded[candidates] = _fast_contains_watertight(
                item["vertices"], item["triangles"], points[candidates],
            )
        else:
            excluded[candidates] = _brep_classify_points_m(item["shape"], points[candidates])
    return excluded


def _build_discretization_guide(
    *,
    workspace: Path,
    document_id: str,
    revision: int,
    current_entry: dict,
    assembly: list[dict] | None = None,
    min_part_thickness_mm: float | None = None,
    requested_spacing_mm: float | None = None,
    requested_ppc_axis: int | list[int] = 2,
    extra_warnings: list[dict] | None = None,
) -> dict:
    """Compute SI-meter domain bounds, octree/uniform grid configs matching mpmgpu/octree.py, and scale warnings."""
    from math import ceil

    active_by_slot: dict[tuple[str, tuple[str, ...]], tuple[int, dict]] = {}
    inputs_dir = workspace / "inputs"
    if assembly is None and inputs_dir.is_dir():
        for folder in [*inputs_dir.glob("cad-assets-*"), *inputs_dir.glob("solver-assets-*")]:
            rec_file = folder / "receipt.json"
            if not rec_file.is_file():
                continue
            try:
                rec = json.loads(rec_file.read_text("utf-8"))
                res = rec.get("result") or {}
                src = res.get("source") or {}
                if src.get("document_id") != document_id or src.get("revision") != revision:
                    continue
                wb = res.get("world_bounds_m")
                if not isinstance(wb, list) or len(wb) != 6:
                    continue
                r_role = str(res.get("role") or "deformable")
                fids_tuple = tuple(sorted(src.get("feature_ids") or ()))
                slot = (r_role, fids_tuple)
                mtime = int(rec_file.stat().st_mtime_ns)
                prev = active_by_slot.get(slot)
                if prev is None or mtime >= prev[0]:
                    args_saved = rec.get("arguments") or {}
                    sp_mm = args_saved.get("spacing_mm")
                    ppc_saved = _particle_counts(args_saved.get("particles_per_axis", 2), maximum=8)
                    dp_val = (float(sp_mm) * 1e-3 / max(ppc_saved)) if isinstance(sp_mm, (int, float)) and sp_mm > 0 else None
                    rigid_id_saved = None
                    if r_role == "rigid":
                        snippet_rigids = (res.get("unified_case_snippet") or {}).get("rigids")
                        if isinstance(snippet_rigids, list) and snippet_rigids and isinstance(snippet_rigids[0], dict):
                            rigid_id_saved = snippet_rigids[0].get("id")
                    active_by_slot[slot] = (
                        mtime,
                        {
                            "role": r_role,
                            "rigid_id": rigid_id_saved,
                            "feature_ids": list(fids_tuple),
                            "representation": res.get("representation"),
                            "world_bounds_m": [float(v) for v in wb],
                            "particle_count": int(res.get("particle_count") or 0),
                            "particle_spacing_m": dp_val,
                            "spacing_mm": float(sp_mm) if isinstance(sp_mm, (int, float)) else None,
                            "particles_per_axis": ppc_saved,
                            "asset_path": res.get("asset_path"),
                            "sha256": res.get("sha256"),
                            "excluded_rigid_particles": int(res.get("excluded_rigid_particles") or 0),
                        },
                    )
            except Exception:
                continue

    cur_role = str(current_entry["role"])
    cur_fids = tuple(sorted(current_entry.get("feature_ids") or ()))
    active_by_slot[(cur_role, cur_fids)] = (10**20, current_entry)
    entries = [item for _, item in active_by_slot.values()]
    if assembly is not None:
        entries = [*assembly, current_entry]

    bmin = [min(e["world_bounds_m"][i] for e in entries) for i in range(3)]
    bmax = [max(e["world_bounds_m"][i + 3] for e in entries) for i in range(3)]
    spans = [max(bmax[i] - bmin[i], 0.0) for i in range(3)]
    max_span = max(max(spans), 1e-3)
    positive_spans = [s for s in spans if s > 1e-6]
    min_span = min(positive_spans) if positive_spans else max_span

    dp_candidates = [
        float(e["particle_spacing_m"])
        for e in entries
        if isinstance(e.get("particle_spacing_m"), (int, float)) and e["particle_spacing_m"] > 0
    ]
    counts = _particle_counts(requested_ppc_axis, maximum=8)
    # Scalar particle_spacing_m is the finest nominal pitch for grid sizing only.
    ppc_axis = max(counts)
    spacing_estimated = False
    if dp_candidates:
        d_p = min(dp_candidates)
        finest_entry = min(
            (e for e in entries if isinstance(e.get("particle_spacing_m"), (int, float)) and e["particle_spacing_m"] > 0),
            key=lambda item: float(item["particle_spacing_m"]),
        )
        counts = _particle_counts(finest_entry["particles_per_axis"], maximum=8)
        ppc_axis = max(counts)
    elif isinstance(requested_spacing_mm, (int, float)) and requested_spacing_mm > 0:
        d_p = float(requested_spacing_mm) * 1e-3 / ppc_axis
    else:
        spacing_estimated = True
        est_leaf = max(min_span / 8.0, max_span / 32.0, 1e-3)
        d_p = est_leaf / ppc_axis

    h_target = max(float(ppc_axis) * d_p, 1e-6)
    pad_side = max(1.0 * h_target, 0.02 * max_span)
    pad_top = max(3.0 * h_target, 0.15 * max(spans[2], h_target), 0.05 * max_span)

    req_lo = [bmin[0] - pad_side, bmin[1] - pad_side, bmin[2] - pad_side]
    req_hi = [bmax[0] + pad_side, bmax[1] + pad_side, bmax[2] + pad_top]
    raw_lengths = [max(req_hi[i] - req_lo[i], 2.0 * h_target) for i in range(3)]

    ratio_l2 = max(raw_lengths) / max(4.0 * h_target, 1e-12)
    if ratio_l2 > 28.0:
        max_level = 3
    elif ratio_l2 < 4.0:
        max_level = 1
    else:
        max_level = 2

    while max_level > 1:
        scale_test = 1 << max_level
        h_root_test = h_target * scale_test
        c_test = [max(1, int(ceil(raw_lengths[i] / h_root_test - 1e-9))) for i in range(3)]
        nroot_test = c_test[0] * c_test[1] * c_test[2]
        if nroot_test * (1 << (3 * max_level)) < (1 << 61):
            break
        max_level -= 1

    refinement_factor = 1 << max_level
    h_root = h_target * refinement_factor
    oct_cells = [max(1, int(ceil(raw_lengths[i] / h_root - 1e-9))) for i in range(3)]
    oct_lengths = [round(oct_cells[i] * h_root, 9) for i in range(3)]
    oct_origin = [
        round(0.5 * (bmin[0] + bmax[0]) - 0.5 * oct_lengths[0], 9),
        round(0.5 * (bmin[1] + bmax[1]) - 0.5 * oct_lengths[1], 9),
        round(req_lo[2], 9),
    ]
    for ax_i in (0, 1):
        if oct_origin[ax_i] > req_lo[ax_i]:
            oct_origin[ax_i] = round(req_lo[ax_i], 9)
        if oct_origin[ax_i] + oct_lengths[ax_i] < req_hi[ax_i] - 1e-9:
            oct_cells[ax_i] += 1
            oct_lengths[ax_i] = round(oct_cells[ax_i] * h_root, 9)
    if oct_origin[2] + oct_lengths[2] < req_hi[2] - 1e-9:
        oct_cells[2] += 1
        oct_lengths[2] = round(oct_cells[2] * h_root, 9)

    uni_cells = [max(1, int(ceil(raw_lengths[i] / h_target - 1e-9))) for i in range(3)]
    uni_lengths = [round(uni_cells[i] * h_target, 9) for i in range(3)]
    uni_origin = [
        round(0.5 * (bmin[0] + bmax[0]) - 0.5 * uni_lengths[0], 9),
        round(0.5 * (bmin[1] + bmax[1]) - 0.5 * uni_lengths[1], 9),
        oct_origin[2],
    ]
    for ax_i in (0, 1):
        if uni_origin[ax_i] > req_lo[ax_i]:
            uni_origin[ax_i] = round(req_lo[ax_i], 9)
        if uni_origin[ax_i] + uni_lengths[ax_i] < req_hi[ax_i] - 1e-9:
            uni_cells[ax_i] += 1
            uni_lengths[ax_i] = round(uni_cells[ax_i] * h_target, 9)
    if uni_origin[2] + uni_lengths[2] < req_hi[2] - 1e-9:
        uni_cells[2] += 1
        uni_lengths[2] = round(uni_cells[2] * h_target, 9)

    uni_total_cells = int(uni_cells[0] * uni_cells[1] * uni_cells[2])
    deformable_count = sum(int(e["particle_count"]) for e in entries if e["role"] == "deformable")
    fluid_count = sum(int(e["particle_count"]) for e in entries if e["role"] == "fluid")
    total_particles = deformable_count + fluid_count
    rigid_count = sum(1 for e in entries if e["role"] == "rigid")
    total_excluded_rigid = sum(int(e.get("excluded_rigid_particles") or 0) for e in entries)

    # Assess thin layers on their own fitted axis, even when another part sets the grid.
    thin_axis = current_entry.get("thin_axis", 0)
    thin_count = _particle_counts(requested_ppc_axis)[thin_axis]
    thin_pitch = current_entry.get("particle_spacing_xyz_m", [d_p] * 3)[thin_axis]
    warnings: list[dict] = list(extra_warnings or ())
    from_grid = current_entry.get("particle_grid_source") == "grid"
    if from_grid:
        warnings.append({
            "code": "CAD_GRID_SEEDING", "severity": "info",
            "message": "分布粒子按最终背景基网格逐轴划分并裁剪，spacing_mm 只用于推荐网格。"
                       "调整分辨率请修改网格或 particles_per_axis。八叉树后续加密不会重排初始 NPZ。",
        })
    if current_entry.get("representation") == "particle_distribution_npz" and int(current_entry.get("particle_count") or 0) == 0:
        sp_used = current_entry.get("spacing_mm") or requested_spacing_mm or (d_p * ppc_axis * 1e3)
        thin_note = f"（部件最小包围厚度约 {min_part_thickness_mm:.3g} mm）" if isinstance(min_part_thickness_mm, (int, float)) else ""
        rec_sp = round(max(0.1, (min_part_thickness_mm or sp_used) * 0.45), 4)
        if current_entry.get("excluded_rigid_particles"):
            warnings.append({
                "code": "ALL_PARTICLES_INSIDE_RIGID",
                "severity": "error",
                "message": "全部候选粒子落在刚体内部。请检查两相几何的空间关系。",
            })
        else:
            warnings.append({
                "code": "SPACING_EXCEEDS_THIN_LAYER",
                "severity": "error",
                "message": f"导出相 ({cur_role}) 粒子数为 0，当前 spacing_mm={sp_used} mm{thin_note}。可减小至约 {rec_sp} mm 后重新采样。",
            })
    elif (
        current_entry.get("representation") == "particle_distribution_npz"
        and isinstance(min_part_thickness_mm, (int, float))
        and min_part_thickness_mm > 0
        and (thin_pitch * 1e3) > 0.55 * min_part_thickness_mm
    ):
        warnings.append({
            "code": "THIN_LAYER_LOW_RESOLUTION",
            "severity": "warning",
            "message": (
                f"薄壁/薄层厚度约 {min_part_thickness_mm:.3g} mm，当前粒子间距 d_p={thin_pitch * 1e3:.3g} mm（厚度方向不足 2 层粒子）；"
                + (f"如需增加层数，请加密 {'xyz'[thin_axis]} 轴网格或增大 particles_per_axis[{thin_axis}]。" if from_grid else
                   f"如需精确弯曲/渗流梯度，建议将 spacing_mm 减小至 <= {round(min_part_thickness_mm * thin_count * 0.45, 4)} mm。")
            ),
        })

    if total_particles > 150_000:
        cur_sp = current_entry.get("spacing_mm") or (d_p * ppc_axis * 1e3)
        rec_coarse_sp = round(float(cur_sp) * ((total_particles / 80_000.0) ** (1.0 / 3.0)), 3)
        warnings.append({
            "code": "HIGH_PARTICLE_COUNT",
            "severity": "warning",
            "message": (
                f"当前离散粒子总数达 {total_particles:,}（> 150,000），单步隐式求解耗时较高；"
                + ("可减少网格单元数或 particles_per_axis。" if from_grid else
                   f"工程调参与迭代阶段建议将 spacing_mm 增大至约 {rec_coarse_sp} mm 以提升迭代效率。")
            ),
        })

    prefer_octree = uni_total_cells > 64_000
    if prefer_octree:
        warnings.append({
            "code": "PREFER_OCTREE_GRID",
            "severity": "info",
            "message": (
                f"均匀网格总单元数达 {uni_total_cells:,}，建议优先使用 recommended_octree_grid（根网格仅 {oct_cells[0] * oct_cells[1] * oct_cells[2]:,} 单元，按显式加密准则局部加密）。"
            ),
        })

    rigid_entries = [e for e in entries if e.get("role") == "rigid"]
    fluid_entries = [e for e in entries if e.get("role") == "fluid"]
    deformable_entries = [e for e in entries if e.get("role") == "deformable"]
    media_entries = [*deformable_entries, *fluid_entries]

    oct_hi = [round(oct_origin[i] + oct_lengths[i], 9) for i in range(3)]
    rec_octree: dict = {
        "kind": "octree",
        "origin_m": oct_origin,
        "lengths_m": oct_lengths,
        "cells": oct_cells,
        "max_level": max_level,
    }
    if max_level >= 1:
        def _clamp_box_to_octree(lo3: list[float], hi3: list[float], pad_m: float) -> list[float]:
            out_lo = [round(max(oct_origin[i], lo3[i] - pad_m), 9) for i in range(3)]
            out_hi = [round(min(oct_hi[i], hi3[i] + pad_m), 9) for i in range(3)]
            for i in range(3):
                if out_hi[i] <= out_lo[i]:
                    out_lo[i] = oct_origin[i]
                    out_hi[i] = oct_hi[i]
            return [*out_lo, *out_hi]

        if rigid_entries or fluid_entries:
            explicit_adapt: dict = {"mode": "explicit", "every_steps": 5}
            if rigid_entries:
                rigid_names: list[str] = []
                for r_e in rigid_entries:
                    rid = r_e.get("rigid_id")
                    if not rid:
                        fids = r_e.get("feature_ids")
                        if isinstance(fids, (list, tuple)) and len(fids) == 1 and str(fids[0]).strip():
                            rid = str(fids[0]).strip()
                    if isinstance(rid, str) and rid.strip() and rid.strip() not in rigid_names:
                        rigid_names.append(rid.strip())
                if not rigid_names:
                    rigid_names = ["*"]
                contact_bands = [
                    {
                        "level": lvl,
                        "distance_m": round(max(1.5 * h_target * (1 << (max_level - lvl)), 1.0e-4), 6),
                    }
                    for lvl in range(max_level, 0, -1)
                ]
                explicit_adapt["contact_zones"] = [
                    {
                        "rigids": rigid_names,
                        "near_media_only": True,
                        "bands": contact_bands,
                    }
                ]
            if fluid_entries:
                f_lo = [min(float(e["world_bounds_m"][i]) for e in fluid_entries) for i in range(3)]
                f_hi = [max(float(e["world_bounds_m"][i + 3]) for e in fluid_entries) for i in range(3)]
                focus_pad = max(2.0 * h_target, 0.05 * max_span)
                explicit_adapt["liquid_surface"] = {
                    "level": min(2, max_level),
                    "min_speed_m_s": 0.15,
                    "bounds_m": _clamp_box_to_octree(f_lo, f_hi, focus_pad),
                }
            rec_octree["adapt"] = explicit_adapt
        elif deformable_entries:
            d_lo = [min(float(e["world_bounds_m"][i]) for e in deformable_entries) for i in range(3)]
            d_hi = [max(float(e["world_bounds_m"][i + 3]) for e in deformable_entries) for i in range(3)]
            def_pad = max(1.5 * h_target, 0.02 * max_span)
            rec_octree["refinement"] = [
                {
                    "level": max_level,
                    "bounds_m": _clamp_box_to_octree(d_lo, d_hi, def_pad),
                }
            ]

    octree_refinement_guide = {
        "policy": (
            "八叉树 max_level >= 1 已禁用自动默认 AMR（first_principles/universal/zz_equidistribution/auto 与裸 adapt: true/{} 均会报错），"
            "必须显式指定静态 grid.refinement 和/或显式动态 grid.adapt（mode: \"explicit\"）；零加密退化网格设 max_level: 0。"
        ),
        "scenarios": {
            "rigid_penetration_or_contact": (
                "刚体贯入/结构接触：使用 adapt.contact_zones（绑定 rigids + near_media_only: true + 分级 bands），"
                "按需叠加 adapt.rigid_tip 聚焦桩尖/刀刃。"
            ),
            "free_surface_impact_or_sloshing": (
                "自由液面波浪/入水冲击/溃坝：使用 adapt.liquid_surface 并必须配置 bounds_m/xy_bounds_m/cylinder 空间窗口与 min_speed_m_s（如 0.15 m/s），"
                "避免静水初态全场铺满细网格导致叶子爆炸。"
            ),
            "geotechnical_slope_or_deformable": (
                "岩土边坡/基坑/纯变形体：优先使用静态 grid.refinement（bounds_m/cylinder/sphere/elevation_band/slab）聚焦关注区，"
                "大变形剪切带可配合 adapt.solid_particles（min_plastic_strain / min_speed_m_s + 空间限域）。"
            ),
            "coupled_fsi_or_ports": (
                "流固耦合渗流/任意出入水口：组合 adapt.contact_zones + 限域扰动门控 adapt.liquid_surface + 端口局部静态 refinement。"
            ),
        },
        "coupled_dry_density_rule": (
            "Biot 流固耦合中 mpm.material.density_kg_m3 必须填干骨架表观密度 ρ_d = (1 - n₀)·ρ_s"
            "（如 ρ_s=2650 kg/m³、孔隙率 n₀=0.40 时 ρ_d=1590 kg/m³），严禁误填颗粒真密度或饱和总密度导致水重重复计算。"
        ),
    }

    rec_uniform = {
        "kind": "uniform",
        "origin_m": uni_origin,
        "lengths_m": uni_lengths,
        "cells": uni_cells,
    }

    role_tag = str(current_entry.get("role_tag") or "").strip()
    if not role_tag:
        role_tag = "rigid_surface" if cur_role == "rigid" else f"{cur_role}_particles"
    asset_path_ex = current_entry.get("asset_path") or f"inputs/cad-assets-<op>/initial_particles.npz"
    sha_ex = current_entry.get("sha256") or "<64-hex-sha256>"

    return {
        "units": "m",
        "combined_tight_bounds_m": [round(v, 9) for v in (*bmin, *bmax)],
        "origin_m": oct_origin,
        "lengths_m": oct_lengths,
        "particle_spacing_m": round(d_p, 9),
        "spacing_estimated_from_geometry": spacing_estimated,
        "particles_per_axis": _particle_setting(counts),
        "particle_spacing_xyz_m": current_entry.get("particle_spacing_xyz_m", [round(h_target / n, 12) for n in counts]),
        "octree_formula": "h_root = lengths_m / cells; h_min = h_root / (2 ** max_level)",
        "octree_metrics": {
            "h_root_m": round(h_root, 9),
            "h_min_m": round(h_target, 9),
            "n_ppc_1d": round(h_target / max(d_p, 1e-30), 4),
            "cell_aspect_ratio": 1.0,
            "refinement_factor": refinement_factor,
        },
        "phase_particle_counts": {
            "deformable": deformable_count,
            "fluid": fluid_count,
            "total": total_particles,
        },
        "rigid_part_count": rigid_count,
        "excluded_rigid_particles": total_excluded_rigid,
        "recommended_octree_grid": rec_octree,
        "recommended_uniform_grid": rec_uniform,
        "octree_refinement_guide": octree_refinement_guide,
        "uniform_cell_count": uni_total_cells,
        "prefer_octree": prefer_octree,
        "warnings": warnings,
        "asset_registration_example": {
            "register_call": {"tool": "register_solver_asset", "arguments": {"path": asset_path_ex, "role": role_tag}},
            "document_assets_item": {"role": role_tag, "artifact_id": "<artifact_id>", "sha256": sha_ex},
            "case_grid": rec_octree,
        },
    }


def _sanitize_role_slug(raw: str) -> str:
    import re as _re

    cleaned = _re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw or "").strip()).strip("._-")
    return cleaned if len(cleaned) <= 40 else cleaned[:31] + "_" + sha256(raw.encode()).hexdigest()[:8]


def _resolve_unique_role_tag(
    workspace: Path,
    document_id: str,
    revision: int,
    role: str,
    feature_ids: list[str] | None,
    explicit_role_tag: str | None = None,
) -> tuple[str, str]:
    if explicit_role_tag is not None:
        if not isinstance(explicit_role_tag, str) or not explicit_role_tag.strip():
            raise CadError("invalid_parameter", "role_tag must be a non-empty string when provided.")
        tag = _sanitize_role_slug(explicit_role_tag)
        if not tag:
            raise CadError("invalid_parameter", "role_tag must contain ASCII letters, digits, '.', '_', or '-'.")
        rigid_id = tag[:-8] if tag.endswith("_surface") and len(tag) > 8 else tag
        return tag[:64], rigid_id[:48]

    slug = ""
    if feature_ids:
        parts = [_sanitize_role_slug(fid) for fid in feature_ids]
        parts = [p for p in parts if p]
        if parts:
            slug = _sanitize_role_slug("_".join(parts))
        else:
            slug = sha256("|".join(feature_ids).encode("utf-8")).hexdigest()[:8]

    if role == "rigid":
        base_tag = f"rigid_{slug}_surface" if slug else "rigid_surface"
        rigid_id = slug if slug else "cad_rigid"
    else:
        base_tag = f"{role}_{slug}_particles" if slug else f"{role}_particles"
        rigid_id = slug if slug else f"cad_{role}"

    inputs_dir = workspace / "inputs"
    existing_tags: set[str] = set()
    if inputs_dir.is_dir():
        for folder in inputs_dir.glob("cad-assets-*"):
            rec_file = folder / "receipt.json"
            if not rec_file.is_file():
                continue
            try:
                rec = json.loads(rec_file.read_text("utf-8"))
                res = rec.get("result") or {}
                src = res.get("source") or {}
                if src.get("document_id") != document_id or src.get("revision") != revision:
                    continue
                prev_fids = src.get("feature_ids") or None
                if prev_fids == (feature_ids or None) and res.get("role") == role:
                    continue
                prev_tag = res.get("role_tag") or (
                    ((res.get("discretization_guide") or {}).get("asset_registration_example") or {})
                    .get("register_call", {})
                    .get("arguments", {})
                    .get("role")
                )
                if isinstance(prev_tag, str) and prev_tag:
                    existing_tags.add(prev_tag)
            except Exception:
                continue

    candidate = base_tag[:64]
    if candidate in existing_tags:
        idx = 2
        while f"{base_tag[:58]}_{idx}" in existing_tags:
            idx += 1
        candidate = f"{base_tag[:58]}_{idx}"
        rigid_id = f"{rigid_id[:42]}_{idx}"
    return candidate, rigid_id


def _is_octree_graded_particle_grid(particle_grid) -> bool:
    if not isinstance(particle_grid, dict) or particle_grid.get("kind") != "octree":
        return False
    raw_ml = particle_grid.get("max_level", 0)
    if type(raw_ml) is not int or raw_ml < 1:
        return False
    part_ref = particle_grid.get("particle_refinement")
    static_ref = particle_grid.get("refinement")
    return bool(
        (isinstance(part_ref, list) and len(part_ref) > 0)
        or (isinstance(static_ref, list) and len(static_ref) > 0)
    )


def _octree_particle_candidates(particle_grid, low_m, high_m, counts, *, tree=None):
    """Generate graded world-space subcell candidates on a 26-neighbor 2:1 balanced static seed octree."""
    import numpy as np
    from particraft_preprocessing.octree_preview import build_octree_from_unified_spec

    MAX_OCTREE_CANDIDATES = 10_000_000
    spec = dict(particle_grid, adapt=False)
    if tree is None:
        live_tree, seed_tree = build_octree_from_unified_spec(spec)
        tree = seed_tree if seed_tree is not None else live_tree

    lo_m = np.asarray(low_m, dtype=np.float64)
    hi_m = np.asarray(high_m, dtype=np.float64)
    leaf_lo = tree.lower_m
    leaf_sz = tree.size_m
    leaf_hi = leaf_lo + leaf_sz
    eps = 4 * np.finfo(float).eps * np.maximum.reduce((np.abs(lo_m), np.abs(hi_m), hi_m - lo_m))
    inter_lo = np.maximum(leaf_lo, lo_m[None, :])
    inter_hi = np.minimum(leaf_hi, hi_m[None, :])
    keep = np.all(inter_hi - inter_lo > eps, axis=1)
    if not np.any(keep):
        raise CadError("invalid_parameter", "八叉树网格与部件无体积交集，请核对原点、范围和网格设置。")

    sel_lo = leaf_lo[keep]
    sel_sz = leaf_sz[keep]
    sel_lvl = tree.level[keep]
    nx, ny, nz = int(counts[0]), int(counts[1]), int(counts[2])
    ppc_total = nx * ny * nz
    total_candidates = int(len(sel_lo)) * ppc_total
    if total_candidates > MAX_OCTREE_CANDIDATES:
        raise CadError(
            "limit_exceeded",
            f"八叉树候选粒子数（{total_candidates:,}，相交叶节点 {len(sel_lo):,} × 每格 {ppc_total} 粒子）"
            f"超过安全上限 {MAX_OCTREE_CANDIDATES:,}；请缩小 particle_refinement/refinement 范围、降低 max_level 或减小 particles_per_axis。",
        )

    ux, uy, uz = np.meshgrid(
        (np.arange(nx, dtype=np.float64) + 0.5) / nx,
        (np.arange(ny, dtype=np.float64) + 0.5) / ny,
        (np.arange(nz, dtype=np.float64) + 0.5) / nz,
        indexing="ij",
    )
    rel = np.column_stack((ux.ravel(), uy.ravel(), uz.ravel()))
    ppc_arr = np.array([nx, ny, nz], dtype=np.float64)
    world_candidates = (sel_lo[:, None, :] + sel_sz[:, None, :] * rel[None, :, :]).reshape(-1, 3)
    sub_sz_per_leaf = sel_sz / ppc_arr[None, :]
    candidate_sizes = np.repeat(sub_sz_per_leaf, ppc_total, axis=0)

    # Split before clipping so partial subcells retain their volume and centroid.
    # Compact in place to avoid several extra N x 3 arrays on large grids.
    kept = 0
    for start in range(0, total_candidates, 65536):
        check_cad_wait()
        block = slice(start, start + 65536)
        centers = world_candidates[block]
        half = candidate_sizes[block] * 0.5
        lower = np.maximum(centers - half, lo_m)
        upper = np.minimum(centers + half, hi_m)
        sizes = upper - lower
        valid = np.all(sizes > eps, axis=1)
        end = kept + int(valid.sum())
        world_candidates[kept:end] = (lower + sizes * 0.5)[valid]
        candidate_sizes[kept:end] = sizes[valid]
        kept = end
    world_candidates = world_candidates[:kept]
    candidate_sizes = candidate_sizes[:kept]

    fitted_pitch = sub_sz_per_leaf.max(axis=0).tolist()
    min_pitch = sub_sz_per_leaf.min(axis=0).tolist()
    leaf_levels = sorted(int(v) for v in np.unique(sel_lvl))
    return world_candidates, candidate_sizes, fitted_pitch, min_pitch, leaf_levels


def _grid_particle_axes(grid, low, high, counts, *, sparse=False):
    """Split world-space cells before clipping subcells to the CAD envelope."""
    import numpy as np
    from particraft_preprocessing.axes import validate_axis

    centers, sizes = [], []
    candidates = 1
    for i, axis in enumerate("xyz"):
        n = counts[i]
        if "axes_m" in grid:
            edges = validate_axis(grid["axes_m"][axis])
            start = max(0, int(np.searchsorted(edges, low[i], side="right")) - 1)
            stop = min(len(edges) - 1, int(np.searchsorted(edges, high[i], side="left")))
        else:
            origin, length, cells = (grid[k][i] for k in ("origin_m", "lengths_m", "cells"))
            step = length / cells
            start = max(0, int(np.floor((low[i] - origin) / step)))
            stop = min(cells, int(np.ceil((high[i] - origin) / step)))
        if start >= stop:
            raise CadError("invalid_parameter", f"网格 {axis} 轴与部件无体积交集，请核对原点和范围。")
        if (stop - start) * n > 5_000_000:
            raise CadError("limit_exceeded", "请减少网格单元数或 particles_per_axis。")
        if "axes_m" in grid:
            nodes = edges[start:stop+1]
        else:
            nodes = origin + np.arange(start, stop + 1, dtype=np.float64) * step
            if stop == cells:
                nodes[-1] = origin + length
        planes = (nodes[:-1, None] + np.diff(nodes)[:, None] * (np.arange(n) / n)).ravel()
        # Avoid manufacturing a sliver when the same decimal face is recovered
        # through mm conversion and grid arithmetic with different roundoff.
        inner = planes[(planes > low[i]) & (planes < high[i])]
        lo, hi = max(low[i], nodes[0]), min(high[i], nodes[-1])
        err = 4 * np.finfo(float).eps * max(abs(nodes[0]), abs(nodes[-1]), nodes[-1] - nodes[0])
        inner = inner[(inner - lo > err) & (hi - inner > err)]
        clipped = np.concatenate(([lo], inner, [hi]))
        widths = np.diff(clipped)
        if not np.all(widths > 0):
            raise CadError("invalid_parameter", f"请检查网格 {axis} 轴的坐标范围与分辨率。")
        candidates *= len(widths)
        if not sparse and candidates > 5_000_000:
            raise CadError("limit_exceeded", "候选粒子超过 5,000,000，请减少网格单元数或 particles_per_axis。")
        centers.append(clipped[:-1] + widths * 0.5)
        sizes.append(widths)
    return centers, sizes


def _closed_mesh_mass_properties(vertices, triangles) -> dict | None:
    """Exact tetrahedral volume, volumetric centroid, and unit-density inertia tensor."""
    import numpy as np

    verts = np.asarray(vertices, dtype=np.float64)
    tris = np.asarray(triangles, dtype=np.int64)
    if verts.ndim != 2 or verts.shape[1] != 3 or tris.ndim != 2 or tris.shape[1] != 3 or len(tris) == 0:
        return None
    ref = verts.mean(axis=0)
    tri_pts = (verts - ref)[tris]
    a, b, c = tri_pts[:, 0], tri_pts[:, 1], tri_pts[:, 2]
    vol = np.einsum("ij,ij->i", a, np.cross(b, c)) / 6.0
    total_v = float(vol.sum())
    if not math.isfinite(total_v) or total_v <= 0.0:
        return None
    com_rel = np.einsum("i,ij->j", vol, a + b + c) / (4.0 * total_v)
    total = a + b + c
    second = (
        np.einsum("i,ij,ik->jk", vol, total, total)
        + sum(np.einsum("i,ij,ik->jk", vol, p, p) for p in (a, b, c))
    ) / 20.0
    second -= total_v * np.outer(com_rel, com_rel)
    unit_inertia = np.trace(second) * np.eye(3) - second
    unit_inertia = 0.5 * (unit_inertia + unit_inertia.T)
    if not np.all(np.isfinite(unit_inertia)) or float(np.linalg.eigvalsh(unit_inertia)[0]) <= 0.0:
        return None
    return {
        "volume_m3": total_v,
        "centroid_m": com_rel + ref,
        "unit_inertia_m5": unit_inertia,
    }


def _pending_distribution(workspace, request, bounds, solid_count, tag, spacing):
    counts = _particle_counts(request.get("particles_per_axis", 2), maximum=8)
    entry = dict(role=request["role"], feature_ids=request.get("feature_ids"), representation="pending_distribution",
                 world_bounds_m=bounds, particle_count=0, particles_per_axis=_particle_setting(counts),
                 particle_spacing_m=spacing * 1e-3 / max(counts))
    guide = _build_discretization_guide(workspace=workspace, document_id=request["document_id"],
                                       assembly=request.get("assembly"), revision=request["expected_revision"],
                                       current_entry=entry, requested_spacing_mm=spacing, requested_ppc_axis=counts)
    check_cad_wait()
    return dict(entry, role_tag=tag, discretization_guide=guide, assembly_solid_count=solid_count)


def cached_distribution_plan(workspace, request):
    """Only placed bounds are needed before the actual, revision-checked particle export."""
    from .service import dispatch

    reply = dispatch(workspace, dict(action="get_document", document_id=request["document_id"],
                                     revision=request["expected_revision"], include_mesh=False))
    entities = reply.get("result", {}).get("entities")
    if entities:
        bounds = [op(e["bounds_mm"][side][i] for e in entities) * .001
                  for side, op in (("min", min), ("max", max)) for i in range(3)]
        tag, _ = _resolve_unique_role_tag(workspace, request["document_id"], request["expected_revision"],
                                          request["role"], None, request.get("role_tag"))
        return _pending_distribution(workspace, request, bounds, len(entities), tag, request["spacing_mm"])


def _published_grid(workspace, arguments):
    import numpy as np

    docs = {arguments["document_id"]: {"head": arguments["revision"]}}
    for item in published_datasets(workspace, docs, grid_request=arguments):
        folder = (workspace/item["manifest_path"]).parent
        key = json.loads((folder/"receipt.json").read_bytes()).get("publication_key")
        if key:
            grid = _published(workspace, folder, folder.name.removeprefix("discretization-"), key)["grid"]
            return dict(grid, axes_m={a: np.load(folder/f"{a}_nodes.npy").tolist() for a in "xyz"})


def _prepare_solver_assets(workspace: Path, request: dict) -> dict:
    import numpy as np
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from particraft_preprocessing.axes import build_axis
    from .service import FEATURE_MODEL_TYPE, SURFACE_MESH_MODEL_TYPE, document_snapshot

    operation = str(UUID(request["operation_id"]))
    requested_revision = _asset_revision(request)
    request = dict(request, expected_revision=requested_revision)
    if type(requested_revision) is not int or requested_revision < 1:
        raise CadError("invalid_parameter", "A positive expected document revision is required.")
    document_id = str(UUID(request["document_id"]))
    role = request.get("role")
    if role not in ("deformable", "fluid", "rigid"):
        raise CadError("invalid_parameter", "role must be 'deformable', 'fluid', or 'rigid'.")

    raw_feature_ids = request.get("feature_ids")
    if raw_feature_ids is not None:
        if (
            not isinstance(raw_feature_ids, list)
            or not raw_feature_ids
            or not all(isinstance(fid, str) and fid for fid in raw_feature_ids)
        ):
            raise CadError("invalid_parameter", "feature_ids must be a non-empty list of feature IDs.")
        feature_ids = list(dict.fromkeys(raw_feature_ids))
    else:
        feature_ids = None

    from copy import deepcopy

    legacy_key = _publication_key(request)
    request = _asset_parameters(deepcopy(request))
    key = _publication_key(request)
    destination = workspace / "inputs" / f"cad-assets-{operation}"
    saved = _published(workspace, destination, operation, key, repair=True, legacy_key=legacy_key)
    if saved is not None:
        return saved

    explicit_allow_analytic = "allow_analytic" in request
    if role == "rigid":
        allow_analytic = False
    else:
        allow_analytic = request.get("allow_analytic", True)
    if type(allow_analytic) is not bool:
        raise CadError("invalid_parameter", "allow_analytic must be boolean.")

    exclude_rigid_overlap = request["exclude_rigid_overlap"]

    raw_exclude_ids = request.get("exclude_feature_ids")
    if raw_exclude_ids is not None:
        if (
            not isinstance(raw_exclude_ids, list)
            or not raw_exclude_ids
            or not all(isinstance(fid, str) and fid for fid in raw_exclude_ids)
        ):
            raise CadError("invalid_parameter", "exclude_feature_ids must be a non-empty list of feature IDs.")
        exclude_feature_ids = list(dict.fromkeys(raw_exclude_ids))
    else:
        exclude_feature_ids = None

    origin_m = request["domain_origin_m"]

    check_cad_wait()
    info, terminal_shape, shape_map = document_snapshot(workspace, document_id, requested_revision, role == "rigid")
    check_cad_wait()
    source = {
        "provider": "particraft",
        "document_id": document_id,
        "revision": requested_revision,
        "feature_ids": feature_ids,
    }

    imported_mesh = info.get("model_type") == SURFACE_MESH_MODEL_TYPE
    explicit_tag = request.get("role_tag")
    if imported_mesh:
        from .surface_import import pending_registration, stored_surface

        params = info["parameters"]
        if feature_ids and feature_ids != [params["role_tag"]]:
            raise CadError("invalid_parameter", "The selected feature does not identify this imported mesh.")
        if explicit_tag is None:
            explicit_tag = params["role_tag"]
        source["model_type"] = SURFACE_MESH_MODEL_TYPE
    role_tag, rigid_body_id = _resolve_unique_role_tag(
        workspace, document_id, requested_revision, role, feature_ids, explicit_role_tag=explicit_tag,
    )

    # Explicit IDs refer to source features. Only the terminal shape expands
    # the whole scene, including repeated and nested world-space placements.
    target_shape = terminal_shape
    if feature_ids and not imported_mesh:
        if info.get("model_type") != FEATURE_MODEL_TYPE:
            raise CadError("invalid_parameter", "feature_ids selection requires a feature_model document.")
        missing = [fid for fid in feature_ids if fid not in shape_map]
        if missing:
            raise CadError("invalid_parameter", f"Unknown shape-producing feature IDs: {missing}")
        target_shape = shape_map[feature_ids[0]]

    bounds = Bnd_Box()
    selection = None
    if imported_mesh:
        from OCP.gp import gp_Pnt

        surf = stored_surface(workspace, params)
        for corner in (surf["bounds_m"][:3], surf["bounds_m"][3:]):
            bounds.Add(gp_Pnt(*(v * 1000 for v in corner)))
        exact_volume_m3 = params["volume_mm3"] * 1e-9 if surf["is_closed"] else None
    elif role == "rigid":
        target_shape = _closed_union([shape_map[fid] for fid in feature_ids] if feature_ids else target_shape)
        exact_volume_m3 = float(_volume(target_shape)) * 1e-9
        BRepBndLib.AddOptimal_s(target_shape, bounds, False, False)
    else:
        shapes = [shape_map[fid] for fid in feature_ids] if feature_ids else [terminal_shape]
        selection = _document_selection(shapes, info, shape_map)
        bounds = selection.bounds
        exact_volume_m3 = selection.volume * 1e-9 if selection.volume is not None else None

    _part_lo_mm, _part_hi_mm = bounds.CornerMin().Coord(), bounds.CornerMax().Coord()
    _part_extents_mm = [max(0.0, float(_part_hi_mm[i] - _part_lo_mm[i])) for i in range(3)]
    if selection is not None and len(selection.parts) > 1:
        _part_extents_mm = [min(extents[i] for extents in selection.extents_mm) for i in range(3)]
    _pos_extents_mm = [e for e in _part_extents_mm if e > 1e-6]
    min_part_thickness_mm = min(_pos_extents_mm) if _pos_extents_mm else 0.0

    assembly = request.get("assembly")
    rigid_exclusions: list[dict] = []
    if role != "rigid" and exclude_rigid_overlap and assembly is not None:
        for entry in assembly:
            if entry["role"] == "rigid":
                surface = _rigid_exclusion(workspace, entry)
                entry["world_bounds_m"] = surface["bounds_m"]
                rigid_exclusions.append(surface)
    elif role != "rigid" and exclude_rigid_overlap:
        rigid_exclusions = _collect_scene_rigid_exclusions(
            workspace=workspace,
            document_id=document_id,
            revision=requested_revision,
            info=info,
            shape_map=shape_map,
            selected_feature_ids=feature_ids,
            explicit_exclude_ids=exclude_feature_ids,
        )

    # Zero-redundancy analytic fast-path for axis-aligned Box primitives (and Scene box solids)
    analytic_bounds_m = None
    if allow_analytic and selection is not None and selection.is_axis_box():
        analytic_bounds_m = [v * 1e-3 for v in (*_part_lo_mm, *_part_hi_mm)]

    analytic_rigid_overlap_warnings: list[dict] = []
    if analytic_bounds_m is not None and rigid_exclusions:
        has_interior_overlap = False
        for rex in rigid_exclusions:
            rb = rex["bounds_m"]
            overlap_axes = [
                min(analytic_bounds_m[i + 3], rb[i + 3]) - max(analytic_bounds_m[i], rb[i])
                for i in range(3)
            ]
            if all(ov > 1e-6 for ov in overlap_axes):
                has_interior_overlap = True
                break
        if has_interior_overlap:
            if not explicit_allow_analytic:
                analytic_bounds_m = None
            else:
                analytic_rigid_overlap_warnings.append({
                    "code": "ANALYTIC_BOX_RIGID_OVERLAP",
                    "severity": "warning",
                    "message": "当前可变形/流体解析长方体与已导出的刚体包围盒存在内部交叠；建议设 allow_analytic=false 以自动导出挖除刚体内部交叠粒子的 initial_particles.npz，避免 t=0 穿模冲击。",
                })

    if role != "rigid" and request.get("spacing_mm") is not None:
        _pre_sp = finite_number(request.get("spacing_mm"), "spacing_mm")
        if _pre_sp <= 0:
            raise CadError("invalid_parameter", "spacing_mm must be greater than zero for particle discretization.")
        _b_lo, _b_hi = bounds.CornerMin().Coord(), bounds.CornerMax().Coord()
        _check_spacing_mm_unit_guard(_pre_sp, max(float(_b_hi[i] - _b_lo[i]) for i in range(3)))

    check_cad_wait()
    ppc_xyz = _particle_counts(request["particles_per_axis"], maximum=8)
    ppc_axis = _particle_setting(ppc_xyz)
    if analytic_bounds_m is not None:
        if (workspace / "inputs" / f"cad-assets-{operation}").exists():
            raise CadError("operation_conflict", "This operation ID was already used for a file asset.")
        bounds_m = analytic_bounds_m
        req_sp_raw = request.get("spacing_mm")
        req_sp_val = float(req_sp_raw) if isinstance(req_sp_raw, (int, float)) and req_sp_raw > 0 else None
        if role == "deformable" and req_sp_val:
            pitch = req_sp_val / min(ppc_xyz)
            thickness = 1 / sum(1 / extent for extent in _part_extents_mm)
            if thickness < pitch:
                analytic_rigid_overlap_warnings.append(dict(
                    code="THIN_PART_UNDER_RESOLVED", severity="warning", part_id=(feature_ids or [role_tag])[0],
                    characteristic_thickness_mm=thickness, particle_spacing_mm=pitch, particle_count=0,
                    message=f"解析区域特征厚度 {thickness:g} mm，指定粒距 {pitch:g} mm，粒子由求解器初始化。"))
        guide = _build_discretization_guide(
            assembly=assembly,
            workspace=workspace,
            document_id=document_id,
            revision=requested_revision,
            current_entry={
                "role": role,
                "feature_ids": feature_ids,
                "representation": "analytic",
                "world_bounds_m": bounds_m,
                "particle_count": 0,
                "particle_spacing_m": (req_sp_val * 1e-3 / max(ppc_xyz)) if req_sp_val else None,
                "spacing_mm": req_sp_val,
                "particles_per_axis": ppc_axis,
            },
            min_part_thickness_mm=min_part_thickness_mm,
            requested_spacing_mm=req_sp_val,
            requested_ppc_axis=ppc_axis,
            extra_warnings=analytic_rigid_overlap_warnings,
        )
        check_cad_wait()
        return {
            "role": role,
            "representation": "analytic",
            "warnings": analytic_rigid_overlap_warnings,
            "per_part_particle_counts": {fid: 0 for fid in (feature_ids or [role_tag])},
            "particles_per_axis": ppc_axis,
            "analytic": {
                "kind": "box",
                "bounds_m": bounds_m,
            },
            "exact_volume_m3": exact_volume_m3,
            "world_bounds_m": bounds_m,
            "source": source,
            "discretization_guide": guide,
            "recommended_grid": guide["recommended_octree_grid"],
            "role_tag": role_tag,
            "unified_case_snippet": (
                {"rigids": [{"id": rigid_body_id, "mesh": f"asset:{role_tag}", "motion": {"kind": "fixed"}}]}
                if role == "rigid"
                else {"fluid" if role == "fluid" else "mpm": {"initial": {"kind": "box", "bounds_m": bounds_m, "npp_cell": ppc_xyz}}}
            ),
            "note": "Exact axis-aligned box detected; pass analytic bounds_m directly in UnifiedCase YAML without generating an NPZ file.",
        }

    inputs_dir = workspace / "inputs"
    inputs_dir.mkdir(exist_ok=True)
    if inputs_dir.resolve() != inputs_dir:
        raise CadError("invalid_parameter", "The inputs directory must belong to the current workspace.")
    destination = inputs_dir / f"cad-assets-{operation}"

    if role == "rigid":
        deflection_raw = request.get("deflection_mm")
        deflection_mm = finite_number(deflection_raw, "deflection_mm") if deflection_raw is not None else None
        if deflection_mm is not None and deflection_mm <= 0:
            raise CadError("invalid_parameter", "deflection_mm must be positive.")

        max_edge_raw = request.get("max_edge_mm")
        max_edge_mm = finite_number(max_edge_raw, "max_edge_mm") if max_edge_raw is not None else None
        if max_edge_mm is not None and max_edge_mm <= 0:
            raise CadError("invalid_parameter", "max_edge_mm must be positive.")

        arguments = {
            "action": "prepare_solver_assets",
            "role": role,
            "document_id": document_id,
            "revision": requested_revision,
            "feature_ids": feature_ids,
            "deflection_mm": deflection_mm,
        }
        if max_edge_mm is not None:
            arguments["max_edge_mm"] = max_edge_mm
        pose = request.get("initial_pose")
        if pose:
            arguments["initial_pose"] = pose
        recenter_to_centroid = bool(request["recenter_to_centroid"])
        raw_pivot_world = request.get("pivot_world_m")
        pivot_world_m: list[float] | None = None
        if raw_pivot_world is not None:
            if (
                not isinstance(raw_pivot_world, (list, tuple))
                or len(raw_pivot_world) != 3
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in raw_pivot_world)
            ):
                raise CadError("invalid_parameter", "pivot_world_m must contain three finite coordinates in metres.")
            pivot_world_m = [float(v) for v in raw_pivot_world]
            arguments["pivot_world_m"] = pivot_world_m
        elif recenter_to_centroid:
            arguments["recenter_to_centroid"] = True
        if request.get("role_tag") is not None:
            arguments["role_tag"] = role_tag
        bbox_diag_m = math.hypot(*_part_extents_mm) * 1e-3
        if max_edge_mm is not None:
            target_max_edge_m = max_edge_mm * 1e-3
        else:
            grid_hint_m = 0.0
            req_sp = request.get("spacing_mm")
            if isinstance(req_sp, (int, float)) and not isinstance(req_sp, bool) and math.isfinite(req_sp) and req_sp > 0:
                grid_hint_m = max(grid_hint_m, float(req_sp) * 1e-3)
            if isinstance(assembly, list):
                for entry in assembly:
                    if not isinstance(entry, dict):
                        continue
                    sp_m = entry.get("particle_spacing_m")
                    if isinstance(sp_m, (int, float)) and not isinstance(sp_m, bool) and math.isfinite(sp_m) and sp_m > 0:
                        grid_hint_m = max(grid_hint_m, float(sp_m))
            target_max_edge_m = max(bbox_diag_m / 32.0, grid_hint_m) if bbox_diag_m > 0.0 else None

        arguments["spacing_mm"] = request.get("spacing_mm")
        arguments["particles_per_axis"] = request["particles_per_axis"]
        arguments["target_max_edge_m"] = target_max_edge_m
        arguments["assembly_spacing_m"] = [
            item.get("particle_spacing_m") for item in (assembly or []) if isinstance(item, dict)
        ]
        check_cad_wait()
        if not imported_mesh:
            surf = _tessellate_solid_m(
                target_shape,
                deflection_mm=deflection_mm,
                max_edge_m=target_max_edge_m,
                max_triangles=8000,
            )
        check_cad_wait()
        if not surf["is_manifold"]:
            raise CadError("invalid_geometry", "Rigid surface mesh is non-manifold; inspect CAD fillets or self-intersections. For multi-part boolean unions (e.g., blades on a shaft), embed/overlap child solids into the host solid by 2-10 mm instead of touching tangentially.")
        if not surf["is_closed"] and not imported_mesh:
            raise CadError("invalid_geometry", "Dynamic/coupled rigid body requires a closed watertight triangle mesh.")

        from particraft_preprocessing.rigid_pose import rotation_matrix, world_vertices_m
        try:
            world_vertices = world_vertices_m(surf["vertices"], pose)
        except (TypeError, ValueError) as error:
            raise CadError("invalid_parameter", str(error)) from error

        mesh_props = _closed_mesh_mass_properties(surf["vertices"], surf["triangles"]) if surf["is_closed"] else None
        export_vertices = surf["vertices"]
        effective_pose = pose
        local_bounds_m = list(surf["bounds_m"])
        shift_local = np.zeros(3, dtype=np.float64)
        if pivot_world_m is not None or (recenter_to_centroid and mesh_props is not None):
            t0 = np.asarray(pose.get("translation_m", [0.0, 0.0, 0.0]), dtype=np.float64) if pose else np.zeros(3, dtype=np.float64)
            q0 = [float(v) for v in (pose.get("quaternion_wxyz", [1.0, 0.0, 0.0, 0.0]) if pose else [1.0, 0.0, 0.0, 0.0])]
            rot0 = rotation_matrix(q0)
            if pivot_world_m is not None:
                shift_local = rot0.T @ (np.asarray(pivot_world_m, dtype=np.float64) - t0)
            else:
                shift_local = np.asarray(mesh_props["centroid_m"], dtype=np.float64)
            if float(np.linalg.norm(shift_local)) > 1e-12:
                export_vertices = np.asarray(surf["vertices"], dtype=np.float64) - shift_local[None, :]
                t0_new = t0 + rot0 @ shift_local
                effective_pose = {
                    "translation_m": [float(v) for v in t0_new],
                    "quaternion_wxyz": q0,
                }
                local_bounds_m = [*export_vertices.min(0).tolist(), *export_vertices.max(0).tolist()]
                world_vertices = world_vertices_m(export_vertices, effective_pose)

        mass_props_payload: dict | None = None
        if mesh_props is not None:
            t_eff = np.asarray(effective_pose.get("translation_m", [0.0, 0.0, 0.0]), dtype=np.float64) if effective_pose else np.zeros(3, dtype=np.float64)
            q_eff = effective_pose.get("quaternion_wxyz", [1.0, 0.0, 0.0, 0.0]) if effective_pose else [1.0, 0.0, 0.0, 0.0]
            rot_eff = rotation_matrix(q_eff)
            local_com = np.asarray(mesh_props["centroid_m"], dtype=np.float64) - shift_local
            world_com = t_eff + rot_eff @ local_com
            mass_props_payload = {
                "volume_m3": float(mesh_props["volume_m3"]),
                "local_centroid_m": [float(v) for v in local_com],
                "world_centroid_m": [float(v) for v in world_com],
                "unit_inertia_m5": [[float(x) for x in row] for row in mesh_props["unit_inertia_m5"]],
            }

        geometry = dict(mesh_frame="local", local_bounds_m=local_bounds_m,
                        world_bounds_m=[*world_vertices.min(0).tolist(), *world_vertices.max(0).tolist()])
        if effective_pose:
            geometry["initial_pose"] = effective_pose
        features = info.get("parameters", {}).get("features", [])
        by_id = {f["id"]: f for f in features if isinstance(f, dict) and "id" in f}
        selected_feature_dicts = ([by_id[fid] for fid in feature_ids if fid in by_id]
                                  if feature_ids else features[-1:])
        # Imported triangle IDs are already stable. They have no analytic CAD face groups.
        face_groups = [] if imported_mesh else _build_rigid_face_groups(
            surf=surf,
            world_vertices=world_vertices,
            info=info,
            selected_feature_dicts=selected_feature_dicts,
            shape_map=shape_map,
        )

        # Check if any previously exported deformable/fluid NPZ in this same document revision overlaps this rigid mesh
        prior_overlap_warnings: list[dict] = []
        for folder in [*inputs_dir.glob("cad-assets-*"), *inputs_dir.glob("solver-assets-*")]:
            rec_file = folder / "receipt.json"
            p_npz = folder / "initial_particles.npz"
            if not rec_file.is_file() or not p_npz.is_file():
                continue
            try:
                rec = json.loads(rec_file.read_text("utf-8"))
                res = rec.get("result") or {}
                src = res.get("source") or {}
                if (
                    res.get("representation") != "particle_distribution_npz"
                    or src.get("document_id") != document_id
                    or src.get("revision") != requested_revision
                ):
                    continue
                with np.load(p_npz, allow_pickle=False) as pdata:
                    pts_prev = np.asarray(pdata["positions"], dtype=np.float64)
                ov_cnt = int(np.count_nonzero(_fast_contains_watertight(world_vertices, surf["triangles"], pts_prev)))
                if ov_cnt > 0:
                    prior_overlap_warnings.append({
                        "code": "RIGID_OVERLAP_IN_PREVIOUS_PARTICLES",
                        "severity": "warning",
                        "message": (
                            f"检测到先前导出的 {res.get('role')} 粒子资产（{res.get('asset_path')}）中有 {ov_cnt} 个粒子落入当前刚体内部；"
                            "请用新的 operation_id 重新导出该相，剔除刚体内部粒子。"
                        ),
                    })
            except Exception:
                continue

        with TemporaryDirectory(prefix=".cad-asset-", dir=inputs_dir) as tmp:
            stage = Path(tmp) / "bundle"
            stage.mkdir()
            npz_file = stage / "rigid_surface.npz"
            check_cad_wait()
            np.savez_compressed(
                npz_file,
                version=np.asarray(1, dtype=np.int32),
                vertices=export_vertices,
                triangles=surf["triangles"],
                face_ids=surf["face_ids"],
            )
            meta_file = stage / "rigid_surface.meta.json"
            meta_payload = {
                "format": "mpm.rigid_surface.meta/v1",
                "source": source,
                "vertex_count": int(len(export_vertices)),
                "triangle_count": int(len(surf["triangles"])),
                "face_group_count": len(face_groups),
                **geometry,
                "exact_volume_m3": exact_volume_m3,
                **({"mass_properties_unit": mass_props_payload} if mass_props_payload is not None else {}),
                "face_groups": face_groups,
            }
            meta_file.write_text(json.dumps(meta_payload, ensure_ascii=False, allow_nan=False, indent=2), "utf-8")
            digest = _file_sha256(npz_file)
            rel_path = (destination / "rigid_surface.npz").relative_to(workspace).as_posix()
            rel_meta_path = (destination / "rigid_surface.meta.json").relative_to(workspace).as_posix()
            guide = _build_discretization_guide(
                assembly=assembly,
                workspace=workspace,
                document_id=document_id,
                revision=requested_revision,
                current_entry={
                    "role": "rigid",
                    "rigid_id": rigid_body_id,
                    "role_tag": role_tag,
                    "feature_ids": feature_ids,
                    "representation": "rigid_surface_npz",
                    "world_bounds_m": geometry["world_bounds_m"],
                    "particle_count": 0,
                    "particle_spacing_m": None,
                    "asset_path": rel_path,
                    "sha256": digest,
                },
                min_part_thickness_mm=min_part_thickness_mm,
                extra_warnings=prior_overlap_warnings,
            )
            result = {
                "role": "rigid",
                "role_tag": role_tag,
                "per_part_particle_counts": {fid: 0 for fid in (feature_ids or [role_tag])},
                "representation": "rigid_surface_npz",
                "format": "mpm.rigid_surface.npz/v1",
                "asset_path": rel_path,
                "meta_path": rel_meta_path,
                "sha256": digest,
                "vertex_count": int(len(surf["vertices"])),
                "triangle_count": int(len(surf["triangles"])),
                "face_group_count": len(face_groups),
                "face_groups": face_groups,
                "is_closed": bool(surf["is_closed"]),
                **geometry,
                "exact_volume_m3": exact_volume_m3,
                **({"mass_properties_unit": mass_props_payload} if mass_props_payload is not None else {}),
                "source": source,
                "discretization_guide": guide,
                "recommended_grid": guide["recommended_octree_grid"],
                "unified_case_snippet": {
                    "grid": guide["recommended_octree_grid"],
                    "rigids": [
                        {
                            "id": rigid_body_id,
                            "mesh": f"asset:{role_tag}",
                            **({"initial_pose": effective_pose} if effective_pose else {}),
                            "motion": {"kind": "fixed"},
                        }
                    ],
                },
            }
            if imported_mesh:
                result.update(pending_registration(), surface_mode=params["surface_mode"])
                result["unified_case_snippet"]["rigids"][0]["surface_mode"] = params["surface_mode"]
            return _publish(workspace, stage, destination, operation, key, arguments, result)

    # Deformable solid or non-box fluid particle distribution NPZ v1
    raw_spacing = request.get("spacing_mm")
    if raw_spacing is None:
        _lo_auto, _hi_auto = bounds.CornerMin().Coord(), bounds.CornerMax().Coord()
        _extents = [max(1e-3, float(_hi_auto[i] - _lo_auto[i])) for i in range(3)]
        spacing_mm = round(max(min(_extents) / 6.0, max(_extents) / 32.0), 4)
    else:
        spacing_mm = finite_number(raw_spacing, "spacing_mm")
    if spacing_mm <= 0:
        raise CadError("invalid_parameter", "spacing_mm must be greater than zero for particle discretization.")
    density_raw = request["density_kg_m3"]
    density = finite_number(density_raw, "density_kg_m3")
    if density <= 0:
        raise CadError("invalid_parameter", "density_kg_m3 must be positive.")

    if request.get("defer_particles"):
        box = [v * 1e-3 for v in (*_part_lo_mm, *_part_hi_mm)]
        return _pending_distribution(workspace, request, box, len(selection.parts), role_tag, spacing_mm)

    arguments = {
        "action": "prepare_solver_assets",
        "role": role,
        "document_id": document_id,
        "revision": requested_revision,
        "feature_ids": feature_ids,
        "spacing_mm": spacing_mm,
        "particles_per_axis": ppc_axis,
        "density_kg_m3": density,
        "domain_origin_m": origin_m,
    }
    if request.get("role_tag") is not None:
        arguments["role_tag"] = role_tag
    if not exclude_rigid_overlap:
        arguments["exclude_rigid_overlap"] = False
    if exclude_feature_ids is not None:
        arguments["exclude_feature_ids"] = exclude_feature_ids
    arguments.update({k: request[k] for k in ("boundary", "fixed") if k in request})
    particle_grid = request.get("particle_grid")
    if particle_grid is not None:
        arguments["particle_grid"] = particle_grid
    if rigid_exclusions:
        arguments["rigid_exclusion_keys"] = sorted(item["key"] for item in rigid_exclusions)
    if destination.exists():
        return _published(workspace, destination, operation, key, repair=True, arguments=arguments)

    low_mm, high_mm = bounds.CornerMin().Coord(), bounds.CornerMax().Coord()
    spacing_m = spacing_mm * 1e-3
    d_p_m = spacing_m / max(ppc_xyz)
    octree_graded = False
    octree_leaf_levels: list[int] | None = None
    min_pitch: list[float] | None = None
    multi = len(selection.parts) > 1
    from particraft_preprocessing.octree_preview import build_octree_from_unified_spec
    axes, tree = {}, None
    if _is_octree_graded_particle_grid(particle_grid):
        octree_graded = True
        tree, seed_tree = build_octree_from_unified_spec(dict(particle_grid, adapt=False))
        world_candidates, candidate_sizes, fitted_pitch, min_pitch, octree_leaf_levels = _octree_particle_candidates(
            particle_grid, np.asarray(low_mm) * 1e-3, np.asarray(high_mm) * 1e-3, ppc_xyz, tree=seed_tree or tree
        )
        thin_axis = min(range(3), key=lambda i: (_part_extents_mm[i], -fitted_pitch[i]))
    else:
        if particle_grid is not None:
            sub_centers, sub_sizes = _grid_particle_axes(
                particle_grid, np.asarray(low_mm) * 1e-3, np.asarray(high_mm) * 1e-3, ppc_xyz, sparse=multi)
        else:
            sub_centers = []
            sub_sizes = []
            for i, count in enumerate(ppc_xyz):
                edges = axes["xyz"[i]] = build_axis(low_mm[i] * 1e-3, high_mm[i] * 1e-3, spacing=spacing_m)
                cell_widths = np.diff(edges)
                offsets = np.arange(count, dtype=np.float64) + 0.5
                sub_centers.append((edges[:-1, None] + (cell_widths[:, None] / count) * offsets[None, :]).ravel())
                sub_sizes.append(np.repeat(cell_widths / count, count))

        fitted_pitch = [float(widths.max()) for widths in sub_sizes]
        thin_axis = min(range(3), key=lambda i: (_part_extents_mm[i], -fitted_pitch[i]))
        total_candidates = int(len(sub_centers[0]) * len(sub_centers[1]) * len(sub_centers[2]))
        if multi:
            world_candidates, candidate_sizes = selection.cartesian_candidates(sub_centers, sub_sizes)
        else:
            if total_candidates > 5_000_000:
                raise CadError("limit_exceeded", f"Candidate subgrid ({total_candidates}) exceeds 5,000,000 points; increase spacing_mm or use compose_solver_case with contact_grading and grid_mode=orthogonal.")

            # Broadcast directly into the two final XYZ buffers in ij/C order.
            shape_xyz = tuple(map(len, sub_centers))
            world_candidates = np.empty((total_candidates, 3), dtype=np.float64)
            candidate_sizes = np.empty_like(world_candidates)
            for axis in range(3):
                dims = [1, 1, 1]
                dims[axis] = shape_xyz[axis]
                world_candidates[:, axis].reshape(shape_xyz)[:] = sub_centers[axis].reshape(dims)
                candidate_sizes[:, axis].reshape(shape_xyz)[:] = sub_sizes[axis].reshape(dims)

    # Assembly occupancy does not compute a Boolean volume. Both exact-volume
    # diagnostics are nullable together, with a reason in the particle receipt.
    volume_diagnostics = {}
    if len(world_candidates):
        inside_mask = selection.particle_mask(world_candidates, candidate_sizes, fitted_pitch_m=fitted_pitch)
        containment_method = selection.method
        volume_diagnostics = selection.diagnostics()
        volume_diagnostics.update(selection.particle_diagnostics())
        world_pts = np.ascontiguousarray(world_candidates[inside_mask], dtype=np.float64)
        domain_sizes = np.ascontiguousarray(candidate_sizes[inside_mask], dtype=np.float64)
    else:
        containment_method = "octree_empty"
        world_pts = np.empty((0, 3), dtype=np.float64)
        domain_sizes = np.empty((0, 3), dtype=np.float64)
        selection.pitch_mm = [pitch * 1000. for pitch in fitted_pitch]
    raw_particle_count = int(len(world_pts))
    excluded_rigid_count = 0
    if raw_particle_count > 0 and exclude_rigid_overlap and rigid_exclusions:
        overlap_mask = _points_inside_rigid_exclusions(world_pts, rigid_exclusions)
        excluded_rigid_count = int(np.count_nonzero(overlap_mask))
        if excluded_rigid_count > 0:
            keep_mask = ~overlap_mask
            world_pts = np.ascontiguousarray(world_pts[keep_mask], dtype=np.float64)
            domain_sizes = np.ascontiguousarray(domain_sizes[keep_mask], dtype=np.float64)

    n_particles = int(len(world_pts))
    owners = selection.owners[inside_mask] if raw_particle_count else np.empty(0, dtype=int)
    if excluded_rigid_count:
        owners = owners[keep_mask]
    if role == "deformable" and n_particles:
        from .support import particle_cells, support
        if tree is None:
            grid = particle_grid or _published_grid(workspace, arguments) or dict(axes_m=axes)
            tree, _ = build_octree_from_unified_spec(dict(grid, max_level=grid.get("max_level", 0)))
        names = [feature_ids[i] for i in selection.source_indices] if feature_ids else selection.solid_names
        info, keep = support(tree, particle_cells(tree, world_pts), world_pts, owners, names, domain_sizes.prod(1), request)
        volume_diagnostics.update(info, solid_names=names)
        if keep is not None:
            world_pts, domain_sizes, owners = world_pts[keep], domain_sizes[keep], owners[keep]
            n_particles = len(owners)
    counts = np.bincount(owners, minlength=len(selection.parts))
    pitch_mm = max(fitted_pitch) * 1000 if particle_grid is not None else spacing_mm / min(ppc_xyz)
    part_counts, thin_warnings = selection.part_sampling(feature_ids, counts, pitch_mm, role == "deformable")
    if volume_diagnostics.get("pruned_floating_islands"):
        removed = {i for part in info["floating_island_components"] for i in part["solid_indices"] if not counts[i]}
        thin_warnings = [w for w in thin_warnings if w["solid_index"] not in removed]
    if n_particles == 0:
        if particle_grid is not None:
            raise CadError("empty_discretization", "网格裁剪和刚体剔除后无粒子，请核对部件位置、网格范围及 particles_per_axis。",
                           details={"per_part_particle_counts": part_counts, "warnings": thin_warnings})
        part_bounds_m = [
            round(low_mm[0] * 1e-3, 9),
            round(low_mm[1] * 1e-3, 9),
            round(low_mm[2] * 1e-3, 9),
            round(high_mm[0] * 1e-3, 9),
            round(high_mm[1] * 1e-3, 9),
            round(high_mm[2] * 1e-3, 9),
        ]
        empty_guide = _build_discretization_guide(
            assembly=assembly,
            workspace=workspace,
            document_id=document_id,
            revision=requested_revision,
            current_entry={
                "role": role,
                "feature_ids": feature_ids,
                "representation": "particle_distribution_npz",
                "world_bounds_m": part_bounds_m,
                "particle_count": 0,
                "particle_spacing_m": d_p_m,
                "particle_spacing_xyz_m": fitted_pitch,
                "thin_axis": thin_axis,
                "spacing_mm": spacing_mm,
                "particles_per_axis": ppc_axis,
                "excluded_rigid_particles": excluded_rigid_count,
            },
            min_part_thickness_mm=min_part_thickness_mm,
            requested_spacing_mm=spacing_mm,
            requested_ppc_axis=ppc_axis,
            extra_warnings=selection.sampling_warnings(raw_particle_count),
        )
        rec_sp = round(max(0.1, min_part_thickness_mm * 0.45), 4) if min_part_thickness_mm > 0 else round(spacing_mm * 0.5, 4)
        if raw_particle_count > 0 and excluded_rigid_count == raw_particle_count:
            err_msg = (
                f"导出相 ({role}) 粒子数为 0：原采样 {raw_particle_count} 个粒子全部位于刚体内部被净空剔除；"
                "请检查部件与刚体的布尔空间关系或减小 spacing_mm。"
            )
        else:
            err_msg = (
                f"导出相 ({role}) 粒子数为 0：当前 spacing_mm={spacing_mm} mm 大于薄层厚度"
                f"（部件最小厚度约 {min_part_thickness_mm:.3g} mm）；请将 spacing_mm 减小至 <= {rec_sp} mm。"
            )
        raise CadError("empty_discretization", err_msg, details={"discretization_guide": empty_guide, "per_part_particle_counts": part_counts, "warnings": thin_warnings})

    world_origin_zero = np.zeros(3, dtype=np.float64)
    volumes = np.ascontiguousarray(np.prod(domain_sizes, axis=1), dtype=np.float64)
    masses = np.ascontiguousarray(float(density) * volumes, dtype=np.float64)
    particle_ids = np.arange(n_particles, dtype=np.int64)
    discrete_vol = float(volumes.sum())
    complete_sampling = particle_grid is None and not excluded_rigid_count
    rel_vol_err = abs(discrete_vol - exact_volume_m3) / exact_volume_m3 if exact_volume_m3 else None
    # Particle domains have finite thickness even when all centres share one coordinate.
    world_bounds_list = [
        *(world_pts - 0.5 * domain_sizes).min(axis=0).tolist(),
        *(world_pts + 0.5 * domain_sizes).max(axis=0).tolist(),
    ]

    with TemporaryDirectory(prefix=".cad-asset-", dir=inputs_dir) as tmp:
        stage = Path(tmp) / "bundle"
        stage.mkdir()
        npz_file = stage / "initial_particles.npz"
        if role == "deformable":
            np.save(stage / "solid_owners.npy", owners)
        check_cad_wait()
        np.savez_compressed(npz_file, version=np.asarray(1, dtype=np.int32), positions=world_pts,
                            domain_sizes=domain_sizes, mass=masses, volume=volumes, particle_id=particle_ids,
                            domain_origin_m=world_origin_zero, coordinate_frame=np.asarray("world"))
        digest = _file_sha256(npz_file)
        rel_path = (destination / "initial_particles.npz").relative_to(workspace).as_posix()
        guide = _build_discretization_guide(
            assembly=assembly,
            workspace=workspace,
            document_id=document_id,
            revision=requested_revision,
            current_entry={
                "role": role,
                "role_tag": role_tag,
                "feature_ids": feature_ids,
                "representation": "particle_distribution_npz",
                "world_bounds_m": world_bounds_list,
                "particle_count": n_particles,
                "particle_spacing_m": d_p_m,
                "particle_grid_source": "grid" if particle_grid is not None else "spacing_mm",
                "particle_spacing_xyz_m": fitted_pitch,
                "thin_axis": thin_axis,
                "spacing_mm": spacing_mm,
                "particles_per_axis": ppc_axis,
                "asset_path": rel_path,
                "sha256": digest,
                "excluded_rigid_particles": excluded_rigid_count,
            },
            min_part_thickness_mm=min_part_thickness_mm,
            requested_spacing_mm=spacing_mm,
            requested_ppc_axis=ppc_axis,
            extra_warnings=thin_warnings + selection.sampling_warnings(
                raw_particle_count, rel_vol_err if complete_sampling else None, complete=complete_sampling),
        )
        result = {
            "role": role,
            "role_tag": role_tag,
            "representation": "particle_distribution_npz",
            "format": "mpm.initial_distribution.npz/v1",
            "containment_method": containment_method,
            "asset_path": rel_path,
            "sha256": digest,
            "per_part_particle_counts": part_counts,
            "warnings": thin_warnings,
            "particle_count": n_particles,
            "particle_spacing_m": round(d_p_m, 9),
            "particle_grid_source": "grid" if particle_grid is not None else "spacing_mm",
            "particle_spacing_xyz_m": fitted_pitch,
            **({"octree_graded": True, "octree_leaf_levels": octree_leaf_levels, "min_particle_spacing_xyz_m": min_pitch} if octree_graded else {}),
            "particles_per_axis": ppc_axis,
            "spacing_mm": float(spacing_mm),
            "rigid_overlap_filtered": bool(exclude_rigid_overlap and len(rigid_exclusions) > 0),
            "excluded_rigid_particles": excluded_rigid_count,
            "density_kg_m3": float(density),
            "domain_origin_m": origin_m,
            "world_bounds_m": world_bounds_list,
            "local_bounds_m": [v - origin_m[i % 3] for i, v in enumerate(world_bounds_list)],
            "exact_volume_m3": exact_volume_m3,
            "discrete_volume_m3": discrete_vol,
            "relative_volume_error": rel_vol_err,
            **volume_diagnostics,
            "source": source,
            "discretization_guide": guide,
            "recommended_grid": guide["recommended_octree_grid"],
            "unified_case_snippet": {
                "grid": guide["recommended_octree_grid"],
                ("fluid" if role == "fluid" else "mpm"): {
                    "initial": {
                        "kind": "distribution",
                        "file": f"asset:{role_tag}",
                        "reference_bounds_m": world_bounds_list,
                        **({"npp_cell": ppc_xyz} if role == "fluid" else {}),
                    }
                },
            },
        }
        if explicit_allow_analytic:
            arguments["allow_analytic"] = allow_analytic
        return _publish(workspace, stage, destination, operation, key, arguments, result)


def preprocess(workspace: str, request: dict) -> dict:
    from OCP.Standard import Standard_Failure

    try:
        workspace_path = Path(workspace).resolve()
        action = request["action"]
        if action == "get_discretization_preview":
            handler = _preview
        elif action == "get_discretization_layer":
            raise CadError("invalid_request", "get_discretization_layer requires binary MPB1 transport.")
        elif action == "prepare_solver_assets":
            check_cad_wait()
            handler = _prepare_solver_assets
        else:
            handler = _generate
        return {"ok": True, "result": handler(workspace_path, request)}
    except CadError as error:
        err_payload: dict = {"code": error.code, "message": str(error)}
        if error.details is not None:
            err_payload["details"] = error.details
        return {"ok": False, "error": err_payload}
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, MemoryError, Standard_Failure) as error:
        return {"ok": False, "error": {"code": "preprocessing_failed", "message": str(error)}}
