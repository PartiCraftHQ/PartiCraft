"""Import triangle surfaces without converting open shells into CAD solids."""
from hashlib import file_digest, sha256
from io import BytesIO
import math
from pathlib import Path

import numpy as np

from tianix_solver_sdk.workspace import atomic_bytes

from .errors import CadError
from .preprocess import _sanitize_role_slug


def pending_registration() -> dict:
    # Only the gateway can confirm a remote artifact. Never infer that from a local file.
    return {"solver_asset_registered": False,
            "solver_asset_pending_reason": "Local CAD asset saved. Solver registration is pending."}


def register_surface_asset(workspace: Path, result: dict, invoke) -> dict:
    """Complete a local receipt in the gateway process, after the CAD child has committed."""
    from tianix_solver_sdk.integration import SolverIntegrationError

    if result.get("solver_asset_registered") and result.get("document_asset"):
        return result
    args = {"path": result["asset_path"], "role": result["role_tag"]}
    try:
        registered = invoke(workspace, "register_solver_asset", args)
        if registered.get("ok") is False:
            raise SolverIntegrationError(None, registered)
    except SolverIntegrationError as error:
        if error.code not in ("SERVICE_UNAVAILABLE", "SOLVER_SERVICE_UNAVAILABLE"):
            raise
        reason = error.code
    except (ConnectionError, TimeoutError) as error:
        reason = type(error).__name__
    else:
        asset = registered.get("document_asset")
        if (not isinstance(asset, dict) or not asset.get("artifact_id") or asset.get("role") != args["role"]
                or asset.get("sha256", result["sha256"]) != result["sha256"]):
            raise CadError("invalid_solver_asset", "Registration did not identify the committed surface.")
        result.update(document_asset=asset, solver_asset_registered=True)
        result.pop("solver_asset_pending_reason", None)
        return result
    result.update(solver_asset_registered=False, solver_asset_pending_reason=reason)
    return result


def stored_surface(workspace: Path, parameters: dict) -> dict:
    """Read only the content-addressed mesh committed by this document revision."""
    digest = parameters["sha256"]
    path = workspace / "inputs" / "surfaces" / f"{digest}.npz"
    if (path.resolve() != path or path.parent != workspace / "inputs" / "surfaces"
            or path.relative_to(workspace).as_posix() != parameters["asset_path"] or not path.is_file()):
        raise CadError("invalid_workspace_state", "The imported surface file is missing or misplaced.")
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != digest:
            raise CadError("invalid_workspace_state", "The imported surface no longer matches its CAD revision.")
        stream.seek(0)
        with np.load(stream, allow_pickle=False) as data:
            vertices = data["vertices"]
            return dict(vertices=vertices, triangles=data["triangles"], face_ids=data["face_ids"],
                        bounds_m=[*vertices.min(0).tolist(), *vertices.max(0).tolist()],
                        is_closed=parameters["is_closed"], is_manifold=True)


def _read_obj(path):
    vertices, faces = [], []
    with Path(path).open(encoding="utf-8-sig") as stream:
        for line in stream:
            tokens = line.partition("#")[0].split()
            if not tokens:
                continue
            if tokens[0] == "v":
                if len(tokens) < 4:
                    raise ValueError("Expected 3D OBJ vertex coordinates.")
                vertices.append([float(x) for x in tokens[1:4]])
            elif tokens[0] == "f":
                indices = [int(x.split("/")[0]) for x in tokens[1:]]
                if len(indices) < 3 or any(i == 0 or abs(i) > len(vertices) for i in indices):
                    raise ValueError("Expected indexed OBJ faces.")
                resolved = [i - 1 if i > 0 else len(vertices) + i for i in indices]
                for k in range(1, len(resolved) - 1):
                    faces.append([resolved[0], resolved[k], resolved[k + 1]])
    if not vertices or not faces:
        raise ValueError("Expected a nonempty triangle mesh.")
    return np.asarray(vertices, dtype=np.float64), np.asarray(faces, dtype=np.int32)


def _obj(path):
    vertices, faces = _read_obj(path)
    return vertices[faces]


def _orient(vertices, faces):
    # Adjacent triangles must traverse their shared edge in opposite directions.
    edges = {}
    for i, (a, b, c) in enumerate(faces.tolist()):
        for u, v in ((a, b), (b, c), (c, a)):
            entries = edges.setdefault((min(u, v), max(u, v)), [])
            entries.append((i, u < v))
            if len(entries) > 2:
                raise ValueError("Non-manifold triangle edge.")
    neighbors = [[] for _ in faces]
    boundary = set()
    for incident in edges.values():
        if len(incident) == 1:
            boundary.add(incident[0][0])
            continue
        (i, a), (j, b) = incident
        neighbors[i].append((j, a == b))
        neighbors[j].append((i, a == b))
    flips = {}
    volume = 0.
    for start in range(len(faces)):
        if start in flips:
            continue
        flips[start] = False
        component = [start]
        for i in component:
            for j, same in neighbors[i]:
                flip = flips[i] ^ same
                if j not in flips:
                    component.append(j)
                    flips[j] = flip
                elif flips[j] != flip:
                    raise ValueError("Surface is not orientable.")
        reverse = [i for i in component if flips[i]]
        if reverse:
            faces[reverse] = faces[reverse, ::-1]
        if boundary.isdisjoint(component):
            tri = vertices[faces[component]] - vertices[faces[start, 0]]
            signed = np.einsum("ij,ij->", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])) / 6
            if not signed:
                raise ValueError("Closed component has zero volume.")
            if signed < 0:
                faces[component] = faces[component, ::-1]
            volume += abs(signed)
    return not boundary, float(volume)


