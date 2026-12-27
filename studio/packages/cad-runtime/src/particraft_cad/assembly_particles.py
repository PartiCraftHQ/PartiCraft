"""World-grid occupancy for particle selections. All OCCT coordinates are mm."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .errors import CadError, check_cad_wait


def _solids(shape):
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    it = TopExp_Explorer(shape, TopAbs_SOLID)
    while it.More():
        check_cad_wait()
        yield it.Current()  # Includes accumulated parent Location.
        it.Next()


@dataclass
class _PartSample:
    source_mm3: float
    kept: int = 0
    exterior: int = 0
    sampled_mm3: float = 0.


def _isolated_samples(boxes, volumes):
    """Sufficient separation on one axis, including tolerance on both sides."""
    if len(boxes) < 2:
        return {}
    import numpy as np
    from OCP.Precision import Precision

    tol = Precision.Confusion_s()
    bounds = np.asarray(boxes)
    isolated = np.zeros(len(boxes), dtype=bool)
    for axis in range(3):
        order = bounds[:, 0, axis].argsort()
        low = bounds[order, 0, axis] - tol
        high = bounds[order, 1, axis] + tol
        left = np.maximum.accumulate(high)[:-1] < low[1:]
        right = high[:-1] < low[1:]
        isolated[order] |= np.r_[True, left] & np.r_[right, True]
    return {int(j): _PartSample(volumes[j]) for j in np.flatnonzero(isolated)}


class WorldSelection:
    """One material selection. The compiled terminal already carries all placements."""

    def __init__(self, shapes, *, measure_union=True, trusted=False, measurements=()):
        import numpy as np
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib
        from OCP.BRepCheck import BRepCheck_Analyzer
        from OCP.gp import gp_Identity, gp_Pnt, gp_Translation
        from OCP.TopLoc import TopLoc_Location
        from .geometry import _partner_entry
        from .preprocess import _volume

        self.parts, self.boxes, prototypes = [], [], []
        self.indices = {}
        self.source_indices = []
        volumes = []
        self.bounds = Bnd_Box()
        for source_index, shape in enumerate(shapes):
            start = len(self.parts)
            for solid in _solids(shape):
                base = solid.Located(TopLoc_Location())
                proto = _partner_entry(prototypes, base)
                if proto is None:
                    signed = _volume(base)
                    if not (math.isfinite(signed) and signed and (trusted or BRepCheck_Analyzer(base).IsValid())):
                        raise CadError("invalid_geometry", "Assembly requires valid closed solids.")
                    box = Bnd_Box()
                    cached = _partner_entry(measurements, base) if trusted else None
                    if cached:
                        for side in ("min", "max"):
                            box.Add(gp_Pnt(*cached["bounds_mm"][side]))
                        bounds = np.array([box.CornerMin().Coord(), box.CornerMax().Coord()])
                    else:
                        BRepBndLib.AddOptimal_s(base, box, False, False)
                        bounds = _bounds(base)
                    proto = dict(volume=abs(signed), box=box, bounds=bounds,
                                 orientation=(base if signed > 0 else base.Reversed()).Orientation())
                    if cached and "surface_area_mm2" in cached:
                        proto["area"] = cached["surface_area_mm2"]
                    prototypes.append((base, proto))
                volume = proto["volume"]
                solid = solid.Oriented(proto["orientation"])
                trsf = solid.Location().Transformation()
                box = proto["box"].Transformed(trsf)
                if trsf.Form() in (gp_Identity, gp_Translation):
                    self.boxes.append(proto["bounds"] + trsf.TranslationPart().Coord())
                else:
                    box = Bnd_Box()
                    BRepBndLib.AddOptimal_s(solid, box, False, False)
                    self.boxes.append(_bounds(solid))
                self.bounds.Add(box)
                self.indices[len(self.parts)] = {"prototype": proto}
                self.parts.append(solid)
                self.source_indices.append(source_index)
                volumes.append(volume)
            if len(self.parts) == start:
                raise CadError("invalid_geometry", "Preprocessing requires an exact closed solid.")
        self.volumes_mm3 = volumes
        self.extents_mm = [hi - lo for lo, hi in self.boxes]
        self.pitch_mm = None
        self.part_samples = _isolated_samples(self.boxes, volumes)
        self.seam_count = self.exterior_on = self.on_owned = self.on_unresolved = 0
        self.sampled = set()
        self.strict_interior = set()
        self.candidates = set()
        self.seams = {}
        self.volume = self._volume() if measure_union else None
        self.method = "not_performed"

    def _volume(self):
        from .preprocess import _volume

        if len(self.parts) == 1:
            return self.volumes_mm3[0]
        if len(self.parts) == 2:
            # Inclusion-exclusion is diagnostic only. Never sample a Boolean result.
            from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
            from OCP.BRepCheck import BRepCheck_Analyzer
            from OCP.collections import List_TopoDS_Shape

            a, b = self.parts
            check_cad_wait()
            common = BRepAlgoAPI_Common()
            args, tools = List_TopoDS_Shape(), List_TopoDS_Shape()
            args.Append(a)
            tools.Append(b)
            common.SetArguments(args)
            common.SetTools(tools)
            common.SetNonDestructive(True)
            common.Build()
            if common.IsDone() and not common.Shape().IsNull() and BRepCheck_Analyzer(common.Shape()).IsValid():
                overlap = _volume(common.Shape())
                va, vb = self.volumes_mm3
                if 0 <= overlap <= min(va, vb):
                    return va + vb - overlap
        return None

    def part_sampling(self, feature_ids, counts, pitch_mm, deformable):
        from .geometry import _area

        result, warnings = {}, []
        for j, solid in enumerate(self.parts):
            name = feature_ids[self.source_indices[j]] if feature_ids else str(j)
            count = int(counts[j])
            result[name] = result.get(name, 0) + count
            if not deformable:
                continue
            proto = self.indices[j]["prototype"]
            if "area" not in proto:
                proto["area"] = _area(solid)
            area = proto["area"]
            thickness = 2 * self.volumes_mm3[j] / area if area > 0 else None
            if count < 2 or (thickness is not None and thickness < pitch_mm):
                warnings.append(dict(code="THIN_PART_UNDER_RESOLVED", severity="warning",
                                     part_id=name, solid_index=j, characteristic_thickness_mm=thickness,
                                     particle_spacing_mm=pitch_mm, particle_count=count,
                                     message=f"{name} 实采 {count} 个粒子，特征厚度 {thickness} mm，粒距 {pitch_mm:g} mm。"))
        return result, warnings

    def sampling_warnings(self, count, relative_error=None, *, complete=False):
        missing = sorted(set(range(len(self.parts))) - self.sampled)
        boundary = sorted(self.sampled - self.strict_interior)
        if missing or boundary:
            volume = math.fsum(self.volumes_mm3[j] for j in missing)
            message = (f"漏采 {len(missing)} 个实体（索引 {missing[:5]}），未采样实体体积合计 {volume:.6g} mm³；"
                       f"仅边界命中 {len(boundary)} 个实体（索引 {boundary[:5]}），无严格内点。")
            if self.pitch_mm is not None:
                j, axis = min(((j, k) for j in missing + boundary for k in range(3)),
                              key=lambda pair: self.extents_mm[pair[0]][pair[1]] / self.pitch_mm[pair[1]])
                thickness, pitch = self.extents_mm[j][axis], self.pitch_mm[axis]
                if thickness < pitch:
                    message += (f"实体索引 {j} 的 {'xyz'[axis]} 向包围厚度约 {thickness:.4g} mm"
                                f" 小于当前最大粒子间距 {pitch:.4g} mm，采样分辨率不足。")
            if self.on_unresolved:
                message += f"有 {self.on_unresolved} 个边界中心无法确定归属，已保留严格分类结果。"
        elif self.on_unresolved:
            message = f"有 {self.on_unresolved} 个边界中心无法确定归属，已保留严格分类结果。"
        elif (self.exterior_on and 2 * self.exterior_on >= count) or (
                relative_error is not None and relative_error >= .25):
            message = "当前采样可能对网格位置和方向敏感，薄壁可能断开或体积偏差较大。"
        elif complete:
            for j, sample in self.part_samples.items():
                if not sample.kept or 2 * sample.exterior < sample.kept:
                    continue
                error = abs(sample.sampled_mm3 - sample.source_mm3) / sample.source_mm3
                # Chunk sums can round equality down by a few binary64 epsilons.
                if error >= .25 or math.isclose(error, .25, rel_tol=0., abs_tol=4 * math.ulp(1.)):
                    message = (f"实体索引 {j} 的边界中心占比较高，"
                               f"采样体积与该实体 CAD 体积相差约 {error:.0%}。")
                    break
            else:
                return []
        else:
            return []
        return [dict(code="THIN_LAYER_LOW_RESOLUTION", severity="warning",
                     message=message + "建议手动加密网格或增加 particles_per_axis 后复核。")]

    def particle_diagnostics(self):
        # Counts are for geometric fill, before any rigid overlap removal.
        return {
            "particle_boundary_policy": "world_half_open_v1",
            "union_seam_count": self.seam_count,
            "exterior_on_count": self.exterior_on,
            "owned_on_count": self.on_owned,
            "unresolved_on_count": self.on_unresolved,
        }

    def diagnostics(self):
        boundary_only = self.sampled - self.strict_interior
        no_interior = set(range(len(self.parts))) - self.strict_interior
        warnings = [dict(solid_index=j, **event) for j, index in self.indices.items()
                    for event in index.get("section_events", ())]
        return {
            **({"loft_section_warnings": warnings} if warnings else {}),
            "sampling_basis": "assigned_before_rigid_exclusion",
            "boundary_only_solid_count": len(boundary_only),
            "boundary_only_solid_indices": sorted(boundary_only),
            "no_strict_interior_solid_count": len(no_interior),
            "no_strict_interior_solid_indices": sorted(no_interior),
            "assembly_solid_count": len(self.parts),
            "unsampled_solid_count": len(self.parts) - len(self.sampled),
            "unsampled_solid_indices": sorted(set(range(len(self.parts))) - self.sampled),
            "no_candidate_solid_indices": sorted(set(range(len(self.parts))) - self.candidates),
            "source_bounds_m": [v * .001 for corner in (self.bounds.CornerMin(), self.bounds.CornerMax())
                                for v in corner.Coord()],
            **({"exact_volume_unavailable_reason": "assembly_union_not_built"} if self.volume is None else {}),
        }

    def cartesian_candidates(self, centers, sizes):
        """Cull empty space before allocation, retaining ij/C particle ordering."""
        import numpy as np
        from OCP.Precision import Precision

        limit = 5_000_000
        shape = tuple(map(len, centers))
        tol = Precision.Confusion_s()
        axes = [axis * 1000. for axis in centers]
        # Linear IDs, not floats, identify coincident candidates from overlapping
        # boxes. Compact in bounded batches even for many repeated instances.
        batches = []
        buffered = 0
        if math.prod(shape) > np.iinfo(np.int64).max:
            raise CadError("limit_exceeded", "Assembly lattice exceeds int64 indexing.")
        for low, high in self.boxes:
            check_cad_wait()
            spans = [range(axis.searchsorted(lo - tol), axis.searchsorted(hi + tol, "right"))
                     for axis, lo, hi in zip(axes, low, high)]
            count = math.prod(map(len, spans))
            if not count:
                continue
            if count > limit:
                raise CadError("limit_exceeded", "Assembly candidates exceed 5,000,000. Increase spacing_mm.")
            x, y, z = [np.arange(r.start, r.stop, dtype=np.int64) for r in spans]
            rows = (x[:, None] * shape[1] + y) * shape[2]
            batches.append((rows[:, :, None] + z).ravel())
            buffered += count
            if buffered >= limit:
                ids = np.unique(np.concatenate(batches))
                if len(ids) > limit:
                    raise CadError("limit_exceeded", "Assembly candidates exceed 5,000,000. Increase spacing_mm.")
                batches = [ids]
                buffered = len(ids)
        if not batches:
            return np.empty((0, 3)), np.empty((0, 3))
        ids = np.unique(np.concatenate(batches))
        ijk = np.unravel_index(ids, shape)
        return tuple(np.column_stack([a[i] for a, i in zip(values, ijk)]) for values in (centers, sizes))

    def is_axis_box(self):
        """Volume similarity alone cannot exclude small voids or cutouts."""
        from OCP.BRepAdaptor import BRepAdaptor_Surface
        from OCP.GeomAbs import GeomAbs_Plane
        from OCP.Precision import Precision
        from OCP.TopAbs import TopAbs_FACE
        from OCP.TopExp import TopExp_Explorer
        from OCP.TopoDS import TopoDS

        if len(self.parts) != 1:
            return False
        faces = TopExp_Explorer(self.parts[0], TopAbs_FACE)
        sides = set()
        while faces.More():
            surface = BRepAdaptor_Surface(TopoDS.Face(faces.Current()))
            if surface.GetType() != GeomAbs_Plane:
                return False
            plane = surface.Plane()
            direction = plane.Axis().Direction().Coord()
            axis = max(range(3), key=lambda i: abs(direction[i]))
            if any(abs(direction[i]) > Precision.Angular_s() for i in range(3) if i != axis):
                return False
            for side, point in enumerate((self.bounds.CornerMin(), self.bounds.CornerMax())):
                if plane.Distance(point) <= Precision.Confusion_s():
                    sides.add((axis, side))
                    break
            else:
                return False
            faces.Next()
        return len(sides) == 6

    def particle_mask(self, positions_m, sizes_m=None, *, fitted_pitch_m=None):
        """Use half-open ownership only for quadrature with known local widths."""
        check_cad_wait()
        self.method = "assembly_brep" if len(self.parts) > 1 else "exact_brep"
        if sizes_m is None:
            return self.classify(positions_m)
        if fitted_pitch_m is not None:
            self.pitch_mm = [pitch * 1000. for pitch in fitted_pitch_m]
        elif len(positions_m):
            import numpy as np

            widths = np.broadcast_to(sizes_m, positions_m.shape)
            pitch = (widths[0] if widths.strides[0] == 0 else widths.max(axis=0)) * 1000.
            self.pitch_mm = pitch if self.pitch_mm is None else np.maximum(self.pitch_mm, pitch)
        return _classify(self, positions_m, sizes_m)

    def classify(self, positions_m):
        return _classify(self, positions_m)


def _bounds(shape):
    import numpy as np
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, True)
    return np.array([box.CornerMin().Coord(), box.CornerMax().Coord()])


def _batch_fuse(parts):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.collections import List_TopoDS_Shape as TopTools_ListOfShape

    args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(parts[0])
    for part in parts[1:]:
        tools.Append(part)
    op = BRepAlgoAPI_Fuse()
    op.SetArguments(args)
    op.SetTools(tools)
    op.SetNonDestructive(True)
    op.SetRunParallel(True)
    op.SetToFillHistory(False)
    check_cad_wait()
    op.Build()
    check_cad_wait()
    if not op.IsDone() or op.Shape().IsNull() or not BRepCheck_Analyzer(op.Shape(), True, True).IsValid():
        raise CadError("invalid_geometry", "Cannot combine assembly solids.")
    return op.Shape()


def _local_union(parts, tol):
    """Only coincident boundary witnesses can turn ON into interior."""
    import numpy as np
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    result = _batch_fuse(parts)
    boxes = np.stack([_bounds(s) for s in parts])
    expected = np.stack([boxes[:, 0].min(0), boxes[:, 1].max(0)])
    if np.any(np.abs(_bounds(result) - expected) > 2 * tol):
        raise CadError("invalid_geometry", "Incomplete assembly seam bounds.")
    volumes = []
    uncertainty = 0.
    for shape in [*parts, result]:
        check_cad_wait()
        props = GProp_GProps()
        error = BRepGProp.VolumeProperties_s(shape, props, 1e-10, True)
        volume = props.Mass()
        if not (math.isfinite(error) and math.isfinite(volume) and volume > 0):
            raise CadError("invalid_geometry", "Invalid assembly seam volume.")
        volumes.append(volume)
        uncertainty += abs(error * volume)
    x, y, z = expected[1] - expected[0]
    uncertainty += 2 * tol * (x*y + y*z + z*x)
    actual = volumes.pop()
    if not max(volumes) - uncertainty <= actual <= sum(volumes) + uncertainty:
        raise CadError("invalid_geometry", "Incomplete assembly seam volume.")
    solids = list(_solids(result))
    if not solids:
        raise CadError("invalid_geometry", "No closed assembly seam solids.")
    return solids


def _intervals(inter, row, xyz, low, high, tol):
    """Only reuse classifications between ordered, alternating full-line crossings."""
    import numpy as np
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
    from OCP.IntCurveSurface import IntCurveSurface_In, IntCurveSurface_Out
    from OCP.TopAbs import TopAbs_IN, TopAbs_OUT

    _, y, z = xyz[row[0]]
    try:
        inter.Perform(gp_Lin(gp_Pnt(0, y, z), gp_Dir(1, 0, 0)), low, high)
        if not inter.IsDone() or inter.NbPnt() % 2:
            return None
        cuts = []
        for i in range(1, inter.NbPnt() + 1):
            t = inter.WParameter(i)
            if (not low < t < high or (cuts and t - cuts[-1] <= 2 * tol)
                    or inter.State(i) != TopAbs_IN
                    or inter.Transition(i) != (IntCurveSurface_In if i % 2 else IntCurveSurface_Out)):
                return None
            cuts.append(t)
    except CadError:
        raise
    except Exception:
        return None
    if not cuts:
        return [(row, TopAbs_OUT)]
    xx = xyz[row, 0]
    bins = np.searchsorted(cuts, xx)
    near = np.zeros(len(row), dtype=bool)
    for t in cuts:
        near |= np.abs(xx - t) <= tol
    indices = np.asarray(row)
    groups = [(indices[near], None)]
    for b in np.unique(bins[~near]):
        groups.append((indices[(bins == b) & ~near], TopAbs_IN if b % 2 else TopAbs_OUT))
    return groups


def _face_runs(solid, index, group, xyz, tol):
    """Split a proposed constant interval at independent face witnesses."""
    import numpy as np
    from OCP.IntCurvesFace import IntCurvesFace_Intersector
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt

    if "faces" not in index:
        it = TopExp_Explorer(solid, TopAbs_FACE)
        faces = []
        while it.More():
            check_cad_wait()
            face = TopoDS.Face(it.Current())
            faces.append((_bounds(face), face))
            it.Next()
        index["faces"] = faces, {}
    faces, cache = index["faces"]
    x, y, z = xyz[group[0]]
    end = xyz[group[-1], 0]
    breaks = []
    for i, ((lo, hi), face) in enumerate(faces):
        if (hi[0] < x-tol or lo[0] > end+tol or not lo[1]-tol <= y <= hi[1]+tol
                or not lo[2]-tol <= z <= hi[2]+tol):
            continue
        check_cad_wait()
        if i not in cache:
            cache[i] = IntCurvesFace_Intersector(face, tol)
        probe = cache[i]
        probe.Perform(gp_Lin(gp_Pnt(0, y, z), gp_Dir(1, 0, 0)), x-tol, end+tol)
        if not probe.IsDone():
            return [group[j:j+1] for j in range(len(group))]
        for j in range(1, probe.NbPnt()+1):
            t = probe.WParameter(j)
            breaks.extend((t-tol, t+tol))
    if not breaks:
        return [group]
    split = np.unique(np.searchsorted(xyz[group, 0], breaks))
    return np.split(group, split[(split > 0) & (split < len(group))])


def _on_shell(solid, xyz, tol):
    """OCCT ray choice can put a tangent on either side of the boundary."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer

    vertex = BRepBuilderAPI_MakeVertex(gp_Pnt(*xyz)).Vertex()
    shells = TopExp_Explorer(solid, TopAbs_SHELL)
    while shells.More():
        check_cad_wait()
        distance = BRepExtrema_DistShapeShape(vertex, shells.Current())
        if distance.IsDone() and distance.Value() <= tol:
            return True
        shells.Next()
    return False


