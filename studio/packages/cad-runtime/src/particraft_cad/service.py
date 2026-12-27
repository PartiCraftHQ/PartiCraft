from copy import deepcopy
import ctypes
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
from importlib import import_module
from importlib.util import find_spec
import json
import sys
import os
from pathlib import Path
import tempfile
from uuid import UUID, uuid4

from .errors import CadError, check_cad_wait
from .constraints import TYPES as CONSTRAINT_TYPES
from .naming import DEFAULT_SCENE_TITLE, allocate_export_stem
from .parameters import parameter_name, resolve_parameters
from .plate import FACE_IDS, MODEL_TYPE, Plate, finite_number
from .storage import SCHEMA_VERSION, locked_state, save_state

ACTIONS = (
    "capabilities", "create_plate", "list_documents", "workspace_state", "get_document",
    "move_face", "select_face", "get_selection", "create_model", "append_feature", "replace_feature",
    "set_parameter", "replace_model",
)
EDITABLE_FACE_ID = "top"
FEATURE_MODEL_TYPE = "feature_model"
SURFACE_MESH_MODEL_TYPE = "surface_mesh"
CREATE_ACTIONS = ("create_plate", "create_model")
MUTATION_ACTIONS = (
    *CREATE_ACTIONS, "move_face", "append_feature", "replace_feature", "set_parameter", "replace_model",
)
_DEFAULT_SCENE_TITLE = DEFAULT_SCENE_TITLE
_PUBLISH_NAMED_MODEL = "publish_named_model"


def _identifier(value: object, name: str) -> str:
    if isinstance(value, str):
        try:
            return str(UUID(value))
        except ValueError:
            pass
    raise CadError("invalid_parameter", f"{name} must be a UUID.")


def _find_document(state: dict, document_id: str) -> dict:
    document = state["documents"].get(document_id)
    if document is None:
        raise CadError("document_not_found", "The CAD document does not exist in this workspace.")
    return document


def _check_revision(document: dict, value: object) -> int:
    if type(value) is not int or value < 1:
        raise CadError("invalid_parameter", "expected_revision must be a positive integer.")
    if value != document["head"]:
        raise CadError("revision_conflict", "The document changed. Reopen it and select the face again.")
    return value


def _doc_canonical_name(doc: dict) -> str | None:
    if not isinstance(doc, dict):
        return None
    for key in ("name", "label"):
        raw = doc.get(key)
        if isinstance(raw, str) and raw.strip() and raw.strip() != _DEFAULT_SCENE_TITLE:
            return raw.strip()
    head = doc.get("head")
    revisions = doc.get("revisions")
    if type(head) is int and isinstance(revisions, dict):
        rev_data = revisions.get(str(head))
        features = rev_data.get("features") if isinstance(rev_data, dict) else None
        if isinstance(features, list) and features:
            asm = next((f for f in reversed(features) if isinstance(f, dict) and f.get("kind") == "assembly"), None)
            if isinstance(asm, dict):
                asm_lbl = asm.get("label")
                if isinstance(asm_lbl, str) and asm_lbl.strip() and asm_lbl.strip() != _DEFAULT_SCENE_TITLE:
                    return asm_lbl.strip()
            elif len(features) == 1 and isinstance(features[0], dict):
                f_lbl = features[0].get("label")
                if isinstance(f_lbl, str) and f_lbl.strip() and f_lbl.strip() != _DEFAULT_SCENE_TITLE:
                    return f_lbl.strip()
    return None


def _document_info(document_id: str, document: dict, revision: int | None = None) -> dict:
    revision = document["head"] if revision is None else revision
    model_type = document.get("model_type", MODEL_TYPE)
    parameters = document["revisions"][str(revision)]
    if model_type == FEATURE_MODEL_TYPE:
        features = []
        for feature in parameters["features"]:
            if feature["kind"] == "brep":
                summary = {key: value for key, value in feature.items() if key not in ("data", "data_ref")}
                if "data" in feature:
                    summary["data_bytes"] = len(feature["data"])
                summary.update(document.get("brep_measurements", {}).get(feature.get("data_ref"), {}))
                features.append(summary)
            else:
                features.append(feature)
        parameters = {**parameters, "features": features}
    elif model_type == SURFACE_MESH_MODEL_TYPE:
        raw_features = parameters.get("features")
        if not isinstance(raw_features, list) or not raw_features:
            role_tag = str(parameters.get("role_tag") or "surface")
            feat_label = str(document.get("name") or document.get("label") or role_tag)
            parameters = {
                **parameters,
                "features": [{"id": role_tag, "kind": "brep", "label": feat_label, "phase": "rigid"}],
            }
    info: dict = {
        "id": document_id, "revision": revision, "unit": "mm",
        "model_type": model_type, "parameters": deepcopy(parameters),
    }
    doc_name = document.get("name") or document.get("label")
    if isinstance(doc_name, str) and doc_name.strip():
        info["name"] = doc_name.strip()
        info["label"] = doc_name.strip()
    return info


def _load_kernel():
    try:
        return import_module(".geometry", __package__), import_module(".model", __package__)
    except (ImportError, OSError):
        raise CadError("kernel_unavailable", "The modeling kernel could not be loaded.") from None


def _build_surface_mesh_payload(vertices_m, triangles, *, role_tag: str) -> dict:
    import numpy as np

    verts_mm = np.asarray(vertices_m, dtype=np.float64) * 1000.0
    tris = np.asarray(triangles, dtype=np.int64)
    p0 = verts_mm[tris[:, 0]]
    p1 = verts_mm[tris[:, 1]]
    p2 = verts_mm[tris[:, 2]]
    cross = np.cross(p1 - p0, p2 - p0)
    norms = np.linalg.norm(cross, axis=1, keepdims=True)
    normals = np.divide(cross, np.maximum(norms, 1e-30))
    face_id = f"{role_tag}:surface:1"
    return {
        "vertices": verts_mm.tolist(),
        "triangles": tris.tolist(),
        "face_ids": [face_id] * int(len(tris)),
        "face_normals": normals.tolist(),
    }