def import_surface(workspace, source, request):
    from particraft_preprocessing.octree_preview import _read_stl_triangles, _mesh_is_closed

    unit = request.get("unit", "mm")
    scale = request.get("scale", 1.)
    mode = request.get("surface_mode", "auto")
    if (unit not in ("mm", "m") or type(scale) not in (float, int) or not math.isfinite(scale)
            or scale <= 0 or mode not in ("closed", "open", "auto")):
        raise CadError("invalid_parameter", "Invalid mesh unit, scale or surface_mode.")
    try:
        tri = _obj(source) if source.suffix.lower() == ".obj" else _read_stl_triangles(source)
        if tri is None or not len(tri) or tri.shape[1:] != (3, 3):
            raise ValueError("Expected a nonempty triangle mesh.")
        if not np.isfinite(tri).all():
            raise ValueError("Invalid mesh coordinates.")
        tri = np.asarray(tri, dtype=np.float64) * (scale * (0.001 if unit == "mm" else 1.0))
        areas = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1) / 2
        if not np.isfinite(areas).all():
            raise ValueError("Invalid mesh coordinates.")
        valid = areas > 0
        tri, areas = tri[valid], areas[valid]
        vertices, indices = np.unique(tri.reshape(-1, 3), axis=0, return_inverse=True)
        faces = indices.reshape(-1, 3).astype(np.int32)
        distinct = ((faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2])
                    & (faces[:, 0] != faces[:, 2]))
        faces, areas = faces[distinct], areas[distinct]
        if not len(faces):
            raise ValueError("Invalid or degenerate triangles.")
        used, inverse = np.unique(faces, return_inverse=True)
        vertices = vertices[used]
        faces = inverse.reshape(-1, 3).astype(np.int32)
        closed, volume = _orient(vertices, faces)
        if (closed and not _mesh_is_closed(vertices, faces)) or (mode == "closed" and not closed):
            raise ValueError("Mesh is not a valid watertight solid.")
    except (IndexError, ValueError, OverflowError) as exc:
        raise CadError("invalid_geometry", str(exc)) from exc
    workspace = Path(workspace).resolve()
    source = Path(source).resolve()
    if mode == "auto":
        mode = "closed" if closed else "open"
    buf = BytesIO()
    np.savez_compressed(buf, version=np.int32(1), vertices=vertices, triangles=faces,
                        face_ids=np.arange(len(faces), dtype=np.int32))
    digest = sha256(buf.getbuffer()).hexdigest()
    role = _sanitize_role_slug(request.get("role_tag") or source.stem) or "mesh_" + digest[:10]
    folder = (workspace / "inputs" / "surfaces").resolve()
    if not folder.is_relative_to(workspace):
        raise CadError("invalid_parameter", "Mesh output must be in the project.")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (digest + ".npz")
    atomic_bytes(path, buf.getvalue())
    asset_rel = path.relative_to(workspace).as_posix()
    source_rel = source.relative_to(workspace).as_posix() if source.is_relative_to(workspace) else source.name
    area = float(areas.sum())
    bounds_mm = {"min": (vertices.min(0) * 1000.0).tolist(), "max": (vertices.max(0) * 1000.0).tolist()}
    volume_mm3 = volume * 1e9 if closed else None
    surface_area_mm2 = area * 1e6
    char_thickness_mm = 2000.0 * volume / area if closed else None

    from .service import register_surface_document

    doc_display_name = str(request.get("name") or request.get("label") or source.stem or role).strip() or role
    doc_info = register_surface_document(
        workspace,
        name=doc_display_name,
        role_tag=role,
        asset_path=asset_rel,
        source_path=source_rel,
        sha256_hex=digest,
        surface_mode=mode,
        is_closed=bool(closed),
        vertices_m=vertices,
        triangles=faces,
        bounds_mm=bounds_mm,
        surface_area_mm2=surface_area_mm2,
        volume_mm3=volume_mm3,
        characteristic_thickness_mm=char_thickness_mm,
        operation_id=request.get("operation_id"),
    )
    return dict(role="rigid", role_tag=role, representation="rigid_surface_npz", is_closed=closed,
                watertight=bool(closed),
                format="mpm.rigid_surface.npz/v1", per_part_particle_counts={role: 0},
                world_bounds_m=[*vertices.min(0).tolist(), *vertices.max(0).tolist()],
                surface_mode=mode, vertex_count=len(vertices), triangle_count=len(faces),
                asset_path=asset_rel, source_path=source_rel, sha256=digest,
                bounds_mm=bounds_mm,
                surface_area_mm2=surface_area_mm2, volume_mm3=volume_mm3,
                volume_m3=volume if closed else None,
                characteristic_thickness_mm=char_thickness_mm,
                document=doc_info, **pending_registration(),
                unified_case_snippet={"rigids": [{"id": role, "mesh": "asset:" + role,
                                                  "surface_mode": mode, "motion": {"kind": "fixed"}}]})
