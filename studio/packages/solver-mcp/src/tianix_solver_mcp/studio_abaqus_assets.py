"""Abaqus preview and reusable part assets with affine placement handling."""
from __future__ import annotations

import json
import math
import re
from .studio_mesh_manifest import _abaqus_feature_set_name, _feature_set_manifest


def _abaqus_element_records(mesh: dict) -> tuple[list[dict[str, object]], dict[int, int]]:
    """Assign deterministic Abaqus labels while retaining Gmsh ownership."""
    records: list[dict[str, object]] = []
    gmsh_to_abaqus: dict[int, int] = {}
    next_label = 1
    for block in mesh.get('element_blocks', []):
        element_type = str(block.get('type') or '').upper()
        if not element_type:
            continue
        for row in block.get('elements', []):
            if not isinstance(row, list) or len(row) < 2:
                continue
            gmsh_tag = int(row[0])
            record = {'label': next_label, 'gmsh_tag': gmsh_tag,
                      'type': element_type, 'nodes': [int(value) for value in row[1:]]}
            records.append(record)
            gmsh_to_abaqus[gmsh_tag] = next_label
            next_label += 1
    return records, gmsh_to_abaqus


def _abaqus_instance_placement(matrix: object) -> dict[str, object]:
    """Decompose a rigid 4x4 transform into Abaqus instance placement data."""
    if not isinstance(matrix, list) or len(matrix) != 4 or any(not isinstance(row, list) or len(row) != 4 for row in matrix):
        return {'supported': False, 'reason': '矩阵不是 4×4'}
    try:
        values = [[float(value) for value in row] for row in matrix]
    except (TypeError, ValueError):
        return {'supported': False, 'reason': '矩阵包含非数值'}
    if any(not math.isfinite(value) for row in values for value in row):
        return {'supported': False, 'reason': '矩阵包含非有限数'}
    if any(abs(values[3][column] - (0.0 if column < 3 else 1.0)) > 1e-9 for column in range(4)):
        return {'supported': False, 'reason': '齐次行不是 [0,0,0,1]'}
    rotation = [[values[row][column] for column in range(3)] for row in range(3)]
    # Check R^T R=I and det(R)=1.  Scaling, shear and mirror require a
    # different Abaqus representation and must remain explicit metadata.
    gram = [[sum(rotation[index][row] * rotation[index][column] for index in range(3))
             for column in range(3)] for row in range(3)]
    if any(abs(gram[row][column] - (1.0 if row == column else 0.0)) > 1e-7
           for row in range(3) for column in range(3)):
        return {'supported': False, 'reason': '旋转部分包含缩放或剪切'}
    determinant = (rotation[0][0] * (rotation[1][1] * rotation[2][2] - rotation[1][2] * rotation[2][1])
                   - rotation[0][1] * (rotation[1][0] * rotation[2][2] - rotation[1][2] * rotation[2][0])
                   + rotation[0][2] * (rotation[1][0] * rotation[2][1] - rotation[1][1] * rotation[2][0]))
    if abs(determinant - 1.0) > 1e-7:
        return {'supported': False, 'reason': '旋转部分包含镜像'}
    translation = [values[row][3] for row in range(3)]
    cosine = max(-1.0, min(1.0, (rotation[0][0] + rotation[1][1] + rotation[2][2] - 1.0) / 2.0))
    angle = math.acos(cosine)
    if angle <= 1e-9:
        return {'supported': True, 'translation': translation, 'axis': [0.0, 0.0, 1.0], 'angle_degrees': 0.0}
    sine = math.sin(angle)
    if abs(math.pi - angle) <= 1e-6:
        # At pi the skew-symmetric formula becomes singular; select the
        # largest diagonal component for a stable eigen-axis.
        diagonal = [max(0.0, (rotation[index][index] + 1.0) / 2.0) for index in range(3)]
        pivot = max(range(3), key=lambda index: diagonal[index])
        axis = [0.0, 0.0, 0.0]
        axis[pivot] = math.sqrt(diagonal[pivot])
        other = (pivot + 1) % 3
        third = (pivot + 2) % 3
        if axis[pivot] > 1e-9:
            axis[other] = (rotation[other][pivot] + rotation[pivot][other]) / (4.0 * axis[pivot])
            axis[third] = (rotation[third][pivot] + rotation[pivot][third]) / (4.0 * axis[pivot])
    else:
        axis = [(rotation[2][1] - rotation[1][2]) / (2.0 * sine),
                (rotation[0][2] - rotation[2][0]) / (2.0 * sine),
                (rotation[1][0] - rotation[0][1]) / (2.0 * sine)]
    length = math.sqrt(sum(value * value for value in axis))
    if length <= 1e-9:
        return {'supported': False, 'reason': '无法稳定提取旋转轴'}
    axis = [value / length for value in axis]
    return {'supported': True, 'translation': translation, 'axis': axis,
            'angle_degrees': math.degrees(angle)}


