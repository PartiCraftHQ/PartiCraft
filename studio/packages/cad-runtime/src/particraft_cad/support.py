"""Q1 support of interior particle samples on a balanced static forest."""
from itertools import product
import re

import numpy as np
from particraft_preprocessing.octree_preview import morton_encode_3d

from .errors import CadError


def particle_cells(tree, points):
    roots, local = [], []
    for axis, x in zip("xyz", points.T):
        edges = tree.axes_m[axis]
        i = np.searchsorted(edges, x, side="right") - 1
        if i.min() < 0 or i.max() >= len(edges)-1:
            raise ValueError("Particle outside grid")
        roots.append(i)
        if not tree.is_level0:
            local.append((x-edges[i]) * tree.scale / tree.widths_m[axis][i])
    root = roots[0] + tree.nx * (roots[1] + tree.ny * roots[2])
    if tree.is_level0:
        return root
    keys = root * tree.span + morton_encode_3d(np.column_stack(local), tree.max_level)
    return tree.key.searchsorted(keys, side="right") - 1


def support(tree, cells, points, owners, names, volumes, request):
    """Analyse one object. Return pre-prune statistics and a shared row mask for all particle fields."""
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import connected_components

    shape = np.array([tree.nx, tree.ny, tree.nz]) * tree.scale + 1
    stride = np.array([1, shape[0], shape[0]*shape[1]])
    size, keys = int(shape.prod()), None
    dtype = np.int32 if size < 2**31 else np.int64
    origin = (tree.integer_origin @ stride).astype(dtype)
    filled = np.bincount(cells, minlength=tree.nleaf) > 0
    active = np.flatnonzero(filled).astype(np.int32)
    corners = np.array(list(product(range(2), repeat=3)))
    probes = [origin[active, None] + tree.integer_size[active, None] * (corners @ stride)]
    # Only empty coarse leaves need extra links. Occupied neighbours already share a corner.
    offsets = (np.indices((3,)*3).reshape(3,-1).T @ stride).astype(dtype)
    for level in reversed(range(tree.max_level)):
        coarse = origin[~filled & (tree.level == level)]
        probes.append(coarse + (tree.scale >> (level+1)) * offsets[:, None])
    if size > 64 * tree.nleaf:
        keys, inverse = np.unique(np.concatenate([a.ravel() for a in probes]), return_inverse=True)
        probes = [v.reshape(a.shape) for a, v in zip(probes, np.split(inverse, np.cumsum([a.size for a in probes])))]
        size = len(keys)
    incident = np.full(size, -1, np.int32)
    incident[probes[0]] = active[:, None]
    extra = []
    for grid in (p.T for p in probes[1:]):
        for j, mid in enumerate(product(range(3), repeat=3)):
            if mid.count(1) not in (1, 2):
                continue
            # A supported edge/face midpoint transfers to its two/four Q1 masters.
            src = incident[grid[:, j]]
            hit = src >= 0
            if hit.any():
                match = np.all((2*corners == mid) | (np.array(mid) == 1), axis=1)
                dst = grid[np.ix_(hit, 2*corners[match] @ [9,3,1])]
                incident[dst] = src[hit, None]
                extra.append((np.repeat(src[hit], dst.shape[1]), dst.ravel()))
    edges = incident[probes[0]].ravel()
    graph = csr_matrix((np.ones(edges.size, bool), edges, np.r_[0, filled.cumsum(dtype=np.int32)*8]),
                       shape=(tree.nleaf, tree.nleaf))
    if extra:
        src, dst = map(np.concatenate, zip(*extra))
        graph += csr_matrix((np.ones(len(src), bool), (src, incident[dst])), graph.shape)
    leaf = connected_components(graph, directed=False)[1]
    labels = leaf[cells]
    weights = np.bincount(labels, volumes)
    main, islands = weights.argmax(), []
    result = dict(component_count=int(np.count_nonzero(weights)), main_component_fraction=float(weights[main]/weights.sum()),
                  dx_fine_m=float(tree.size_m.min()), floating_island_components=islands, disconnected_volume_fraction=0.)
    bc = request.get("boundary") or {}
    if result["component_count"] < 2 or request.get("fixed") or bc.get("solid_fixed_axes"):
        return result, None
    constrained = {main}
    walls = (bc.get("walls") or []) + (bc.get("prescribed_displacements") or [])
    faces = bc.get("faces") or []
    if isinstance(faces, dict):
        faces = [dict(plane=p, kind=k) for p, k in faces.items()]
    walls += [f for f in faces if isinstance(f, str) or isinstance(f, dict) and f.get("kind") in ("wall", "slip")]
    side = np.flatnonzero(incident >= 0) if walls else []
    coord = side if keys is None else keys[side]
    for wall in walls:
        if isinstance(wall, str):
            wall = {"plane": wall}
        if not isinstance(wall, dict) or wall.get("axes") == []:
            continue
        plane = re.fullmatch(r"([xyz])_?(min|max|sides)", str(wall.get("plane")).strip().lower())
        if not plane:
            continue
        axis = "xyz".index(plane[1])
        edges = (0, shape[axis]-1) if plane[2] == "sides" else (0 if plane[2] == "min" else shape[axis]-1)
        hit = np.isin(coord // stride[axis] % shape[axis], edges)
        if box := wall.get("bounds_m"):
            for i, name in enumerate("xyz"):
                nodes = tree.axes_m[name]
                x = np.interp((coord // stride[i] % shape[i])/tree.scale, np.arange(len(nodes)), nodes)
                hit &= (x >= box[i]) & (x <= box[i+3])
        constrained.update(leaf[incident[side[hit]]])
    keep = np.isin(labels, list(constrained))
    if keep.all():
        return result, None
    order = np.flatnonzero(~keep)
    order = order[np.argsort(labels[order], kind="stable")]
    def bounds(ids):
        xyz = points[ids]
        return xyz.min(0), xyz.max(0)
    low, high = bounds(labels == main)
    total = volumes.sum()
    for ids in np.split(order, np.flatnonzero(np.diff(labels[order]))+1):
        parts = np.unique(owners[ids]).tolist()
        lo, hi = bounds(ids)
        islands.append(dict(solid_indices=parts, solid_names=[names[i] for i in parts], particle_count=len(ids),
                            volume_fraction=float(volumes[ids].sum()/total),
                            bbox_gap_m=float(np.linalg.norm(np.maximum(0, np.maximum(lo-high, low-hi))))))
    missing = sorted({n for island in islands for n in island["solid_names"]})
    fraction = result["disconnected_volume_fraction"] = float(volumes[order].sum()/total)
    if fraction >= .10 or np.isclose(fraction, .10, rtol=1e-13, atol=0):
        hint = "若属同一结构请消除间隙并合并，若属多体接触中的独立接触体请拆分为独立物体资产 / 独立 mpm.regions。"
        gaps = ", ".join(f"{i['bbox_gap_m']:.4g}" for i in islands)
        raise CadError("major_disconnected_component",
                       f"同一物体内存在未连通大部件（{', '.join(missing)}），体积占比 {fraction:.1%} (>= 10%)，"
                       f"包围盒间隙 {gaps} m。{hint}", dict(result, solid_names=missing, hint=hint))
    result["pruned_floating_islands"] = dict(solid_names=missing, pruned_particle_count=len(order),
                                              pruned_volume_fraction=fraction)
    return result, keep