def _mesh_states(solid, pts, tol, proto):
    import numpy as np
    from OCP.TopLoc import TopLoc_Location
    from .geometry import _trsf_matrix
    from .preprocess import _tessellate_solid_m, _fast_contains_watertight, _ray_index

    if "mesh" not in proto:
        base = solid.Located(TopLoc_Location())
        # Cavities can lose both crossings when a shell is below tessellation resolution.
        from OCP.TopAbs import TopAbs_SHELL
        from OCP.TopExp import TopExp_Explorer
        shells = TopExp_Explorer(base, TopAbs_SHELL)
        shells.Next()
        if shells.More():
            proto["mesh"] = None
            return None
        bounds = proto["bounds"] if "bounds" in proto else _bounds(base)
        delta = min(.4, max(.02, 5e-4 * max(bounds[1] - bounds[0])))
        mesh = _tessellate_solid_m(base, delta)
        proto["mesh"] = (_ray_index(mesh["vertices"], mesh["triangles"], closed=True), delta) if mesh["is_closed"] else None
    if proto["mesh"] is None:
        return None
    surface, delta = proto["mesh"]
    matrix = np.asarray(_trsf_matrix(solid.Location().Transformation().Inverted())).reshape(3, 4)
    local = (pts @ matrix[:, :3].T + matrix[:, 3]) * .001
    from particraft_preprocessing.octree_preview import _point_to_triangles_sq_dist

    # A triangle can only touch particles in all three expanded axis intervals.
    # Enumerate its shortest interval in bounded batches, then check exact distance.
    band = (3 * delta + 8 * tol) * .001
    near = np.zeros(len(pts), dtype=bool)
    order = np.argsort(local, axis=0)
    coords = np.take_along_axis(local, order, axis=0).T
    lo, hi = surface.tri_lo - band, surface.tri_hi + band
    first = np.stack([v.searchsorted(x) for v, x in zip(coords, lo.T)], axis=1)
    stop = np.stack([v.searchsorted(x, "right") for v, x in zip(coords, hi.T)], axis=1)
    axis = (stop - first).argmin(1)
    rows = np.arange(len(axis)), axis
    ends = np.cumsum(stop[rows] - first[rows])
    for start in range(0, int(ends[-1]), 200000):
        check_cad_wait()
        offset = np.arange(start, min(start + 200000, ends[-1]))
        ti = ends.searchsorted(offset, "right")
        d = axis[ti]
        pi = order[stop[ti, d] + offset - ends[ti], d]
        keep = ((local[pi] >= lo[ti]) & (local[pi] <= hi[ti])).all(1)
        pi, ti = pi[keep], ti[keep]
        d2 = _point_to_triangles_sq_dist(local[pi], surface.a[ti], surface.b[ti], surface.c[ti])
        near[pi[d2 <= band ** 2]] = True
    return near, _fast_contains_watertight(surface.vertices, surface.triangles, local[~near], index=surface)