def _inverse_rigid_transform(matrix: object) -> list[list[float]] | None:
    """Return the inverse of a supported rigid transform for local PART nodes."""
    placement = _abaqus_instance_placement(matrix)
    if not placement.get('supported'):
        return None
    values = [[float(value) for value in row] for row in matrix]
    rotation = [[values[row][column] for column in range(3)] for row in range(3)]
    translation = [values[row][3] for row in range(3)]
    inverse_translation = [-sum(rotation[column][row] * translation[column] for column in range(3))
                           for row in range(3)]
    return [
        [rotation[0][0], rotation[1][0], rotation[2][0], inverse_translation[0]],
        [rotation[0][1], rotation[1][1], rotation[2][1], inverse_translation[1]],
        [rotation[0][2], rotation[1][2], rotation[2][2], inverse_translation[2]],
        [0.0, 0.0, 0.0, 1.0],
    ]


def _identity_affine_matrix() -> list[list[float]]:
    return [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]


def _is_identity_affine(matrix: object, tolerance: float = 1e-12) -> bool:
    if not isinstance(matrix, list) or len(matrix) != 4:
        return False
    if any(not isinstance(row, list) or len(row) != 4 for row in matrix):
        return False
    identity = _identity_affine_matrix()
    try:
        return all(abs(float(matrix[row][column]) - identity[row][column]) <= tolerance
                   for row in range(4) for column in range(4))
    except (TypeError, ValueError):
        return False


def _affine_determinant(matrix: list[list[float]]) -> float:
    linear = [[float(matrix[row][column]) for column in range(3)] for row in range(3)]
    return (
        linear[0][0] * (linear[1][1] * linear[2][2] - linear[1][2] * linear[2][1])
        - linear[0][1] * (linear[1][0] * linear[2][2] - linear[1][2] * linear[2][0])
        + linear[0][2] * (linear[1][0] * linear[2][1] - linear[1][1] * linear[2][0])
    )


def _affine_bake_matrix(matrix: object) -> list[list[float]]:
    """Validate an invertible affine transform that can be baked into PART nodes.

    Abaqus instances support rigid placement, but not arbitrary scaling or
    shear.  Any invertible affine map can be applied to PART node coordinates;
    a negative determinant additionally requires an orientation-preserving
    connectivity permutation, which is performed only for known 3-D element
    types by the PART renderer.
    """
    if not isinstance(matrix, list) or len(matrix) != 4 or any(
        not isinstance(row, list) or len(row) != 4 for row in matrix
    ):
        raise ValueError('Abaqus 装配变换不是 4×4 仿射矩阵，无法生成安全的 PART 资产')
    try:
        values = [[float(value) for value in row] for row in matrix]
    except (TypeError, ValueError) as exc:
        raise ValueError('Abaqus 装配变换包含非数值，无法生成安全的 PART 资产') from exc
    if any(not math.isfinite(value) for row in values for value in row):
        raise ValueError('Abaqus 装配变换包含非有限数，无法生成安全的 PART 资产')
    if any(abs(values[3][column] - (0.0 if column < 3 else 1.0)) > 1e-9 for column in range(4)):
        raise ValueError('Abaqus 装配变换的齐次行必须是 [0,0,0,1]')
    determinant = _affine_determinant(values)
    if abs(determinant) <= 1e-12:
        raise ValueError('Abaqus 装配变换的线性部分不可逆，无法生成安全的 PART 资产')
    return values


