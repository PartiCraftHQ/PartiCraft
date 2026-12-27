"""Revision-aware topology migration candidates for persisted feature assets."""
from __future__ import annotations

import math


def _topology_migration_candidates(previous_mesh: dict[str, object] | None,
                                   current_mesh: dict[str, object] | None) -> dict[str, object] | None:
    """Map stale revision-local entities to current revision candidates.

    OCC tags and topology keys are revision-local.  This helper only proposes
    candidates using feature ownership, entity dimension/type, bbox geometry,
    face normals, and adjacent semantic geometry families; it never reuses an
    old tag or silently claims that a reference is still valid.
    """
    if not isinstance(previous_mesh, dict) or not isinstance(current_mesh, dict):
        return None
    previous_features = previous_mesh.get('feature_entities') if isinstance(previous_mesh.get('feature_entities'), dict) else {}
    current_features = current_mesh.get('feature_entities') if isinstance(current_mesh.get('feature_entities'), dict) else {}
    candidates: list[dict[str, object]] = []

    def vector_norm(values):
        return math.sqrt(sum(float(value) * float(value) for value in values))

    def center(record):
        value = record.get('center')
        if isinstance(value, list) and len(value) == 3:
            return [float(item) for item in value]
        bbox = record.get('bbox')
        if isinstance(bbox, list) and len(bbox) == 6:
            return [(float(bbox[index]) + float(bbox[index + 3])) / 2.0 for index in range(3)]
        return None

    def diagonal(record):
        bbox = record.get('bbox')
        if isinstance(bbox, list) and len(bbox) == 6:
            return max(vector_norm([float(bbox[index + 3]) - float(bbox[index]) for index in range(3)]), 1e-12)
        return 1.0

    def size_delta(left, right):
        left_bbox, right_bbox = left.get('bbox'), right.get('bbox')
        if not (isinstance(left_bbox, list) and len(left_bbox) == 6 and isinstance(right_bbox, list) and len(right_bbox) == 6):
            return 1.0
        left_size = [float(left_bbox[index + 3]) - float(left_bbox[index]) for index in range(3)]
        right_size = [float(right_bbox[index + 3]) - float(right_bbox[index]) for index in range(3)]
        scale = max(vector_norm(left_size), vector_norm(right_size), 1e-12)
        return vector_norm([left_size[index] - right_size[index] for index in range(3)]) / scale

    def adjacency_signature(record):
        """Return a stable, provider-independent boundary signature.

        The raw adjacent entity tags are revision-local.  Relation direction,
        dimension, entity kind and analytic geometry family remain meaningful
        across a recompute and are therefore the only values used for scoring.
        """
        raw = record.get('adjacent_semantics')
        if not isinstance(raw, list):
            return None
        signature = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                dimension = int(item.get('dimension'))
            except (TypeError, ValueError):
                continue
            signature.add((
                str(item.get('relation') or ''),
                dimension,
                str(item.get('entity_type') or ''),
                str(item.get('geometry_type') or ''),
            ))
        return tuple(sorted(signature))

    def adjacency_comparison(old_record, new_record):
        old_signature = adjacency_signature(old_record)
        new_signature = adjacency_signature(new_record)
        if old_signature is None or new_signature is None:
            return 0.0, 'adjacency_unavailable', old_signature, new_signature
        old_set, new_set = set(old_signature), set(new_signature)
        if old_set == new_set:
            return -0.12, 'adjacency_signature_equal', old_signature, new_signature
        if old_set and new_set and old_set & new_set:
            overlap = len(old_set & new_set) / max(len(old_set | new_set), 1)
            return -0.08 * overlap, 'adjacency_signature_overlap', old_signature, new_signature
        if old_set or new_set:
            return 0.12, 'adjacency_signature_changed', old_signature, new_signature
        return 0.0, 'adjacency_empty', old_signature, new_signature

    def source_signature(record):
        raw = record.get('source_features')
        if not isinstance(raw, list):
            return tuple()
        return tuple(sorted({str(value) for value in raw if isinstance(value, str) and value}))

    def source_comparison(old_record, new_record):
        old_sources = set(source_signature(old_record))
        new_sources = set(source_signature(new_record))
        if not old_sources or not new_sources:
            return 0.0, 'source_features_unavailable', old_sources, new_sources
        if old_sources == new_sources:
            return -0.08, 'source_features_equal', old_sources, new_sources
        overlap = old_sources & new_sources
        if overlap:
            return -0.05 * len(overlap) / max(len(old_sources | new_sources), 1), 'source_features_overlap', old_sources, new_sources
        return 0.06, 'source_features_changed', old_sources, new_sources

    def compact_adjacency(record):
        """Keep migration responses small while retaining semantic evidence.

        Revision-local tags and nested topology keys remain available in the
        mesh JSON selected by the Agent.  The migration response only needs
        the portable relation signature for choosing a new reference.
        """
        raw = record.get('adjacent_semantics')
        if not isinstance(raw, list):
            return []
        compact = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                dimension = int(item.get('dimension'))
            except (TypeError, ValueError):
                continue
            compact.add((
                str(item.get('relation') or ''),
                dimension,
                str(item.get('entity_type') or ''),
                str(item.get('geometry_type') or ''),
            ))
        return [
            {'relation': relation, 'dimension': dimension,
             'entity_type': entity_type, 'geometry_type': geometry_type}
            for relation, dimension, entity_type, geometry_type in sorted(compact)
        ]

    for feature_id, old_records in previous_features.items():
        if not isinstance(old_records, list):
            continue
        # A feature id is useful evidence, but it is not a durable identity:
        # an Agent may rename a feature while preserving its geometry.  Keep
        # the same-id fast path, then compare against all current features
        # when that id disappeared.  A changed id receives an explicit score
        # penalty and is reported as a candidate requiring confirmation.
        current_feature_sets: list[tuple[str, list[object], bool]] = []
        same_id_records = current_features.get(feature_id)
        if isinstance(same_id_records, list):
            current_feature_sets.append((str(feature_id), same_id_records, False))
        else:
            for current_feature_id, records in current_features.items():
                if isinstance(records, list):
                    current_feature_sets.append((str(current_feature_id), records, True))
        for old_record in old_records:
            if not isinstance(old_record, dict):
                continue
            old_center = center(old_record)
            scored: list[tuple[float, str, dict[str, object], list[str], object, object, str, object, object]] = []
            for current_feature_id, current_records, feature_id_changed in current_feature_sets:
                for new_record in current_records:
                    if not isinstance(new_record, dict):
                        continue
                    if int(new_record.get('dimension', -1)) != int(old_record.get('dimension', -2)):
                        continue
                    if str(new_record.get('entity_type')) != str(old_record.get('entity_type')):
                        continue
                    old_geometry_type = str(old_record.get('geometry_type') or '')
                    new_geometry_type = str(new_record.get('geometry_type') or '')
                    if old_geometry_type and new_geometry_type and old_geometry_type != new_geometry_type:
                        continue
                    new_center = center(new_record)
                    if old_center is None or new_center is None:
                        continue
                    scale = max(diagonal(old_record), diagonal(new_record), 1e-12)
                    center_error = vector_norm([old_center[index] - new_center[index] for index in range(3)]) / scale
                    reasons = []
                    old_sources = source_signature(old_record)
                    new_sources = source_signature(new_record)
                    if old_record.get('topology_key') == new_record.get('topology_key'):
                        reasons.append('topology_key_equal')
                        score = 0.0
                        old_adjacency = adjacency_signature(old_record)
                        new_adjacency = adjacency_signature(new_record)
                        adjacency_status = 'unchanged' if old_adjacency == new_adjacency else 'unavailable'
                    else:
                        score = 0.65 * center_error + 0.35 * size_delta(old_record, new_record)
                        if old_geometry_type and old_geometry_type == new_geometry_type:
                            score = max(0.0, score - 0.1)
                            reasons.append('geometry_type_equal')
                        old_normal, new_normal = old_record.get('normal'), new_record.get('normal')
                        if isinstance(old_normal, list) and len(old_normal) == 3 and isinstance(new_normal, list) and len(new_normal) == 3:
                            old_length, new_length = vector_norm(old_normal), vector_norm(new_normal)
                            if old_length > 1e-12 and new_length > 1e-12:
                                normal_dot = sum(float(old_normal[index]) * float(new_normal[index]) for index in range(3)) / old_length / new_length
                                if normal_dot >= 0.98:
                                    reasons.append('normal_aligned')
                                else:
                                    score += 0.15
                        adjacency_delta, adjacency_reason, old_adjacency, new_adjacency = adjacency_comparison(old_record, new_record)
                        score = max(0.0, score + adjacency_delta)
                        if adjacency_reason not in {'adjacency_unavailable', 'adjacency_empty'}:
                            reasons.append(adjacency_reason)
                        adjacency_status = {
                            'adjacency_signature_equal': 'unchanged',
                            'adjacency_signature_overlap': 'overlap',
                            'adjacency_signature_changed': 'changed',
                        }.get(adjacency_reason, 'unavailable')
                    source_delta, source_reason, old_sources, new_sources = source_comparison(old_record, new_record)
                    score = max(0.0, score + source_delta)
                    if source_reason not in {'source_features_unavailable'}:
                        reasons.append(source_reason)
                    if feature_id_changed:
                        score += 0.18
                        reasons.append('feature_id_changed')
                    scored.append((score, current_feature_id, new_record, reasons, old_adjacency, new_adjacency,
                                   adjacency_status, old_sources, new_sources))
            scored.sort(key=lambda item: (item[0], str(item[2].get('semantic_key') or item[2].get('topology_key') or ''), item[1]))
            proposed = []
            # One best candidate per stale entity keeps the Agent response
            # bounded.  The complete revision-local entity graph remains in
            # mesh_data_file, and an ambiguous status still requires an
            # explicit selector call rather than silently accepting this hint.
            for score, current_feature_id, record, reasons, old_adjacency, new_adjacency, adjacency_status, old_sources, new_sources in scored[:1]:
                proposed.append({
                    'feature_id': current_feature_id,
                    'old_feature_id': feature_id,
                    'dimension': int(record.get('dimension', 0)),
                    'entity_type': record.get('entity_type'),
                    'geometry_type': record.get('geometry_type'),
                    'boundary_role': record.get('boundary_role') or 'unknown',
                    'feature_kind': record.get('feature_kind'),
                    'topology_key': record.get('topology_key'),
                    'semantic_key': record.get('semantic_key') or record.get('topology_key'),
                    'center': record.get('center'),
                    'bbox': record.get('bbox'),
                    'adjacent_semantics': compact_adjacency(record),
                    'adjacent_semantic_count': len(record.get('adjacent_semantics') or [])
                    if isinstance(record.get('adjacent_semantics'), list) else 0,
                    'old_adjacency_signature': [list(item) for item in (old_adjacency or ())],
                    'adjacency_signature': [list(item) for item in (new_adjacency or ())],
                    'adjacency_status': adjacency_status,
                    'old_source_features': sorted(old_sources),
                    'source_features': sorted(new_sources),
                    'score': round(float(score), 8),
                    'confidence': round(max(0.0, 1.0 - float(score)), 8),
                    'reasons': reasons,
                })
            if not proposed:
                status = 'missing'
            elif len(scored) > 1 and scored[1][0] - scored[0][0] < 0.05:
                status = 'ambiguous'
            else:
                status = 'candidate'
            candidates.append({
                'feature_id': feature_id,
                'current_feature_id': proposed[0].get('feature_id') if proposed else None,
                'old_topology_key': old_record.get('topology_key'),
                'old_semantic_key': old_record.get('semantic_key') or old_record.get('topology_key'),
                'dimension': old_record.get('dimension'),
                'entity_type': old_record.get('entity_type'),
                'geometry_type': old_record.get('geometry_type'),
                'status': status,
                'candidates': proposed,
            })
    migration_limit = 32
    result_feature_ids = {
        str(value) for value in (previous_mesh.get('result_feature'), current_mesh.get('result_feature'))
        if isinstance(value, str) and value
    }
    # The bounded Agent response must keep the authoritative result branch
    # visible.  Construction operands can produce many helper entities and
    # otherwise consume all 32 slots before a boolean result is reported.
    ordered_candidates = sorted(
        enumerate(candidates),
        key=lambda item: (0 if str(item[1].get('feature_id') or '') in result_feature_ids
                          or str(item[1].get('current_feature_id') or '') in result_feature_ids else 1,
                          item[0]),
    )
    returned_candidates = [item for _, item in ordered_candidates[:migration_limit]]
    return {
        'schema_version': 'particraft-topology-migration/v1',
        'source_feature_revision': previous_mesh.get('feature_revision'),
        'current_feature_revision': current_mesh.get('feature_revision'),
        'source_result_feature': previous_mesh.get('result_feature'),
        'current_result_feature': current_mesh.get('result_feature'),
        'candidate_count': len(candidates),
        'returned_candidate_count': len(returned_candidates),
        'matched_count': sum(1 for item in candidates if item.get('status') == 'candidate'),
        'ambiguous_count': sum(1 for item in candidates if item.get('status') == 'ambiguous'),
        'missing_count': sum(1 for item in candidates if item.get('status') == 'missing'),
        'candidates': returned_candidates,
        'candidates_truncated': len(candidates) > migration_limit,
        'candidate_entity_limit': migration_limit,
        'candidate_limit': 1,
        'details_in_mesh_data_file': True,
        'tags_are_revision_local': True,
        'requires_agent_or_user_confirmation': True,
    }