def _states(solid, indices, xyz, low, high, tol, index):
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    from OCP.gp import gp_Pnt

    if "classifier" not in index:
        index["classifier"] = BRepClass3d_SolidClassifier(solid)
    classifier = index["classifier"]

    def point(k):
        check_cad_wait()
        classifier.Perform(gp_Pnt(*xyz[k]), tol)
        return classifier.State()

    import numpy as np

    from .loft_sections import loft_index, resolve_near, section_states
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON, TopAbs_OUT

    if "loft" not in index:
        # A worker may already have reported this solid's complete section audit.
        events = []
        index["loft"] = loft_index(solid, tol, events)
        index["section_events"] = events
    if index["loft"] is not None:
        for group, state in section_states(index["loft"], xyz, indices):
            if state is True:
                if len(group):
                    yield group, TopAbs_IN
            else:
                for k in group:
                    if _on_shell(solid, xyz[k], tol):
                        state = TopAbs_ON
                    else:
                        resolved = resolve_near(index["loft"], xyz[k], tol)
                        state = point(k) if resolved is None else (TopAbs_IN if resolved else TopAbs_OUT)
                    yield [k], state
        return

    if len(indices) >= 64:
        proto = index.setdefault("prototype", {})
        try:
            classified = _mesh_states(solid, xyz[indices], tol, proto)
        except Exception as exc:
            if not (isinstance(exc, (CadError, RuntimeError, ValueError, ImportError))
                    or type(exc).__module__.startswith("OCP.")) or getattr(exc, "code", None) == "cad_cancelled":
                raise
            proto["mesh"] = classified = None
        if classified is not None:
            near, inside = classified
            far = indices[~near]
            yield far[inside], TopAbs_IN
            yield far[~inside], TopAbs_OUT
            indices = indices[near]
            if not len(indices):
                return
    ordered = indices[np.lexsort(xyz[indices].T)]
    cuts = np.flatnonzero(np.any(np.diff(xyz[ordered, 1:], axis=0), axis=1)) + 1
    inter = index.get("inter")
    for row in np.split(ordered, cuts):
        check_cad_wait()
        groups = None
        if len(row) >= 8:
            if inter is None:
                inter = IntCurvesFace_ShapeIntersector()
                inter.Load(solid, tol)
                index["inter"] = inter
            groups = _intervals(inter, row, xyz, low, high, tol)
        for group, expected in groups or [(row, None)]:
            runs = (_face_runs(solid, index, group, xyz, tol)
                    if expected is not None and len(group) > 2 else [group])
            for run in runs:
                if (expected is not None and len(run) > 2
                        and point(run[0]) == expected and point(run[-1]) == expected):
                    yield run, expected
                else:
                    for k in run:
                        yield [k], point(k)


