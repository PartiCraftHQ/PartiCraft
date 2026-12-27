"""Feature mesh provenance, change impact and independent component reuse."""
from __future__ import annotations

import json
import hashlib
from pathlib import Path
import re


def _abaqus_feature_set_name(feature_id: str) -> str:
    value = re.sub(r'[^A-Za-z0-9_]+', '_', str(feature_id or '')).strip('_').upper() or 'FEATURE'
    return f'PARTICRAFT_FEATURE_{value}'[:80]


def _feature_set_manifest(mesh: dict, gmsh_to_abaqus: dict[int, int]) -> dict[str, dict[str, object]]:
    manifest: dict[str, dict[str, object]] = {}
    for feature_id, tags in (mesh.get('feature_element_tags') or {}).items():
        if not isinstance(tags, list):
            continue
        labels = sorted({gmsh_to_abaqus[int(tag)] for tag in tags if int(tag) in gmsh_to_abaqus})
        if labels:
            manifest[str(feature_id)] = {
                'name': _abaqus_feature_set_name(str(feature_id)),
                'element_labels': labels,
            }
    return manifest


def _mesh_manifest(mesh: dict, graph, title: str, files: dict[str, Path], root: Path) -> dict[str, object]:
    """Create a compact, auditable manifest for the generated solver mesh.

    The full ``.mesh.json`` remains available for exact remapping.  This
    manifest is the stable hand-off for the Agent: it records the inputs,
    counts, quality, semantic regions, feature ownership and hashes without
    forcing a model to parse a potentially very large node table.
    """
    def relative(path: Path) -> str:
        return str(path.relative_to(root)).replace('\\', '/')

    def digest(path: Path) -> dict[str, object]:
        data = path.read_bytes()
        return {'path': relative(path), 'bytes': len(data),
                'sha256': hashlib.sha256(data).hexdigest()}

    feature_signatures = {}
    for node in graph.features:
        canonical = {'id': node.id, 'kind': node.kind, 'inputs': list(node.inputs),
                     'parameters': node.parameters}
        encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        feature_signatures[node.id] = {
            'kind': node.kind, 'inputs': list(node.inputs),
            'sha256': hashlib.sha256(encoded.encode('utf8')).hexdigest(),
        }

    named_region_signatures = {}
    for index, region in enumerate(graph.named_regions):
        if not isinstance(region, dict):
            continue
        name = str(region.get('name') or f'region-{index + 1}')
        canonical = dict(region)
        encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        named_region_signatures[name] = {
            'name': name, 'feature': region.get('feature') or graph.result,
            'entity': region.get('entity') or 'volume', 'role': region.get('role'),
            'where': region.get('where') or {},
            'material': region.get('material'), 'section': region.get('section'),
            'contact': region.get('contact'), 'coupling': region.get('coupling'),
            'coupling_role': region.get('coupling_role'),
            'sha256': hashlib.sha256(encoded.encode('utf8')).hexdigest(),
        }

    physical_groups = []
    for group in mesh.get('physical_groups', []) or []:
        if not isinstance(group, dict):
            continue
        physical_groups.append({
            'name': group.get('name'), 'dimension': group.get('dimension'),
            'abaqus_elset': group.get('abaqus_elset'), 'abaqus_nset': group.get('abaqus_nset'),
            'abaqus_surface': group.get('abaqus_surface'),
            'material': group.get('material'), 'section': group.get('section'),
            'role': group.get('role'), 'contact': group.get('contact'),
            'coupling': group.get('coupling'), 'coupling_role': group.get('coupling_role'),
            'node_count': len(group.get('node_tags') or []),
            'element_count': len(group.get('element_tags') or []),
            'surface_face_count': int(group.get('surface_face_count') or 0),
        })
    groups_by_name = {str(item.get('name')): item for item in physical_groups if item.get('name')}
    contact_regions: dict[str, list[str]] = {}
    coupling_regions: list[str] = []
    for region in named_region_signatures.values():
        if region.get('contact'):
            contact_regions.setdefault(str(region['contact']), []).append(str(region['name']))
        if str(region.get('role') or '').lower() in {'coupling', 'coupled', 'tie'}:
            coupling_regions.append(str(region['name']))
    contact_pairs = []
    for contact, names in sorted(contact_regions.items()):
        surfaces = [groups_by_name.get(name, {}).get('abaqus_surface') or
                    groups_by_name.get(name, {}).get('abaqus_elset') or
                    groups_by_name.get(name, {}).get('abaqus_nset') for name in names]
        contact_pairs.append({
            'contact': contact, 'regions': names, 'abaqus_surfaces': [value for value in surfaces if value],
            'status': 'ready' if len(names) >= 2 else 'needs_pairing',
        })
    coupling_groups: dict[str, list[str]] = {}
    for region in named_region_signatures.values():
        if region.get('coupling'):
            coupling_groups.setdefault(str(region['coupling']), []).append(str(region['name']))
    coupling_pairs = []
    for coupling, names in sorted(coupling_groups.items()):
        entries = [named_region_signatures[name] for name in names]
        surfaces = [groups_by_name.get(name, {}).get('abaqus_surface') or
                    groups_by_name.get(name, {}).get('abaqus_elset') or
                    groups_by_name.get(name, {}).get('abaqus_nset') for name in names]
        roles = [str(entry.get('coupling_role') or entry.get('role') or '').lower() for entry in entries]
        has_control = any(role in {'control', 'reference', 'reference_point', 'control_point'} for role in roles)
        has_surface = any(entry.get('entity') == 'surface' and role not in {
            'control', 'reference', 'reference_point', 'control_point'
        } for entry, role in zip(entries, roles))
        coupling_pairs.append({
            'coupling': coupling, 'regions': names,
            'abaqus_regions': [value for value in surfaces if value],
            'status': 'ready' if has_control and has_surface else 'needs_pairing',
            'control_regions': [name for name, role in zip(names, roles)
                                if role in {'control', 'reference', 'reference_point', 'control_point'}],
            'surface_regions': [name for name, entry, role in zip(names, entries, roles)
                                if entry.get('entity') == 'surface'
                                and role not in {'control', 'reference', 'reference_point', 'control_point'}],
        })
    return {
        'schema_version': 'particraft-mesh-manifest/v1',
        'title': title,
        'result_feature': graph.result,
        'feature_revision': graph.revision,
        'units': graph.units,
        'feature_signatures': feature_signatures,
        'named_region_signatures': named_region_signatures,
        'mesh': {
            'size': mesh.get('mesh_size'), 'algorithm3d': mesh.get('algorithm3d'),
            'element_order': mesh.get('element_order'), 'mesh_controls': mesh.get('mesh_controls') or [],
            'quality': mesh.get('quality'),
        },
        # Exact OCC measurements are kept beside the mesh summary so a
        # reloaded model can be checked without estimating dimensions from
        # mesh nodes.
        'geometry_metrics': mesh.get('geometry_metrics'),
        'counts': {
            'node_count': len(mesh.get('nodes') or []),
            'element_count': sum(len(block.get('elements') or []) for block in mesh.get('element_blocks', []) if isinstance(block, dict)),
            'element_types': [block.get('type') for block in mesh.get('element_blocks', []) if isinstance(block, dict)],
            'feature_entity_counts': mesh.get('feature_entity_counts') or {},
        },
        'feature_sets': mesh.get('abaqus_feature_sets') or {},
        'physical_groups': physical_groups,
        'semantic_candidates': {
            'contact_pairs': contact_pairs,
            'coupling_pairs': coupling_pairs,
            'coupling_regions': [{'name': name, 'status': 'candidate'} for name in sorted(coupling_regions)],
        },
        'import_reports': mesh.get('import_reports') or [],
        'assembly': mesh.get('abaqus_assembly') or {'parts': [], 'instances': []},
        'assets': {name: digest(path) for name, path in files.items() if path.is_file()},
    }


