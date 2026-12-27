"""Conservative planar sections of monotone, untrimmed B-spline lofts."""
from __future__ import annotations

from math import atan2, hypot, log, pi, sqrt

import numpy as np

from .errors import CadError, check_cad_wait


def _rectangle(face, surface, resolution):
    """Require exactly four iso edges traversing the entire parameter box."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve2d
    from OCP.GeomAbs import GeomAbs_Line, GeomAbs_BSplineCurve
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    bounds = np.array(surface.Bounds()).reshape(2, 2)
    sides = []
    it = TopExp_Explorer(face, TopAbs_EDGE)
    count = 0
    while it.More():
        count += 1
        curve = BRepAdaptor_Curve2d(TopoDS.Edge(it.Current()), face)
        ends = [curve.Value(t).Coord() for t in (curve.FirstParameter(), curve.LastParameter())]
        if curve.GetType() == GeomAbs_BSplineCurve:
            b = curve.BSpline()
            poles = [b.Pole(i+1).Coord() for i in range(b.NbPoles())]
        elif curve.GetType() == GeomAbs_Line:
            poles = ends
        else:
            return False
        for k in range(2):
            for side in range(2):
                if (np.max(np.abs(np.asarray(poles)[:, k] - bounds[k, side])) <= resolution[k]
                        and np.max(np.abs(np.sort(np.asarray(ends)[:, 1-k]) - bounds[1-k])) <= resolution[1-k]):
                    sides.append((k, side))
        it.Next()
    return count == len(sides) == len(set(sides)) == 4


def loft_index(solid, tol, diagnostics=None):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane, GeomAbs_BSplineSurface
    from OCP.TopAbs import TopAbs_FACE, TopAbs_EDGE, TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    axis = None
    panels = []
    stations = []
    signs = []
    guard = max(tol, BRep_Tool.MaxTolerance_s(solid, TopAbs_EDGE),
                BRep_Tool.MaxTolerance_s(solid, TopAbs_VERTEX))
    it = TopExp_Explorer(solid, TopAbs_FACE)
    faces = []
    while it.More():
        faces.append(TopoDS.Face(it.Current()))
        it.Next()
    for face in sorted(faces, key=lambda f: BRepAdaptor_Surface(f).GetType() != GeomAbs_Plane):
        check_cad_wait()
        a = BRepAdaptor_Surface(face)
        guard = max(guard, BRep_Tool.Tolerance_s(face))
        if a.GetType() == GeomAbs_Plane:
            n = np.abs(a.Plane().Axis().Direction().Coord())
            k = int(n.argmax())

            box = Bnd_Box()
            BRepBndLib.AddOptimal_s(face, box, False, False)
            lo, hi = box.CornerMin().Coord()[k], box.CornerMax().Coord()[k]
            if hi-lo > 4*guard:
                return None
            stations.extend((lo, hi))
        elif a.GetType() == GeomAbs_BSplineSurface:
            b = a.BSpline()  # world location included
            if (b.IsVPeriodic() or b.IsUPeriodic() or b.IsVRational()
                    or b.UDegree() not in (1, 3)
                    or not _rectangle(face, b, (a.UResolution(tol), a.VResolution(tol)))):
                return None
            poles = np.array([[b.Pole(u+1, v+1).Coord() for v in range(b.NbVPoles())]
                              for u in range(b.NbUPoles())])
            # Cubic sections must each close on their own. Pairing separate
            # curved panels by nearby endpoints alone cannot distinguish
            # swapped seams on a twisted loft. Leave these to the BRep path.
            if b.UDegree() == 3 and not b.IsUClosed():
                return None
            spread = np.ptp(poles, axis=0).max(0)
            k = int(spread.argmin()) if axis is None else axis
            diff = np.diff(poles[0, :, k])
            if spread[k] > tol or not (np.all(diff > tol) or np.all(diff < -tol)):
                return None
            # Bound transverse drift when replacing the slightly nonplanar
            # section by a constant-v isocurve. Derivative control differences
            # share positive basis weights in numerator and denominator.
            slope = np.max(np.abs(np.diff(poles, axis=1) / diff[None, :, None]))
            guard = max(guard, (spread[k] + tol) * (1 + slope))
            ends = poles[0, [0, -1], k]
            stations.extend(ends)
            from OCP.TopAbs import TopAbs_FORWARD
            signs.append((1 if face.Orientation() == TopAbs_FORWARD else -1) * np.sign(ends[1]-ends[0]))
            panels.append((b, *ends))
        else:
            return None
        if axis is not None and k != axis:
            return None
        axis = k
    if panels:
        from functools import lru_cache, partial

        events = _audit_sections(axis, panels, signs, tol)
        if diagnostics is not None:
            diagnostics.extend(events)
        # Reuse sections when the publisher splits a plane over multiple blocks.
        section = lru_cache(maxsize=512)(partial(_section, axis, panels, np.array(stations), guard * 8, events, tol))
        return axis, section, guard * 8


def _section(axis, panels, stations, guard, events, tol, level):
    if any(abs(level-e["level_mm"]) <= tol for e in events):
        raise CadError("invalid_geometry", f"Degenerate loft section on axis {axis} at {level} mm.")
    from OCP.GeomConvert import GeomConvert_BSplineCurveToBezierCurve

    if np.min(np.abs(stations - level)) <= guard:
        return None
    cycles = []
    segments = []
    weights = []
    for b, start, stop in panels:
        check_cad_wait()
        if not min(start, stop) < level < max(start, stop):
            continue
        u, _, lo, hi = b.Bounds()
        if b.VDegree() == 1 and b.NbVPoles() == 2:
            v = lo + (hi-lo) * ((level-start)/(stop-start))
        else:
            for _ in range(50):
                v = (lo+hi)/2
                if (b.Value(u, v).Coord()[axis] < level) == (start < stop):
                    lo = v
                else:
                    hi = v
        if abs(b.Value(u, v).Coord()[axis]-level) > guard:
            return None
        curve = b.VIso(v)
        if curve.Degree() == 1:
            if curve.NbPoles() - 1 + len(segments) > 512:
                return None
            p = [curve.Pole(j+1).Coord() for j in range(curve.NbPoles())]
            weights.extend([(1.,)*4] * (len(p)-1))
            segments.extend((a, a, z, z) for a, z in zip(p, p[1:]))
        elif curve.Degree() == 3:
            arcs = GeomConvert_BSplineCurveToBezierCurve(curve)
            if arcs.NbArcs() + len(segments) > 512:
                return None
            cycles.append(range(len(segments), len(segments)+arcs.NbArcs()))
            for j in range(arcs.NbArcs()):
                arc = arcs.Arc(j+1)
                weights.append([arc.Weight(m+1) for m in range(4)])
                segments.append([arc.Pole(m+1).Coord() for m in range(4)])
        else:
            return None
    if not segments:
        return None
    p = np.delete(np.array(segments), axis, axis=2)
    # Closed cubic panels carry their own topology. Coordinate clustering
    # loses the continuation at a knot visited twice by the same contour.
    joints = []
    linear = np.ones(len(p), dtype=bool)
    for cycle in cycles:
        linear[cycle] = False
        joints.extend((i, -1, j, 0) for i, j in zip(cycle, [*cycle[1:], cycle.start]))
        ends = p[cycle, -1]
        starts = np.roll(p[cycle, 0], -1, axis=0)
        if np.max(abs(ends-starts)) > guard:
            return None
        p[cycle, -1] = (ends+starts)/2
        p[cycle, 0] = np.roll(p[cycle, -1], 1, axis=0)
    if linear.any():
        ends = p[linear][:, [0, -1]].reshape(-1, 2)
        links = np.max(abs(ends[:, None] - ends), axis=2) <= guard
        if not np.all(links.sum(1) == 2):
            return None
        p[linear, 0], p[linear, -1] = ((links @ ends) / 2).reshape(-1, 2, 2).transpose(1, 0, 2)
        if cycles:
            ids = np.flatnonzero(linear)
            for u, v in zip(*np.nonzero(np.triu(links, 1))):
                joints.append((ids[u//2], -(u%2), ids[v//2], -(v%2)))
    weights = np.asarray(weights)
    pending = []
    overlaps = {}
    if _simple(p, weights, pending, joints or None, overlaps) is False:
        raise CadError("invalid_geometry", f"Self-intersecting loft section on axis {axis} at {level} mm.")
    if not pending:
        return p, weights
    section = (p, weights, np.asarray(pending))
    return (*section, overlaps) if overlaps else section


def _crossings(p, x, y, pad):
    # A positive-weight Bezier arc and its chord are homotopic inside
    # the control hull. Bound the hull by its box and a strip about the
    # chord. Only centers inside both can be affected by the substitution.
    a, z = p[:, 0], p[:, -1]
    dx, dy = (z-a).T
    width = np.max(abs((p[:, :, 0]-a[:, :1])*dy[:, None]
                       - (p[:, :, 1]-a[:, 1:])*dx[:, None]), axis=1)
    width += pad * (abs(dx)+abs(dy))
    left, bottom = (p.min(1)-pad).T
    right, top = (p.max(1)+pad).T
    cross = (x-a[:, 0])*dy - (y-a[:, 1])*dx
    unsure = ((x >= left) & (x <= right) & (y >= bottom) & (y <= top)
              & (abs(cross) <= width))
    hits = ((a[:, 1] > y) != (z[:, 1] > y)) & ((cross < 0) == (dy > 0))
    return hits, unsure


def _parity(p, weights, points, pad, depth=10):
    x, y = points.T
    hits, unsure = _crossings(p, x[:, None], y[:, None], pad)
    inside = ((hits & ~unsure).sum(axis=1) % 2).astype(bool)
    ids, arcs = np.nonzero(unsure)
    if len(ids):
        # Subdivide just the unresolved (center, arc) pairs in homogeneous
        # coordinates. Never count a parent chord as well as its children.
        w = weights[arcs, :, None]
        q = np.concatenate((p[arcs]*w, w), axis=2)
        for _ in range(depth):
            if not len(ids) or len(ids) > 50000:
                break
            check_cad_wait()
            a, b, c, d = q.transpose(1, 0, 2)
            ab, bc, cd = (a+b)/2, (b+c)/2, (c+d)/2
            l, r = (ab+bc)/2, (bc+cd)/2
            mid = (l+r)/2
            q = np.concatenate((np.stack((a, ab, l, mid), 1), np.stack((mid, r, cd, d), 1)))
            ids = np.tile(ids, 2)
            hits, unsure = _crossings(q[:, :, :2]/q[:, :, 2:], x[ids], y[ids], pad)
            np.logical_xor.at(inside, ids[hits & ~unsure], True)
            ids, q = ids[unsure], q[unsure]
    inside[ids] = False
    return inside, np.unique(ids)


def section_states(index, xyz, indices):
    """Yield only certified labels. The caller point-tests remaining indices."""
    axis, get_section, guard = index
    ordered = indices[np.argsort(xyz[indices, axis])]
    for row in np.split(ordered, np.flatnonzero(np.diff(xyz[ordered, axis]))+1):
        check_cad_wait()
        section = get_section(xyz[row[0], axis])
        if section is None:
            yield row, None
            continue
        p, weights = section[:2]
        for batch in np.array_split(row, 1 + len(row)*len(p)//250000):
            points = np.delete(xyz[batch], axis, axis=1)
            inside, unsure = _parity(p, weights, points, 4*guard)
            if len(section) > 2:
                local = _unresolved(points, 4*guard, *section[2:])
                inside[local] = False
                unsure = np.union1d(unsure, np.flatnonzero(local))
            yield batch[inside], True
            yield batch[unsure], None


def _ray_parity(p, weights, point):
    # Independent ray through the actual rational arcs. Avoid vertices,
    # grazing roots and ill-conditioned directions instead of rounding them.
    for direction in ((0., 1.), (1., 0.), (2., 3.), (-3., 5.), (7., -2.)):
        check_cad_wait()
        x, y = ((p-point) @ np.array([direction, (-direction[1], direction[0])]).T).transpose(2, 0, 1)
        eps = np.finfo(float).eps * 256 * max(abs(x).max(), abs(y).max())
        if np.any(abs(y[:, [0, -1]]) <= eps):
            continue
        count = 0
        for i in np.flatnonzero((y.min(1) < 0) & (y.max(1) > 0)):
            w = weights[i] / weights[i].max()
            a, b, c, d = y[i]*w
            roots = np.roots([d-3*c+3*b-a, 3*(c-2*b+a), 3*(b-a), a])
            for root in roots:
                t = root.real
                if not 0 < t < 1 or abs(root.imag) > 1e-7:
                    continue
                h = 1-t
                basis = w*np.array([h**3, 3*h*h*t, 3*h*t*t, t**3])
                if (root.imag or abs(basis @ y[i]) > eps*basis.sum()
                        or abs(basis @ x[i]) <= eps*basis.sum()):
                    break
                count += int(basis @ x[i] > 0)
            else:
                continue
            break
        else:
            return bool(count % 2)
    return None


def resolve_near(index, xyz, tol):
    axis, get_section, guard = index
    section = get_section(xyz[axis])
    if section is None:
        return None  # station or unsupported section
    point = np.delete(xyz, axis)
    if len(section) > 2 and _unresolved(point[None], 4*guard, *section[2:])[0]:
        return None
    inside, pending = _parity(*section[:2], point[None], tol/16, depth=30)
    if len(pending) or _ray_parity(*section[:2], point) != inside[0]:
        raise CadError("invalid_geometry", f"Ambiguous loft boundary at {xyz.tolist()} mm.")
    return bool(inside[0])


def _unresolved(points, pad, boxes, overlaps=None):
    mask = np.zeros(len(points), dtype=bool)
    for i, (lo, hi) in enumerate(boxes):
        local = np.all((points >= lo-pad) & (points <= hi+pad), axis=1)
        if overlaps and i in overlaps:
            # A folded arc can have a large empty bounding box. Refine
            # only against actual query points, never against its copy.
            q = overlaps[i]
            ids = np.flatnonzero(local)
            if len(ids):
                _, near = _parity(q[:, :, :2], q[:, :, 2], points[ids], pad, depth=30)
                mask[ids[near]] = True
        else:
            mask |= local
    return mask


def _split_arc(q, fraction=.5):
    # Rational de Casteljau. Keep Cartesian endpoints bit-identical at seams.
    def mix(a, b):
        w = (1-fraction)*a[2]+fraction*b[2]
        t = fraction*b[2]/w
        return (a[0]+t*(b[0]-a[0]), a[1]+t*(b[1]-a[1]), w)

    a, b, c, d = q
    ab, bc, cd = mix(a, b), mix(b, c), mix(c, d)
    l, r = mix(ab, bc), mix(bc, cd)
    mid = mix(l, r)
    return (a, ab, l, mid), (mid, r, cd, d)


def _bounds(q):
    x, y, _ = zip(*q)
    return (min(x), min(y)), (max(x), max(y))


def _strip(a, b, eps):
    # Project both hulls onto the normal of a's chord. A crossing is
    # certified only if BOTH arcs traverse the other's entire strip:
    # the two signed projections then have opposite signs on opposite
    # faces of the parameter square (Poincare-Miranda).
    x, y, _ = a[0]
    dx, dy = a[-1][0]-x, a[-1][1]-y
    pad = eps*(abs(dx)+abs(dy))
    u, v = ((i-x)*dy-(j-y)*dx for i, j, _ in a[1:3])
    lo, hi = min(0., u, v)-pad, max(0., u, v)+pad
    z = [(i-x)*dy-(j-y)*dx for i, j, _ in b]
    if min(z) > hi or max(z) < lo:
        return -1
    return int(min(z[0], z[-1]) < lo and max(z[0], z[-1]) > hi)


def _seam_only(a, b, eps):
    # A supporting line through the common endpoint with the two open
    # arcs strictly on opposite sides allows even tangent continuations.
    x, y, _ = a[0]
    ax, ay = a[-1][0]-x, a[-1][1]-y
    bx, by = b[-1][0]-x, b[-1][1]-y
    na, nb = hypot(ax, ay), hypot(bx, by)
    dx, dy = ax*nb-bx*na, ay*nb-by*na
    pad = eps*(abs(dx)+abs(dy))
    return (na > eps and nb > eps and pad > 0
            and all((i == x and j == y) or (i-x)*dx+(j-y)*dy > pad for i, j, _ in a[1:])
            and all((i == x and j == y) or (i-x)*dx+(j-y)*dy < -pad for i, j, _ in b[1:]))


def _flat(q, eps):
    # Positive weights keep the entire arc in this chord strip. Two
    # opposite crossings with a resolved excursion cannot share a pair
    # of flat spans: between the roots both chords stay within roundoff.
    x, y, _ = q[0]
    dx, dy = q[-1][0]-x, q[-1][1]-y
    length = hypot(dx, dy)
    if length <= eps:
        return all(hypot(i-x, j-y) <= eps for i, j, _ in q[1:])
    return all(abs((i-x)*dy-(j-y)*dx) <= eps*length for i, j, _ in q[1:3])


def _neighborhood(arc, before, after, radius, eps, *, at_start=False):
    # Neighbours point away from the joint. Trim by control hull size,
    # keeping the endpoint fixed, including at artificial subdivision cuts.
    def trim(q):
        x, y, _ = q[0]
        while not (all(max(abs(i-x), abs(j-y)) <= radius for i, j, _ in q)
                   and _flat(q, eps)):
            q = _split_arc(q)[0]
        return q

    chain = [trim(arc) if at_start else arc]
    if before:
        chain.insert(0, trim(before)[::-1])
    if after and not at_start:
        chain.append(trim(after))
    return chain


def _crosses_joint(a, b, eps):
    # Degree of A(s)-B(t) around the parameter rectangle. Each boundary
    # span lies in a positive-weight control hull. Only replace it by its
    # chord when an open half-plane excludes zero throughout the hull.
    # Nonzero winding proves a crossing even for two corners. Tangencies
    # cancel, and a shared boundary point leaves the test inconclusive.
    angle = 0.
    for chain, point, sign in ((a, b[0][0], 1), (b, a[-1][-1], 1),
                               (a, b[-1][-1], -1), (b, a[0][0], -1)):
        x, y, _ = point
        for q in chain:
            lo, hi = _bounds(q)
            if lo[0]-eps <= x <= hi[0]+eps and lo[1]-eps <= y <= hi[1]+eps:
                # Every span here is already flat. If the chord strip
                # cannot exclude this point, the boundary is ambiguous
                # at coordinate resolution.
                if _strip(q, (point,)*4, eps) >= 0:
                    return False
            u, v = q[0][0]-x, q[0][1]-y
            r, t = q[-1][0]-x, q[-1][1]-y
            angle += sign*atan2(u*t-v*r, u*r+v*t)
    return abs(angle) > pi


def _local_crossing(a, b, radius, eps, *, at_start=False):
    # A neighbour can contain another root of opposite degree. Shrink
    # across knots down to coordinate resolution before leaving a contact
    # unresolved. The interior spans have already passed the strip bound.
    radius = max(radius, 8*eps)
    while radius >= 8*eps:
        if _crosses_joint(_neighborhood(*a, radius, eps, at_start=at_start),
                          _neighborhood(*b, radius, eps, at_start=at_start), eps):
            return True
        if not at_start and not (a[1] or a[2] or b[1] or b[2]):
            break
        radius *= .25
    return False


def _arc_parameter(q, point, eps):
    """Invert the monotone projection certified when building pieces."""
    x, y, _ = point
    lo, hi = _bounds(q)
    if not (lo[0]-eps <= x <= hi[0]+eps and lo[1]-eps <= y <= hi[1]+eps):
        return None

    def close(p):
        return max(abs(p[0]-x), abs(p[1]-y)) <= eps

    if close(q[0]):
        return 0.
    if close(q[-1]):
        return 1.
    dx, dy = q[-1][0]-q[0][0], q[-1][1]-q[0][1]
    for k in sorted((0, 1), key=lambda k: -abs(q[-1][k]-q[0][k])):
        delta = q[-1][k]-q[0][k]
        if delta and all((v[k]-u[k])*delta >= 0 for u, v in zip(q, q[1:])):
            dx, dy = (delta, 0.) if k == 0 else (0., delta)
            break
    left, right = 0., 1.
    while left < (t := (left+right)/2) < right:
        first, last = _split_arc(q, t)
        p = first[-1]
        if p[0] == x and p[1] == y:
            return t
        if (p[0]-x)*dx+(p[1]-y)*dy < 0:
            left = t
            child = last
        else:
            right = t
            child = first
        if _strip(child, (point,)*4, eps) < 0:
            return None
    for t in (left, right):
        if close(_split_arc(q, t)[0][-1]):
            return t
    return None


def _arc_interval(context, start, end):
    q, before, after = context
    tails = []
    if end < 1:
        q, right = _split_arc(q, end)
        tails.append((right, q[::-1], after))
    if start > 0:
        left, q = _split_arc(q, start/end)
        tails.append((left, before, q))
    return q, tails


def _overlap_interval(A, B, eps):
    # An overlap of two injective pieces ends at endpoints of their
    # parameter domains. Endpoint incidence alone does not prove equality.
    a, b = A[0], B[0]
    matches = set()
    for i, t in ((0, 0.), (-1, 1.)):
        u = _arc_parameter(b, a[i], eps)
        if u is not None:
            matches.add((t, u))
        u = _arc_parameter(a, b[i], eps)
        if u is not None:
            matches.add((u, t))
    if len(matches) != 2:
        return None
    (s, u), (t, v) = sorted(matches)
    if s == t or u == v:
        return None
    p, tails_a = _arc_interval(A, s, t)
    q, tails_b = _arc_interval(B, min(u, v), max(u, v))
    if u > v:
        q = q[::-1]
    if any(max(abs(x-i), abs(y-j)) > eps
           for (x, y, _), (i, j, _) in zip(p, q)):
        return None
    # Weight ratios must form a geometric progression (positive
    # fractional-linear reparameterization). Bound their effect in mm.
    ratios = [log(x[2])-log(y[2]) for x, y in zip(p, q)]
    lo, hi = _bounds(p)
    size = max(hi[0]-lo[0], hi[1]-lo[1])
    if size <= eps or any(abs(ratios[k]-ratios[0]-k*(ratios[3]-ratios[0])/3)*size > eps
                          for k in (1, 2)):
        return None
    # By injectivity neither tail can revisit its own shared interval.
    # Only tail vs tail can still contain an isolated crossing.
    return p, [(x, y, False) for x in tails_a for y in tails_b]


def _simple(p, weights, pending=None, joints=None, overlaps=None):
    """False for proven crossings, None for unresolved local contacts."""
    if joints is None and np.array_equal(p[:, 0], p[:, 1]) and np.array_equal(p[:, 2], p[:, 3]):
        import shapely

        lines = shapely.linestrings(p[:, [0, -1]])
        return bool(shapely.is_simple(shapely.multilinestrings(lines)))

    if pending is None:
        pending = []
    origin = p[0, 0]
    p = p-origin
    span = float(np.ptp(p.reshape(-1, 2), axis=0).max())
    eps = 128*float(np.finfo(float).eps)*span
    if not eps:
        pending.append((origin, origin))
        return None
    # A positive fractional-linear reparameterization multiplies weight
    # k by r**k. Balance endpoint weights without changing the locus.
    if np.any(weights[:, 0] != weights[:, -1]):
        logs = np.log(weights)
        logs -= logs[:, :1]+(logs[:, -1:]-logs[:, :1])*np.linspace(0, 1, 4)
        weights = np.exp(logs-logs.max(axis=1, keepdims=True))
    q = np.concatenate((p, weights[..., None]), axis=2).tolist()
    # A monotone nonconstant coordinate implies injectivity for positive
    # rational Bernstein weights. Split only arcs lacking this certificate.
    pieces = []
    starts = {}
    stack = [(arc, i) for i, arc in reversed(list(enumerate(q)))]
    while stack:
        arc, source = stack.pop()
        starts.setdefault(source, len(pieces))
        x, y, _ = zip(*arc)
        dx, dy = x[-1]-x[0], y[-1]-y[0]
        if (any((a < d and a <= b <= c <= d) or (a > d and a >= b >= c >= d)
                for a, b, c, d in (x, y))
                or all((x[k+1]-x[k])*dx+(y[k+1]-y[k])*dy > eps*hypot(dx, dy)
                       for k in range(3))):
            pieces.append(arc)
        elif max(max(x)-min(x), max(y)-min(y)) <= eps:
            pending.append(_bounds(arc))
            pieces.append(arc)
        else:
            stack.extend((child, source) for child in reversed(_split_arc(arc)))

    starts[len(q)] = len(pieces)
    # Preserve endpoint identity, including separate visits to the same
    # coordinates and opposite orientations of linear panel edges.
    if joints is None:
        joints = [(i, -1, (i+1) % len(q), 0) for i, arc in enumerate(q)
                  if arc[-1][:2] == q[(i+1) % len(q)][0][:2]]
    mates = {}
    for i, u, j, v in joints:
        left = (starts[i+1]-1 if u else starts[i], u)
        right = (starts[j+1]-1 if v else starts[j], v)
        mates[left], mates[right] = right, left
    for k in range(len(q)):
        for i in range(starts[k]+1, starts[k+1]):
            mates[i-1, -1], mates[i, 0] = (i, 0), (i-1, -1)

    def oriented(i, end):
        return pieces[i][::-1] if end else pieces[i]

    def context(i, end):
        def neighbor(side):
            mate = mates.get((i, side))
            return oriented(*mate) if mate else None

        return oriented(i, end), neighbor(end), neighbor(-1-end)

    # Broad phase on the original control hulls, never on sampled chords.
    xy = np.asarray(pieces)[:, :, :2]
    lo, hi = xy.min(1), xy.max(1)
    overlap = (lo[:, None, 0] <= hi[:, 0]+eps) & (lo[:, None, 1] <= hi[:, 1]+eps)
    pairs = np.nonzero(np.triu(overlap & overlap.T, 1))
    for i, j in zip(*pairs):
        a, b = pieces[i], pieces[j]
        seam = next(((u, v) for u in (0, -1) for v in (0, -1)
                     if a[u][0] == b[v][0] and a[u][1] == b[v][1]), None)
        u, v = seam or (0, 0)
        A, B = context(i, u), context(j, v)
        a, b = A[0], B[0]
        if seam is not None and mates.get((i, u)) != (j, v):
            if _local_crossing(A, B, span, eps, at_start=True):
                return False
            x, y, _ = a[0]
            pending.append(((x-eps, y-eps), (x+eps, y+eps)))
        check_cad_wait()
        if seam is not None and _seam_only(a, b, eps):
            continue
        shared = _overlap_interval(A, B, eps)
        if shared is not None:
            common, stack = shared
            if overlaps is not None:
                arc = np.array([common])
                arc[:, :, :2] += origin
                overlaps[len(pending)] = arc
            pending.append(_bounds(common))
        elif seam is not None and a[-1][:2] == b[-1][:2]:
            left, right = _split_arc(a)
            stack = [((left, A[1], right), B, True),
                     ((right[::-1], A[2], left[::-1]), (b[::-1], B[2], B[1]), True)]
        else:
            stack = [(A, B, seam is not None)]
        visits = 0
        while stack:
            A, B, joined = stack.pop()
            a, b = A[0], B[0]
            visits += 1
            if visits % 128 == 0:
                check_cad_wait()
            if joined and _seam_only(a, b, eps):
                continue
            ab = _strip(a, b, eps)
            if ab < 0:
                continue
            ba = _strip(b, a, eps)
            if ba < 0:
                continue
            if ab and ba:
                return False
            al, ah = _bounds(a)
            bl, bh = _bounds(b)
            low = (max(al[0], bl[0]), max(al[1], bl[1]))
            high = (min(ah[0], bh[0]), min(ah[1], bh[1]))
            if low[0] > high[0]+eps or low[1] > high[1]+eps:
                continue
            size_a = max(ah[0]-al[0], ah[1]-al[1])
            size_b = max(bh[0]-bl[0], bh[1]-bl[1])
            flat_a, flat_b = _flat(a, eps), _flat(b, eps)
            if flat_a and flat_b:
                if _local_crossing(A, B, max(size_a, size_b), eps):
                    return False
                pending.append(((low[0]-eps, low[1]-eps), (high[0]+eps, high[1]+eps)))
                continue
            if flat_a or (not flat_b and size_a < size_b):
                A, B = B, A
            # Avoid systematically putting symmetric intersections at
            # subdivision endpoints where the strict strip test cannot fire.
            left, right = _split_arc(A[0], (3-sqrt(5))/2)
            stack.extend((((left, A[1], right), B, joined),
                          ((right, left[::-1], A[2]), B, False)))
    if pending:
        pending[:] = list(np.asarray(pending)+origin)
        return None
    return True


def _audit_sections(axis, panels, signs, tol):
    # For synchronised polynomial rails, signed polygon area has degree
    # at most twice the rail degree on each knot span. Recover all roots,
    # even two reversals between consecutive particle layers.
    from numpy.polynomial import Chebyshev
    from scipy.interpolate import BSpline

    ref = panels[0][0]
    degree = ref.VDegree()
    knots = list(ref.VKnotSequence())
    if any(b.UDegree() != 1 or b.VDegree() != degree or list(b.VKnotSequence()) != knots
           for b, _, _ in panels):
        return []
    rails = [([b.UIso(b.UKnot(i+1)) for i in range(b.NbUKnots())], sign)
             for (b, _, _), sign in zip(panels, signs)]
    if any(abs(rail.Pole(j).Coord()[axis]-rails[0][0][0].Pole(j).Coord()[axis]) > tol
           for row, _ in rails for rail in row for j in range(1, rail.NbPoles()+1)):
        return []

    weights = [ref.Weight(1, j+1) for j in range(ref.NbVPoles())]
    if any(b.Weight(i+1, j+1) != w for b, _, _ in panels
           for i in range(b.NbUPoles()) for j, w in enumerate(weights)):
        return []
    denominator = BSpline(knots, weights, degree)

    def edges(v):
        rows = [np.array([r.Value(v).Coord() for r in row])[::int(sign)] for row, sign in rails]
        a = np.concatenate([r[:-1] for r in rows])
        z = np.concatenate([r[1:] for r in rows])
        return np.delete(np.stack([a, z], 1)-a[0], axis, axis=2)

    def area(v):
        e = edges(v)
        return np.linalg.det(e).sum()/2

    events = []
    def record(v, kind):
        level = rails[0][0][0].Value(v).Coord()[axis]
        if not any(abs(e["level_mm"]-level) <= tol for e in events):
            events.append(dict(axis=axis, level_mm=level, issue=kind,
                               policy="simple_section_parity_only"))

    spans = np.unique(knots)
    for left, right in zip(spans, spans[1:]):
        check_cad_wait()
        nodes = np.linspace(left, right, 2*degree+1)
        values = [area(v)*denominator(v)**2 for v in nodes]
        polynomial = Chebyshev.fit(nodes, values, 2*degree)
        for root in polynomial.roots():
            if abs(root.imag) > np.sqrt(np.finfo(float).eps)*(right-left) or not left <= root.real <= right:
                continue
            v = float(root.real)
            if abs(area(v)) <= tol*np.linalg.norm(np.diff(edges(v), axis=1), axis=2).sum():
                record(v, "zero_signed_area_or_orientation_reversal")
        for v in nodes:
            e = edges(v)
            if not _simple(e[:, [0, 0, 1, 1]], None):
                record(v, "self_intersection")
    return events
