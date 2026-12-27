"""Opt-in CAD contact grading. All coordinates after snapshot extraction are SI."""
import itertools
import math


def contact_grid(root, doc_id, revision, parts, spacing_mm, options):
    import numpy as np
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from particraft_cad.service import document_snapshot
    from particraft_preprocessing.axes import build_axis
    from particraft_preprocessing.rigid_pose import world_vertices_m

    if not isinstance(options, dict) or options.keys() - {
        'max_growth', 'coarse_spacing_mm', 'padding_mm', 'candidate_budget', 'estimate_only'
    }:
        raise ValueError('contact_grading 参数无效。')
    if type(options.get('estimate_only', False)) is not bool:
        raise ValueError('estimate_only 必须为布尔值。')
    if type(spacing_mm) not in (float, int) or not math.isfinite(spacing_mm) or spacing_mm <= 0:
        raise ValueError('contact_grading 需要明确的正数 spacing_mm。')
    for key in ('padding_mm', 'coarse_spacing_mm', 'max_growth'):
        if key in options and (type(options[key]) not in (float, int) or not math.isfinite(options[key])):
            raise ValueError(f'{key} 必须是有限数值。')
    fine = spacing_mm / 1000
    padding = options.get('padding_mm', spacing_mm * 2) / 1000
    coarse = options.get('coarse_spacing_mm', spacing_mm * 12) / 1000
    growth = options.get('max_growth', 1.35)
    budget = options.get('candidate_budget', 5_000_000)
    if type(budget) is not int or not 1 <= budget <= 5_000_000:
        raise ValueError('candidate_budget 必须在 1..5000000。')
    if growth <= 1:
        raise ValueError('max_growth 必须大于 1。')
    if padding < 0:
        raise ValueError('padding_mm 必须为非负有限数。')

    _, terminal, shapes = document_snapshot(root, doc_id, revision)
    domain, contact, ppc = [], [], []
    for role, part, counts, pose in parts:
        ids = part.get('feature_ids')
        if isinstance(ids, str):
            ids = [ids.strip()]
        box = Bnd_Box()
        for key in ids or [None]:
            if key is not None and key not in shapes:
                raise ValueError(f'未知 CAD 特征 {key}')
            BRepBndLib.AddOptimal_s(terminal if key is None else shapes[key], box, False, False)
        corners = np.asarray(list(itertools.product(*zip(box.CornerMin().Coord(), box.CornerMax().Coord())))) / 1000
        if role == 'rigid':
            corners = world_vertices_m(corners, pose)
            contact.extend(corners)
        else:
            if part.get('spacing_mm', spacing_mm) != spacing_mm:
                raise ValueError('分级网格需要统一近场 spacing_mm，或改用显式 grid。')
            ppc.append(math.prod(counts))
        domain.extend(corners)
    if not contact or not ppc:
        raise ValueError('接触分级需要刚体和至少一个固相或液相部件。')
    lo, hi = np.min(domain, axis=0), np.max(domain, axis=0)
    start = np.maximum(lo, np.min(contact, axis=0) - padding)
    end = np.minimum(hi, np.max(contact, axis=0) + padding)
    specs = {axis: dict(lower=lo[i], upper=hi[i], fine_windows=[(start[i], end[i])],
                        fine_spacing=fine, coarse_spacing=coarse, max_growth=growth)
             for i, axis in enumerate('xyz')}
    cells = [build_axis(**spec, count_only=True) for spec in specs.values()]
    count = math.prod(cells) * sum(ppc)
    plan = dict(cells=cells, bounds_m=[lo.tolist(), hi.tolist()],
                fine_bounds_m=[start.tolist(), end.tolist()], candidate_upper_bound=count,
                candidate_budget=budget, within_budget=count <= budget,
                coordinate_and_size_bytes=count * 48, preview_position_bytes=count * 12)
    if count <= budget:
        axes = {axis: build_axis(**spec).tolist() for axis, spec in specs.items()}
        plan['grid'] = dict(kind='orthogonal', axes_m=axes)
    return plan