def _surface_mesh_result(workspace: Path, document_id: str, document: dict, revision: int | None = None) -> dict:
    import numpy as np

    info = _document_info(document_id, document, revision)
    parameters = document["revisions"][str(info["revision"])]
    rel_asset = parameters.get("asset_path")
    if not isinstance(rel_asset, str) or not rel_asset:
        raise CadError("invalid_workspace_state", "The surface mesh document is missing its asset_path.")
    root = workspace.resolve()
    asset_file = (root / rel_asset).resolve()
    if not asset_file.is_relative_to(root) or not asset_file.is_file():
        raise CadError("invalid_workspace_state", "The surface mesh asset file is missing from this workspace.")
    with np.load(asset_file, allow_pickle=False) as data:
        vertices_m = np.asarray(data["vertices"], dtype=np.float64)
        triangles = np.asarray(data["triangles"], dtype=np.int32)
    role_tag = str(parameters.get("role_tag") or "surface")
    mesh = _build_surface_mesh_payload(vertices_m, triangles, role_tag=role_tag)
    measurements: dict = {
        "bounds_mm": parameters.get("bounds_mm") or {
            "min": (vertices_m.min(axis=0) * 1000.0).tolist(),
            "max": (vertices_m.max(axis=0) * 1000.0).tolist(),
        },
        "surface_area_mm2": parameters.get("surface_area_mm2"),
        "volume_mm3": parameters.get("volume_mm3"),
        "characteristic_thickness_mm": parameters.get("characteristic_thickness_mm"),
        "vertex_count": int(len(vertices_m)),
        "triangle_count": int(len(triangles)),
        "is_closed": bool(parameters.get("is_closed", False)),
        "watertight": bool(parameters.get("is_closed", False)),
        "surface_mode": str(parameters.get("surface_mode") or "open"),
    }
    return {
        "document": info,
        "measurements": measurements,
        "mesh": mesh,
        "movable_face_ids": [],
    }