def classify(parts, positions_m):
    selection = WorldSelection(parts)
    return selection.classify(positions_m), selection.diagnostics()


# One world-space perturbation shared by every material. Axis flips only
# break algebraic ties on smooth faces, never rotate an edge probe.
_DIRECTION = (1., math.sqrt(2), math.sqrt(3))


def _smooth_side(face, p, tol):
    """Return membership on an oriented, trimmed face interior, else None."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.GeomAbs import GeomAbs_Plane, GeomAbs_Sphere
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON, TopAbs_REVERSED

    if face.IsNull():
        return None
    surface = BRepAdaptor_Surface(face)
    kind = surface.GetType()
    if kind == GeomAbs_Plane:
        plane = surface.Plane()
        if plane.Distance(p) > tol:
            return None
        frame = plane.Position()
        normal = frame.XDirection().Crossed(frame.YDirection())
    elif kind == GeomAbs_Sphere:
        from OCP.gp import gp_Vec
        sphere = surface.Sphere()
        radial = gp_Vec(sphere.Location(), p)
        if abs(radial.Magnitude() - sphere.Radius()) > tol or not radial.Magnitude():
            return None
        normal = radial.Normalized()
        if not sphere.Position().Direct():
            normal.Reverse()
    else:
        # For a regular curved face require an actual projection, not merely
        # a UV point in its trimming domain. Singularities use the cone path.
        from OCP.BRepLProp import BRepLProp_SLProps
        from OCP.Extrema import Extrema_ExtPS
        projection = Extrema_ExtPS(p, surface, surface.UResolution(tol), surface.VResolution(tol))
        if not projection.IsDone():
            return None
        hits = [i for i in range(1, projection.NbExt() + 1) if projection.SquareDistance(i) <= tol * tol]
        if len(hits) != 1:
            return None
        u, v = projection.Point(hits[0]).Parameter()
        props = BRepLProp_SLProps(surface, u, v, 1, tol)
        if not props.IsNormalDefined():
            return None
        normal = props.Normal()

    state = BRepClass_FaceClassifier(face, p, tol).State()
    if state == TopAbs_ON and kind == GeomAbs_Sphere:
        # A complete sphere has only a parameter seam and degenerate poles.
        from OCP.BRep import BRep_Tool
        from OCP.TopAbs import TopAbs_EDGE
        from OCP.TopExp import TopExp_Explorer
        from OCP.TopoDS import TopoDS
        edges = TopExp_Explorer(face, TopAbs_EDGE)
        while edges.More():
            check_cad_wait()
            edge = TopoDS.Edge(edges.Current())
            if not (BRep_Tool.Degenerated_s(edge) or BRep_Tool.IsClosed_s(edge, face)):
                return None
            edges.Next()
    elif state != TopAbs_IN:
        return None

    terms = [n * d for n, d in zip(normal.Coord(), _DIRECTION)]
    dot = math.fsum(terms)
    for value in (dot, *(dot - 2 * t for t in terms)):
        if abs(value) > 64 * math.ulp(1.):  # unit-normal roundoff only
            return (value < 0) != (face.Orientation() == TopAbs_REVERSED)


def _incident_side(solid, index, point, limit, tol):
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_FACE, TopAbs_IN, TopAbs_ON, TopAbs_OUT
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    if "classifier" not in index:  # original batch ran in a worker
        index["classifier"] = BRepClass3d_SolidClassifier(solid)
    classifier = index["classifier"]
    p = gp_Pnt(*point)
    classifier.Perform(p, tol)
    if classifier.State() == TopAbs_ON:
        side = _smooth_side(classifier.Face(), p, tol)
        if side is not None:
            return side

    # Test the local material cone, including reentrant edges. Keep the
    # direction fixed even for anisotropic cells and near-tangent sectors.
    for step in (32 * tol, 1024 * tol):
        check_cad_wait()
        if step * max(_DIRECTION) > limit:
            break
        probe = tuple(x + step * d for x, d in zip(point, _DIRECTION))
        if any(abs((y - x) - step * d) > tol for x, y, d in zip(point, probe, _DIRECTION)):
            break
        # A second crossing can put even a tiny probe beyond a thin wall.
        from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
        from OCP.gp import gp_Dir, gp_Lin
        if "inter" not in index:
            index["inter"] = IntCurvesFace_ShapeIntersector()
            index["inter"].Load(solid, tol)
        inter = index["inter"]
        inter.Perform(gp_Lin(p, gp_Dir(*_DIRECTION)), 0., step * math.sqrt(6) + tol)
        if not inter.IsDone() or any(inter.WParameter(i) > tol for i in range(1, inter.NbPnt() + 1)):
            return None
        classifier.Perform(gp_Pnt(*probe), tol)
        state = classifier.State()
        if state in (TopAbs_IN, TopAbs_OUT):
            return state == TopAbs_IN
        if state != TopAbs_ON:
            return None

    # Face() can be missing at tangency. Only trust a unique smooth witness.
    faces = TopExp_Explorer(solid, TopAbs_FACE)
    result = None
    while faces.More():
        check_cad_wait()
        side = _smooth_side(TopoDS.Face(faces.Current()), p, tol)
        if side is not None:
            if result is not None:
                return None
            result = side
        faces.Next()
    return result


def _boundary_owners(selection, ids, point, widths, tol):
    owners = []
    unresolved = False
    for j in ids:
        check_cad_wait()
        try:
            side = _incident_side(selection.parts[j], selection.indices[j], point, min(widths) / 256, tol)
        except Exception as exc:
            # OCP exposes independent exception classes, not a common base.
            if not type(exc).__module__.startswith("OCP."):
                raise
            # Optional OCCT witness/probe failed. Preserve strict membership.
            side = None
        if side:
            owners.append(j)
        elif side is None:
            unresolved = True
    return None if unresolved and not owners else owners


def _classify(selection, positions_m, sizes_m=None):
    import numpy as np
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.Precision import Precision
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON, TopAbs_OUT

    tol = Precision.Confusion_s()
    xyz = positions_m * 1000.
    order = np.argsort(xyz[:, 0])
    x = xyz[order, 0]
    inside = np.zeros(len(x), dtype=bool)
    parts = selection.parts
    if sizes_m is not None:
        selection.owners = np.full(len(x), -1, dtype=np.int32)
    if not len(xyz):
        return inside
    block_lo, block_hi = xyz.min(0), xyz.max(0)
    boundary = {}
    jobs = []
    buffered = 0

    samples = selection.part_samples if sizes_m is not None else {}
    if sizes_m is not None:
        widths = np.broadcast_to(sizes_m, xyz.shape)

    def consume():
        from .assembly_workers import parallel

        results = parallel(selection.parts, jobs, xyz, tol, selection.indices)
        for j, ix, low, high in jobs:
            check_cad_wait()
            index = selection.indices[j]
            if results is None:
                groups = _states(parts[j], ix, xyz, low, high, tol, index)
            else:
                states, events = results.pop(j)
                index.setdefault("section_events", events)
                groups = ((ix[states == int(state)], state) for state in (TopAbs_IN, TopAbs_ON))
            for group, state in groups:
                if not len(group):
                    continue
                if state == TopAbs_IN:
                    if sizes_m is not None:
                        selection.owners[np.asarray(group)[~inside[group]]] = j
                    inside[group] = True
                    selection.sampled.add(j)
                    selection.strict_interior.add(j)
                elif state == TopAbs_ON:
                    for k in group:
                        boundary.setdefault(k, []).append(j)
                elif state != TopAbs_OUT:
                    raise CadError("invalid_geometry", "Unknown assembly containment.")
            # No other solid can own a row of this isolated box. Reduce once
            # per block, even when the serial classifier yields tiny groups.
            if j in samples:
                sample = samples[j]
                kept = ix[inside[ix]]
                sample.kept += len(kept)
                if widths.strides[0] == 0:
                    sample.sampled_mm3 += len(kept) * math.prod(widths[0]) * 1e9
                else:
                    dx, dy, dz = widths[kept].T
                    sample.sampled_mm3 += (dx * dy * dz).sum(dtype=float) * 1e9
        jobs.clear()

    for j in range(len(parts)):
        check_cad_wait()
        low, high = selection.boxes[j]
        lo, hi = low - tol, high + tol
        if np.any(block_hi < lo) or np.any(block_lo > hi):
            continue
        ix = order[x.searchsorted(lo[0]):x.searchsorted(hi[0], "right")]
        ix = ix[((xyz[ix] >= lo) & (xyz[ix] <= hi)).all(1)]
        if not len(ix):
            continue
        selection.candidates.add(j)
        # Bound queued indices even for millions of coincident instances.
        # Never split an entity's rows or change a section's original batch.
        if jobs and (buffered + len(ix) > 1_000_000 or len(jobs) >= 4096):
            consume()
            buffered = 0
        jobs.append((j, ix, lo[0], hi[0]))
        buffered += len(ix)
    if jobs:
        consume()
    cache = selection.seams
    for k, ids in boundary.items():
        check_cad_wait()
        if inside[k] or len(ids) < 2:
            continue
        key = tuple(ids)
        if key not in cache:
            union = _local_union([parts[j] for j in ids], tol)
            cache[key] = [BRepClass3d_SolidClassifier(s) for s in union]
        for classifier in cache[key]:
            classifier.Perform(gp_Pnt(*xyz[k]), tol)
            if classifier.State() == TopAbs_IN:
                inside[k] = True
                if sizes_m is not None:
                    selection.owners[k] = ids[0]
                    selection.seam_count += 1
                    selection.sampled.update(ids)
                break
            if classifier.State() not in (TopAbs_ON, TopAbs_OUT):
                raise CadError("invalid_geometry", "Unknown assembly seam containment.")
    if boundary and sizes_m is not None:
        for k, ids in boundary.items():
            if inside[k]:
                continue
            selection.exterior_on += 1
            owners = _boundary_owners(selection, ids, xyz[k], widths[k] * 1000., tol)
            # An isolated exterior center can only belong to its sole incident solid.
            sample = samples.get(ids[0]) if len(ids) == 1 else None
            if sample is not None:
                sample.exterior += 1
                if owners:
                    sample.kept += 1
                    sample.sampled_mm3 += math.prod(widths[k]) * 1e9
            if owners is None:
                selection.on_unresolved += 1  # retain strict membership
            elif owners:
                selection.owners[k] = min(owners)
                selection.on_owned += 1
                selection.sampled.update(owners)
                inside[k] = True
    return inside