# Each permutation is a symmetry of the corresponding reference element that
# reverses its orientation while preserving edge/face node ownership.  The
# coordinates are transformed by a mirror, so applying the same symmetry to
# connectivity restores a positive Jacobian without changing the physical
# volume occupied by the element.
_MIRROR_REORIENTATION = {
    'C3D4': (1, 0, 2, 3),
    'C3D5': (1, 0, 3, 2, 4),
    'C3D6': (1, 0, 2, 4, 3, 5),
    'C3D8': (1, 0, 3, 2, 5, 4, 7, 6),
    'C3D10': (1, 0, 2, 3, 6, 5, 4, 8, 7, 9),
    'C3D15': (1, 0, 2, 4, 3, 5, 6, 8, 7, 9, 11, 10, 13, 12, 14),
    'C3D20': (1, 0, 3, 2, 5, 4, 7, 6, 8, 11, 10, 9, 12, 15, 14, 13, 17, 16, 19, 18),
}
_ELEMENT_FACE_CORNERS = {
    'C3D4': ((0, 1, 2), (0, 3, 1), (1, 3, 2), (0, 2, 3)),
    'C3D8': ((0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)),
    'C3D10': ((0, 1, 2), (0, 3, 1), (1, 3, 2), (0, 2, 3)),
    'C3D20': ((0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)),
}


def _reorient_mirrored_element(element_type: str, nodes: list[int]) -> list[int]:
    permutation = _MIRROR_REORIENTATION.get(str(element_type).upper())
    if permutation is None or len(permutation) != len(nodes):
        raise ValueError(
            f'Abaqus 镜像装配暂不支持单元类型 {element_type} 的连接重排；已停止生成可能错误的输入'
        )
    return [int(nodes[index]) for index in permutation]


def _reorient_mirrored_side(element_type: str, nodes: list[int], side: str) -> str:
    patterns = _ELEMENT_FACE_CORNERS.get(str(element_type).upper())
    if not patterns:
        return str(side)
    match = re.fullmatch(r'S(\d+)', str(side).strip().upper())
    if not match:
        return str(side)
    old_index = int(match.group(1)) - 1
    if old_index < 0 or old_index >= len(patterns):
        return str(side)
    old_face = {int(nodes[index]) for index in patterns[old_index]}
    reordered = _reorient_mirrored_element(element_type, nodes)
    for index, pattern in enumerate(patterns):
        if {int(reordered[position]) for position in pattern} == old_face:
            return f'S{index + 1}'
    raise ValueError(
        f'Abaqus 镜像装配无法重映射 {element_type} 的 {side} 表面，已停止生成可能错误的接触面'
    )


def _apply_affine_point(matrix: list[list[float]], point: tuple[float, float, float]) -> tuple[float, float, float]:
    return tuple(sum(float(matrix[row][column]) * (point[column] if column < 3 else 1.0)
                     for column in range(4)) for row in range(3))