def _feature_mesh_change_impact(graph, mesh_manifest: dict[str, object] | None) -> dict[str, object] | None:
    """Compare a reloaded feature graph with the graph used for its mesh."""
    if not isinstance(mesh_manifest, dict):
        return None
    previous_raw = mesh_manifest.get('feature_signatures')
    previous = previous_raw if isinstance(previous_raw, dict) else {}
    current: dict[str, dict[str, object]] = {}
    for node in graph.features:
        canonical = {'id': node.id, 'kind': node.kind, 'inputs': list(node.inputs),
                     'parameters': node.parameters}
        encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        current[node.id] = {'kind': node.kind, 'inputs': list(node.inputs),
                            'sha256': hashlib.sha256(encoded.encode('utf8')).hexdigest()}
    old_ids = set(str(key) for key in previous)
    new_ids = set(current)
    added = sorted(new_ids - old_ids)
    removed = sorted(old_ids - new_ids)
    modified = sorted(feature_id for feature_id in old_ids & new_ids
                      if isinstance(previous.get(feature_id), dict)
                      and previous[feature_id].get('sha256') != current[feature_id]['sha256'])
    stale = bool(mesh_manifest.get('feature_revision') != graph.revision or added or removed or modified)
    changed = sorted(set(added + removed + modified))
    affected_feature_ids = set(changed)
    feature_inputs = {node.id: set(node.inputs) for node in graph.features}
    expanded = True
    while expanded:
        expanded = False
        for feature_id, inputs in feature_inputs.items():
            if feature_id not in affected_feature_ids and inputs & affected_feature_ids:
                affected_feature_ids.add(feature_id)
                expanded = True
    affected_features = sorted(affected_feature_ids)
    feature_sets = mesh_manifest.get('feature_sets') if isinstance(mesh_manifest.get('feature_sets'), dict) else {}
    unchanged_features = sorted(new_ids & old_ids - affected_feature_ids)
    # These are candidates for incremental reuse only.  A final Boolean or
    # assembly result still has to be rebuilt if it depends on an affected
    # feature; the plan is deliberately explicit so the Agent cannot mistake
    # a reusable source set for a valid current result mesh.
    reusable_feature_candidates = sorted(feature_id for feature_id in unchanged_features if feature_id in feature_sets)
    previous_regions_raw = mesh_manifest.get('named_region_signatures')
    previous_regions = previous_regions_raw if isinstance(previous_regions_raw, dict) else {}
    current_regions: dict[str, dict[str, object]] = {}
    for index, region in enumerate(graph.named_regions):
        if not isinstance(region, dict):
            continue
        name = str(region.get('name') or f'region-{index + 1}')
        canonical = dict(region)
        encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        current_regions[name] = {
            'name': name, 'feature': region.get('feature') or graph.result,
            'entity': region.get('entity') or 'volume', 'role': region.get('role'),
            'where': region.get('where') or {},
            'material': region.get('material'), 'section': region.get('section'),
            'contact': region.get('contact'), 'coupling': region.get('coupling'),
            'coupling_role': region.get('coupling_role'),
            'sha256': hashlib.sha256(encoded.encode('utf8')).hexdigest(),
        }
    old_region_ids = set(str(key) for key in previous_regions)
    new_region_ids = set(current_regions)
    added_regions = sorted(new_region_ids - old_region_ids)
    removed_regions = sorted(old_region_ids - new_region_ids)
    modified_regions = sorted(name for name in old_region_ids & new_region_ids
                              if isinstance(previous_regions.get(name), dict)
                              and previous_regions[name].get('sha256') != current_regions[name]['sha256'])
    affected_region_ids = set(added_regions + removed_regions + modified_regions)
    for name, region in current_regions.items():
        if region.get('feature') in affected_feature_ids:
            affected_region_ids.add(name)
    for name, region in previous_regions.items():
        if region.get('feature') in affected_feature_ids:
            affected_region_ids.add(name)
    physical_groups = mesh_manifest.get('physical_groups') if isinstance(mesh_manifest.get('physical_groups'), list) else []
    affected_region_details = []
    for name in sorted(affected_region_ids):
        current_region = current_regions.get(name) or previous_regions.get(name) or {}
        group = next((item for item in physical_groups if isinstance(item, dict) and item.get('name') == name), {})
        affected_region_details.append({
            'name': name, 'feature': current_region.get('feature'),
            'entity': current_region.get('entity'), 'where': current_region.get('where') or {},
            'role': current_region.get('role'),
            'material': current_region.get('material'), 'section': current_region.get('section'),
            'contact': current_region.get('contact'), 'coupling': current_region.get('coupling'),
            'coupling_role': current_region.get('coupling_role'),
            'abaqus_elset': group.get('abaqus_elset'), 'abaqus_nset': group.get('abaqus_nset'),
            'abaqus_surface': group.get('abaqus_surface'),
        })
    affected_region_sets = []
    for item in affected_region_details:
        for key in ('abaqus_elset', 'abaqus_nset', 'abaqus_surface'):
            value = item.get(key)
            if value and value not in affected_region_sets:
                affected_region_sets.append(value)
    candidates = mesh_manifest.get('semantic_candidates') if isinstance(mesh_manifest.get('semantic_candidates'), dict) else {}
    affected_contact_candidates = []
    for candidate in candidates.get('contact_pairs', []) if isinstance(candidates.get('contact_pairs'), list) else []:
        if not isinstance(candidate, dict):
            continue
        if set(candidate.get('regions') or []) & affected_region_ids:
            affected_contact_candidates.append(candidate)
    affected_coupling_candidates = []
    for candidate in candidates.get('coupling_regions', []) if isinstance(candidates.get('coupling_regions'), list) else []:
        if isinstance(candidate, dict) and candidate.get('name') in affected_region_ids:
            affected_coupling_candidates.append(candidate)
    affected_coupling_pairs = []
    for candidate in candidates.get('coupling_pairs', []) if isinstance(candidates.get('coupling_pairs'), list) else []:
        if isinstance(candidate, dict) and set(candidate.get('regions') or []) & affected_region_ids:
            affected_coupling_pairs.append(candidate)
    return {
        'schema_version': 'particraft-mesh-impact/v1',
        'stale': stale,
        'source_feature_revision': mesh_manifest.get('feature_revision'),
        'current_feature_revision': graph.revision,
        'added_features': added,
        'removed_features': removed,
        'modified_features': modified,
        'affected_features': affected_features,
        'recompute_plan': {
            'changed_features': changed,
            'dependency_closure': affected_features,
            'recompute_features': affected_features,
            'reusable_feature_candidates': reusable_feature_candidates,
            'reusable_assets_are_candidates_only': True,
            'reason': '只有未受影响且仍有旧 feature set 的源特征可以作为候选复用；最终 result 的布尔/装配依赖仍必须重新评估。',
        },
        'affected_abaqus_sets': sorted(feature_id for feature_id in affected_features if feature_id in feature_sets),
        'added_regions': added_regions,
        'removed_regions': removed_regions,
        'modified_regions': modified_regions,
        'affected_regions': affected_region_details,
        'affected_region_sets': affected_region_sets,
        'affected_contact_candidates': affected_contact_candidates,
        'affected_coupling_candidates': affected_coupling_candidates,
        'affected_coupling_pairs': affected_coupling_pairs,
        'needs_mesh_regeneration': stale,
        'topology_selection_allowed': not stale,
        'reasons': ([
            '特征图修订或特征签名发生变化，旧网格拓扑和集合不能继续作为当前模型依据。'
        ] if stale else []),
    }


