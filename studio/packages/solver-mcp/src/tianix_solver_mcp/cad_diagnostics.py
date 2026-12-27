"""Non-blocking evidence from final CAD assets, before rigid exclusion."""
import math
from pathlib import PurePosixPath
import re

ISSUE = 'zero_signed_area_or_orientation_reversal'
_LIMIT = 8


def _index(value):
    return type(value) is int and 0 <= value < 2**63


def _indices(values):
    if isinstance(values, list) and all(_index(v) for v in values):
        return set(values)
    return None


def summarize(records):
    """Count part/asset pairs once. Keep totals independent of inline detail limits."""
    seen = set()
    parts, sections = [], []
    missing = empty = groups = levels = affected = 0
    boundary_total = 0
    partial = subset_unknown = coverage_unknown = False
    parity_only = True
    for record in records:
        asset = record['prepared']
        if record['role'] == 'rigid':
            continue
        part, sha = record['part_id'], asset.get('sha256')
        if not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{64}', sha):
            partial = True
            continue
        if (part, sha) in seen:
            continue
        seen.add((part, sha))
        ref = dict(asset_sha256=sha)
        if len(part) <= 128:
            ref['part_id'] = part
        path = asset.get('asset_path')
        if isinstance(path, str) and re.fullmatch(r'inputs/cad-assets-[a-zA-Z0-9_-]{1,100}/[^/]+', path):
            ref['receipt'] = str(PurePosixPath(path).with_name('receipt.json'))
        ids = _indices(asset.get('unsampled_solid_indices'))
        candidates = _indices(asset.get('no_candidate_solid_indices'))
        count = asset.get('unsampled_solid_count')
        if ids is not None:
            count = len(ids)
        # Only explicit ownership evidence distinguishes legacy receipts from zero.
        boundary = _indices(asset.get('boundary_only_solid_indices'))
        interior_missing = _indices(asset.get('no_strict_interior_solid_indices'))
        if (ids is None or boundary is None or not ids.isdisjoint(boundary)
                or interior_missing != ids | boundary):
            coverage_unknown = True
            boundary = None
        else:
            boundary_total += len(boundary)
        if not _index(count):
            partial = True
        elif not count and not boundary:
            if candidates != set():
                subset_unknown = True
        else:
            affected += 1
            missing += count
            if ids is None or candidates is None or not candidates <= ids:
                subset_unknown = True
                candidates = None
            else:
                empty += len(candidates)
            if len(parts) < _LIMIT:
                row = dict(ref, unsampled_solid_count=count)
                if ids is not None:
                    row['unsampled_solid_indices'] = sorted(ids)[:_LIMIT]
                if candidates is not None:
                    row.update(no_candidate_solid_count=len(candidates),
                               no_candidate_solid_indices=sorted(candidates)[:_LIMIT])
                if boundary is not None:
                    row.update(boundary_only_solid_count=len(boundary),
                               boundary_only_solid_indices=sorted(boundary)[:_LIMIT],
                               no_strict_interior_solid_count=len(interior_missing),
                               no_strict_interior_solid_indices=sorted(interior_missing)[:_LIMIT])
                parts.append(row)

        by_axis = {}
        events = asset.get('loft_section_warnings')
        for event in events if isinstance(events, list) else ():
            if not isinstance(event, dict) or event.get('issue') != ISSUE:
                continue
            solid, axis, level = (event.get(k) for k in ('solid_index', 'axis', 'level_mm'))
            if (_index(solid) and _index(axis) and axis < 3 and type(level) in (int, float)
                    and abs(level) < 1e308 and math.isfinite(level)):
                parity_only &= event.get('policy') == 'simple_section_parity_only'
                by_axis.setdefault((solid, axis), set()).add(level)
        for (solid, axis), positions in sorted(by_axis.items()):
            groups += 1
            levels += len(positions)
            if len(sections) < _LIMIT:
                sections.append(dict(ref, solid_index=solid, axis=axis, level_count=len(positions),
                                     levels_mm=sorted(positions)[:_LIMIT]))

    result = {}
    if seen and (missing or boundary_total or not partial):
        result.update(unsampled_solid_count=missing)
        if not coverage_unknown and not partial:
            result.update(sampling_basis='assigned_before_rigid_exclusion',
                          boundary_only_solid_count=boundary_total,
                          no_strict_interior_solid_count=missing + boundary_total)
        if partial:
            result['sampling_partial'] = True
        if not subset_unknown:
            result['no_candidate_solid_count'] = empty
        if parts:
            result.update(affected_part_count=affected, parts=parts)
    if sections:
        result.update(section_issue=ISSUE, section_group_count=groups, section_level_count=levels,
                      sections=sections)
        if parity_only:
            result['section_policy'] = 'simple_section_parity_only'
    if parts or sections:
        result['severity'] = 'warning'
    return result