def _render_abaqus_preview_deck(mesh: dict, title: str) -> str:
    """Render a mesh-only open deck used to register the CAD preview.

    It deliberately contains no material, section, step, load, or boundary
    assumptions.  The compute service marks it as geometry-preview and blocks
    accidental submission until the user/Agent supplies a complete deck.
    """
    lines = [f"*HEADING", title, "** PartiCraft geometry preview; complete this open deck before solving.", "*NODE"]
    for label, x, y, z in mesh.get('nodes', []):
        lines.append(f"{int(label)}, {float(x):.16g}, {float(y):.16g}, {float(z):.16g}")
    records, gmsh_to_abaqus = _abaqus_element_records(mesh)
    element_labels = [int(record['label']) for record in records]
    blocks_by_type: dict[str, list[dict[str, object]]] = {}
    for record in records:
        blocks_by_type.setdefault(str(record['type']), []).append(record)
    for block_index, (element_type, type_records) in enumerate(blocks_by_type.items(), start=1):
        set_name = f"PARTICRAFT_BODY_{block_index}"
        lines.append(f"*ELEMENT, TYPE={element_type}, ELSET={set_name}")
        for record in type_records:
            lines.append(', '.join(str(int(value)) for value in [record['label'], *record['nodes']]))
    if element_labels:
        lines.append("*ELSET, ELSET=PARTICRAFT_ALL_ELEMENTS")
        for offset in range(0, len(element_labels), 16):
            lines.append(', '.join(str(value) for value in element_labels[offset:offset + 16]))
    feature_sets = _feature_set_manifest(mesh, gmsh_to_abaqus)
    mesh['abaqus_feature_sets'] = feature_sets
    for feature_id, entry in feature_sets.items():
        lines.append(f"** Feature element set: {feature_id} -> {entry['name']}")
        lines.append(f"*ELSET, ELSET={entry['name']}")
        labels = entry['element_labels']
        for offset in range(0, len(labels), 16):
            lines.append(', '.join(str(value) for value in labels[offset:offset + 16]))
    physical_groups = mesh.get('physical_groups') or []
    for index, group in enumerate(physical_groups, start=1):
        if not isinstance(group, dict):
            continue
        dimension = int(group.get('dimension', 3))
        if dimension == 2:
            labels = sorted({int(tag) for tag in group.get('node_tags', [])})
            set_name = str(group.get('abaqus_nset') or f"PARTICRAFT_SURFACE_{index}")
            keyword = f"*NSET, NSET={set_name}"
            element_faces = []
            for face in group.get('element_faces', []):
                if not isinstance(face, dict):
                    continue
                try:
                    element_tag = int(face.get('element_tag'))
                    side = str(face.get('side') or '')
                except (TypeError, ValueError):
                    continue
                mapped = gmsh_to_abaqus.get(element_tag)
                if mapped is not None and side:
                    element_faces.append((mapped, side))
        elif dimension in (0, 1):
            labels = sorted({int(tag) for tag in group.get('node_tags', [])})
            set_name = str(group.get('abaqus_nset') or f"PARTICRAFT_REGION_{index}")
            keyword = f"*NSET, NSET={set_name}"
            element_faces = []
        else:
            labels = [gmsh_to_abaqus[int(tag)] for tag in group.get('element_tags', []) if int(tag) in gmsh_to_abaqus]
            set_name = str(group.get('abaqus_elset') or f"PARTICRAFT_REGION_{index}")
            keyword = f"*ELSET, ELSET={set_name}"
            element_faces = []
        if not labels and not element_faces:
            continue
        lines.append(f"** Named region: {group.get('name', set_name)} -> {set_name}")
        for semantic in ('material', 'section', 'role', 'contact', 'coupling', 'coupling_role'):
            if group.get(semantic):
                lines.append(f"** FE semantic {semantic}: {group[semantic]}")
        if element_faces:
            surface_name = str(group.get('abaqus_surface') or f"PARTICRAFT_SURFACE_FACE_{index}")
            lines.append(f"*SURFACE, TYPE=ELEMENT, NAME={surface_name}")
            for element_label, side in element_faces:
                lines.append(f"{element_label}, {side}")
        if labels:
            lines.append(keyword)
            for offset in range(0, len(labels), 16):
                lines.append(', '.join(str(value) for value in labels[offset:offset + 16]))
    return '\n'.join(lines) + '\n'