def _feature_dependency_closure(graph, feature_id: str) -> set[str]:
    """Return a feature and all of its transitive inputs.

    A compound component may be an instance, boolean result, or another
    derived feature.  Keeping the closure explicit lets the partial mesh
    path retain only the geometry needed to evaluate that component and its
    named regions.
    """
    by_id = {str(node.id): node for node in graph.features}
    closure: set[str] = set()
    pending = [str(feature_id)]
    while pending:
        current = pending.pop()
        if current in closure:
            continue
        closure.add(current)
        node = by_id.get(current)
        if node:
            pending.extend(str(item) for item in node.inputs)
    return closure


def _compound_partial_recompute_candidate(graph, impact: dict[str, object] | None,
                                          reuse_mesh: dict[str, object] | None,
                                          reuse_manifest: dict[str, object] | None,
                                          mesh_size: float, algorithm3d: int,
                                          element_order: int) -> dict[str, object] | None:
    """Describe a safe partial remesh for independent compound components.

    This is deliberately stricter than a generic dependency-closure check:
    only a compound with the same direct component ids can be partitioned.
    Boolean results, region edits, added/removed components, and missing old
    element ownership fall back to the full OpenCASCADE evaluation path.
    """
    if not impact or not isinstance(reuse_mesh, dict) or not isinstance(reuse_manifest, dict):
        return None
    result_node = next((node for node in graph.features if node.id == graph.result), None)
    if result_node is None or result_node.kind != 'compound':
        return None
    direct = [str(item) for item in result_node.inputs]
    if len(direct) < 2 or len(set(direct)) != len(direct):
        return None
    changed = set(str(item) for item in (impact.get('recompute_plan', {}) or {}).get('changed_features', []))
    affected = set(str(item) for item in (impact.get('affected_features') or []))
    if not changed or not affected:
        return None
    old_features = set(str(item) for item in (reuse_manifest.get('feature_signatures') or {}).keys())
    current_features = {str(node.id) for node in graph.features}
    if old_features != current_features:
        return None
    if set(str(item) for item in (impact.get('added_features') or [])) or set(str(item) for item in (impact.get('removed_features') or [])):
        return None
    if impact.get('affected_regions'):
        return None
    old_settings = reuse_manifest.get('mesh') if isinstance(reuse_manifest.get('mesh'), dict) else {}
    if (float(old_settings.get('size')) != mesh_size
            or int(old_settings.get('algorithm3d')) != algorithm3d
            or int(old_settings.get('element_order')) != element_order
            or list(old_settings.get('mesh_controls') or []) != list(graph.mesh_controls)):
        return None
    old_tags = reuse_mesh.get('feature_element_tags') if isinstance(reuse_mesh.get('feature_element_tags'), dict) else {}
    if any(not old_tags.get(component) for component in direct):
        return None
    changed_components = [component for component in direct if component in affected]
    unchanged_components = [component for component in direct if component not in affected]
    if not changed_components or not unchanged_components:
        return None
    # A changed feature must belong to exactly one direct branch.  If an
    # independent construction feature changes, the normal reuse path handles
    # it; if a dependency crosses branches, full remeshing is safer.
    branch_owners = {component: _feature_dependency_closure(graph, component) for component in direct}
    owners = [component for component, closure in branch_owners.items() if changed & closure]
    if sorted(owners) != sorted(changed_components):
        return None
    return {
        'status': 'candidate',
        'result': str(graph.result),
        'components': direct,
        'changed_components': changed_components,
        'reused_components': unchanged_components,
        'branch_closures': {component: sorted(branch_owners[component]) for component in direct},
        'scope': 'compound_independent_components',
    }


