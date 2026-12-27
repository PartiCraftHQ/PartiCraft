"""Optional CAD identity for verified, current solver preview surfaces."""
from collections import Counter
from hashlib import file_digest, sha256
import json
from pathlib import Path
from uuid import UUID

from .storage import _storage_directory, save_state


def _digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def pin_rigid_receipt(root, operation, receipt):
    # Inputs are editable. Keep the export digest in the private CAD store,
    # outside the bundle that can be supplied to register_solver_asset.
    save_state(_storage_directory(root) / f"rigid-{operation}.json", {"sha256": _digest(receipt)})


def _local(path, root):
    if not path.is_relative_to(root) or path.resolve(strict=True) != path:
        raise ValueError("Not a project file")
    return path


def _read(path, root):
    return json.loads(_local(path, root).read_bytes())


def _source(root, asset, location, documents):
    mesh = _local(Path(location["path"]), root)
    if (mesh.parent.parent != root / "inputs" or mesh.name != "rigid_surface.npz"
            or not mesh.parent.name.startswith("cad-assets-")
            or location["role"] != asset["role"] or location["sha256"] != asset["sha256"]):
        return None
    operation = UUID(mesh.parent.name.removeprefix("cad-assets-"))
    pin = _read(root / ".particraft" / "cad" / f"rigid-{operation}.json", root)
    raw = _local(mesh.with_name("receipt.json"), root).read_bytes()
    if sha256(raw).hexdigest() != pin["sha256"]:
        return None
    result = json.loads(raw)["result"]
    if (result["role"] != "rigid" or result["representation"] != "rigid_surface_npz"
            or result["asset_path"] != mesh.relative_to(root).as_posix()
            or result["sha256"] != asset["sha256"] or _digest(mesh) != asset["sha256"]):
        return None
    src = result["source"]
    doc_id, revision, ids = src["document_id"], src["revision"], src["feature_ids"]
    doc = documents[doc_id]
    if (src["provider"] != "particraft" or type(revision) is not int or not 0 <= revision < 2**53
            or type(doc["head"]) is not int or doc["head"] != revision
            or not isinstance(ids, list) or not ids or not all(isinstance(x, str) and x.strip() for x in ids)
            or len(set(ids)) != len(ids)):
        return None
    features = Counter(f["id"] for f in doc["revisions"][str(revision)]["features"])
    if all(features[fid] == 1 for fid in ids):
        return dict(document_id=doc_id, revision=revision, feature_ids=ids)
    return None


def _verified_sources(root, path, manifest):
    source = manifest["source"]
    vid = source["validation_id"]
    integration = root / ".solver-integration"
    state = _read(integration / "state.json", root)
    record = state["validations"][vid]
    frozen = record["frozen_input"]
    view = _read(integration / "input-previews" / (sha256(vid.encode()).hexdigest() + ".json"), root)
    if (not vid or source["kind"] != "solver_input" or state["validation_id"] != vid
            or frozen["validation_id"] != vid or view["validation_id"] != vid
            or _local(root / view["manifest_path"], root) != path
            or _digest(path) != view["manifest_sha256"]):
        return {}
    document = _read(Path(record["input_path"]), root)["document"]
    canonical = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if sha256(canonical.encode()).hexdigest() != frozen["document_sha256"] or document["assets"] != frozen["assets"]:
        return {}
    parameters = document["parameters"]
    if record.get("effective_parameters_path"):
        raw = _local(Path(record["effective_parameters_path"]), root).read_bytes()
        if sha256(raw).hexdigest() != frozen["effective_parameters"]["sha256"]:
            return {}
        parameters = json.loads(raw)["parameters"]
    if sha256(json.dumps(parameters, sort_keys=True, ensure_ascii=False).encode()).hexdigest() != source["input_sha256"]:
        return {}
    documents = _read(root / ".particraft" / "cad" / "workspace-v1.json", root)["documents"]
    found = {}
    for index, body in enumerate(parameters["rigids"]):
        # The exporter numbers files by input ordinal even when a mesh is
        # unavailable. Neither user-editable labels nor list positions suffice.
        vertices, faces = f"rigid_{index}_vertices.npy", f"rigid_{index}_triangles.npy"
        matches = [r for r in manifest["rigids"] if r["vertices"] == vertices and r["triangles"] == faces]
        assets = [a for a in frozen["assets"] if "asset:" + a["role"] == body.get("mesh")]
        if len(matches) != 1 or len(assets) != 1 or "geometry" in body:
            continue
        asset = assets[0]
        try:
            src = _source(root, asset, state["asset_sources"][asset["artifact_id"]], documents)
            if src and all(_digest(_local(path.parent / name, root)) == manifest["artifact_identity"][name]["sha256"]
                           for name in (vertices, faces)):
                found[vertices] = src
        except (KeyError, TypeError, ValueError, OSError, RuntimeError):
            continue
    uses = Counter((s["document_id"], fid) for s in found.values() for fid in s["feature_ids"])
    return {name: s for name, s in found.items() if all(uses[s["document_id"], i] == 1 for i in s["feature_ids"])}


def verified_rigid_fields(root, path, manifest):
    """Fail closed for identity while leaving legacy world meshes readable."""
    items = manifest.get("rigids")
    if not isinstance(items, list) or not items:
        return {}
    try:
        sources = _verified_sources(root, path, manifest)
    except (KeyError, TypeError, ValueError, AttributeError, OSError, RuntimeError):
        return {}
    return {name: {"cad_source": src} for name, src in sources.items()}
