"""Isolated OpenCASCADE/Gmsh worker for exact solid preprocessing.

The Agent process never imports Gmsh.  A single JSON request is evaluated in
this short-lived process, which keeps Gmsh's global model state and native
library lifetime away from the MCP server.  Only the normalized feature graph
and a mesh-size/output path are accepted; no user supplied Python or commands
are executed here.
"""
from __future__ import annotations

import json
import hashlib
import math
from pathlib import Path
import re
import sys
from typing import Any


ELEMENT_TYPES = {
    4: ("C3D4", 4),
    5: ("C3D8", 8),
    6: ("C3D6", 6),
    7: ("C3D5", 5),
    11: ("C3D10", 10),
    17: ("C3D15", 15),
    18: ("C3D20", 20),
}


class CadImportDiagnostic(ValueError):
    """A CAD import failure with structured evidence for the Agent."""

    def __init__(self, message: str, diagnostic: dict[str, Any]):
        super().__init__(message)
        self.diagnostic = diagnostic

# Corner-node indices for the Abaqus volume faces.  The generated preview
# keeps the original Gmsh connectivity, so these sets are sufficient to map a
# geometric Gmsh surface to an Abaqus element side without depending on a
# provider-specific surface element numbering.
VOLUME_FACE_CORNERS = {
    "C3D4": ((0, 1, 2), (0, 3, 1), (1, 3, 2), (0, 2, 3)),
    "C3D8": ((0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)),
    "C3D10": ((0, 1, 2), (0, 3, 1), (1, 3, 2), (0, 2, 3)),
    "C3D20": ((0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)),
}


def _surface_corner_count(gmsh_type: int) -> int | None:
    if gmsh_type in (2, 9):  # triangle / second-order triangle
        return 3
    if gmsh_type in (3, 10):  # quadrangle / second-order quadrangle
        return 4
    return None


def _abaqus_name(prefix: str, value: Any) -> str:
    """Create a deterministic, readable Abaqus name from a feature id."""
    normalized = re.sub(r"[^A-Za-z0-9_]+", "_", str(value or "")).strip("_").upper() or "FEATURE"
    return f"{prefix}_{normalized}"[:80]


def _topology_key(feature_id: str, dimension: int, bbox: list[float]) -> str:
    """Create a revision-local semantic key independent of OCC integer tags."""
    payload = {
        "feature": str(feature_id),
        "dimension": int(dimension),
        "bbox": [round(float(value), 12) for value in bbox],
    }
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")).hexdigest()[:20]
    return f"{_abaqus_name('TOPOLOGY', feature_id)}_{int(dimension)}_{digest}"


def _entity_type(dimension: int) -> str:
    return {0: "vertex", 1: "edge", 2: "face", 3: "body"}.get(int(dimension), "entity")


def _geometry_type(gmsh, dimension: int, tag: int) -> str:
    """Return a stable analytic geometry family for semantic face selection."""
    if int(dimension) == 0:
        return "point"
    if int(dimension) == 3:
        return "volume"
    try:
        raw = str(gmsh.model.getType(int(dimension), int(tag)) or "").lower()
    except Exception:
        raw = ""
    if "plane" in raw:
        return "plane"
    if "cylinder" in raw:
        return "cylinder"
    if "sphere" in raw:
        return "sphere"
    if "cone" in raw:
        return "cone"
    if "torus" in raw:
        return "torus"
    if "circle" in raw:
        return "circle"
    if "ellipse" in raw:
        return "ellipse"
    if "line" in raw:
        return "line"
    if "bezier" in raw:
        return "bezier"
    if "bspline" in raw:
        return "bspline"
    if int(dimension) == 2:
        return "surface"
    if int(dimension) == 1:
        return "curve"
    return "entity"