def _merge_partial_compound_mesh(old_mesh: dict[str, object], branch_meshes: dict[str, dict[str, object]],
                                 candidate: dict[str, object], graph) -> dict[str, object]:
    """Merge remeshed compound branches with reused branch cells.

    Nodes and element labels are renumbered into one namespace.  Components
    in a compound are independent solids, so preserving duplicate interface
    nodes is intentional; it avoids inventing a tie or contact relation.
    """
    output_nodes: list[list[float | int]] = []
    output_blocks: dict[tuple[str, int, int], dict[str, object]] = {}
    feature_element_tags: dict[str, list[int]] = {}
    feature_entities: dict[str, list[dict[str, object]]] = {}
    physical_groups: list[dict[str, object]] = []
    old_nodes = {int(row[0]): row for row in old_mesh.get('nodes', [])
                 if isinstance(row, list) and len(row) >= 4}
    old_blocks = old_mesh.get('element_blocks') if isinstance(old_mesh.get('element_blocks'), list) else []
    old_elements_by_tag: dict[int, tuple[dict[str, object], list[object]]] = {}
    for block in old_blocks:
        if not isinstance(block, dict):
            continue
        for row in block.get('elements', []) if isinstance(block.get('elements'), list) else []:
            if isinstance(row, list) and row:
                try:
                    old_elements_by_tag[int(row[0])] = (block, row)
                except (TypeError, ValueError):
                    continue
    next_node = 1
    next_element = 1

    region_features = {
        str(region.get('name')): str(region.get('feature') or graph.result)
        for region in graph.named_regions if isinstance(region, dict) and region.get('name')
    }
    seen_group_names: set[str] = set()

    def append_partition(component: str, mesh: dict[str, object], element_tags: set[int],
                         is_reused: bool, allowed_features: set[str]) -> tuple[dict[int, int], dict[int, int]]:
        nonlocal next_node, next_element
        blocks = mesh.get('element_blocks') if isinstance(mesh.get('element_blocks'), list) else []
        source_rows: list[tuple[dict[str, object], list[object]]] = []
        if is_reused:
            source_rows = [(block, row) for tag in sorted(element_tags)
                           for block, row in [old_elements_by_tag.get(int(tag), (None, None))]
                           if isinstance(block, dict) and isinstance(row, list)]
        else:
            source_rows = [(block, row) for block in blocks if isinstance(block, dict)
                           for row in block.get('elements', []) if isinstance(row, list) and row]
        referenced = sorted({int(value) for _, row in source_rows for value in row[1:]})
        source_nodes = old_nodes if is_reused else {
            int(row[0]): row for row in mesh.get('nodes', [])
            if isinstance(row, list) and len(row) >= 4
        }
        node_map: dict[int, int] = {}
        for old_tag in referenced:
            row = source_nodes.get(old_tag)
            if row is None:
                raise ValueError(f'局部网格分支 {component} 缺少单元节点 {old_tag}')
            node_map[old_tag] = next_node
            output_nodes.append([next_node, float(row[1]), float(row[2]), float(row[3])])
            next_node += 1
        element_map: dict[int, int] = {}
        for block, row in source_rows:
            source_label = int(row[0])
            label = next_element
            next_element += 1
            element_map[source_label] = label
            key = (str(block.get('type')), int(block.get('gmsh_type', 0)), int(block.get('nodes_per_element', max(0, len(row) - 1))))
            target = output_blocks.setdefault(key, {
                'type': key[0], 'gmsh_type': key[1], 'nodes_per_element': key[2], 'elements': []})
            target['elements'].append([label, *[node_map[int(value)] for value in row[1:]]])
        raw_feature_tags = mesh.get('feature_element_tags') if isinstance(mesh.get('feature_element_tags'), dict) else {}
        for feature_id, tags in raw_feature_tags.items():
            if str(feature_id) not in allowed_features:
                continue
            mapped = sorted(element_map[int(tag)] for tag in tags if int(tag) in element_map)
            if mapped:
                feature_element_tags.setdefault(str(feature_id), []).extend(mapped)
        raw_entities = mesh.get('feature_entities') if isinstance(mesh.get('feature_entities'), dict) else {}
        for feature_id, records in raw_entities.items():
            if str(feature_id) not in allowed_features:
                continue
            if isinstance(records, list) and records:
                feature_entities.setdefault(str(feature_id), []).extend(
                    dict(record) for record in records if isinstance(record, dict))

        raw_groups = mesh.get('physical_groups') if isinstance(mesh.get('physical_groups'), list) else []
        for raw_group in raw_groups:
            if not isinstance(raw_group, dict):
                continue
            group_name = str(raw_group.get('name') or '')
            if group_name and region_features.get(group_name) not in allowed_features:
                continue
            if group_name and group_name in seen_group_names:
                continue
            group = dict(raw_group)
            group['element_tags'] = sorted(element_map[int(tag)] for tag in raw_group.get('element_tags', []) if int(tag) in element_map)
            group['node_tags'] = sorted(node_map[int(tag)] for tag in raw_group.get('node_tags', []) if int(tag) in node_map)
            group['element_faces'] = [dict(face, element_tag=element_map[int(face['element_tag'])])
                                        for face in raw_group.get('element_faces', [])
                                        if isinstance(face, dict) and int(face.get('element_tag')) in element_map]
            if group['element_tags'] or group['node_tags'] or group['element_faces']:
                physical_groups.append(group)
                if group_name:
                    seen_group_names.add(group_name)
        return node_map, element_map

    direct = [str(item) for item in candidate['components']]
    changed = set(str(item) for item in candidate['changed_components'])
    for component in direct:
        branch = branch_meshes.get(component) if component in changed else old_mesh
        if branch is None:
            raise ValueError(f'局部网格分支 {component} 没有生成结果')
        tags = set(int(tag) for tag in (old_mesh.get('feature_element_tags', {}).get(component, []) or [])) if component not in changed else set()
        allowed = set(candidate.get('branch_closures', {}).get(component, []))
        append_partition(component, branch, tags, component not in changed, allowed)

    # Feature ids belonging to reused branches retain their semantic records;
    # changed branches use freshly evaluated records.  Aggregate the compound
    # result so the current result remains selectable by feature id.
    result_records: list[dict[str, object]] = []
    result_tags: list[int] = []
    for component in direct:
        result_records.extend(feature_entities.get(component, []))
        result_tags.extend(feature_element_tags.get(component, []))
    if result_records:
        feature_entities[str(graph.result)] = result_records
    if result_tags:
        feature_element_tags[str(graph.result)] = sorted(set(result_tags))
    for feature_id, tags in list(feature_element_tags.items()):
        feature_element_tags[feature_id] = sorted(set(int(tag) for tag in tags))
    for feature_id, records in list(feature_entities.items()):
        unique: list[dict[str, object]] = []
        seen: set[str] = set()
        for record in records:
            if not isinstance(record, dict):
                continue
            key = json.dumps({
                'dimension': record.get('dimension'),
                'entity_type': record.get('entity_type'),
                'bbox': record.get('bbox'),
                'topology_key': record.get('topology_key'),
            }, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
            if key not in seen:
                seen.add(key)
                unique.append(record)
        feature_entities[feature_id] = unique
    old_assembly = old_mesh.get('abaqus_assembly') if isinstance(old_mesh.get('abaqus_assembly'), dict) else {}
    parts_by_name = {str(item.get('name')): dict(item) for item in old_assembly.get('parts', []) or []
                     if isinstance(item, dict) and item.get('name')}
    instances_by_key = {}
    for item in old_assembly.get('instances', []) or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get('id') or item.get('source_feature') or item.get('name') or '')
        if key:
            instances_by_key[key] = dict(item)
    for component in changed:
        branch_assembly = branch_meshes.get(component, {}).get('abaqus_assembly')
        if not isinstance(branch_assembly, dict):
            continue
        for item in branch_assembly.get('parts', []) or []:
            if isinstance(item, dict) and item.get('name'):
                parts_by_name[str(item['name'])] = dict(item)
        for item in branch_assembly.get('instances', []) or []:
            if isinstance(item, dict):
                key = str(item.get('id') or item.get('source_feature') or item.get('name') or '')
                if key:
                    instances_by_key[key] = dict(item)
    merged_assembly = {
        'parts': list(parts_by_name.values()),
        'instances': list(instances_by_key.values()),
    }
    quality_parts = []
    old_quality = old_mesh.get('quality') if isinstance(old_mesh.get('quality'), dict) else None
    if old_quality:
        quality_parts.append(old_quality)
    for branch in branch_meshes.values():
        quality = branch.get('quality') if isinstance(branch.get('quality'), dict) else None
        if quality:
            quality_parts.append(quality)
    quality = None
    if quality_parts:
        total_samples = sum(int(item.get('sample_count', 0)) for item in quality_parts)
        quality = {
            'metric': 'minSICN',
            'minimum': min(float(item.get('minimum')) for item in quality_parts),
            'mean': (sum(float(item.get('mean', 0)) * int(item.get('sample_count', 0)) for item in quality_parts) / total_samples) if total_samples else None,
            'non_positive': sum(int(item.get('non_positive', 0)) for item in quality_parts),
            'sample_count': total_samples,
            'partial_recompute': True,
        }
    result = {
        'nodes': output_nodes,
        'element_blocks': list(output_blocks.values()),
        'physical_groups': physical_groups,
        'mesh_size': old_mesh.get('mesh_size'),
        'algorithm3d': old_mesh.get('algorithm3d'),
        'element_order': old_mesh.get('element_order'),
        'mesh_controls': old_mesh.get('mesh_controls') or [],
        'quality': quality,
        'units': old_mesh.get('units', graph.units),
        'result_entities': [],
        'feature_revision': graph.revision,
        'feature_entities': feature_entities,
        'feature_entity_counts': {feature_id: len(records) for feature_id, records in feature_entities.items()},
        'feature_element_tags': feature_element_tags,
        'abaqus_assembly': merged_assembly,
        'import_reports': old_mesh.get('import_reports', []),
        'partial_recompute': {
            'status': 'merged',
            'scope': 'compound_independent_components',
            'changed_components': sorted(changed),
            'reused_components': [component for component in direct if component not in changed],
            'topology_requires_confirmation': True,
        },
    }
    return result