def register_surface_document(
    workspace: Path | str,
    *,
    name: str,
    role_tag: str,
    asset_path: str,
    source_path: str,
    sha256_hex: str,
    surface_mode: str,
    is_closed: bool,
    vertices_m,
    triangles,
    bounds_mm: dict,
    surface_area_mm2: float,
    volume_mm3: float | None,
    characteristic_thickness_mm: float | None,
    operation_id: object = None,
) -> dict:
    """Register or update an imported STL/OBJ triangle surface as a viewable CAD document."""
    root = Path(workspace).resolve()
    valid_op_id: str | None = None
    if isinstance(operation_id, str) and operation_id.strip():
        try:
            valid_op_id = str(UUID(operation_id))
        except ValueError:
            valid_op_id = None

    params = {
        "role_tag": role_tag,
        "asset_path": asset_path,
        "source_path": source_path,
        "sha256": sha256_hex,
        "surface_mode": surface_mode,
        "is_closed": bool(is_closed),
        "bounds_mm": bounds_mm,
        "surface_area_mm2": surface_area_mm2,
        "volume_mm3": volume_mm3,
        "characteristic_thickness_mm": characteristic_thickness_mm,
        "unit": "mm",
        "features": [{"id": role_tag, "kind": "brep", "label": name, "phase": "rigid"}],
    }
    face_id = f"{role_tag}:surface:1"
    arg_sha = hashlib.sha256(
        json.dumps(params, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    with locked_state(root) as (path, state):
        if valid_op_id is not None and valid_op_id in state["operations"]:
            prev = state["operations"][valid_op_id]
            if prev.get("action") != "import_surface" or prev.get("argument_sha256") != arg_sha:
                raise CadError("operation_conflict", "This operation ID already belongs to a different request.")
            doc_id = prev["document_id"]
            return _document_info(doc_id, _find_document(state, doc_id), prev["revision"])

        document_id = None
        for cand_id, cand in reversed(state["documents"].items()):
            if cand.get("model_type") == SURFACE_MESH_MODEL_TYPE and (
                cand.get("name") == name
                or cand.get("revisions", {}).get(str(cand.get("head")), {}).get("role_tag") == role_tag
            ):
                document_id = cand_id
                break

        if document_id is not None:
            document = state["documents"][document_id]
            revision = int(document["head"]) + 1
            document["head"] = revision
            document["name"] = name
            document["label"] = name
            document["face_ids"] = [face_id]
            document["revisions"][str(revision)] = params
        else:
            document_id = str(uuid4())
            revision = 1
            document = {
                "head": revision,
                "model_type": SURFACE_MESH_MODEL_TYPE,
                "name": name,
                "label": name,
                "face_ids": [face_id],
                "revisions": {str(revision): params},
            }

        state["documents"].pop(document_id, None)
        state["documents"][document_id] = document
        if valid_op_id is not None:
            state["operations"][valid_op_id] = {
                "action": "import_surface",
                "argument_sha256": arg_sha,
                "document_id": document_id,
                "revision": revision,
            }
        save_state(path, state)

        info = _document_info(document_id, document, revision)
        cached_result = {
            "document": info,
            "measurements": {
                "bounds_mm": bounds_mm,
                "surface_area_mm2": surface_area_mm2,
                "volume_mm3": volume_mm3,
                "characteristic_thickness_mm": characteristic_thickness_mm,
                "vertex_count": int(len(vertices_m)),
                "triangle_count": int(len(triangles)),
                "is_closed": bool(is_closed),
                "watertight": bool(is_closed),
                "surface_mode": surface_mode,
            },
            "mesh": _build_surface_mesh_payload(vertices_m, triangles, role_tag=role_tag),
            "movable_face_ids": [],
        }
        _write_cached_result(path.parent, document_id, document, cached_result, revision)
        return info


def _profile_cache(workspace, profiles=None):
    if workspace is not None:
        return workspace / ".particraft" / "cad" / "profiles", profiles


def _result(kernel, document_id: str, document: dict, revision: int | None = None, *, workspace: Path | None = None) -> dict:
    if document.get("model_type") == SURFACE_MESH_MODEL_TYPE:
        if workspace is None:
            raise CadError("invalid_workspace_state", "Workspace path is required to load a surface mesh document.")
        return _surface_mesh_result(workspace, document_id, document, revision)
    geometry, model = kernel
    info = _document_info(document_id, document, revision)
    parameters = document["revisions"][str(info["revision"])]
    details = {}
    if info["model_type"] == FEATURE_MODEL_TYPE:
        features = parameters["features"]
        # Mutations validate the incoming features before recomputing this saved graph.
        profiles = []
        cache = _profile_cache(workspace, profiles)
        compiled = model.compile_model(_with_imported_data(document, features), parameters.get("variables"),
                                       replay=True, profile_cache=cache)
        if cache and profiles:
            _prune_cache_dir(cache[0], max_files=1024)
        terminal_id = compiled.leaf_shape_ids[-1]
        measurements, mesh, movable = geometry.inspect_shape(compiled.shape, terminal_id, compiled.instances, profiles=profiles)
        if any(f["kind"] == "brep" for f in features):
            from .assembly_particles import _solids

            # Keep derived measurements out of the editable feature graph. Identical
            # BRep sources share metadata across revisions and list_documents.
            by_digest = document.setdefault("brep_measurements", {})
            for raw, summary in zip(features, info["parameters"]["features"]):
                if raw["kind"] != "brep":
                    continue
                shape = compiled.shapes[raw["id"]]
                digest = raw.get("data_ref")
                if digest not in by_digest:
                    measures = geometry._placed_measurements(shape, profiles)
                    by_digest[digest] = {k: measures[k] for k in (
                        "bounds_mm", "volume_mm3", "surface_area_mm2", "characteristic_thickness_mm")}
                summary.update(by_digest[digest])
            # Use placed terminal solids, not the untransformed assembly prototypes.
            details["entities"] = [
                dict(feature_id=identity, solid_index=index,
                     **geometry._placed_measurements(solid, profiles, requires_volume=True))
                for identity, shape in (compiled.instances or [(terminal_id, compiled.shape)])
                for index, solid in enumerate(_solids(shape))
            ]
        if compiled.sketches:
            details["sketches"] = compiled.sketches
    else:
        measurements, mesh = geometry.inspect_plate(Plate.from_parameters(parameters))
        movable = [EDITABLE_FACE_ID]
    return {"document": info, "measurements": measurements, "mesh": mesh,
            "movable_face_ids": movable, **details}


def _model_arguments(request: dict, model, allow_embedded_brep: bool) -> dict:
    features = request.get("features")
    if not isinstance(features, list) or not 1 <= len(features) <= model.MAX_FEATURES:
        raise CadError("invalid_parameter", f"A model needs 1 to {model.MAX_FEATURES} features.")
    arguments = {"features": [
        model.validate_feature(feature, allow_embedded_brep=allow_embedded_brep)
        for feature in features
    ]}
    if "variables" in request:
        arguments["variables"] = request["variables"]
        resolve_parameters(arguments["variables"])
    return arguments


def _mutation_arguments(action: str, request: dict, model, allow_embedded_brep: bool) -> dict:
    if action == "create_plate":
        return asdict(Plate.from_parameters(request))
    if action in ("create_model", _PUBLISH_NAMED_MODEL):
        return _model_arguments(request, model, allow_embedded_brep)

    expected_revision = request.get("expected_revision")
    if type(expected_revision) is not int or expected_revision < 1:
        raise CadError("invalid_parameter", "expected_revision must be a positive integer.")
    args = {"document_id": _identifier(request.get("document_id"), "document_id"),
            "expected_revision": expected_revision}
    if action == "move_face":
        face_id = request.get("face_id")
        if not isinstance(face_id, str) or not face_id or len(face_id) > 160:
            raise CadError("unsupported_face", "A current face identifier is required.")
        return {**args, "face_id": face_id, "distance_mm": finite_number(request.get("distance_mm"), "distance_mm")}
    if action == "set_parameter":
        return {**args, "name": parameter_name(request.get("name")), "value": request.get("value")}
    if action == "replace_model":
        return {**args, **_model_arguments(request, model, allow_embedded_brep)}
    return {**args, "feature": model.validate_feature(
        request.get("feature"), allow_embedded_brep=allow_embedded_brep,
    )}


def _edit_parameters(document: dict, revision: int, action: str, arguments: dict, operation_id: str) -> dict:
    parameters = document["revisions"][str(revision)]
    if action == "move_face":
        if document.get("model_type") == SURFACE_MESH_MODEL_TYPE:
            raise CadError("unsupported_face", "Imported triangle surface meshes do not support face offset.")
        if document.get("model_type", MODEL_TYPE) == MODEL_TYPE:
            if arguments["face_id"] != EDITABLE_FACE_ID:
                raise CadError("unsupported_face", "Only the top face of this plate can move.")
            return asdict(Plate.from_parameters(parameters).move_top(arguments["distance_mm"]))
        features = parameters["features"]
        source = next((f["id"] for f in reversed(features) if f["kind"] != "sketch"), features[-1]["id"])
        prefix = f"{source}:face:"
        face_id = arguments["face_id"]
        ordinal = face_id.removeprefix(prefix)
        if not face_id.startswith(prefix) or not ordinal.isascii() or not ordinal.isdecimal():
            raise CadError("unsupported_face", "Select a planar face from one solid.")
        return {**parameters, "features": [*features, {
            "id": f"FaceOffset-{operation_id}", "kind": "offset_face", "source": source,
            "face_index": int(ordinal), "distance_mm": arguments["distance_mm"],
        }]}
    if document.get("model_type") != FEATURE_MODEL_TYPE:
        raise CadError("invalid_feature_reference", "This document does not contain an editable feature graph.")
    if action == "set_parameter":
        variables = {**parameters.get("variables", {}), arguments["name"]: arguments["value"]}
        return {**parameters, "variables": variables}
    if action == "replace_model":
        return {key: arguments[key] for key in ("features", "variables") if key in arguments}
    feature = arguments["feature"]
    features = list(parameters["features"])
    if action == "append_feature":
        features.append(feature)
    else:
        for index, original in enumerate(features):
            if original["id"] == feature["id"]:
                if original["kind"] == "brep":
                    raise CadError("unsupported_feature", "An imported shape is an immutable source feature.")
                features[index] = feature
                break
        else:
            raise CadError("invalid_feature_reference", f"Feature '{feature['id']}' does not exist.")
    return {**parameters, "features": features}


def _store_imported_data(document: dict, parameters: dict) -> dict:
    if document["model_type"] != FEATURE_MODEL_TYPE:
        return parameters
    features = []
    for feature in parameters["features"]:
        if feature["kind"] == "brep" and "data" in feature:
            data = feature["data"]
            digest = hashlib.sha256(data.encode("ascii")).hexdigest()
            document.setdefault("brep_sources", {})[digest] = data
            feature = {key: value for key, value in feature.items() if key != "data"}
            feature.update(data_ref=digest, data_bytes=len(data))
        features.append(feature)
    return {**parameters, "features": features}


def _with_imported_data(document: dict, features: list[dict]) -> list[dict]:
    hydrated = []
    for feature in features:
        if feature["kind"] == "brep" and "data_ref" in feature:
            data = document.get("brep_sources", {}).get(feature["data_ref"])
            if data is None:
                raise CadError("invalid_workspace_state", "The document is missing its imported source geometry.")
            feature = {**feature, "data": data}
        hydrated.append(feature)
    return hydrated


def _modify(
    path: Path, state: dict, action: str, request: dict, kernel, allow_embedded_brep: bool,
    *, sdk_target: dict | None = None, step_alias_key: str | None = None,
    step_alias_name: str | None = None,
) -> dict:
    operation_id = _identifier(request.get("operation_id"), "operation_id")
    arguments = _mutation_arguments(action, request, kernel[1], allow_embedded_brep)
    operation_action = action
    # An SDK name-based publish can be replayed even after the document head moves.
    operation_arguments = {**arguments, "name": request["name"]} if action == _PUBLISH_NAMED_MODEL else arguments
    try:
        canonical = json.dumps(operation_arguments, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        raise CadError("invalid_parameter", "Feature parameters must be finite JSON values.") from None

    argument_sha256 = hashlib.sha256(canonical).hexdigest()
    previous = state["operations"].get(operation_id)
    if previous is not None:
        if "argument_sha256" in previous:
            same_arguments = previous["argument_sha256"] == argument_sha256
        else:
            same_arguments = previous["arguments"] == operation_arguments
        if previous["action"] != action or not same_arguments:
            raise CadError("operation_conflict", "This operation ID already belongs to a different request.")
        document_id = previous["document_id"]
        document = _find_document(state, document_id)
        return _result(kernel, document_id, document, previous["revision"], workspace=path.parents[2])

    if action == _PUBLISH_NAMED_MODEL:
        # The caller holds locked_state from this lookup through save_state below.
        action = "create_model"
        for candidate_id, candidate in reversed(state["documents"].items()):
            if _doc_canonical_name(candidate) == request["name"]:
                head = candidate.get("head")
                if type(head) is int and head > 0:
                    action = "replace_model"
                    arguments.update(document_id=candidate_id, expected_revision=head)
                    break

    if action in CREATE_ACTIONS:
        document_id = str(uuid4())
        revision = 1
        model_type = MODEL_TYPE if action == "create_plate" else FEATURE_MODEL_TYPE
        document = {"head": revision, "revisions": {}, "model_type": model_type}
        raw_doc_name = request.get("name") if isinstance(request.get("name"), str) and request.get("name").strip() else request.get("label")
        if isinstance(raw_doc_name, str) and raw_doc_name.strip():
            document["name"] = raw_doc_name.strip()
            document["label"] = raw_doc_name.strip()
        document["revisions"]["1"] = _store_imported_data(document, arguments)
    else:
        document_id = arguments["document_id"]
        document = _find_document(state, document_id)
        previous_revision = _check_revision(document, arguments["expected_revision"])
        revision = previous_revision + 1
        if action == "move_face" and document.get("model_type") == FEATURE_MODEL_TYPE:
            selection = {key: arguments[key] for key in ("document_id", "expected_revision", "face_id")}
            if _current_selection(state) != selection:
                raise CadError("selection_conflict", "Select that face in the current document before moving it.")
        parameters = _edit_parameters(document, previous_revision, action, arguments, operation_id)
        if document.get("model_type") == FEATURE_MODEL_TYPE:
            if action != "replace_model":
                kernel[1].check_topology_references(document["revisions"][str(previous_revision)], parameters)
            parameters = _store_imported_data(document, parameters)
        raw_doc_name = request.get("name") if isinstance(request.get("name"), str) and request.get("name").strip() else request.get("label")
        if isinstance(raw_doc_name, str) and raw_doc_name.strip():
            document["name"] = raw_doc_name.strip()
            document["label"] = raw_doc_name.strip()
        document["revisions"][str(revision)] = parameters
        document["head"] = revision

    result = _result(kernel, document_id, document, workspace=path.parents[2])
    if document.get("model_type") == FEATURE_MODEL_TYPE:
        document["face_ids"] = sorted(set(result["mesh"]["face_ids"]))
    state["documents"].pop(document_id, None)
    state["documents"][document_id] = document
    state["operations"][operation_id] = {
        "action": operation_action, "argument_sha256": argument_sha256, "document_id": document_id, "revision": revision,
    }
    if sdk_target is not None:
        state["operations"][operation_id]["sdk_target"] = sdk_target
    if step_alias_key is not None:
        state.setdefault("step_aliases", {})[step_alias_key] = [document_id, revision]
    allocate_export_stem(
        state, document_id, document, revision, path.parents[2], alias_name=step_alias_name,
    )
    check_cad_wait()
    save_state(path, state)
    _write_cached_result(path.parent, document_id, document, result)
    return result


def _publish_sdk_model(
    workspace: Path, request: dict, *, turn_document_id: str | None, append_to_revision: bool,
    force_create_new: bool, step_alias_key: str | None, step_alias_name: str | None = None,
) -> dict:
    """Resolve the target and reserve its STEP alias in the same transaction as the revision."""
    kernel = _load_kernel()
    operation_id = _identifier(request["operation_id"], "operation_id")
    name = request.get("name")
    document_id = request.get("document_id")
    revision = request.get("expected_revision")
    if document_id is not None:
        document_id = _identifier(document_id, "document_id")
    if revision is not None and (document_id is None or type(revision) is not int or revision < 1):
        raise CadError("invalid_parameter", "Updating a model requires a document ID and its expected revision.")
    sdk_target = {
        "name": name, "document_id": document_id, "expected_revision": revision,
        "append_to_revision": append_to_revision, "force_create_new": force_create_new,
    }
    try:
        with locked_state(workspace) as (path, state):
            previous = state["operations"].get(operation_id)
            if previous is not None and "sdk_target" in previous:
                if previous["sdk_target"] != sdk_target:
                    raise CadError("operation_conflict", "This operation ID already belongs to a different request.")
                action = previous["action"]
                if action in ("append_feature", "replace_model"):
                    document_id, revision = previous["document_id"], previous["revision"] - 1
            elif document_id is not None:
                action = "append_feature" if append_to_revision and revision is not None else "replace_model"
                if revision is None:
                    revision = _find_document(state, document_id)["head"]
            elif not force_create_new and name and name != _DEFAULT_SCENE_TITLE:
                action = _PUBLISH_NAMED_MODEL
            else:
                action = "create_model"
                turn_doc = state["documents"].get(turn_document_id)
                if not force_create_new and turn_doc is not None and _doc_canonical_name(turn_doc) is None:
                    action = "replace_model"
                    document_id, revision = turn_document_id, turn_doc["head"]

            if action in ("append_feature", "replace_model"):
                request = {**request, "document_id": document_id, "expected_revision": revision}
            if action == "append_feature":
                request["feature"] = request["features"][0]
            return _modify(
                path, state, action, request, kernel, allow_embedded_brep=True,
                sdk_target=sdk_target, step_alias_key=step_alias_key,
                step_alias_name=step_alias_name,
            )
    except OSError:
        raise CadError("storage_error", "The CAD workspace could not be read or written.") from None


def _cache_file(cad_dir: Path, document_id: str, document: dict, revision: int | None = None) -> Path:
    rev = document["head"] if revision is None else revision
    payload = json.dumps(
        {"measurements_version": 3 if document.get("model_type") == FEATURE_MODEL_TYPE else 2,
         "model_type": document.get("model_type", MODEL_TYPE),
         "parameters": document["revisions"][str(rev)]},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:16]
    return cad_dir / ".cache" / f"{document_id}-r{rev}-{digest}.json"


_BINARY_WORKER = object()


def binary_doc_enabled() -> bool:
    return os.environ.get("PARTICRAFT_CAD_BINARY_DOC", "1").strip().lower() not in ("0", "false", "no", "off")


def _pid_is_alive(pid: object) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    if os.name == "nt":
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            # ERROR_ACCESS_DENIED (5) means the process exists under another privilege level.
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259)
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def document_packet(workspace, request):
    reply = dispatch(workspace, dict(request, action="get_document", _binary_worker=_BINARY_WORKER))
    return reply, reply.get("result", {}).pop("_mesh_payload", b"")


def _validate_mesh(result):
    def invalid():
        raise CadError("invalid_mesh", "Invalid cached CAD mesh data.")

    if not isinstance(result, dict) or not isinstance(result.get("document"), dict):
        invalid()
    mesh = result.get("mesh")
    if not isinstance(mesh, dict):
        invalid()
    vertices, triangles = mesh.get("vertices"), mesh.get("triangles")
    if not isinstance(vertices, list) or not isinstance(triangles, list):
        invalid()
    for row in vertices:
        if not isinstance(row, list) or len(row) != 3:
            invalid()
        for value in row:
            if type(value) not in (int, float) or not -sys.float_info.max <= value <= sys.float_info.max:
                invalid()
    for row in triangles:
        if not isinstance(row, list) or len(row) != 3:
            invalid()
        for index in row:
            if type(index) is not int or not 0 <= index < len(vertices) or index > 0xffffffff:
                invalid()
    for key in ("face_ids", "instance_ids"):
        if key == "instance_ids" and key not in mesh:
            continue
        ids = mesh.get(key)
        if (not isinstance(ids, list) or len(ids) != len(triangles)
                or any(not isinstance(value, str) or not value for value in ids)):
            invalid()


def _mesh_packet(result):
    from array import array
    _validate_mesh(result)
    mesh = result["mesh"]
    payload = bytearray()
    views = {}

    def pack(name, code, values):
        data = array(code, values)
        if sys.byteorder != "little":
            data.byteswap()
        views[name] = {"byte_offset": len(payload), "count": len(data)}
        payload.extend(data.tobytes())

    pack("vertices_f64", "d", (v for row in mesh["vertices"] for v in row))
    pack("triangles_u32", "I", (v for row in mesh["triangles"] for v in row))
    for kind in ("face", "instance"):
        ids = mesh.get(kind + "_ids")
        if ids is None:
            continue
        index = {value: i for i, value in enumerate(dict.fromkeys(ids))}
        views[kind + "_id_table"] = list(index)
        pack("triangle_" + kind + "_indices_u32", "I", (index[value] for value in ids))
    meta = {k: v for k, v in result.items() if k != "mesh"}
    return dict(meta, format_version=2, mesh_binary_views=views), bytes(payload)


def _write_cache(target, data):
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            pending = Path(stream.name)
            stream.write(data)
        os.replace(pending, target)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def _save_packet(target, meta, payload):
    header = dict(meta, mesh_sha256=hashlib.sha256(payload).hexdigest())
    _write_cache(target.with_suffix(".mesh.bin"), payload)
    _write_cache(target.with_suffix(".meta.json"), json.dumps(header, allow_nan=False).encode())
    _prune_cache_dir(target.parent)


def _document_view(meta, payload=None):
    if payload is not None:
        return dict(meta, _mesh_payload=payload)
    result = dict(meta)
    views = result.pop("mesh_binary_views")
    result.pop("format_version", None)
    result["face_ids"] = sorted(views["face_id_table"])
    return result


def _read_cached_result(cad_dir: Path, document_id: str, document: dict, revision: int | None = None) -> dict | None:
    try:
        return json.loads(_cache_file(cad_dir, document_id, document, revision).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _prune_cache_dir(cache_dir: Path, *, max_files: int = 12, max_bytes: int = 128 * 1024 * 1024) -> None:
    try:
        entries: list[tuple[int, int, Path]] = []
        total = 0
        for item in cache_dir.iterdir():
            if not item.is_file() or item.suffix != ".json":
                continue
            st = item.stat()
            size = st.st_size
            if item.name.endswith(".meta.json"):
                binary = item.with_suffix("").with_suffix(".mesh.bin")
                if binary.is_file():
                    size += binary.stat().st_size
            entries.append((st.st_mtime_ns, size, item))
            total += size
        if len(entries) <= max_files and total <= max_bytes:
            return
        entries.sort(key=lambda row: row[0])
        remaining_count = len(entries)
        for _mtime, size, item in entries:
            if remaining_count <= 1 or (remaining_count <= max_files and total <= max_bytes):
                break
            try:
                if item.name.endswith(".meta.json"):
                    item.with_suffix("").with_suffix(".mesh.bin").unlink(missing_ok=True)
                item.unlink(missing_ok=True)
                total = max(0, total - size)
                remaining_count -= 1
            except OSError:
                continue
    except OSError:
        pass


def _write_cached_result(
    cad_dir: Path, document_id: str, document: dict, result: dict, revision: int | None = None,
) -> None:
    pending = None
    try:
        target = _cache_file(cad_dir, document_id, document, revision)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent, prefix=".cache-", suffix=".tmp", delete=False,
        ) as stream:
            pending = Path(stream.name)
            stream.write(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")))
            stream.flush()
        os.replace(pending, target)
        _prune_cache_dir(target.parent)
    except (OSError, ValueError, TypeError):
        pass
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def write_live_status(workspace: Path | str, payload: dict) -> None:
    """Atomically persist transient live modeling status for real-time Studio updates."""
    pending = None
    try:
        cad_dir = Path(workspace).absolute() / ".particraft" / "cad"
        cad_dir.mkdir(parents=True, exist_ok=True)
        target = cad_dir / "live-status.json"
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=cad_dir, prefix=".live-", suffix=".tmp", delete=False,
        ) as stream:
            pending = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.flush()
        os.replace(pending, target)
    except (OSError, ValueError, TypeError):
        pass
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def _acquire_live_lock(lock_file):
    try:
        lock_file.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
    except OSError:
        pass


def _live_task(root):
    base = root / ".particraft" / "python"
    pointer = json.loads((base / "current.json").read_bytes())
    task_id = pointer.get("task_id") if isinstance(pointer, dict) else None
    if not isinstance(task_id, str) or not task_id or Path(task_id).name != task_id or task_id == "..":
        return None
    directory = base / "tasks" / task_id
    path = directory / "task.json"
    if path.resolve() != path:
        return None
    task = json.loads(path.read_bytes())
    if not isinstance(task, dict) or task.get("task_id") != task_id or task.get("created_at") is None:
        return None
    return directory, task


def append_live_step(
    workspace: Path | str,
    label: str,
    *,
    status: str = "completed",
    title: str | None = None,
    document_id: str | None = None,
    revision: int | None = None,
    reset: bool = False,
) -> dict:
    """Append or update a human-readable modeling step in live-status.json."""
    root = Path(workspace).absolute()
    cad_dir = root / ".particraft" / "cad"
    cad_dir.mkdir(parents=True, exist_ok=True)
    lock_path = cad_dir / "live-status.lock"
    live_file = cad_dir / "live-status.json"
    with lock_path.open("a+b") as lock_stream:
        _acquire_live_lock(lock_stream)
        current: dict = {}
        if not reset:
            try:
                loaded = json.loads(live_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    current = loaded
            except (OSError, ValueError):
                current = {}
        identity = {}
        task_dir = os.environ.get("PARTICRAFT_PYTHON_TASK_DIR")
        if task_dir:
            try:
                active = _live_task(root)
            except (OSError, ValueError):
                return current
            if active is None or active[0] != Path(task_dir).absolute():
                return current
            task = active[1]
            if task.get("script_pid") != os.getpid() or task.get("status") not in ("running", "queued"):
                return current
            identity = {"task_id": task["task_id"], "task_created_at": task["created_at"]}
        if any(current.get(k) != identity.get(k) for k in ("task_id", "task_created_at")):
            current = {}
        steps = list(current.get("steps", [])) if isinstance(current.get("steps"), list) else []
        now = datetime.now(timezone.utc).isoformat()
        cleaned_label = label.strip() if isinstance(label, str) and label.strip() else "更新三维几何"
        for prev in steps:
            if isinstance(prev, dict) and prev.get("status") == "running":
                prev["status"] = "completed"
        entry: dict = {
            "id": f"step-{len(steps) + 1}",
            "label": cleaned_label,
            "status": status,
            "timestamp": now,
        }
        if document_id is not None:
            entry["document_id"] = document_id
        if revision is not None:
            entry["revision"] = revision
        steps.append(entry)
        payload: dict = {
            **identity,
            "status": status,
            "title": title or current.get("title") or "三维几何建模",
            "updated_at": now,
            "steps": steps[-24:],
        }
        if status == "running":
            payload["owner_pid"] = os.getpid()
        if document_id is not None or current.get("document_id"):
            payload["document_id"] = document_id or current.get("document_id")
        if revision is not None or current.get("revision"):
            payload["revision"] = revision if revision is not None else current.get("revision")
        write_live_status(root, payload)
        return payload


def _mark_live_interrupted(live: dict) -> dict:
    updated_steps = []
    for item in live.get("steps") or []:
        if isinstance(item, dict) and item.get("status") == "running":
            updated_steps.append({**item, "status": "interrupted"})
        else:
            updated_steps.append(item)
    return {**live, "status": "interrupted", "stale": True, "steps": updated_steps}


def read_live_status(workspace: Path) -> dict | None:
    live_file = workspace / ".particraft" / "cad" / "live-status.json"
    live: dict | None = None
    try:
        loaded = json.loads(live_file.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            live = loaded
    except (OSError, ValueError):
        live = None

    if live is not None and live.get("status") == "running":
        owner_pid = live.get("owner_pid")
        if type(owner_pid) is int and owner_pid > 0 and not _pid_is_alive(owner_pid):
            live = _mark_live_interrupted(live)

    try:
        active = _live_task(workspace)
        if active:
            task_dir, task = active
            identity = {"task_id": task["task_id"], "task_created_at": task["created_at"]}
            linked = live is not None and all(live.get(k) == value for k, value in identity.items())
            task_status = task.get("status")
            if task_status in ("completed", "failed", "cancelled") and linked:
                steps = [
                    {**step, "status": task_status}
                    if isinstance(step, dict) and step.get("status") in ("running", "interrupted") else step
                    for step in live.get("steps") or []
                ]
                live = {**live, "status": task_status, "steps": steps}
                live.pop("stale", None)
                live.pop("owner_pid", None)
            elif task_status in ("queued", "running"):
                if not linked:
                    if live and not live.get("task_id") and live.get("status") == "running":
                        return live
                    live = None
                worker_info = task.get("_worker") if isinstance(task.get("_worker"), dict) else {}
                task_pid = worker_info.get("pid") if type(worker_info.get("pid")) is int else task.get("pid")
                task_alive = True
                if type(task_pid) is int and task_pid > 0:
                    task_alive = _pid_is_alive(task_pid)
                if not task_alive:
                    if live is not None and live.get("status") == "running":
                        live = _mark_live_interrupted(live)
                else:
                    stdout_lines: list[str] = []
                    stdout_path = task_dir / "stdout.log"
                    if stdout_path.is_file():
                        raw = stdout_path.read_text(encoding="utf-8", errors="replace").splitlines()
                        stdout_lines = [line.strip() for line in raw if line.strip()][-4:]
                    if live is None:
                        live = {
                            "status": "running",
                            **identity,
                            "title": "正在运行几何建模脚本…",
                            "updated_at": task.get("started_at") or task.get("created_at") or "",
                            "steps": [],
                        }
                    else:
                        live = {**live, "status": "running"}
                    if type(task_pid) is int and task_pid > 0:
                        live["owner_pid"] = task_pid
                    if stdout_lines:
                        live["stdout_lines"] = stdout_lines
    except (OSError, ValueError):
        pass
    return live


def read_view_request(workspace: Path) -> dict | None:
    view_file = workspace / ".particraft" / "precision-cad" / "view-request.json"
    try:
        loaded = json.loads(view_file.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("nonce"), str) and loaded["nonce"]:
            return loaded
    except (OSError, ValueError):
        pass
    return None


def _current_selection(state: dict) -> dict | None:
    selection = state.get("selection")
    if selection is not None:
        document = state["documents"].get(selection["document_id"])
        if document and document["head"] == selection["expected_revision"]:
            return selection
    return None


def _select(path: Path, state: dict, request: dict) -> dict:
    document_id = _identifier(request.get("document_id"), "document_id")
    document = _find_document(state, document_id)
    revision = _check_revision(document, request.get("expected_revision"))
    face_ids = (
        document.get("face_ids", [])
        if document.get("model_type") in (FEATURE_MODEL_TYPE, SURFACE_MESH_MODEL_TYPE)
        else FACE_IDS
    )
    face_id = request.get("face_id")
    if "face_id" not in request or (
        face_id is not None and (not isinstance(face_id, str) or face_id not in face_ids)
    ):
        raise CadError("invalid_parameter", "face_id must identify an existing face or be null.")
    if face_id is None:
        current = _current_selection(state)
        if current is not None and current["document_id"] != document_id:
            raise CadError("selection_conflict", "The current selection belongs to another document.")
        selection = None
    else:
        selection = {"document_id": document_id, "expected_revision": revision, "face_id": face_id}
    if selection != state.get("selection"):
        state["selection"] = selection
        save_state(path, state)
    return {"selection": selection}


def _execute(workspace: Path, request: dict, allow_embedded_brep: bool) -> dict:
    if not isinstance(request, dict):
        raise CadError("invalid_request", "A CAD request must be a JSON object.")
    action = request.get("action")
    if action not in ACTIONS:
        raise CadError("unsupported_action", "The CAD action is unsupported.")
    kernel = _load_kernel() if action in ("capabilities", *MUTATION_ACTIONS) else None
    if action == "capabilities":
        profiles = ["rectangle", "circle", "polygon"]
        constraints = []
        if find_spec("numpy") is not None and find_spec("scipy") is not None:
            profiles.append("constrained")
            constraints = list(CONSTRAINT_TYPES)
        return {
            "schema_version": SCHEMA_VERSION, "unit": "mm", "actions": list(ACTIONS),
            "model_types": [MODEL_TYPE, FEATURE_MODEL_TYPE], "editable_face_ids": [EDITABLE_FACE_ID],
            "move_face_support": {
                "rectangular_through_hole_plate": "top",
                "feature_model": "selected_planar_face_of_one_solid",
            },
            "feature_kinds": list(kernel[1].PUBLIC_FEATURE_KINDS),
            "sketch_profiles": profiles, "constraint_types": constraints,
        }

    with locked_state(workspace) as (path, state):
        if action in ("list_documents", "workspace_state"):
            result = {"documents": [
                _document_info(document_id, document)
                for document_id, document in state["documents"].items()
            ]}
            if action == "workspace_state":
                from .preprocess import published_datasets

                result["selection"] = _current_selection(state)
                result["datasets"] = published_datasets(workspace, state["documents"])
                result["view_request"] = read_view_request(workspace)
                selected = (result["view_request"] or {}).get("manifest_path")
                if selected and not any(item.get("manifest_path") == selected for item in result["datasets"]):
                    result["view_request"] = None
                live = read_live_status(workspace)
                if live is not None:
                    result["live_status"] = live
            return result
        if action == "get_selection":
            return {"selection": _current_selection(state)}
        if action == "select_face":
            return _select(path, state, request)
        if action == "get_document":
            document_id = _identifier(request.get("document_id"), "document_id")
            document = _find_document(state, document_id)
            raw_rev = request.get("revision")
            if raw_rev is not None:
                if type(raw_rev) is not int or str(raw_rev) not in document["revisions"]:
                    raise CadError("invalid_parameter", "Requested revision does not exist in this document.")
            binary_enabled = binary_doc_enabled()
            binary = request.get("_binary_worker") is _BINARY_WORKER and binary_enabled
            include_mesh_false = request.get("include_mesh") is False
            compact = include_mesh_false or binary
            target = _cache_file(path.parent, document_id, document, raw_rev)
            if compact and binary_enabled:
                try:
                    meta = json.loads(target.with_suffix(".meta.json").read_bytes())
                    if meta["format_version"] == 2 and meta["document"] == _document_info(document_id, document, raw_rev):
                        expected = meta.pop("mesh_sha256")
                        if not binary:
                            return _document_view(meta)
                        payload = target.with_suffix(".mesh.bin").read_bytes()
                        if hashlib.sha256(payload).hexdigest() == expected:
                            return _document_view(meta, payload)
                except (OSError, ValueError, TypeError, KeyError):
                    pass
            result = _read_cached_result(path.parent, document_id, document, raw_rev)
            if result is not None and document.get("model_type") == SURFACE_MESH_MODEL_TYPE:
                result = {**result, "document": _document_info(document_id, document, raw_rev)}
            if result is None:
                if document.get("model_type") == SURFACE_MESH_MODEL_TYPE:
                    result = _surface_mesh_result(workspace, document_id, document, raw_rev)
                else:
                    result = _result(_load_kernel(), document_id, document, raw_rev, workspace=workspace)
                _write_cached_result(path.parent, document_id, document, result, raw_rev)
            if compact:
                if not binary_enabled:
                    _validate_mesh(result)
                    meta = {k: v for k, v in result.items() if k != "mesh"}
                    meta["face_ids"] = sorted(set(result["mesh"].get("face_ids") or ()))
                    return meta
                meta, payload = _mesh_packet(result)
                try:
                    _save_packet(target, meta, payload)
                except OSError:
                    pass
                return _document_view(meta, payload if binary else None)
            return result
        return _modify(path, state, action, request, kernel, allow_embedded_brep)


def ensure_document_export_stem(
    workspace: Path | str,
    document_id: str,
    revision: int,
    *,
    alias_name: str | None = None,
) -> str:
    """Read or allocate the persisted per-document semantic export_stem inside locked_state."""
    document_id = _identifier(document_id, "document_id")
    root = Path(workspace).absolute()
    with locked_state(root) as (path, state):
        document = _find_document(state, document_id)
        if type(revision) is not int or str(revision) not in document["revisions"]:
            raise CadError("invalid_parameter", "Requested revision does not exist in this document.")
        stem, changed = allocate_export_stem(
            state, document_id, document, revision, root, alias_name=alias_name,
        )
        if changed:
            save_state(path, state)
        return stem


def document_snapshot(
    workspace: Path | str, document_id: str, expected_revision: int | None = None,
    allow_surface_mesh: bool = False, *, revision: int | None = None,
):
    """Read a committed revision. Rigid asset preparation can also use a stored mesh without a BRep."""
    geometry, model = _load_kernel()
    document_id = _identifier(document_id, "document_id")
    with locked_state(Path(workspace).absolute()) as (_, state):
        document = _find_document(state, document_id)
        if expected_revision is not None:
            _check_revision(document, expected_revision)
        if revision is not None and (type(revision) is not int or str(revision) not in document["revisions"]):
            raise CadError("invalid_parameter", "Requested revision does not exist in this document.")
        info = _document_info(document_id, document, revision)
        parameters = document["revisions"][str(info["revision"])]
        if info["model_type"] == SURFACE_MESH_MODEL_TYPE:
            if allow_surface_mesh:
                return info, None, {}
            raise CadError("unsupported_operation", "Imported triangle surface meshes are stored as NPZ surfaces, not B-Rep solids.")
        if info["model_type"] == FEATURE_MODEL_TYPE:
            compiled = model.compile_model(
                _with_imported_data(document, parameters["features"]), parameters.get("variables"), replay=True,
                profile_cache=_profile_cache(Path(workspace)),
            )
            info["leaf_shape_ids"] = list(compiled.leaf_shape_ids)
            from .assembly_particles import _solids
            info["solid_names"] = [name for name, shape in compiled.instances for _ in _solids(shape)]
            return info, compiled.shape, compiled.shapes
        return info, geometry.build_plate(Plate.from_parameters(parameters)), {}


def document_shape(workspace: Path | str, document_id: str, expected_revision: int | None = None):
    """Return a snapshot identity and exact shape from one committed revision."""
    info, shape, _ = document_snapshot(workspace, document_id, expected_revision)
    return info, shape


def dispatch(workspace: Path | str, request: dict, *, allow_embedded_brep: bool = False) -> dict:
    try:
        return {"ok": True, "result": _execute(Path(workspace).absolute(), request, allow_embedded_brep)}
    except CadError as error:
        detail = {"code": error.code, "message": str(error)}
        if error.details is not None:
            detail["details"] = error.details
        return {"ok": False, "error": detail}
    except OSError:
        return {
            "ok": False,
            "error": {"code": "storage_error", "message": "The CAD workspace could not be read or written."},
        }