def _repair_geometry_signature(gmsh, entities: list[tuple[int, int]]) -> list[dict[str, Any]]:
    """Return a compact geometry fingerprint for explicit CAD repair auditing.

    OCC tags can be renumbered by heal/removeAllDuplicates, so the signature
    deliberately excludes tags and only keeps stable geometric properties.
    """
    top_dimension = max((int(dimension) for dimension, _ in entities), default=-1)
    signature: list[dict[str, Any]] = []
    for dimension, tag in entities:
        dimension = int(dimension)
        tag = int(tag)
        if dimension != top_dimension:
            continue
        record: dict[str, Any] = {"dimension": dimension}
        try:
            bbox = [float(value) for value in gmsh.model.getBoundingBox(dimension, tag)]
            if len(bbox) == 6 and all(math.isfinite(value) for value in bbox):
                record["bbox"] = [round(value, 10) for value in bbox]
        except Exception:
            pass
        try:
            mass = float(gmsh.model.occ.getMass(dimension, tag))
            if math.isfinite(mass):
                record["mass"] = round(mass, 10)
        except Exception:
            pass
        try:
            center = [float(value) for value in gmsh.model.occ.getCenterOfMass(dimension, tag)]
            if len(center) == 3 and all(math.isfinite(value) for value in center):
                record["center_of_mass"] = [round(value, 10) for value in center]
        except Exception:
            pass
        signature.append(record)
    return sorted(signature, key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")))


def _surface_normal(gmsh, tag: int) -> list[float] | None:
    """Evaluate a deterministic normal at a surface bounding-box center."""
    try:
        bbox = gmsh.model.getBoundingBox(2, int(tag))
        center = [(float(bbox[index]) + float(bbox[index + 3])) / 2.0 for index in range(3)]
        parametric = gmsh.model.getParametrization(2, int(tag), center)
        normal = gmsh.model.getNormal(int(tag), parametric)
        values = [float(value) for value in normal[:3]]
        length = math.sqrt(sum(value * value for value in values))
        if length > 1e-12 and all(math.isfinite(value) for value in values):
            return [value / length for value in values]
    except Exception:
        pass
    return None


def _select_surface_tags(gmsh, surface_tags: list[int], selector: dict[str, Any],
                         boundary_cache: dict[tuple[int, int], str] | None = None) -> list[int]:
    """Resolve a stable face selector to current OCC surface tags.

    Feature operations must not expose revision-local OCC tags to the Agent.
    This uses the same semantic vocabulary as ``named_regions`` so a face
    removed by a shell/thicken operation can be described by its geometry,
    normal, boundary role, or min/max coordinate side.
    """
    selected = [int(tag) for tag in surface_tags]
    requested_geometry_type = selector.get("geometry_type")
    if requested_geometry_type:
        requested_geometry_type = str(requested_geometry_type).strip().lower()
        selected = [tag for tag in selected if _geometry_type(gmsh, 2, tag) == requested_geometry_type]
    requested_role = selector.get("boundary_role")
    if requested_role:
        requested_role = str(requested_role).strip().lower()
        boundary_cache = boundary_cache if boundary_cache is not None else {}
        selected = [tag for tag in selected
                    if _boundary_role(gmsh, 2, tag, boundary_cache) in
                    ({"outer", "inner", "mixed"} if requested_role == "boundary" else {requested_role})]
    requested_normal = selector.get("normal")
    if requested_normal is not None:
        requested_normal = _direction(requested_normal, "remove_faces.normal")
        normal_tolerance = float(selector.get("normal_tolerance", 0.02))
        selected = [tag for tag in selected
                    if (actual := _surface_normal(gmsh, tag)) is not None
                    and sum(actual[index] * requested_normal[index] for index in range(3)) >= 1.0 - normal_tolerance]
    axis_value = selector.get("axis")
    value = selector.get("value")
    side = selector.get("side")
    if axis_value is not None:
        axis = int(axis_value)
        if axis not in (0, 1, 2):
            raise ValueError("remove_faces.axis 必须是 0、1 或 2")
        tolerance = max(float(selector.get("tolerance", 1e-8)), 1e-7)
        if side in {"min", "max"}:
            centers = {}
            for tag in selected:
                bbox = gmsh.model.getBoundingBox(2, tag)
                centers[tag] = (float(bbox[axis]) + float(bbox[axis + 3])) / 2.0
            if centers:
                target = min(centers.values()) if side == "min" else max(centers.values())
                selected = [tag for tag in selected if abs(centers[tag] - target) <= tolerance]
        elif value is not None:
            target = float(value)
            selected = [tag for tag in selected
                        if (abs(float(gmsh.model.getBoundingBox(2, tag)[axis]) - target) <= tolerance
                            or abs(float(gmsh.model.getBoundingBox(2, tag)[axis + 3]) - target) <= tolerance)]
    elif value is not None or side is not None:
        raise ValueError("remove_faces 使用 value/side 时必须同时提供 axis")
    return sorted(set(selected))


def _select_edge_tags(gmsh, edge_tags: list[int], selector: dict[str, Any],
                      boundary_cache: dict[tuple[int, int], str] | None = None) -> list[int]:
    """Resolve an edge selector using the same semantic vocabulary as faces."""
    selected = [int(tag) for tag in edge_tags]
    requested_geometry_type = selector.get("geometry_type")
    if requested_geometry_type:
        requested_geometry_type = str(requested_geometry_type).strip().lower()
        selected = [tag for tag in selected if _geometry_type(gmsh, 1, tag) == requested_geometry_type]
    requested_role = selector.get("boundary_role")
    if requested_role:
        requested_role = str(requested_role).strip().lower()
        boundary_cache = boundary_cache if boundary_cache is not None else {}
        selected = [tag for tag in selected
                    if _boundary_role(gmsh, 1, tag, boundary_cache) in
                    ({"outer", "inner", "mixed"} if requested_role == "boundary" else {requested_role})]
    adjacent_geometry_type = selector.get("adjacent_geometry_type")
    adjacent_relation = selector.get("adjacent_relation")
    if adjacent_geometry_type or adjacent_relation:
        adjacent_geometry_type = str(adjacent_geometry_type).strip().lower() if adjacent_geometry_type else None
        adjacent_relation = str(adjacent_relation).strip().lower() if adjacent_relation else None
        filtered = []
        for tag in selected:
            upward, downward = gmsh.model.getAdjacencies(1, int(tag))
            adjacent = ([('upward', 2, int(value)) for value in upward]
                        + [('downward', 0, int(value)) for value in downward])
            if any((not adjacent_relation or relation == adjacent_relation)
                   and (not adjacent_geometry_type or _geometry_type(gmsh, dimension, child) == adjacent_geometry_type)
                   for relation, dimension, child in adjacent):
                filtered.append(tag)
        selected = filtered
    axis_value = selector.get("axis")
    value = selector.get("value")
    side = selector.get("side")
    if axis_value is not None:
        axis = int(axis_value)
        if axis not in (0, 1, 2):
            raise ValueError("edge_selectors.axis 必须是 0、1 或 2")
        tolerance = max(float(selector.get("tolerance", 1e-8)), 1e-7)
        if side in {"min", "max"}:
            centers = {}
            for tag in selected:
                bbox = gmsh.model.getBoundingBox(1, tag)
                centers[tag] = (float(bbox[axis]) + float(bbox[axis + 3])) / 2.0
            if centers:
                target = min(centers.values()) if side == "min" else max(centers.values())
                selected = [tag for tag in selected if abs(centers[tag] - target) <= tolerance]
        elif value is not None:
            target = float(value)
            selected = [tag for tag in selected
                        if (abs(float(gmsh.model.getBoundingBox(1, tag)[axis]) - target) <= tolerance
                            or abs(float(gmsh.model.getBoundingBox(1, tag)[axis + 3]) - target) <= tolerance)]
    elif value is not None or side is not None:
        raise ValueError("edge_selectors 使用 value/side 时必须同时提供 axis")
    return sorted(set(selected))


def _edge_diagnostic_summary(gmsh, edge_tags: list[int],
                             boundary_cache: dict[tuple[int, int], str] | None = None) -> dict[str, Any]:
    """Return a bounded, semantic summary for an edge-operation failure.

    OCC integer tags are only useful inside the current evaluation, so they
    are retained as diagnostics alongside stable properties that an Agent can
    actually use to repair a radius/distance or selector.  Keep this bounded
    because a failed operation may otherwise echo hundreds of edges into the
    conversation.
    """
    cache = boundary_cache if boundary_cache is not None else {}
    details: list[dict[str, Any]] = []
    lengths: list[float] = []
    adjacent_types: set[str] = set()
    for raw_tag in list(edge_tags)[:32]:
        tag = int(raw_tag)
        try:
            bbox = [float(value) for value in gmsh.model.getBoundingBox(1, tag)]
        except Exception:
            bbox = []
        try:
            length = float(gmsh.model.occ.getMass(1, tag))
            if not math.isfinite(length) or length <= 0:
                length = None
        except Exception:
            length = None
        if length is None and len(bbox) == 6:
            # A straight edge's bounding-box diagonal is a useful fallback
            # when the OCC mass query is unavailable in an older Gmsh build.
            diagonal = math.sqrt(sum((bbox[index + 3] - bbox[index]) ** 2 for index in range(3)))
            if math.isfinite(diagonal) and diagonal > 0:
                length = diagonal
        if length is not None:
            lengths.append(length)
        try:
            upward, _ = gmsh.model.getAdjacencies(1, tag)
        except Exception:
            upward = []
        faces = []
        for face in upward:
            face_tag = int(face)
            geometry_type = _geometry_type(gmsh, 2, face_tag)
            adjacent_types.add(geometry_type)
            faces.append({"tag": face_tag, "geometry_type": geometry_type})
        try:
            boundary_role = _boundary_role(gmsh, 1, tag, cache)
        except Exception:
            boundary_role = "unknown"
        details.append({
            "tag": tag,
            "geometry_type": _geometry_type(gmsh, 1, tag),
            "boundary_role": boundary_role,
            "length": length,
            "bbox": bbox,
            "adjacent_faces": faces,
        })
    summary: dict[str, Any] = {
        "edge_count": len(edge_tags),
        "edges": details,
        "truncated": len(edge_tags) > len(details),
        "adjacent_face_geometry_types": sorted(adjacent_types),
    }
    if lengths:
        summary["length_range"] = [min(lengths), max(lengths)]
    return summary


def _select_mesh_control_entities(gmsh, candidates: list[tuple[int, int]], control: dict[str, Any]) -> list[tuple[int, int]]:
    """Resolve an optional semantic mesh-control selector to live OCC entities."""
    entity_name = str(control.get("entity") or "").strip().lower()
    target_dimension = {"volume": 3, "surface": 2, "edge": 1, "vertex": 0}.get(entity_name)
    live_by_dimension = {
        dimension: {int(tag) for _, tag in gmsh.model.getEntities(dimension)}
        for dimension in (0, 1, 2, 3)
    }
    selected: set[tuple[int, int]] = set()
    frontier = [(int(dimension), int(tag)) for dimension, tag in candidates
                if int(tag) in live_by_dimension.get(int(dimension), set())]
    if target_dimension is None:
        selected.update(frontier)
    else:
        visited: set[tuple[int, int]] = set()
        while frontier:
            current = frontier.pop()
            if current in visited:
                continue
            visited.add(current)
            dimension, tag = current
            if dimension == target_dimension:
                selected.add(current)
                continue
            if dimension < target_dimension:
                continue
            try:
                boundary = gmsh.model.getBoundary([current], combined=True, oriented=False, recursive=False)
            except Exception:
                boundary = []
            frontier.extend((int(child_dimension), int(child_tag)) for child_dimension, child_tag in boundary
                            if int(child_tag) in live_by_dimension.get(int(child_dimension), set()))
    where = control.get("where") if isinstance(control.get("where"), dict) else {}
    if where:
        geometry_type = str(where.get("geometry_type") or "").strip().lower() or None
        if geometry_type:
            selected = {(dimension, tag) for dimension, tag in selected
                        if _geometry_type(gmsh, dimension, tag) == geometry_type}
        boundary_role = str(where.get("boundary_role") or "").strip().lower() or None
        if boundary_role:
            cache: dict[tuple[int, int], str] = {}
            allowed = {"outer", "inner", "mixed"} if boundary_role == "boundary" else {boundary_role}
            selected = {(dimension, tag) for dimension, tag in selected
                        if _boundary_role(gmsh, dimension, tag, cache) in allowed}
        adjacent_geometry_type = str(where.get("adjacent_geometry_type") or "").strip().lower() or None
        adjacent_relation = str(where.get("adjacent_relation") or "").strip().lower() or None
        if adjacent_geometry_type or adjacent_relation:
            adjacent_selected: set[tuple[int, int]] = set()
            for dimension, tag in selected:
                try:
                    upward, downward = gmsh.model.getAdjacencies(dimension, tag)
                except Exception:
                    upward, downward = [], []
                adjacent = ([('upward', dimension + 1, int(value)) for value in upward]
                            + [('downward', dimension - 1, int(value)) for value in downward])
                if any((not adjacent_relation or relation == adjacent_relation)
                       and (not adjacent_geometry_type or _geometry_type(gmsh, child_dimension, child_tag) == adjacent_geometry_type)
                       and 0 <= child_dimension <= 3
                       for relation, child_dimension, child_tag in adjacent):
                    adjacent_selected.add((dimension, tag))
            selected = adjacent_selected
        normal = where.get("normal")
        if normal is not None:
            expected = _direction(normal, "mesh_controls.where.normal")
            normal_tolerance = float(where.get("normal_tolerance", 0.02))
            selected = {(dimension, tag) for dimension, tag in selected
                        if dimension == 2 and (actual := _surface_normal(gmsh, tag)) is not None
                        and sum(actual[index] * expected[index] for index in range(3)) >= 1.0 - normal_tolerance}
        axis = where.get("axis")
        value = where.get("value")
        side = where.get("side")
        if axis is not None:
            axis = int(axis)
            tolerance = max(float(where.get("tolerance", 1e-8)), 1e-7)
            centers = {}
            for dimension, tag in selected:
                bbox = gmsh.model.getBoundingBox(dimension, tag)
                centers[(dimension, tag)] = (float(bbox[axis]) + float(bbox[axis + 3])) / 2.0
            if side in {"min", "max"} and centers:
                target = min(centers.values()) if side == "min" else max(centers.values())
                selected = {item for item in selected if abs(centers[item] - target) <= tolerance}
            elif value is not None:
                target = float(value)
                selected = {item for item in selected
                            if (abs(float(gmsh.model.getBoundingBox(item[0], item[1])[axis]) - target) <= tolerance
                                or abs(float(gmsh.model.getBoundingBox(item[0], item[1])[axis + 3]) - target) <= tolerance)}
    return sorted(selected)


def _boundary_role(gmsh, dimension: int, tag: int, cache: dict[tuple[int, int], str] | None = None,
                   active: set[tuple[int, int]] | None = None) -> str:
    """Classify a CAD entity relative to its adjacent solid(s).

    ``outer``/``inner`` is derived from the analytic surface normal and the
    center of each adjacent volume.  Lower-dimensional entities inherit a
    role from their adjacent surfaces, preserving ``mixed`` when an edge or
    vertex joins an exterior and a cavity boundary.  The result is semantic
    metadata only; it never changes the generated geometry or mesh.
    """
    key = (int(dimension), int(tag))
    cache = cache if cache is not None else {}
    active = active if active is not None else set()
    if key in cache:
        return cache[key]
    if key in active:
        return "unknown"
    active.add(key)
    role = "unknown"
    try:
        if key[0] == 3:
            role = "solid"
        elif key[0] == 2:
            upward, _ = gmsh.model.getAdjacencies(2, key[1])
            normal = _surface_normal(gmsh, key[1])
            face_bbox = gmsh.model.getBoundingBox(2, key[1])
            face_center = [(float(face_bbox[index]) + float(face_bbox[index + 3])) / 2.0 for index in range(3)]
            signs = []
            if normal is not None:
                for volume_tag in upward:
                    volume_bbox = gmsh.model.getBoundingBox(3, int(volume_tag))
                    volume_center = [(float(volume_bbox[index]) + float(volume_bbox[index + 3])) / 2.0 for index in range(3)]
                    score = sum(float(normal[index]) * (face_center[index] - volume_center[index]) for index in range(3))
                    scale = max(math.sqrt(sum((float(volume_bbox[index + 3]) - float(volume_bbox[index])) ** 2
                                               for index in range(3))), 1e-12)
                    if abs(score) > scale * 1e-9:
                        signs.append(score > 0.0)
            if signs and all(signs):
                role = "outer"
            elif signs and not any(signs):
                role = "inner"
            elif len(set(signs)) > 1:
                role = "mixed"
        elif key[0] in (0, 1):
            upward, _ = gmsh.model.getAdjacencies(key[0], key[1])
            child_roles = [_boundary_role(gmsh, key[0] + 1, int(child), cache, active) for child in upward]
            meaningful = {value for value in child_roles if value in {"outer", "inner", "mixed"}}
            if "mixed" in meaningful or len(meaningful) > 1:
                role = "mixed"
            elif len(meaningful) == 1:
                role = next(iter(meaningful))
    except Exception:
        role = "unknown"
    active.discard(key)
    cache[key] = role
    return role


def _assembly_manifest(graph: dict[str, Any]) -> dict[str, Any]:
    """Describe instance-to-part relationships without hiding them in tags.

    Gmsh/OCC tags are revision-local.  This manifest intentionally uses the
    feature ids and instance labels from the parametric source so the Agent can
    build a complete Abaqus PART/INSTANCE section in a later deck edit.
    """
    parts: dict[str, dict[str, Any]] = {}
    instances: list[dict[str, Any]] = []
    nodes = [node for node in graph.get("features", []) if isinstance(node, dict)]
    by_id = {str(node.get("id")): node for node in nodes}
    result_id = str(graph.get("result") or (nodes[-1].get("id") if nodes else ""))
    reachable: set[str] = set()
    pending = [result_id] if result_id else []
    while pending:
        current = str(pending.pop())
        if current in reachable:
            continue
        reachable.add(current)
        node = by_id.get(current)
        if node:
            pending.extend(str(value) for value in node.get("inputs") or [])
    used_instance_names: set[str] = set()
    identity_matrix = [[1, 0, 0, 0], [0, 1, 0, 0],
                       [0, 0, 1, 0], [0, 0, 0, 1]]

    def occurrence_transform(component_id: str, active: set[str] | None = None) -> tuple[list[list[float]], list[str]]:
        """Compose rigid feature transforms from a leaf source to an occurrence."""
        active = set(active or ())
        component_id = str(component_id)
        if component_id in active:
            return [row[:] for row in identity_matrix], [component_id]
        active.add(component_id)
        component = by_id.get(component_id) or {}
        kind = str(component.get("kind") or "")
        inputs = component.get("inputs") or []
        source_id = str(inputs[0]) if inputs else ""
        parent_matrix, chain = occurrence_transform(source_id, active) if source_id else (
            [row[:] for row in identity_matrix], []
        )
        if kind not in {"transform", "instance"}:
            return parent_matrix, chain + [component_id]
        parameters = component.get("parameters") or {}
        local_matrix = _resolve_feature_matrix(graph, parameters) or [row[:] for row in identity_matrix]
        return _matrix_multiply(local_matrix, parent_matrix), chain + [component_id]

    def add_part(source: str) -> str:
        part_name = _abaqus_name("PARTICRAFT_PART", source)
        parts.setdefault(part_name, {"name": part_name, "source_feature": source})
        return part_name

    def unique_instance_name(source: str) -> str:
        base_name = _abaqus_name("PARTICRAFT_INSTANCE", source)
        name = base_name
        suffix = 2
        while name in used_instance_names:
            name = f"{base_name}_{suffix}"
            suffix += 1
        used_instance_names.add(name)
        return name

    for node in nodes:
        if not isinstance(node, dict) or str(node.get("kind")) != "instance":
            continue
        node_id = str(node.get("id") or "instance")
        if node_id not in reachable:
            continue
        inputs = node.get("inputs") or []
        source = str(inputs[0]) if inputs else ""
        parameters = node.get("parameters") or {}
        part_source = source or node_id
        # A standalone instance is the only geometry in the result closure;
        # its source body is therefore not meshed as an independent feature.
        # Use the instance feature as the PART source so its generated labels
        # remain available, while the composed matrix restores local placement.
        is_root_instance = node_id == result_id
        if is_root_instance:
            part_source = node_id
        part_name = add_part(part_source)
        label = str(parameters.get("label") or node_id)
        # Abaqus names are ASCII-oriented.  Keep the user-facing label in the
        # manifest, but fall back to the stable feature id for non-ASCII-only
        # labels so two Chinese labels cannot collapse to the same name.
        name_source = label if re.search(r"[A-Za-z0-9]", label) else node_id
        instance_name = unique_instance_name(name_source)
        try:
            resolved_matrix = _resolve_feature_matrix(graph, parameters)
        except Exception:
            resolved_matrix = parameters.get("matrix")
        source_chain = [source, node_id] if source else [node_id]
        if is_root_instance:
            try:
                resolved_matrix, source_chain = occurrence_transform(node_id)
            except Exception:
                source_chain = [source, node_id] if source else [node_id]
        instances.append({
            "id": node_id,
            "name": instance_name,
            "part": part_name,
            "source_feature": source,
            "part_source_feature": part_source,
            "label": label,
            "matrix": resolved_matrix,
            "source_matrix": parameters.get("matrix"),
            "frame": parameters.get("frame"),
            "source_chain": source_chain,
        })
    # A compound result can contain nested compounds and standalone bodies
    # alongside explicit instances. Flatten the result tree into leaf parts so
    # a nested assembly never becomes an opaque PART that hides its source
    # bodies. Explicit instances are already registered above; every other
    # leaf gets an identity instance so the generated assembly remains complete.
    result_node = by_id.get(result_id)
    identity_counts: dict[str, int] = {}

    def register_identity(component_id: str, part_name_override: str | None = None,
                          instance_name_source: str | None = None,
                          matrix: Any | None = None, frame: Any | None = None,
                          source_matrix: Any | None = None,
                          source_chain: list[str] | None = None) -> None:
        occurrence = identity_counts.get(component_id, 0) + 1
        identity_counts[component_id] = occurrence
        identity_id = f"{component_id}-identity" if occurrence == 1 else f"{component_id}-identity-{occurrence}"
        if part_name_override:
            part_name = str(part_name_override)
            parts.setdefault(part_name, {"name": part_name, "source_feature": component_id})
        else:
            part_name = add_part(component_id)
        resolved_matrix = matrix or [[1, 0, 0, 0], [0, 1, 0, 0],
                                     [0, 0, 1, 0], [0, 0, 0, 1]]
        instances.append({"id": identity_id, "name": unique_instance_name(instance_name_source or component_id), "part": part_name,
                          "source_feature": component_id, "label": component_id,
                          "matrix": resolved_matrix, "source_matrix": source_matrix, "frame": frame,
                          "source_chain": [str(value) for value in (source_chain or [component_id])]})

    def walk_result(component_id: str, *, root: bool = False) -> None:
        component = by_id.get(str(component_id))
        if not component:
            return
        component_kind = str(component.get("kind"))
        if component_kind == "instance":
            return
        if component_kind == "transform":
            parameters = component.get("parameters") or {}
            try:
                matrix, source_chain = occurrence_transform(str(component_id))
            except Exception:
                matrix = parameters.get("matrix")
                source_chain = [str(component_id)]
            register_identity(
                str(component_id),
                "PARTICRAFT_GEOMETRY" if root else None,
                "geometry" if root else None,
                matrix=matrix,
                frame=parameters.get("frame"),
                source_matrix=parameters.get("matrix"),
                source_chain=source_chain,
            )
            return
        if component_kind == "compound":
            for child_id in component.get("inputs") or []:
                walk_result(str(child_id))
            return
        # Preserve the historical generic single-body PART name while the
        # manifest gains a real identity occurrence.  Multi-part compounds
        # retain feature-specific PART names for traceability.
        register_identity(
            str(component_id),
            "PARTICRAFT_GEOMETRY" if root else None,
            "geometry" if root else None,
        )

    # Every reachable result needs an explicit assembly occurrence.  Earlier
    # versions only flattened compound results, leaving a plain body,
    # transform, or boolean result with an empty PART/INSTANCE manifest even
    # though the geometry itself was valid.  A leaf identity instance keeps
    # the Abaqus skeleton complete without changing the geometric result.
    if result_node:
        walk_result(str(result_node.get("id")), root=True)
    return {"parts": list(parts.values()), "instances": instances}


def _vector(value: Any, size: int, label: str) -> list[float]:
    if not isinstance(value, list) or len(value) != size:
        raise ValueError(f"{label} 必须包含 {size} 个数值")
    result = [float(item) for item in value]
    if not all(math.isfinite(item) for item in result):
        raise ValueError(f"{label} 必须是有限数值")
    return result


def _direction(value: Any, label: str) -> list[float]:
    vector = _vector(value, 3, label)
    length = math.sqrt(sum(item * item for item in vector))
    if length <= 1e-15:
        raise ValueError(f"{label} 不能是零向量")
    return [item / length for item in vector]


def _plane_axes(normal: Any, x_direction: Any | None, label: str) -> tuple[list[float], list[float], list[float]]:
    """Return deterministic in-plane x/y axes and the normalized normal."""
    n_axis = _direction(normal, f"{label}.normal")
    if x_direction is None:
        candidates = ([1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])
        candidate = min(candidates, key=lambda axis: abs(sum(axis[index] * n_axis[index] for index in range(3))))
    else:
        candidate = _vector(x_direction, 3, f"{label}.x_direction")
    projection = [candidate[index] - sum(candidate[item] * n_axis[item] for item in range(3)) * n_axis[index]
                  for index in range(3)]
    x_axis = _direction(projection, f"{label}.x_direction")
    cross = [n_axis[1] * x_axis[2] - n_axis[2] * x_axis[1],
             n_axis[2] * x_axis[0] - n_axis[0] * x_axis[2],
             n_axis[0] * x_axis[1] - n_axis[1] * x_axis[0]]
    y_axis = _direction(cross, f"{label}.y_direction")
    return x_axis, y_axis, n_axis


def _matrix_multiply(left: list[list[float]], right: list[list[float]]) -> list[list[float]]:
    return [[sum(left[row][index] * right[index][column] for index in range(4)) for column in range(4)] for row in range(4)]


def _resolve_feature_matrix(graph: dict[str, Any], parameters: dict[str, Any]) -> list[list[float]]:
    matrix = parameters.get("matrix")
    frame_id = parameters.get("frame")
    if not frame_id:
        return matrix
    frame = next((item for item in graph.get("frames", []) if item.get("id") == frame_id), None)
    if not isinstance(frame, dict):
        raise ValueError(f"变换引用了不存在的 frame：{frame_id}")
    origin = _vector(frame.get("origin"), 3, f"{frame_id}.origin")
    x_axis = _direction(frame.get("x_axis"), f"{frame_id}.x_axis")
    y_axis = _direction(frame.get("y_axis"), f"{frame_id}.y_axis")
    normal = _direction(frame.get("normal"), f"{frame_id}.normal")
    placement = [[x_axis[0], y_axis[0], normal[0], origin[0]],
                 [x_axis[1], y_axis[1], normal[1], origin[1]],
                 [x_axis[2], y_axis[2], normal[2], origin[2]],
                 [0.0, 0.0, 0.0, 1.0]]
    inverse = [[x_axis[0], x_axis[1], x_axis[2], -sum(x_axis[index] * origin[index] for index in range(3))],
               [y_axis[0], y_axis[1], y_axis[2], -sum(y_axis[index] * origin[index] for index in range(3))],
               [normal[0], normal[1], normal[2], -sum(normal[index] * origin[index] for index in range(3))],
               [0.0, 0.0, 0.0, 1.0]]
    return _matrix_multiply(_matrix_multiply(placement, matrix), inverse)


def _frame_point(graph: dict[str, Any], parameters: dict[str, Any], point: list[float]) -> list[float]:
    frame_id = parameters.get("frame")
    if not frame_id:
        return [float(point[0]), float(point[1]), 0.0]
    frame = next((item for item in graph.get("frames", []) if item.get("id") == frame_id), None)
    if not isinstance(frame, dict):
        raise ValueError(f"草图引用了不存在的 frame：{frame_id}")
    origin = _vector(frame.get("origin"), 3, f"{frame_id}.origin")
    x_axis = _direction(frame.get("x_axis"), f"{frame_id}.x_axis")
    y_axis = _direction(frame.get("y_axis"), f"{frame_id}.y_axis")
    return [origin[index] + x_axis[index] * float(point[0]) + y_axis[index] * float(point[1]) for index in range(3)]


def _sketch_plane_axes(graph: dict[str, Any], parameters: dict[str, Any]) -> tuple[list[float], list[float], list[float]]:
    """Return the world-space axes used by a sketch's local XY plane."""
    frame_id = parameters.get("frame")
    if not frame_id:
        return [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]
    frame = next((item for item in graph.get("frames", []) if item.get("id") == frame_id), None)
    if not isinstance(frame, dict):
        raise ValueError(f"草图引用了不存在的 frame：{frame_id}")
    return (
        _direction(frame.get("x_axis"), f"{frame_id}.x_axis"),
        _direction(frame.get("y_axis"), f"{frame_id}.y_axis"),
        _direction(frame.get("normal"), f"{frame_id}.normal"),
    )


def _feature_primitives(gmsh, node: dict[str, Any], project_root: Path, graph: dict[str, Any]):
    kind = node["kind"]
    params = node.get("parameters") or {}
    if kind == "box":
        origin = _vector(params["origin"], 3, f"{node['id']}.origin")
        size = _vector(params["size"], 3, f"{node['id']}.size")
        return [(3, gmsh.model.occ.addBox(*origin, *size))]
    if kind == "rectangle":
        origin = _vector(params["origin"], 3, f"{node['id']}.origin")
        size = _vector(params["size"], 2, f"{node['id']}.size")
        return [(2, gmsh.model.occ.addRectangle(origin[0], origin[1], origin[2], size[0], size[1]))]
    if kind == "datum_plane":
        origin = _vector(params["origin"], 3, f"{node['id']}.origin")
        size = _vector(params["size"], 2, f"{node['id']}.size")
        x_axis, y_axis, _ = _plane_axes(params.get("normal", [0, 0, 1]), params.get("x_direction"), node["id"])
        points = []
        for sx, sy in ((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)):
            point = [origin[index] + 0.5 * (sx * size[0] * x_axis[index] + sy * size[1] * y_axis[index])
                     for index in range(3)]
            points.append(gmsh.model.occ.addPoint(*point))
        curves = [gmsh.model.occ.addLine(points[index], points[(index + 1) % 4]) for index in range(4)]
        loop = gmsh.model.occ.addCurveLoop(curves)
        return [(2, gmsh.model.occ.addPlaneSurface([loop]))]
    if kind == "polygon":
        points = [_vector(point, 3, f"{node['id']}.points") for point in params.get("points", [])]
        if len(points) < 3:
            raise ValueError(f"多边形 {node['id']} 至少需要三个点")
        point_tags = [gmsh.model.occ.addPoint(*point) for point in points]
        curve_tags = [gmsh.model.occ.addLine(point_tags[index], point_tags[(index + 1) % len(point_tags)]) for index in range(len(point_tags))]
        loop = gmsh.model.occ.addCurveLoop(curve_tags)
        return [(2, gmsh.model.occ.addPlaneSurface([loop]))]
    if kind == "polyline":
        points = [_vector(point, 3, f"{node['id']}.points") for point in params.get("points", [])]
        if len(points) < 2:
            raise ValueError(f"折线 {node['id']} 至少需要两个点")
        point_tags = [gmsh.model.occ.addPoint(*point) for point in points]
        curve_tags = [gmsh.model.occ.addLine(point_tags[index], point_tags[index + 1]) for index in range(len(point_tags) - 1)]
        return [(1, gmsh.model.occ.addWire(curve_tags, checkClosed=False))]
    if kind == "disk":
        center = _vector(params["center"], 3, f"{node['id']}.center")
        radius = float(params["radius"])
        return [(2, gmsh.model.occ.addDisk(center[0], center[1], center[2], radius, radius))]
    if kind == "sketch":
        geometry = params.get("geometry") or []
        curves_by_id: dict[str, int] = {}
        for item in geometry:
            geometry_id = str(item.get("id") or "")
            geometry_type = str(item.get("type") or "").lower()
            if geometry_type == "line":
                start = _frame_point(graph, params, _vector(item.get("start"), 2, f"{node['id']}.start"))
                end = _frame_point(graph, params, _vector(item.get("end"), 2, f"{node['id']}.end"))
                first = gmsh.model.occ.addPoint(*start)
                second = gmsh.model.occ.addPoint(*end)
                curves_by_id[geometry_id] = gmsh.model.occ.addLine(first, second)
            elif geometry_type in {"circle", "arc", "ellipse", "ellipse_arc"}:
                center = _frame_point(graph, params, _vector(item.get("center"), 2, f"{node['id']}.center"))
                x_axis, y_axis, normal = _sketch_plane_axes(graph, params)
                if geometry_type in {"circle", "arc"}:
                    radius = float(item["radius"])
                if geometry_type == "circle":
                    start_angle, end_angle = 0.0, 2.0 * math.pi
                elif geometry_type == "arc":
                    start_angle = math.radians(float(item["start_angle_degrees"]))
                    end_angle = math.radians(float(item["end_angle_degrees"]))
                else:
                    rotation = math.radians(float(item.get("rotation_degrees", 0.0)))
                    rotated_x_axis = [math.cos(rotation) * x_axis[index] + math.sin(rotation) * y_axis[index] for index in range(3)]
                    start_angle = 0.0 if geometry_type == "ellipse" else math.radians(float(item["start_angle_degrees"]))
                    end_angle = 2.0 * math.pi if geometry_type == "ellipse" else math.radians(float(item["end_angle_degrees"]))
                    curves_by_id[geometry_id] = gmsh.model.occ.addEllipse(
                        *center, float(item["major_radius"]), float(item["minor_radius"]), -1,
                        start_angle, end_angle, normal, rotated_x_axis
                    )
                if geometry_type in {"circle", "arc"}:
                    curves_by_id[geometry_id] = gmsh.model.occ.addCircle(
                        *center, radius, -1, start_angle, end_angle, normal, x_axis
                    )
            else:
                raise ValueError(f"草图 {node['id']} 不支持的几何类型：{geometry_type}")
        if not curves_by_id:
            raise ValueError(f"草图 {node['id']} 没有可生成的曲线")
        loops = params.get("loops") or [list(curves_by_id)]
        if not params.get("closed", True) and len(loops) != 1:
            raise ValueError(f"开放草图 {node['id']} 只能包含一个轮廓")
        wires = []
        for loop_index, loop in enumerate(loops):
            if not isinstance(loop, list) or not loop:
                raise ValueError(f"草图 {node['id']} 的轮廓 {loop_index + 1} 为空")
            try:
                loop_curves = [curves_by_id[str(geometry_id)] for geometry_id in loop]
            except KeyError as exc:
                raise ValueError(f"草图 {node['id']} 的轮廓引用了不存在的几何 id：{exc.args[0]}") from exc
            wires.append(gmsh.model.occ.addWire(loop_curves, checkClosed=bool(params.get("closed", True))))
        if params.get("closed", True):
            return [(2, gmsh.model.occ.addPlaneSurface(wires))]
        wire = wires[0]
        return [(1, wire)]
    if kind == "sphere":
        center = _vector(params["center"], 3, f"{node['id']}.center")
        return [(3, gmsh.model.occ.addSphere(*center, float(params["radius"]))) ]
    if kind in {"cylinder", "cone"}:
        center = _vector(params["center"], 3, f"{node['id']}.center")
        direction = _direction(params["direction"], f"{node['id']}.direction")
        height = float(params["height"])
        base = [center[index] - direction[index] * height / 2.0 for index in range(3)]
        delta = [direction[index] * height for index in range(3)]
        if kind == "cylinder":
            tag = gmsh.model.occ.addCylinder(*base, *delta, float(params["radius"]))
        else:
            tag = gmsh.model.occ.addCone(*base, *delta, float(params["radius"]), float(params.get("radius2", 0.0)))
        return [(3, tag)]
    if kind == "import_cad":
        relative = str(params.get("path") or "").replace("\\", "/")
        source = (project_root / relative).resolve()
        try:
            source.relative_to(project_root.resolve())
        except ValueError as exc:
            raise ValueError("CAD 文件路径不能越过当前项目目录") from exc
        if source.parent != (project_root / "models").resolve() or source.suffix.lower() not in {".step", ".stp", ".iges", ".igs", ".brep"}:
            raise ValueError("CAD 文件必须位于当前项目 models/ 目录且为 STEP、IGES 或 BREP")
        if not source.is_file():
            raise ValueError(f"CAD 文件不存在：{relative}")
        had_existing_geometry = any(gmsh.model.getEntities(dimension) for dimension in range(4))
        imported = gmsh.model.occ.importShapes(str(source), highestDimOnly=False)
        gmsh.model.occ.synchronize()
        parameters = params
        source_units = parameters.get("source_units")
        target_units = str(graph.get("units") or "model units")
        explicit_scale = parameters.get("unit_scale")
        unit_factors = {"m": 1.0, "mm": 1e-3, "cm": 1e-2, "in": 0.0254}
        if explicit_scale is not None:
            scale = float(explicit_scale)
            unit_status = "explicit_scale"
            if source_units in unit_factors and target_units in unit_factors:
                expected_scale = unit_factors[source_units] / unit_factors[target_units]
                if not math.isclose(scale, expected_scale, rel_tol=1e-9, abs_tol=1e-15):
                    raise CadImportDiagnostic(
                        f"导入特征 {node['id']} 的 source_units={source_units} 与 unit_scale={scale:g} 冲突；"
                        f"目标单位 {target_units} 对应的换算应为 {expected_scale:g}。"
                        "请只保留 source_units，或把 unit_scale 改为该值，禁止静默猜测。",
                        {
                            "kind": "cad_unit_conflict",
                            "feature_id": str(node["id"]),
                            "source_units": source_units,
                            "target_units": target_units,
                            "provided_scale": scale,
                            "expected_scale": expected_scale,
                            "action": "只保留 source_units，或将 unit_scale 改为 expected_scale",
                        },
                    )
                unit_status = "explicit_scale_consistent"
        elif source_units is None:
            scale = 1.0
            unit_status = "declared_model_units_only"
        elif source_units == "model units" or source_units == target_units:
            scale = 1.0
            unit_status = "explicit_source_units"
        elif target_units not in unit_factors:
            raise ValueError(
                f"导入特征 {node['id']} 已声明 source_units={source_units}，但模型单位为 model units；"
                "请显式提供 unit_scale，禁止猜测换算"
            )
        else:
            scale = unit_factors[source_units] / unit_factors[target_units]
            unit_status = "explicit_source_units"
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError(f"导入特征 {node['id']}.unit_scale 必须是大于零的有限数值")
        repair = parameters.get("repair") or {}
        repair_mode = repair.get("mode", "none") if isinstance(repair, dict) else str(repair)
        repair_tolerance = float(repair.get("tolerance", 1e-8)) if isinstance(repair, dict) else 1e-8
        repair_options = {}
        for option in ("fix_degenerated", "fix_small_edges", "fix_small_faces", "sew_faces", "make_solids"):
            value = repair.get(option, True) if isinstance(repair, dict) else True
            if not isinstance(value, bool):
                raise ValueError(f"导入特征 {node['id']}.repair.{option} 必须是布尔值")
            repair_options[option] = value
        repair_performed = False
        repair_before_counts = {str(dimension): len(gmsh.model.getEntities(dimension)) for dimension in range(4)}
        repair_after_counts = dict(repair_before_counts)
        repair_before_geometry = _repair_geometry_signature(gmsh, imported)
        repair_after_geometry = list(repair_before_geometry)
        if repair_mode == "heal":
            try:
                healed = gmsh.model.occ.healShapes(
                    imported, repair_tolerance,
                    repair_options["fix_degenerated"], repair_options["fix_small_edges"],
                    repair_options["fix_small_faces"], repair_options["sew_faces"],
                    repair_options["make_solids"]
                )
            except Exception as exc:
                raise ValueError(f"导入特征 {node['id']} 的显式 heal 修复失败：{exc}") from exc
            if healed:
                imported = [(int(dim), int(tag)) for dim, tag in healed]
            gmsh.model.occ.synchronize()
            repair_after_counts = {str(dimension): len(gmsh.model.getEntities(dimension)) for dimension in range(4)}
            repair_after_geometry = _repair_geometry_signature(gmsh, imported)
            repair_performed = True
        elif repair_mode == "deduplicate":
            if had_existing_geometry:
                raise ValueError(
                    f"导入特征 {node['id']} 的 deduplicate 修复必须在特征图的第一个几何节点执行；"
                    "它会对当前 OCC 文档做全局重复实体清理，请先单独导入并确认结果"
                )
            try:
                gmsh.model.occ.removeAllDuplicates()
                gmsh.model.occ.synchronize()
            except Exception as exc:
                raise ValueError(f"导入特征 {node['id']} 的 deduplicate 修复失败：{exc}") from exc
            imported = [
                (int(entity_dim), int(tag))
                for dim in range(4)
                for entity_dim, tag in gmsh.model.getEntities(dim)
            ]
            repair_after_counts = {str(dimension): len(gmsh.model.getEntities(dimension)) for dimension in range(4)}
            repair_after_geometry = _repair_geometry_signature(gmsh, imported)
            repair_performed = True
        volumes = [(dim, tag) for dim, tag in imported if dim == 3]
        if not math.isclose(scale, 1.0, rel_tol=0.0, abs_tol=1e-15):
            matrix = [scale, 0.0, 0.0, 0.0,
                      0.0, scale, 0.0, 0.0,
                      0.0, 0.0, scale, 0.0,
                      0.0, 0.0, 0.0, 1.0]
            # Transform only top-level solids when available.  Passing a
            # volume together with all of its boundary faces makes OCC count
            # the same shape twice and rejects the transform.
            gmsh.model.occ.affineTransform(volumes or imported, matrix)
        # Carry the explicit import decisions through the node for the report
        # builder without changing the public graph schema.
        node.setdefault("_import_runtime", {})
        node["_import_runtime"].update({
            "source_units": source_units,
            "unit_scale": scale,
            "unit_status": unit_status,
            "repair_mode": repair_mode,
            "repair_options": repair_options,
            "repair_performed": repair_performed,
            "repair_before_counts": repair_before_counts,
            "repair_after_counts": repair_after_counts,
            "repair_before_geometry": repair_before_geometry,
            "repair_after_geometry": repair_after_geometry,
            "repair_geometry_changed": repair_before_geometry != repair_after_geometry,
        })
        return volumes or imported
    raise ValueError(f"不支持的基础特征：{kind}")


def _apply_transform(gmsh, dim_tags, matrix: Any):
    rows = matrix
    if not isinstance(rows, list) or len(rows) != 4 or any(not isinstance(row, list) or len(row) != 4 for row in rows):
        raise ValueError("变换特征需要 4×4 矩阵")
    values = [float(item) for row in rows for item in row]
    if not all(math.isfinite(item) for item in values):
        raise ValueError("变换矩阵必须是有限数值")
    gmsh.model.occ.affineTransform(dim_tags, values)


def _unit_between(start: list[float], end: list[float], label: str) -> list[float]:
    vector = [float(end[index]) - float(start[index]) for index in range(3)]
    length = math.sqrt(sum(value * value for value in vector))
    if length <= 1e-15:
        raise ValueError(f"{label} 不能是零长度路径段")
    return [value / length for value in vector]


def _cross(left: list[float], right: list[float]) -> list[float]:
    return [left[1] * right[2] - left[2] * right[1],
            left[2] * right[0] - left[0] * right[2],
            left[0] * right[1] - left[1] * right[0]]


def _rotate_profile_to_segment(gmsh, profile, profile_origin: list[float], first_tangent: list[float],
                               segment_origin: list[float], segment_tangent: list[float]):
    axis = _cross(first_tangent, segment_tangent)
    dot = max(-1.0, min(1.0, sum(first_tangent[index] * segment_tangent[index] for index in range(3))))
    angle = math.acos(dot)
    axis_length = math.sqrt(sum(value * value for value in axis))
    if axis_length > 1e-12 and angle > 1e-12:
        axis = [value / axis_length for value in axis]
        gmsh.model.occ.rotate(profile, *profile_origin, *axis, angle)
    elif dot < -1.0 + 1e-12:
        reference = [1.0, 0.0, 0.0] if abs(first_tangent[0]) < 0.9 else [0.0, 1.0, 0.0]
        axis = _cross(first_tangent, reference)
        axis_length = math.sqrt(sum(value * value for value in axis))
        axis = [value / axis_length for value in axis]
        gmsh.model.occ.rotate(profile, *profile_origin, *axis, math.pi)
    gmsh.model.occ.translate(profile, *(segment_origin[index] - profile_origin[index] for index in range(3)))


def _sweep_polyline(gmsh, profile, points: list[list[float]], trihedron: str, node_id: str):
    if len(points) < 2:
        raise ValueError(f"扫掠特征 {node_id} 的路径至少需要两个点")
    first_tangent = _unit_between(points[0], points[1], f"扫掠特征 {node_id} 的第一段")
    segment_results: list[list[tuple[int, int]]] = []
    for index in range(len(points) - 1):
        segment_origin = [float(value) for value in points[index]]
        segment_end = [float(value) for value in points[index + 1]]
        first_point = gmsh.model.occ.addPoint(*segment_origin)
        second_point = gmsh.model.occ.addPoint(*segment_end)
        edge = gmsh.model.occ.addLine(first_point, second_point)
        wire = gmsh.model.occ.addWire([edge], checkClosed=False)
        segment_profile = profile if index == 0 else gmsh.model.occ.copy(profile)
        if index:
            tangent = _unit_between(segment_origin, segment_end, f"扫掠特征 {node_id} 的路径段 {index + 1}")
            _rotate_profile_to_segment(gmsh, segment_profile, points[0], first_tangent, segment_origin, tangent)
        result = gmsh.model.occ.addPipe(segment_profile, wire, trihedron)
        result = [(int(dim), int(tag)) for dim, tag in result if int(dim) in (2, 3)]
        if not result:
            raise ValueError(f"扫掠特征 {node_id} 的路径段 {index + 1} 没有生成实体")
        segment_results.append(result)
        gmsh.model.occ.synchronize()
    volumes = [entity for result in segment_results for entity in result if entity[0] == 3]
    if len(volumes) <= 1:
        return [entity for result in segment_results for entity in result]
    merged = [volumes[0]]
    for volume in volumes[1:]:
        merged, _ = gmsh.model.occ.fuse(merged, [volume], removeObject=True, removeTool=True)
        merged = [(int(dim), int(tag)) for dim, tag in merged if int(dim) in (2, 3)]
        if not merged:
            raise ValueError(f"扫掠特征 {node_id} 的转角实体无法融合")
        gmsh.model.occ.synchronize()
    return merged


def _cad_import_quality_report(gmsh, node_id: str, relative_path: str,
                               imported: list[tuple[int, int]], units: str,
                               runtime: dict[str, Any] | None = None) -> dict[str, Any]:
    """Summarize an imported CAD shape without silently repairing it.

    OCC/Gmsh does not expose a reliable source-unit header for every STEP,
    IGES or BREP dialect.  The report therefore separates the declared model
    units from the unknown source units and never invents a conversion.
    Boundary counts provide a conservative open-shell/non-manifold check;
    the original shape remains available for a later explicit repair step.
    """
    by_dimension: dict[str, int] = {}
    bounds: list[list[float]] = []
    solids: list[dict[str, Any]] = []
    edge_counts: dict[int, int] = {}
    for dimension, tag in imported:
        dimension = int(dimension); tag = int(tag)
        key = str(dimension)
        by_dimension[key] = by_dimension.get(key, 0) + 1
        try:
            bbox = [float(value) for value in gmsh.model.getBoundingBox(dimension, tag)]
            if len(bbox) == 6 and all(math.isfinite(value) for value in bbox):
                bounds.append(bbox)
        except Exception:
            bbox = None
        if dimension == 3:
            surfaces = gmsh.model.getBoundary([(3, tag)], combined=False,
                                              oriented=False, recursive=False)
            for surface_dimension, surface_tag in surfaces:
                if int(surface_dimension) != 2:
                    continue
                try:
                    edges = gmsh.model.getBoundary([(2, int(surface_tag))], combined=False,
                                                   oriented=False, recursive=False)
                except Exception:
                    edges = []
                for edge_dimension, edge_tag in edges:
                    if int(edge_dimension) == 1:
                        edge_counts[int(edge_tag)] = edge_counts.get(int(edge_tag), 0) + 1
            mass = None
            center = None
            try:
                mass = float(gmsh.model.occ.getMass(3, tag))
                center = [float(value) for value in gmsh.model.occ.getCenterOfMass(3, tag)]
            except Exception:
                pass
            solids.append({
                'tag': tag,
                'bbox': bbox,
                'mass': mass,
                'center_of_mass': center,
            })
    union_bbox = None
    if bounds:
        union_bbox = [
            min(item[0] for item in bounds), min(item[1] for item in bounds), min(item[2] for item in bounds),
            max(item[3] for item in bounds), max(item[4] for item in bounds), max(item[5] for item in bounds),
        ]
    bbox_dimensions = None
    zero_extent_axes = []
    if union_bbox is not None:
        bbox_dimensions = [
            float(union_bbox[index + 3]) - float(union_bbox[index])
            for index in range(3)
        ]
        zero_extent_axes = [
            axis for axis, size in enumerate(bbox_dimensions) if abs(size) <= 1e-15
        ]
    volume_values = [float(item['mass']) for item in solids
                     if isinstance(item.get('mass'), (int, float)) and math.isfinite(float(item['mass']))]
    geometry_metrics = {
        'solid_count': len(solids),
        'solid_volume': sum(volume_values) if volume_values else None,
        'bbox_dimensions': bbox_dimensions,
        'zero_extent_axes': zero_extent_axes,
        'degenerate_bbox': bool(zero_extent_axes),
    }
    open_edges = sorted(tag for tag, count in edge_counts.items() if count == 1)
    non_manifold_edges = sorted(tag for tag, count in edge_counts.items() if count > 2)
    if not solids:
        status = 'surface_or_wire'
    elif open_edges or non_manifold_edges:
        status = 'open_or_non_manifold'
    else:
        status = 'closed_solid'
    diagnostics = []
    if open_edges:
        diagnostics.append(f'发现 {len(open_edges)} 条开放边，可能存在未缝合缺口。')
    if non_manifold_edges:
        diagnostics.append(f'发现 {len(non_manifold_edges)} 条非流形边，不能直接假设为可求解实体。')
    if not solids:
        diagnostics.append('导入结果没有三维实体，生成体网格前必须确认这是有意的曲面或线框。')
    if zero_extent_axes:
        diagnostics.append('导入结果的包围盒在一个或多个坐标轴方向没有尺寸，可能是退化几何。')
    runtime = runtime or {}
    repair_mode = str(runtime.get('repair_mode') or 'none')
    repair_options = runtime.get('repair_options') if isinstance(runtime.get('repair_options'), dict) else None
    repair_performed = bool(runtime.get('repair_performed', False))
    repair_before_counts = runtime.get('repair_before_counts')
    repair_after_counts = runtime.get('repair_after_counts')
    repair_before_geometry = runtime.get('repair_before_geometry')
    repair_after_geometry = runtime.get('repair_after_geometry')
    repair_geometry_changed = runtime.get('repair_geometry_changed')
    unit_status = str(runtime.get('unit_status') or 'declared_model_units_only')
    source_units = runtime.get('source_units')
    unit_scale = float(runtime.get('unit_scale', 1.0))
    suggested = []
    if open_edges or non_manifold_edges:
        if repair_mode == 'none':
            suggested.append('如需修改几何，请明确设置 repair={mode:heal,confirmed:true} 后重新导入')
        else:
            suggested.append('heal 已执行但仍存在质量问题，请检查原始 CAD 实体或提高修复容差')
    if repair_mode == 'deduplicate' and repair_before_counts != repair_after_counts:
        suggested.append('重复实体已清理；请根据修复后的实体数量重新确认材料区、接触区和拓扑引用')
    if repair_mode == 'heal' and repair_before_counts != repair_after_counts:
        suggested.append('heal 改变了导入实体数量；请根据修复后的实体重新确认材料区、接触区和拓扑引用')
    if repair_mode in {'heal', 'deduplicate'} and repair_geometry_changed is True:
        suggested.append('显式修复改变了几何指纹；请重新确认尺寸、材料区、接触区和拓扑引用')
    if repair_mode == 'heal' and repair_geometry_changed is False:
        suggested.append('heal 已执行，但几何指纹未改变；如果仍有开放边或非流形边，请检查源 CAD 或提高修复容差')
    topology_reconfirmation_reasons = []
    if repair_mode in {'heal', 'deduplicate'}:
        if repair_geometry_changed is True:
            topology_reconfirmation_reasons.append('geometry_changed')
        if repair_before_counts is not None and repair_before_counts != repair_after_counts:
            topology_reconfirmation_reasons.append('entity_counts_changed')
    topology_reconfirmation_required = bool(topology_reconfirmation_reasons)
    return {
        'schema_version': 'particraft-cad-import-report/v1',
        'feature_id': node_id,
        'path': relative_path,
        'format': Path(relative_path).suffix.lower().lstrip('.'),
        'declared_units': units,
        'source_units': source_units,
        'unit_scale': unit_scale,
        'unit_status': unit_status,
        'status': status,
        'entity_counts': by_dimension,
        'bounds': union_bbox,
        'geometry_metrics': geometry_metrics,
        'solids': solids,
        'open_boundary_edges': open_edges,
        'non_manifold_edges': non_manifold_edges,
        'repair': {
            'required': bool(open_edges or non_manifold_edges or not solids),
            'mode': repair_mode,
            'confirmed': repair_mode != 'none',
            'performed': repair_performed,
            **({'options': repair_options} if repair_options is not None and repair_mode == 'heal' else {}),
            **({'geometry_changed': bool(repair_geometry_changed),
                'before_geometry': repair_before_geometry,
                'after_geometry': repair_after_geometry}
               if repair_before_geometry is not None else {}),
            **({'before_counts': repair_before_counts, 'after_counts': repair_after_counts}
               if repair_before_counts is not None else {}),
            'topology_reconfirmation_required': topology_reconfirmation_required,
            'topology_reconfirmation_reasons': topology_reconfirmation_reasons,
            'suggested_actions': suggested,
        },
        'diagnostics': diagnostics,
    }


def _evaluate(gmsh, graph: dict[str, Any], project_root: Path):
    nodes = graph.get("features")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("特征图没有 features")
    by_id = {str(node["id"]): node for node in nodes}
    entities: dict[str, list[tuple[int, int]]] = {}
    import_reports: list[dict[str, Any]] = []
    pending = list(nodes)
    while pending:
        ready = [node for node in pending if all(item in entities for item in node.get("inputs", []))]
        if not ready:
            raise ValueError("特征依赖无法解析，可能存在循环或缺失引用")
        for node in ready:
            pending.remove(node)
            node_id = str(node["id"])
            kind = str(node["kind"])
            inputs = [entities[item] for item in node.get("inputs", [])]
            if kind in {"box", "sphere", "cylinder", "cone", "rectangle", "polygon", "polyline", "disk", "sketch", "datum_plane", "import_cad"}:
                result = _feature_primitives(gmsh, node, project_root, graph)
            elif kind in {"transform", "instance"}:
                # Transformations and assembly instances are functional
                # features: always copy the source entities before applying a
                # matrix so a source can be reused by multiple branches.
                result = gmsh.model.occ.copy(inputs[0])
                _apply_transform(gmsh, result, _resolve_feature_matrix(graph, node.get("parameters") or {}))
            elif kind == "extrude":
                params = node.get("parameters") or {}
                direction = _vector(params.get("direction"), 3, f"{node_id}.direction")
                result = gmsh.model.occ.extrude(inputs[0], *direction)
                result = [(int(dim), int(tag)) for dim, tag in result if int(dim) in (2, 3)]
            elif kind == "revolve":
                params = node.get("parameters") or {}
                origin = _vector(params.get("axis_origin"), 3, f"{node_id}.axis_origin")
                axis = _direction(params.get("axis_direction"), f"{node_id}.axis_direction")
                angle = math.radians(float(params.get("angle_degrees")))
                result = gmsh.model.occ.revolve(inputs[0], *origin, *axis, angle)
                result = [(int(dim), int(tag)) for dim, tag in result if int(dim) in (2, 3)]
            elif kind == "sweep":
                params = node.get("parameters") or {}
                path_id = (node.get("inputs") or [None, None])[1]
                path_node = by_id.get(path_id) or {}
                if path_node.get("kind") == "polyline":
                    points = (path_node.get("parameters") or {}).get("points", [])
                    if len(points) > 2:
                        result = _sweep_polyline(gmsh, inputs[0], points, str(params.get("trihedron", "DiscreteTrihedron")), node_id)
                        result = [(int(dim), int(tag)) for dim, tag in result if int(dim) in (2, 3)]
                        gmsh.model.occ.synchronize()
                        if not result:
                            raise ValueError(f"扫掠特征 {node_id} 的多段路径没有生成实体")
                        entities[node_id] = result
                        continue
                paths = [tag for dim, tag in inputs[1] if dim == 1]
                if len(paths) != 1:
                    raise ValueError(f"扫掠特征 {node_id} 的路径必须是一个折线 wire")
                result = gmsh.model.occ.addPipe(inputs[0], paths[0], str(params.get("trihedron", "DiscreteTrihedron")))
                result = [(int(dim), int(tag)) for dim, tag in result if int(dim) in (2, 3)]
            elif kind == "loft":
                params = node.get("parameters") or {}
                wires = []
                for section in inputs:
                    surfaces = [tag for dim, tag in section if dim == 2]
                    section_wires = [tag for dim, tag in section if dim == 1]
                    if len(section_wires) == 1:
                        wires.append(section_wires[0])
                        continue
                    if len(surfaces) != 1:
                        raise ValueError(f"放样特征 {node_id} 的每个截面必须是一个面或 wire")
                    boundary = gmsh.model.getBoundary([(2, int(surfaces[0]))], combined=True, oriented=False, recursive=False)
                    curves = [int(tag) for dim, tag in boundary if dim == 1]
                    if not curves:
                        raise ValueError(f"放样特征 {node_id} 的截面没有闭合边界")
                    wires.append(gmsh.model.occ.addWire(curves, checkClosed=True))
                result = gmsh.model.occ.addThruSections(
                    wires, makeSolid=bool(params.get("make_solid", True)),
                    makeRuled=bool(params.get("make_ruled", False)),
                    continuity=str(params.get("continuity", "")),
                    smoothing=bool(params.get("smoothing", False)),
                )
                result = [(int(dim), int(tag)) for dim, tag in result if int(dim) in (2, 3)]
            elif kind == "fillet":
                params = node.get("parameters") or {}
                volumes = [tag for dim, tag in inputs[0] if dim == 3]
                if not volumes:
                    raise ValueError(f"圆角特征 {node_id} 的输入不是实体体")
                surfaces = gmsh.model.getBoundary([(3, int(tag)) for tag in volumes], combined=False, oriented=False, recursive=False)
                boundary = gmsh.model.getBoundary(surfaces, combined=False, oriented=False, recursive=False)
                curves = sorted({tag for dim, tag in boundary if dim == 1})
                if not curves:
                    raise ValueError(f"圆角特征 {node_id} 没有可处理的边")
                selectors = params.get("edge_selectors") or []
                if selectors:
                    boundary_cache: dict[tuple[int, int], str] = {}
                    selected: set[int] = set()
                    for selector in selectors:
                        matches = _select_edge_tags(gmsh, curves, selector, boundary_cache)
                        if not matches:
                            diagnostics = _edge_diagnostic_summary(gmsh, curves, boundary_cache)
                            raise ValueError(
                                f"圆角特征 {node_id} 的 edge_selectors 没有匹配到输入边：{selector}；"
                                f"当前候选边诊断 edge_diagnostics={json.dumps(diagnostics, ensure_ascii=False, separators=(',', ':'))}"
                            )
                        selected.update(matches)
                    curves = sorted(selected)
                radius = float(params["radius"])
                try:
                    result = gmsh.model.occ.fillet(volumes, curves, [radius])
                except Exception as exc:
                    selector_hint = "；请缩小 radius，或用 edge_selectors 缩小边集合"
                    diagnostics = _edge_diagnostic_summary(gmsh, curves, boundary_cache if selectors else None)
                    raise ValueError(
                        f"圆角特征 {node_id} 无法生成：半径 {radius:g} 不能用于选中的 {len(curves)} 条边"
                        f"（输入实体 {len(volumes)} 个）。{selector_hint}；"
                        f"edge_diagnostics={json.dumps(diagnostics, ensure_ascii=False, separators=(',', ':'))}。"
                        f"原始几何内核信息：{exc}"
                    ) from exc
                result = [(int(dim), int(tag)) for dim, tag in result if int(dim) == 3]
            elif kind == "chamfer":
                params = node.get("parameters") or {}
                volumes = [tag for dim, tag in inputs[0] if dim == 3]
                if not volumes:
                    raise ValueError(f"倒角特征 {node_id} 的输入不是实体体")
                surfaces = gmsh.model.getBoundary([(3, int(tag)) for tag in volumes], combined=False, oriented=False, recursive=False)
                edge_to_surface: dict[int, int] = {}
                for _, surface in surfaces:
                    curves = gmsh.model.getBoundary([(2, int(surface))], combined=False, oriented=False, recursive=False)
                    for dim, curve in curves:
                        if dim == 1:
                            edge_to_surface.setdefault(int(curve), int(surface))
                if not edge_to_surface:
                    raise ValueError(f"倒角特征 {node_id} 没有可处理的边")
                curve_tags = sorted(edge_to_surface)
                selectors = params.get("edge_selectors") or []
                if selectors:
                    boundary_cache: dict[tuple[int, int], str] = {}
                    selected: set[int] = set()
                    for selector in selectors:
                        matches = _select_edge_tags(gmsh, curve_tags, selector, boundary_cache)
                        if not matches:
                            diagnostics = _edge_diagnostic_summary(gmsh, curve_tags, boundary_cache)
                            raise ValueError(
                                f"倒角特征 {node_id} 的 edge_selectors 没有匹配到输入边：{selector}；"
                                f"当前候选边诊断 edge_diagnostics={json.dumps(diagnostics, ensure_ascii=False, separators=(',', ':'))}"
                            )
                        selected.update(matches)
                    curve_tags = sorted(selected)
                surface_tags = [edge_to_surface[curve] for curve in curve_tags]
                distance = float(params["distance"])
                try:
                    result = gmsh.model.occ.chamfer(volumes, curve_tags, surface_tags, [distance])
                except Exception as exc:
                    selector_hint = "；请缩小 distance，或用 edge_selectors 缩小边集合"
                    diagnostics = _edge_diagnostic_summary(gmsh, curve_tags, boundary_cache if selectors else None)
                    raise ValueError(
                        f"倒角特征 {node_id} 无法生成：距离 {distance:g} 不能用于选中的 {len(curve_tags)} 条边"
                        f"（输入实体 {len(volumes)} 个）。{selector_hint}；"
                        f"edge_diagnostics={json.dumps(diagnostics, ensure_ascii=False, separators=(',', ':'))}。"
                        f"原始几何内核信息：{exc}"
                    ) from exc
                result = [(int(dim), int(tag)) for dim, tag in result if int(dim) == 3]
            elif kind in {"thicken", "shell"}:
                params = node.get("parameters") or {}
                volumes = [int(tag) for dim, tag in inputs[0] if int(dim) == 3]
                if not volumes:
                    raise ValueError(f"壳化特征 {node_id} 的输入没有实体体")
                selectors = params.get("remove_faces") or []
                boundary_cache: dict[tuple[int, int], str] = {}
                result = []
                for volume in volumes:
                    source_faces = [int(tag) for dim, tag in gmsh.model.getBoundary(
                        [(3, volume)], combined=False, oriented=False, recursive=False
                    ) if int(dim) == 2]
                    excluded: list[int] = []
                    for selector in selectors:
                        matches = _select_surface_tags(gmsh, source_faces, selector, boundary_cache)
                        if not matches:
                            raise ValueError(f"壳化特征 {node_id} 的 remove_faces 筛选器没有匹配到实体 {volume} 的输入面：{selector}")
                        excluded.extend(matches)
                    output = gmsh.model.occ.addThickSolid(
                        volume, sorted(set(excluded)), float(params["thickness"])
                    )
                    result.extend((int(dim), int(tag)) for dim, tag in output if int(dim) == 3)
                if not result:
                    raise ValueError(f"壳化特征 {node_id} 没有生成实体；请检查厚度或移除面")
            elif kind == "mirror":
                params = node.get("parameters") or {}
                point = _vector(params.get("point", [0, 0, 0]), 3, f"{node_id}.point")
                normal = _direction(params.get("normal"), f"{node_id}.normal")
                result = gmsh.model.occ.copy(inputs[0])
                d = -sum(point[index] * normal[index] for index in range(3))
                gmsh.model.occ.symmetrize(result, *normal, d)
                result = [(int(dim), int(tag)) for dim, tag in result if int(dim) in (2, 3)]
            elif kind == "pattern_linear":
                params = node.get("parameters") or {}
                direction = _vector(params.get("direction"), 3, f"{node_id}.direction")
                spacing = float(params.get("spacing"))
                count = int(params.get("count"))
                if count < 2 or count > 1000 or spacing <= 0:
                    raise ValueError(f"线性阵列 {node_id} 的 count/spacing 无效")
                result = [(int(dim), int(tag)) for dim, tag in inputs[0]]
                for index in range(1, count):
                    copy = gmsh.model.occ.copy(inputs[0])
                    gmsh.model.occ.translate(copy, *(spacing * index * value for value in direction))
                    result.extend((int(dim), int(tag)) for dim, tag in copy if int(dim) in (2, 3))
            elif kind == "pattern_circular":
                params = node.get("parameters") or {}
                origin = _vector(params.get("axis_origin", [0, 0, 0]), 3, f"{node_id}.axis_origin")
                axis = _direction(params.get("axis_direction", [0, 0, 1]), f"{node_id}.axis_direction")
                angle = float(params.get("angle_degrees", 360))
                count = int(params.get("count"))
                if count < 2 or count > 1000 or abs(angle) <= 1e-12 or abs(angle) > 360:
                    raise ValueError(f"圆周阵列 {node_id} 的 count/angle_degrees 无效")
                result = [(int(dim), int(tag)) for dim, tag in inputs[0]]
                for index in range(1, count):
                    copy = gmsh.model.occ.copy(inputs[0])
                    gmsh.model.occ.rotate(copy, *origin, *axis, math.radians(angle * index / count))
                    result.extend((int(dim), int(tag)) for dim, tag in copy if int(dim) in (2, 3))
            elif kind == "partition":
                params = node.get("parameters") or {}
                base = [(int(dim), int(tag)) for dim, tag in inputs[0] if int(dim) == 3]
                tools = [
                    (int(dim), int(tag))
                    for group in inputs[1:]
                    for dim, tag in group
                    if int(dim) in (2, 3)
                ]
                if not base:
                    raise ValueError(f"分区特征 {node_id} 的第一个输入必须包含实体体")
                if not tools:
                    raise ValueError(f"分区特征 {node_id} 至少需要一个实体或曲面分割工具")
                # OCC returns correspondence maps in input order.  Keep only
                # pieces descended from the base, so construction tools do not
                # silently become physical result solids.  keep_tools is an
                # explicit opt-in for workflows that need the tool bodies too.
                def unique_dimtags(values):
                    return sorted(
                        {(int(dim), int(tag)) for dim, tag in values if int(dim) in (2, 3)},
                        key=lambda item: (item[0], item[1]),
                    )
                # Reject obviously disjoint construction tools before OCC can
                # silently return the unchanged base.  The final volume-count
                # check below also catches tangential/coplanar no-op tools.
                base_boxes = [gmsh.model.getBoundingBox(3, int(tag)) for _, tag in base]
                for tool in unique_dimtags(tools):
                    tool_box = gmsh.model.getBoundingBox(int(tool[0]), int(tool[1]))
                    overlaps = any(
                        all(tool_box[axis + 3] >= box[axis] - 1e-12 and box[axis + 3] >= tool_box[axis] - 1e-12
                            for axis in range(3))
                        for box in base_boxes
                    )
                    if not overlaps:
                        raise ValueError(
                            f"分区特征 {node_id} 的工具 {tool[0]}:{tool[1]} 与基体包围盒不相交；"
                            "请调整工具位置或尺寸后重试"
                        )
                previous_count = len(base)
                try:
                    fragmented, source_maps = gmsh.model.occ.fragment(
                        base, unique_dimtags(tools), removeObject=True, removeTool=True
                    )
                except Exception as exc:
                    raise ValueError(
                        f"分区特征 {node_id} 无法生成共形分区；请确认基体与分割工具是有效的封闭实体或曲面，"
                        f"且确实相交。原始几何内核信息：{exc}"
                    ) from exc
                result = unique_dimtags(source_maps[0] if source_maps else fragmented)
                result = [item for item in result if item[0] == 3]
                if len(result) <= previous_count:
                    raise ValueError(
                        f"分区特征 {node_id} 没有把基体切出新的实体分区；"
                        "请确认工具与基体有实际体积/面积相交，而不是仅相切或完全不相交"
                    )
                if bool(params.get("keep_tools")):
                    for mapping in source_maps[1:]:
                        result.extend(unique_dimtags(mapping))
                    result = unique_dimtags(result)
                result = [item for item in result if item[0] == 3]
                if not result:
                    raise ValueError(
                        f"分区特征 {node_id} 没有生成基体分区体；请检查分割工具是否与基体相交"
                    )
            elif kind == "compound":
                result = [item for group in inputs for item in group]
            else:
                result = list(inputs[0])
                for operand in inputs[1:]:
                    if kind == "union":
                        result, _ = gmsh.model.occ.fuse(result, operand, removeObject=True, removeTool=True)
                    elif kind == "difference":
                        result, _ = gmsh.model.occ.cut(result, operand, removeObject=True, removeTool=True)
                    else:
                        result, _ = gmsh.model.occ.intersect(result, operand, removeObject=True, removeTool=True)
                    if not result:
                        raise ValueError(f"布尔特征 {node_id} 生成了空实体")
            gmsh.model.occ.synchronize()
            if not result:
                raise ValueError(f"特征 {node_id} 生成了空实体")
            if kind == 'import_cad':
                import_reports.append(_cad_import_quality_report(
                    gmsh, node_id, str((node.get('parameters') or {}).get('path') or ''),
                    result, str(graph.get('units') or 'model units'),
                    node.get('_import_runtime') or {},
                ))
            entities[node_id] = result
    result_id = graph.get("result") or nodes[-1]["id"]
    if result_id not in entities:
        raise ValueError("result 没有引用已生成的特征")
    return entities, entities[result_id], import_reports


def _retain_result_volumes(gmsh, result_entities: list[tuple[int, int]]) -> None:
    """Remove unreferenced solids before meshing the authoritative result.

    Construction sketches, helper bodies, and unused branches remain in the
    feature graph for editing, but they must not create mesh cells or make a
    valid result fail.  Result topology and named regions are still evaluated
    against the surviving OCC model after this pruning step.
    """
    result_volumes = {int(tag) for dimension, tag in result_entities if int(dimension) == 3}
    all_volumes = [(int(dimension), int(tag)) for dimension, tag in gmsh.model.getEntities(3)]
    remove = [item for item in all_volumes if item[1] not in result_volumes]
    if remove:
        gmsh.model.occ.remove(remove, recursive=True)
        gmsh.model.occ.synchronize()


def _result_geometry_metrics(gmsh, result_volumes: list[tuple[int, int]]) -> dict[str, Any]:
    """Return exact OCC measurements for the current result solids.

    These values are intentionally independent of the generated finite-element
    mesh.  Mesh nodes are an approximation and can change with mesh size,
    whereas a geometry review needs deterministic dimensions, volume and
    centroid from the actual B-Rep result.
    """
    bounds: list[list[float]] = []
    volumes: list[float] = []
    weighted_centers: list[tuple[float, list[float]]] = []
    for dimension, tag in result_volumes:
        if int(dimension) != 3:
            continue
        try:
            bbox = [float(value) for value in gmsh.model.getBoundingBox(3, int(tag))]
        except Exception:
            bbox = []
        if len(bbox) == 6 and all(math.isfinite(value) for value in bbox):
            # Gmsh expands OCC bounds by 1e-7 for robust topological
            # predicates.  Remove only that documented numerical margin from
            # the measurement; keep the raw mesh bounding boxes unchanged for
            # selection and migration logic.
            occ_margin = 1e-7
            tight = [bbox[index] + occ_margin for index in range(3)] + [
                bbox[index] - occ_margin for index in range(3, 6)
            ]
            if all(tight[index] <= tight[index + 3] for index in range(3)):
                bbox = tight
            bounds.append(bbox)
        try:
            volume = float(gmsh.model.occ.getMass(3, int(tag)))
        except Exception:
            volume = float("nan")
        if math.isfinite(volume) and volume > 0:
            volumes.append(volume)
            try:
                center = [float(value) for value in gmsh.model.occ.getCenterOfMass(3, int(tag))]
            except Exception:
                center = []
            if len(center) == 3 and all(math.isfinite(value) for value in center):
                weighted_centers.append((volume, center))

    union_bbox = None
    if bounds:
        union_bbox = [
            min(item[0] for item in bounds), min(item[1] for item in bounds), min(item[2] for item in bounds),
            max(item[3] for item in bounds), max(item[4] for item in bounds), max(item[5] for item in bounds),
        ]
    dimensions = None
    zero_extent_axes: list[int] = []
    if union_bbox is not None:
        dimensions = [union_bbox[index + 3] - union_bbox[index] for index in range(3)]
        zero_extent_axes = [axis for axis, value in enumerate(dimensions) if abs(value) <= 1e-15]
    total_volume = sum(volumes) if volumes else None
    center_of_mass = None
    if total_volume and weighted_centers:
        center_of_mass = [
            sum(weight * center[index] for weight, center in weighted_centers) / total_volume
            for index in range(3)
        ]
    return {
        "solid_count": len(result_volumes),
        "solid_volume": total_volume,
        "bbox": union_bbox,
        "bbox_dimensions": dimensions,
        "center_of_mass": center_of_mass,
        "zero_extent_axes": zero_extent_axes,
        "degenerate_bbox": bool(zero_extent_axes),
    }


def _mesh(gmsh, graph: dict[str, Any], result_entities, feature_entities: dict[str, list[tuple[int, int]]], output_path: Path, mesh_size: float,
          algorithm3d: int = 1, element_order: int = 1, optimize: bool = True):
    if not math.isfinite(mesh_size) or mesh_size <= 0:
        raise ValueError("mesh_size 必须是大于零的数值")
    _retain_result_volumes(gmsh, result_entities)
    result_volumes = [
        (int(dimension), int(tag)) for dimension, tag in result_entities
        if int(dimension) == 3
    ]
    if not result_volumes:
        result_dimensions = sorted({int(dimension) for dimension, _ in result_entities})
        raise ValueError(
            "当前结果没有三维实体体，无法生成 Abaqus 体网格；"
            f"当前实体维度为 {result_dimensions or '空'}。"
            "如果这是有意的曲面模型，请使用壳/梁专用网格流程；"
            "如果需要实体计算，请先使用 thicken/shell 或提供封闭实体。"
        )
    geometry_metrics = _result_geometry_metrics(gmsh, result_volumes)
    controls = graph.get("mesh_controls") or []
    control_sizes = [float(item["size"]) for item in controls if isinstance(item, dict) and isinstance(item.get("size"), (int, float))]
    if any(not math.isfinite(value) or value <= 0 for value in control_sizes):
        raise ValueError("mesh_controls.size 必须是大于零的数值")
    all_sizes = [mesh_size] + control_sizes
    gmsh.option.setNumber("Mesh.CharacteristicLengthMin", min(all_sizes))
    gmsh.option.setNumber("Mesh.CharacteristicLengthMax", max(all_sizes))
    if algorithm3d not in range(1, 11):
        raise ValueError("algorithm3d 必须是 1 到 10 的整数")
    if element_order not in (1, 2):
        raise ValueError("element_order 只能是 1 或 2")
    gmsh.option.setNumber("Mesh.Algorithm3D", algorithm3d)
    applied_controls = []
    for control in controls:
        if not isinstance(control, dict):
            raise ValueError("mesh_controls 必须是对象数组")
        feature = str(control.get("feature") or "")
        size = float(control.get("size"))
        if not feature or not math.isfinite(size) or size <= 0:
            raise ValueError("mesh_controls 需要 feature 和正数 size")
        candidates = feature_entities.get(feature, [])
        if not candidates:
            raise ValueError(f"mesh_controls 引用了没有几何实体的 feature：{feature}")
        selected_entities = _select_mesh_control_entities(gmsh, candidates, control)
        if not selected_entities:
            selector = json.dumps(control.get("where") or {}, ensure_ascii=False, separators=(",", ":"))
            entity = str(control.get("entity") or "feature boundary")
            raise ValueError(
                f"mesh_controls feature {feature} 的 {entity} 选择没有匹配到当前结果实体：where={selector}。"
                "请先用 select_cad_topology 检查当前修订，禁止静默忽略局部网格控制。"
            )
        points = set()
        for dimension, tag in selected_entities:
            try:
                if int(dimension) == 0:
                    boundary = [(0, int(tag))]
                else:
                    boundary = gmsh.model.getBoundary([(int(dimension), int(tag))], combined=True,
                                                      oriented=False, recursive=True)
            except Exception as exc:
                raise ValueError(f"无法为 mesh_controls feature {feature} 获取几何边界") from exc
            points.update((int(dim), int(point_tag)) for dim, point_tag in boundary if int(dim) == 0)
        if not points:
            raise ValueError(f"mesh_controls feature {feature} 没有可设置尺寸的几何点")
        gmsh.model.mesh.setSize(list(points), size)
        applied = {"feature": feature, "size": size, "point_count": len(points),
                   "entity_count": len(selected_entities)}
        if control.get("entity") is not None:
            applied["entity"] = str(control["entity"])
        if control.get("where"):
            applied["where"] = dict(control["where"])
        applied_controls.append(applied)
    gmsh.model.mesh.generate(3)
    if optimize:
        try:
            gmsh.model.mesh.optimize("Relocate3D")
        except Exception:
            # Optimization is a quality improvement, not permission to
            # replace or simplify a failed mesh.  Keep the generated mesh and
            # report its actual quality in the future quality pass.
            pass
    # Improve the linear geometry first; relocating quadratic mid-edge nodes
    # after order elevation can invert otherwise valid C3D10 cells.
    if element_order == 2:
        gmsh.model.mesh.setOrder(2)
    gmsh.write(str(output_path))

    node_tags, coords, _ = gmsh.model.mesh.getNodes()
    nodes = []
    for index, tag in enumerate(node_tags):
        base = index * 3
        nodes.append([int(tag), float(coords[base]), float(coords[base + 1]), float(coords[base + 2])])
    blocks = []
    element_types, element_tags, element_nodes = gmsh.model.mesh.getElements(3)
    for element_type, tags, connectivity in zip(element_types, element_tags, element_nodes):
        if element_type not in ELEMENT_TYPES:
            continue
        abaqus_type, nodes_per_element = ELEMENT_TYPES[element_type]
        blocks.append({
            "type": abaqus_type,
            "gmsh_type": int(element_type),
            "nodes_per_element": nodes_per_element,
            "elements": [
                [int(tags[item]), *[int(value) for value in connectivity[item * nodes_per_element:(item + 1) * nodes_per_element]]]
                for item in range(len(tags))
            ],
        })
    if not blocks:
        raise ValueError("实体没有生成受支持的三维有限元单元")

    all_element_tags = [int(row[0]) for block in blocks for row in block["elements"]]
    quality = []
    if all_element_tags:
        try:
            quality = [float(value) for value in gmsh.model.mesh.getElementQualities(all_element_tags, "minSICN")]
        except Exception:
            quality = []
    quality_summary = None
    if quality:
        finite_quality = [value for value in quality if math.isfinite(value)]
        if finite_quality:
            quality_summary = {
                "metric": "minSICN", "minimum": min(finite_quality),
                "mean": sum(finite_quality) / len(finite_quality),
                "non_positive": sum(1 for value in finite_quality if value <= 0),
                "sample_count": len(finite_quality),
            }
            if quality_summary["non_positive"]:
                raise ValueError(f"生成的体网格包含 {quality_summary['non_positive']} 个质量非正单元")

    # Build a geometric-surface to volume-element-side index.  This is what
    # lets the Abaqus preview turn a selected CAD face into a real
    # ``*SURFACE, TYPE=ELEMENT`` definition instead of only a node set.
    volume_face_index: dict[frozenset[int], list[dict[str, Any]]] = {}
    for block in blocks:
        face_patterns = VOLUME_FACE_CORNERS.get(str(block.get("type")))
        if not face_patterns:
            continue
        for row in block.get("elements", []):
            connectivity = [int(value) for value in row[1:]]
            for side_index, corners in enumerate(face_patterns, start=1):
                if max(corners, default=-1) >= len(connectivity):
                    continue
                key = frozenset(connectivity[index] for index in corners)
                volume_face_index.setdefault(key, []).append({"element_tag": int(row[0]), "side": f"S{side_index}"})

    region_metadata = {str(region.get("name")): region for region in graph.get("named_regions", [])
                       if isinstance(region, dict) and region.get("name")}
    region_indices = {str(region.get("name")): index
                      for index, region in enumerate(graph.get("named_regions", []), start=1)
                      if isinstance(region, dict) and region.get("name")}
    physical_groups = []
    for fallback_index, (dimension, tag) in enumerate(gmsh.model.getPhysicalGroups(), start=1):
        name = gmsh.model.getPhysicalName(dimension, tag) or f"SET_{tag}"
        region_index = int(region_indices.get(str(name), fallback_index))
        entities = gmsh.model.getEntitiesForPhysicalGroup(dimension, tag)
        element_tags: set[int] = set()
        node_tags: set[int] = set()
        surface_face_sets: set[frozenset[int]] = set()
        for entity in entities:
            if dimension == 3:
                entity_types, entity_tag_blocks, _ = gmsh.model.mesh.getElements(3, int(entity))
                for block_type, block_tags in zip(entity_types, entity_tag_blocks):
                    if block_type in ELEMENT_TYPES:
                        element_tags.update(int(value) for value in block_tags)
            elif dimension in (0, 1, 2):
                entity_nodes, _, _ = gmsh.model.mesh.getNodes(dimension, int(entity), includeBoundary=True)
                node_tags.update(int(value) for value in entity_nodes)
                if dimension != 2:
                    continue
                surface_types, surface_tag_blocks, surface_connectivity = gmsh.model.mesh.getElements(2, int(entity))
                for surface_type, surface_tags, connectivity in zip(surface_types, surface_tag_blocks, surface_connectivity):
                    corner_count = _surface_corner_count(int(surface_type))
                    if corner_count is None:
                        continue
                    # Gmsh places the corner nodes first for the supported
                    # first- and second-order triangle/quadrangle elements.
                    nodes_per_surface = len(connectivity) // len(surface_tags) if len(surface_tags) else 0
                    if nodes_per_surface < corner_count:
                        continue
                    for offset in range(len(surface_tags)):
                        start = offset * nodes_per_surface
                        surface_face_sets.add(frozenset(int(value) for value in connectivity[start:start + corner_count]))
        element_faces: list[dict[str, Any]] = []
        if dimension == 2:
            seen_faces: set[tuple[int, str]] = set()
            for face in surface_face_sets:
                for candidate in volume_face_index.get(face, []):
                    key = (int(candidate["element_tag"]), str(candidate["side"]))
                    if key not in seen_faces:
                        seen_faces.add(key)
                        element_faces.append({"element_tag": key[0], "side": key[1]})
        group = {"name": name, "dimension": int(dimension), "region_index": region_index,
                 "entities": [int(value) for value in entities],
                 "element_tags": sorted(element_tags), "node_tags": sorted(node_tags),
                 "element_faces": element_faces, "surface_face_count": len(element_faces)}
        metadata = region_metadata.get(str(name), {})
        for key in ("material", "section", "role", "contact", "coupling", "coupling_role"):
            if isinstance(metadata, dict) and metadata.get(key):
                group[key] = str(metadata[key])
        if dimension == 2:
            group["abaqus_nset"] = f"PARTICRAFT_SURFACE_{region_index}"
            group["abaqus_surface"] = f"PARTICRAFT_SURFACE_FACE_{region_index}" if element_faces else None
        elif dimension in (0, 1):
            group["abaqus_nset"] = f"PARTICRAFT_REGION_{region_index}"
            group["abaqus_surface"] = None
        else:
            group["abaqus_elset"] = f"PARTICRAFT_REGION_{region_index}"
        physical_groups.append(group)
    # Preserve feature IDs alongside the provider-specific entity tags.  Tags
    # are useful for diagnostics and surface selection in this mesh revision;
    # the feature ID and graph revision remain the stable references after a
    # recompute.  Boolean operations may remove source entities, so stale tags
    # are omitted instead of being presented as selectable geometry.
    feature_entity_map: dict[str, list[dict[str, Any]]] = {}
    feature_nodes = {
        str(item.get("id")): item
        for item in (graph.get("features") or [])
        if isinstance(item, dict) and item.get("id")
    }
    feature_element_tags: dict[str, list[int]] = {}
    for feature_id, candidates in feature_entities.items():
        records: list[dict[str, Any]] = []
        feature_tags: set[int] = set()
        topology_occurrences: dict[str, int] = {}
        # The evaluator keeps the feature's result entity (usually a body),
        # while users need to select its actual faces and edges for loads,
        # contact and coupling.  Expand each volume to its direct boundary
        # entities and then descend to edges/vertices without exposing
        # transient OCC tags as the public identity.
        expanded_candidates: list[tuple[int, int]] = []
        seen_candidates: set[tuple[int, int]] = set()
        frontier = [(int(dimension), int(tag)) for dimension, tag in candidates]
        while frontier:
            candidate = frontier.pop()
            if candidate in seen_candidates:
                continue
            seen_candidates.add(candidate)
            expanded_candidates.append(candidate)
            if candidate[0] not in (1, 2, 3):
                continue
            try:
                boundary = gmsh.model.getBoundary([candidate], combined=True,
                                                  oriented=False, recursive=False)
            except Exception:
                boundary = []
            for child_dimension, child_tag in boundary:
                child = (int(child_dimension), int(child_tag))
                if child not in seen_candidates:
                    frontier.append(child)
        for dimension, tag in expanded_candidates:
            dimension = int(dimension); tag = int(tag)
            try:
                bbox = gmsh.model.getBoundingBox(dimension, tag)
            except Exception:
                continue
            if len(bbox) != 6 or not all(math.isfinite(float(value)) for value in bbox):
                continue
            normalized_bbox = [float(value) for value in bbox]
            topology_key = _topology_key(str(feature_id), dimension, normalized_bbox)
            occurrence = topology_occurrences.get(topology_key, 0)
            topology_occurrences[topology_key] = occurrence + 1
            if occurrence:
                topology_key = f"{topology_key}_{occurrence + 1}"
            record = {"dimension": dimension, "tag": tag,
                      "entity_type": _entity_type(dimension),
                      "geometry_type": _geometry_type(gmsh, dimension, tag),
                      "bbox": normalized_bbox,
                      "center": [
                          (normalized_bbox[0] + normalized_bbox[3]) / 2.0,
                          (normalized_bbox[1] + normalized_bbox[4]) / 2.0,
                          (normalized_bbox[2] + normalized_bbox[5]) / 2.0,
                      ],
                      "topology_key": topology_key,
                      "semantic_key": topology_key}
            feature_node = feature_nodes.get(str(feature_id), {})
            record["feature_kind"] = str(feature_node.get("kind") or "")
            record["source_features"] = [str(value) for value in (feature_node.get("inputs") or [])
                                          if isinstance(value, str)]
            try:
                upward, downward = gmsh.model.getAdjacencies(dimension, tag)
                record["adjacent_entities"] = {
                    "upward": [int(value) for value in upward],
                    "downward": [int(value) for value in downward],
                }
            except Exception:
                record["adjacent_entities"] = {"upward": [], "downward": []}
            if dimension == 2:
                try:
                    parametric = gmsh.model.getParametrization(2, tag, record["center"])
                    normal = gmsh.model.getNormal(tag, parametric)
                    if len(normal) >= 3 and all(math.isfinite(float(value)) for value in normal[:3]):
                        record["normal"] = [float(value) for value in normal[:3]]
                except Exception:
                    # Some imported analytic faces do not expose a usable
                    # parametrization; the face remains selectable by its
                    # stable semantic key and bounding box.
                    pass
            records.append(record)
            if dimension == 3:
                try:
                    element_types, element_tag_blocks, _ = gmsh.model.mesh.getElements(3, tag)
                    for block_type, block_tags in zip(element_types, element_tag_blocks):
                        if int(block_type) in ELEMENT_TYPES:
                            feature_tags.update(int(value) for value in block_tags)
                except Exception:
                    # A feature can be a surface or a construction entity with
                    # no volume elements.  Keep its topology record without
                    # inventing element ownership.
                    pass
        if records:
            feature_entity_map[str(feature_id)] = records
        if feature_tags:
            feature_element_tags[str(feature_id)] = sorted(feature_tags)
    boundary_role_cache: dict[tuple[int, int], str] = {}
    for records in feature_entity_map.values():
        for record in records:
            try:
                record["boundary_role"] = _boundary_role(
                    gmsh, int(record.get("dimension", 0)), int(record.get("tag")), boundary_role_cache
                )
            except (TypeError, ValueError):
                record["boundary_role"] = "unknown"
    feature_entity_counts = {feature_id: len(records) for feature_id, records in feature_entity_map.items()}
    # Expose adjacency as semantic records as well as revision-local OCC
    # integers.  An edge can then be selected by the analytic face families
    # around it (for example, an edge adjacent to a cylindrical fillet) after
    # a recompute without guessing a provider tag.
    entity_lookup: dict[tuple[int, int], dict[str, Any]] = {}
    for feature_id, records in feature_entity_map.items():
        for record in records:
            try:
                entity_lookup[(int(record.get("dimension")), int(record.get("tag")))] = {
                    "feature_id": str(feature_id),
                    "dimension": int(record.get("dimension")),
                    "tag": int(record.get("tag")),
                    "geometry_type": record.get("geometry_type"),
                    "boundary_role": record.get("boundary_role"),
                    "feature_kind": record.get("feature_kind"),
                    "source_features": record.get("source_features") or [],
                    "topology_key": record.get("topology_key"),
                    "semantic_key": record.get("semantic_key") or record.get("topology_key"),
                }
            except (TypeError, ValueError):
                continue
    for records in feature_entity_map.values():
        for record in records:
            dimension = int(record.get("dimension", 0))
            adjacency = record.get("adjacent_entities") if isinstance(record.get("adjacent_entities"), dict) else {}
            semantic_adjacency = []
            for relation, delta in (("upward", 1), ("downward", -1)):
                for adjacent_tag in adjacency.get(relation, []) if isinstance(adjacency.get(relation), list) else []:
                    target = entity_lookup.get((dimension + delta, int(adjacent_tag)))
                    if target:
                        semantic_adjacency.append({"relation": relation, **target})
            record["adjacent_semantics"] = semantic_adjacency
    return {
        "nodes": nodes,
        "element_blocks": blocks,
        "physical_groups": physical_groups,
        "mesh_size": mesh_size,
        "algorithm3d": algorithm3d,
        "element_order": element_order,
        "mesh_controls": applied_controls,
        "quality": quality_summary,
        "geometry_metrics": geometry_metrics,
        "units": graph.get("units", "model units"),
        "result_feature": graph.get("result"),
        "result_entities": [[int(dim), int(tag)] for dim, tag in result_entities],
        "feature_revision": graph.get("revision"),
        "feature_entities": feature_entity_map,
        "feature_entity_counts": feature_entity_counts,
        "feature_element_tags": feature_element_tags,
        "abaqus_assembly": _assembly_manifest(graph),
    }


def run(request: dict[str, Any]) -> dict[str, Any]:
    try:
        import gmsh
    except ImportError as exc:  # pragma: no cover - depends on bundled runtime
        raise RuntimeError("当前 Python 运行时没有安装 Gmsh/OpenCASCADE 组件") from exc
    graph = request.get("graph")
    if not isinstance(graph, dict):
        raise ValueError("worker 请求缺少 graph")
    output = Path(str(request.get("output_msh", ""))).resolve()
    if not output.name or output.suffix.lower() != ".msh":
        raise ValueError("output_msh 必须是 .msh 文件")
    output.parent.mkdir(parents=True, exist_ok=True)
    gmsh.initialize([], False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("PartiCraftFeature")
        project_root = Path(str(request.get("project_root") or ".")).resolve()
        if not project_root.is_dir():
            raise ValueError("worker project_root 无效")
        entities, result_entities, import_reports = _evaluate(gmsh, graph, project_root)
        for region in graph.get("named_regions", []):
            if not isinstance(region, dict):
                continue
            feature = str(region.get("feature") or graph.get("result"))
            region_entities = entities.get(feature, [])
            entity_kind = str(region.get("entity") or "volume").lower()
            if entity_kind == "volume":
                target_dimension = 3
                selected_tags = [tag for dim, tag in region_entities if dim == 3]
            elif entity_kind in {"surface", "edge", "vertex"}:
                target_dimension = {"surface": 2, "edge": 1, "vertex": 0}[entity_kind]
                selected_tags = sorted({int(tag) for dim, tag in region_entities if dim == target_dimension})
                if not selected_tags:
                    # ``recursive=True`` returns only the lowest-dimensional
                    # boundary in Gmsh.  Walk one topological level at a time
                    # so edge regions receive edges (and vertex regions receive
                    # vertices) instead of skipping directly from a solid to
                    # its corner points.
                    pending = [(int(dim), int(tag)) for dim, tag in region_entities if int(dim) > target_dimension]
                    visited: set[tuple[int, int]] = set()
                    while pending:
                        current = pending.pop()
                        if current in visited:
                            continue
                        visited.add(current)
                        dim, tag = current
                        if dim == target_dimension:
                            selected_tags.append(tag)
                            continue
                        if dim < target_dimension:
                            continue
                        boundary = gmsh.model.getBoundary([current], combined=True, oriented=False, recursive=False)
                        pending.extend((int(child_dim), int(child_tag)) for child_dim, child_tag in boundary)
                    selected_tags = sorted(set(selected_tags))
            else:
                raise ValueError(f"named_region {region.get('name')}.entity 不支持：{entity_kind}")
            where = region.get("where") or {}
            axis_value = where.get("axis")
            axis = int(axis_value) if axis_value is not None else 0
            side = where.get("side"); value = where.get("value")
            value = float(value) if value is not None else None
            tolerance = max(float(where.get("tolerance", 1e-8)), 1e-7)
            requested_geometry_type = where.get("geometry_type")
            if requested_geometry_type:
                requested_geometry_type = str(requested_geometry_type).strip().lower()
                selected_tags = [tag for tag in selected_tags
                                 if _geometry_type(gmsh, target_dimension, int(tag)) == requested_geometry_type]
            requested_adjacent_geometry_type = where.get("adjacent_geometry_type")
            requested_adjacent_relation = where.get("adjacent_relation")
            requested_boundary_role = where.get("boundary_role")
            if requested_adjacent_geometry_type:
                requested_adjacent_geometry_type = str(requested_adjacent_geometry_type).strip().lower()
            if requested_adjacent_relation:
                requested_adjacent_relation = str(requested_adjacent_relation).strip().lower()
            if requested_adjacent_geometry_type or requested_adjacent_relation:
                adjacent_filtered = []
                for tag in selected_tags:
                    try:
                        upward, downward = gmsh.model.getAdjacencies(target_dimension, int(tag))
                    except Exception:
                        upward, downward = [], []
                    adjacent_entities = (
                        [("upward", target_dimension + 1, int(value)) for value in upward]
                        + [("downward", target_dimension - 1, int(value)) for value in downward]
                    )
                    if any((not requested_adjacent_relation or relation == requested_adjacent_relation)
                           and (not requested_adjacent_geometry_type
                                or _geometry_type(gmsh, adjacent_dimension, adjacent_tag) == requested_adjacent_geometry_type)
                           for relation, adjacent_dimension, adjacent_tag in adjacent_entities
                           if adjacent_dimension in (0, 1, 2, 3)):
                        adjacent_filtered.append(tag)
                selected_tags = adjacent_filtered
            if requested_boundary_role:
                requested_boundary_role = str(requested_boundary_role).strip().lower()
                boundary_cache: dict[tuple[int, int], str] = {}
                selected_tags = [tag for tag in selected_tags
                                 if (_boundary_role(gmsh, target_dimension, int(tag), boundary_cache) in
                                     ({"outer", "inner", "mixed"} if requested_boundary_role == "boundary"
                                      else {requested_boundary_role}))]
            requested_normal = where.get("normal")
            if requested_normal is not None:
                if target_dimension != 2:
                    raise ValueError(f"named_region {region.get('name')}.where.normal 只能用于 surface")
                requested_normal = _direction(requested_normal, f"named_region {region.get('name')}.where.normal")
                normal_tolerance = float(where.get("normal_tolerance", 0.02))
                if normal_tolerance < 0 or normal_tolerance > 1:
                    raise ValueError(f"named_region {region.get('name')}.where.normal_tolerance 必须在 0 到 1 之间")
                filtered = []
                for tag in selected_tags:
                    actual = _surface_normal(gmsh, int(tag))
                    if actual is not None and sum(actual[index] * requested_normal[index] for index in range(3)) >= 1.0 - normal_tolerance:
                        filtered.append(tag)
                selected_tags = filtered
            # OpenCASCADE deliberately expands bounding boxes by a tiny
            # tolerance.  Add a small relative margin so a face exactly
            # on a requested plane is not lost to binary rounding.
            tolerance = tolerance * 1.001 + 1e-12 * max(1.0, abs(value or 0.0))
            if side in {"min", "max"}:
                centers = {int(tag): sum(gmsh.model.getBoundingBox(target_dimension, int(tag))[axis::3]) / 2.0 for tag in selected_tags}
                if centers:
                    target = min(centers.values()) if side == "min" else max(centers.values())
                    selected_tags = [tag for tag in selected_tags if abs(centers[int(tag)] - target) <= tolerance]
            elif value is not None:
                selected_tags = [tag for tag in selected_tags
                                 if abs(gmsh.model.getBoundingBox(target_dimension, int(tag))[axis] - value) <= tolerance
                                 or abs(gmsh.model.getBoundingBox(target_dimension, int(tag))[axis + 3] - value) <= tolerance]
            if not selected_tags:
                region_name = str(region.get("name") or "<unnamed>")
                selector = json.dumps(where, ensure_ascii=False, separators=(",", ":")) if where else "{}"
                raise ValueError(
                    f"命名区域 {region_name} 没有匹配到实体：feature={feature}、entity={entity_kind}、where={selector}。"
                    "请先用 select_cad_topology 检查当前修订的几何族、坐标和边界角色，再修改 where 后重试；禁止静默省略该区域。"
                )
            dimension = target_dimension
            physical_tag = gmsh.model.addPhysicalGroup(dimension, selected_tags)
            gmsh.model.setPhysicalName(dimension, physical_tag, str(region["name"]))
        data = _mesh(
            gmsh, graph, result_entities, entities, output, float(request.get("mesh_size", 0.01)),
            int(request.get("algorithm3d", 1)), int(request.get("element_order", 1)), bool(request.get("optimize", True)),
        )
        data['import_reports'] = import_reports
        mesh_json = str(request.get("output_mesh_json") or "").strip()
        if mesh_json:
            mesh_json_path = Path(mesh_json).resolve()
            if mesh_json_path.suffix.lower() != ".json":
                raise ValueError("output_mesh_json 必须是 .json 文件")
            mesh_json_path.parent.mkdir(parents=True, exist_ok=True)
            mesh_json_path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf8")
            return {"ok": True, "mesh": {
                "nodes": len(data["nodes"]),
                "element_blocks": [{"type": block["type"], "count": len(block["elements"])} for block in data["element_blocks"]],
                "physical_groups": data["physical_groups"], "mesh_size": data["mesh_size"],
                "algorithm3d": data["algorithm3d"], "element_order": data["element_order"],
                "quality": data.get("quality"), "geometry_metrics": data.get("geometry_metrics"),
                "units": data["units"],
                "feature_revision": data.get("feature_revision"),
                "feature_entity_counts": data.get("feature_entity_counts", {}),
            }, "mesh_json": str(mesh_json_path), "output_msh": str(output)}
        return {"ok": True, "mesh": data, "output_msh": str(output)}
    finally:
        gmsh.finalize()


def main() -> int:
    try:
        request = json.loads(sys.stdin.read())
        response = run(request)
        print(json.dumps(response, ensure_ascii=False, separators=(",", ":")))
        return 0
    except CadImportDiagnostic as exc:
        print(json.dumps({"ok": False, "error": str(exc), "diagnostic": exc.diagnostic},
                         ensure_ascii=False, separators=(",", ":")))
        return 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, separators=(",", ":")))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