def _render_abaqus_part_asset(mesh: dict, title: str) -> str:
    """Render a geometry-only part/assembly asset.

    Explicit instances use the source feature's element ELSET when available,
    so a compound of repeated bodies can become separate PARTs. Translation
    and rotation matrices are emitted using Abaqus' instance data line.
    Positive-determinant scaling/shear is baked into a dedicated PART for the
    affected occurrence because Abaqus INSTANCE has no general affine syntax.
    Mirror occurrences use an explicit connectivity reorientation for known
    3-D element types and are rejected when that mapping is unavailable.
    """
    _render_abaqus_preview_deck(mesh, title)  # resolves feature sets in-place
    records, gmsh_to_abaqus = _abaqus_element_records(mesh)
    feature_sets = mesh.get('abaqus_feature_sets') or {}
    nodes = {int(row[0]): (float(row[1]), float(row[2]), float(row[3]))
             for row in mesh.get('nodes', []) if isinstance(row, list) and len(row) >= 4}
    records_by_label = {int(record['label']): record for record in records}
    assembly = mesh.get('abaqus_assembly') or {}
    raw_parts = assembly.get('parts') if isinstance(assembly, dict) else []
    raw_instances = assembly.get('instances') if isinstance(assembly, dict) else []
    part_specs: list[dict[str, object]] = []
    instance_specs: list[dict[str, object]] = []
    if isinstance(raw_parts, list) and isinstance(raw_instances, list) and raw_instances:
        identity_placements = {
            str(item.get('part')): item.get('matrix')
            for item in raw_instances
            if isinstance(item, dict) and str(item.get('id') or '').endswith('-identity')
            and item.get('part')
        }
        fallback_placements = {
            str(item.get('part')): item.get('matrix')
            for item in raw_instances
            if isinstance(item, dict) and item.get('part') and item.get('matrix') is not None
        }
        for part in raw_parts:
            if not isinstance(part, dict):
                continue
            source = str(part.get('source_feature') or '')
            feature_set = feature_sets.get(source)
            labels = [int(value) for value in (feature_set or {}).get('element_labels', [])] if isinstance(feature_set, dict) else []
            labels = [value for value in labels if value in records_by_label]
            if not labels:
                continue
            part_name = str(part.get('name') or _abaqus_feature_set_name(source))
            part_specs.append({'name': part_name, 'source_feature': source, 'labels': labels,
                               'placement_matrix': identity_placements.get(
                                   part_name, fallback_placements.get(part_name)
                               )})
        part_names = {str(part['name']) for part in part_specs}
        # Normalize every occurrence before rendering.  A part can be reused
        # by several instances, so a non-rigid transform cannot be attached to
        # the shared PART.  Clone that PART and bake the affine map into its
        # node coordinates instead.  Result-only transformed geometry already
        # has global coordinates in the mesh; it uses an identity instance and
        # therefore does not need a clone.
        original_specs = {str(spec['name']): spec for spec in part_specs}
        used_names = set(original_specs)

        def unique_baked_name(part_name: str, instance_name: str) -> str:
            suffix = re.sub(r'[^A-Za-z0-9_]+', '_', instance_name).strip('_').upper() or 'INSTANCE'
            base = f'{part_name}_AFFINE_{suffix}'
            name = base[:80]
            index = 2
            while name in used_names:
                suffix_value = f'{suffix}_{index}'
                name = f'{part_name}_AFFINE_{suffix_value}'[:80]
                index += 1
            used_names.add(name)
            return name

        identity = _identity_affine_matrix()
        for raw_item in raw_instances:
            if not isinstance(raw_item, dict) or str(raw_item.get('part') or '') not in original_specs:
                continue
            item = dict(raw_item)
            part_name = str(item.get('part') or '')
            matrix = item.get('matrix')
            if _is_identity_affine(matrix):
                item['matrix'] = identity
                instance_specs.append(item)
                continue
            placement = _abaqus_instance_placement(matrix)
            if placement.get('supported'):
                instance_specs.append(item)
                continue
            affine = _affine_bake_matrix(matrix)
            reverse_orientation = _affine_determinant(affine) < -1e-12
            source_feature = str(item.get('source_feature') or '')
            part_source_feature = item.get('part_source_feature')
            # ``transform``/root-instance results use a PART whose mesh is
            # already in the transformed global coordinates.  Explicit
            # occurrences that reuse another feature must be cloned.
            uses_global_geometry = (
                not part_source_feature
                or str(part_source_feature) != source_feature
            )
            if uses_global_geometry:
                original_specs[part_name]['placement_matrix'] = identity
                original_specs[part_name]['baked_global_transform'] = affine
                original_specs[part_name]['reverse_orientation'] = reverse_orientation
                item['matrix'] = identity
                instance_specs.append(item)
                continue
            clone_name = unique_baked_name(part_name, str(item.get('name') or item.get('id') or 'INSTANCE'))
            clone = dict(original_specs[part_name])
            clone['name'] = clone_name
            clone['placement_matrix'] = identity
            clone['node_transform'] = affine
            clone['baked_affine_transform'] = affine
            clone['reverse_orientation'] = reverse_orientation
            part_specs.append(clone)
            item['part'] = clone_name
            item['matrix'] = identity
            item['baked_affine_transform'] = affine
            instance_specs.append(item)
        # A source PART with only affine-cloned occurrences is not emitted as
        # an unreferenced artifact.  This keeps the generated deck compact and
        # prevents Agent-side section assignments from targeting a dead part.
        referenced_parts = {str(item.get('part') or '') for item in instance_specs}
        part_specs = [spec for spec in part_specs if str(spec.get('name') or '') in referenced_parts]
    if not part_specs or not instance_specs:
        # A single final result remains a useful and lossless geometry part.
        all_labels = [int(record['label']) for record in records]
        part_specs = [{'name': 'PARTICRAFT_GEOMETRY', 'source_feature': 'result', 'labels': all_labels}]
        instance_specs = [{'name': 'PARTICRAFT_INSTANCE_GEOMETRY', 'part': 'PARTICRAFT_GEOMETRY',
                           'matrix': [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
                           'label': 'geometry'}]
    lines = [
        '*HEADING', title,
        '** PartiCraft geometry-only PART/ASSEMBLY asset; add sections and steps before solving.',
    ]
    for part in part_specs:
        labels = [int(value) for value in part['labels']]
        selected = [records_by_label[value] for value in labels]
        used_nodes = sorted({int(node) for record in selected for node in record['nodes']})
        node_transform = part.get('node_transform')
        if node_transform is not None:
            local_nodes = {
                node: _apply_affine_point(node_transform, coordinates)
                for node, coordinates in nodes.items()
            }
        else:
            local_nodes = nodes
            inverse = _inverse_rigid_transform(part.get('placement_matrix'))
            if inverse is not None:
                local_nodes = {
                    node: _apply_affine_point(inverse, coordinates)
                    for node, coordinates in nodes.items()
                }
        lines.append(f"*PART, NAME={part['name']}")
        if part.get('baked_affine_transform') or part.get('baked_global_transform'):
            transform_kind = 'Mirror/affine' if part.get('reverse_orientation') else 'Positive-determinant affine'
            lines.append(f'** {transform_kind} transform baked into PART node coordinates.')
            lines.append('** MATRIX=' + json.dumps(
                part.get('baked_affine_transform') or part.get('baked_global_transform'),
                ensure_ascii=True, separators=(',', ':')
            ))
        lines.append('*NODE')
        for node in used_nodes:
            x, y, z = local_nodes[node]
            lines.append(f'{node}, {x:.16g}, {y:.16g}, {z:.16g}')
        by_type: dict[str, list[dict[str, object]]] = {}
        for record in selected:
            by_type.setdefault(str(record['type']), []).append(record)
        set_name = _abaqus_feature_set_name(str(part.get('source_feature') or part['name']))
        for element_type, type_records in by_type.items():
            lines.append(f'*ELEMENT, TYPE={element_type}, ELSET={set_name}')
            for record in type_records:
                connectivity = [int(value) for value in record['nodes']]
                if part.get('reverse_orientation'):
                    connectivity = _reorient_mirrored_element(str(element_type), connectivity)
                lines.append(', '.join(str(int(value)) for value in [record['label'], *connectivity]))
        lines.append(f'*ELSET, ELSET={set_name}')
        for offset in range(0, len(labels), 16):
            lines.append(', '.join(str(value) for value in labels[offset:offset + 16]))
        # Carry named CAD regions into each PART whenever their mesh labels
        # belong to this part.  These are solver-neutral semantic sets: the
        # caller still chooses material/section/contact keywords, but the
        # exact node/element/surface membership survives the PART split.
        part_label_set = set(labels)
        part_node_set = set(used_nodes)
        for group in mesh.get('physical_groups', []) or []:
            if not isinstance(group, dict):
                continue
            dimension = int(group.get('dimension', 3))
            group_element_labels = sorted({
                int(gmsh_to_abaqus[int(tag)])
                for tag in group.get('element_tags', [])
                if int(tag) in gmsh_to_abaqus and int(gmsh_to_abaqus[int(tag)]) in part_label_set
            })
            group_node_labels = sorted({int(tag) for tag in group.get('node_tags', [])
                                        if int(tag) in part_node_set})
            group_faces = []
            for face in group.get('element_faces', []) or []:
                if not isinstance(face, dict):
                    continue
                try:
                    mapped = gmsh_to_abaqus.get(int(face.get('element_tag')))
                    side = str(face.get('side') or '')
                except (TypeError, ValueError):
                    mapped, side = None, ''
                if mapped in part_label_set and side:
                    mapped_record = records_by_label.get(int(mapped))
                    if part.get('reverse_orientation') and mapped_record is not None:
                        side = _reorient_mirrored_side(
                            str(mapped_record.get('type') or ''),
                            [int(value) for value in mapped_record.get('nodes', [])],
                            side,
                        )
                    group_faces.append((int(mapped), side))
            if dimension == 3:
                if not group_element_labels:
                    continue
                region_set = str(group.get('abaqus_elset') or '')
                if not region_set:
                    continue
                labels_for_region = group_element_labels
                keyword = f'*ELSET, ELSET={region_set}'
            else:
                if not group_node_labels and not group_faces:
                    continue
                region_set = str(group.get('abaqus_nset') or '')
                keyword = f'*NSET, NSET={region_set}' if region_set else ''
                labels_for_region = group_node_labels
            lines.append(f"** Named region: {group.get('name', region_set)}")
            for semantic in ('material', 'section', 'role', 'contact', 'coupling', 'coupling_role'):
                if group.get(semantic):
                    lines.append(f"** FE semantic {semantic}: {group[semantic]}")
            if keyword and labels_for_region:
                lines.append(keyword)
                for offset in range(0, len(labels_for_region), 16):
                    lines.append(', '.join(str(value) for value in labels_for_region[offset:offset + 16]))
            if group_faces and group.get('abaqus_surface'):
                lines.append(f"*SURFACE, TYPE=ELEMENT, NAME={group['abaqus_surface']}")
                for element_label, side in group_faces:
                    lines.append(f'{element_label}, {side}')
        lines.append('*END PART')
    lines.append('*ASSEMBLY, NAME=PARTICRAFT_ASSEMBLY')
    valid_parts = {str(part['name']) for part in part_specs}
    for item in instance_specs:
        part_name = str(item.get('part') or '')
        instance_name = str(item.get('name') or 'PARTICRAFT_INSTANCE')
        if part_name not in valid_parts:
            continue
        lines.append(f'*INSTANCE, NAME={instance_name}, PART={part_name}')
        matrix = item.get('matrix')
        placement = _abaqus_instance_placement(matrix)
        if placement.get('supported'):
            translation = [float(value) for value in placement.get('translation', [])]
            angle = float(placement.get('angle_degrees', 0.0))
            if any(abs(value) > 1e-12 for value in translation) or abs(angle) > 1e-9:
                lines.append(', '.join(f'{value:.16g}' for value in translation))
            if abs(angle) > 1e-9:
                axis = [float(value) for value in placement['axis']]
                # Abaqus takes two points on the rotation axis followed by
                # the angle.  The first point is the local origin.
                lines.append(', '.join(f'{value:.16g}' for value in [0.0, 0.0, 0.0, *axis, angle]))
        elif not _is_identity_affine(matrix):
            # Non-rigid occurrences have already been normalized above.  Keep
            # this guard for malformed hand-authored manifests so an unsafe
            # matrix cannot silently leak into the deck.
            raise ValueError(
                f'Abaqus 实例 {instance_name} 的非刚体变换未能安全烘焙：{placement.get("reason") or "unknown"}'
            )
        lines.append('*END INSTANCE')
    lines.append('*END ASSEMBLY')
    return '\n'.join(lines) + '\n'
