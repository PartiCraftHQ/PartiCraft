import json
import struct
import subprocess
import sys
from contextlib import nullcontext
from uuid import uuid4

from particraft_cad import service


def test_revision_packet_and_compact_read(tmp_path, monkeypatch):
    doc_id = str(uuid4())
    doc = {"head": 2, "revisions": {"1": {}, "2": {}}}
    state = {"documents": {doc_id: doc}}
    monkeypatch.setattr(service, "locked_state", lambda _: nullcontext((tmp_path / "workspace-v1.json", state)))
    result = {"document": service._document_info(doc_id, doc, 1), "measurements": {},
              "mesh": {"vertices": [[1.123456789, 0, 0], [0, 1, 0], [0, 0, 1]],
                       "triangles": [[0, 1, 2]], "face_ids": ["top"], "instance_ids": ["part"]}}
    service._write_cached_result(tmp_path, doc_id, doc, result, 1)
    request = dict(action="get_document", document_id=doc_id, revision=1)
    reply, payload = service.document_packet(tmp_path, request)
    views = reply["result"]["mesh_binary_views"]
    assert struct.unpack_from("<d", payload)[0] == 1.123456789
    assert struct.unpack_from("<III", payload, views["triangles_u32"]["byte_offset"]) == (0, 1, 2)
    assert views["face_id_table"] == ["top"] and views["instance_id_table"] == ["part"]
    assert service.dispatch(tmp_path, request)["result"] == result
    binary = next((tmp_path / ".cache").glob("*.mesh.bin"))
    binary.write_bytes(b"broken")
    assert service.document_packet(tmp_path, request)[1] == payload
    monkeypatch.setattr(service, "_read_cached_result", lambda *_: 1 / 0)
    compact = service.dispatch(tmp_path, dict(request, include_mesh=False))["result"]
    assert compact["face_ids"] == ["top"] and "mesh" not in compact
    assert compact["document"]["revision"] == 1


def test_read_worker_rejects_edits_and_survives_binary_error(tmp_path):
    requests = [{"action": "create_model"}, {"action": "get_document", "binary_mesh": True},
                {"action": "workspace_state"}]
    run = subprocess.run([sys.executable, "-m", "particraft_cad", str(tmp_path), "--read-worker"],
                         input=b"".join(json.dumps(r).encode() + b"\n" for r in requests),
                         timeout=15, capture_output=True, check=True)
    first, rest = run.stdout.split(b"\n", 1)
    assert json.loads(first)["error"]["code"] == "read_only"
    assert rest[:4] == b"MPB1"
    size, length = struct.unpack_from("<II", rest, 4)
    assert length == 0 and not json.loads(rest[12:12 + size])["ok"]
    assert json.loads(rest[12 + size:])["result"]["documents"] == []


def test_invalid_legacy_mesh_worker(tmp_path):
    from particraft_cad.storage import locked_state, save_state

    doc_id = str(uuid4())
    doc = {"head": 1, "revisions": {"1": {}}}
    with locked_state(tmp_path) as (path, state):
        state["documents"][doc_id] = doc
        save_state(path, state)
    request = dict(action="get_document", document_id=doc_id, revision=1, include_mesh=False)
    requests = [request, dict(request, binary_mesh=True), dict(action="list_documents")]
    for patch in [{}, {"face_ids": ["bad"]}, {"vertices": [[1]], "face_ids": []},
                  {"vertices": [[1e309, 0, 0]], "face_ids": []},
                  {"triangles": [[0, 0, 1]], "face_ids": ["x"]},
                  {"triangles": [[0, False, 0]], "face_ids": ["x"]},
                  {"face_ids": [], "instance_ids": [1]}]:
        mesh = dict(vertices=[[0, 0, 0]], triangles=[])
        mesh.update(patch)
        result = dict(document=service._document_info(doc_id, doc, 1), mesh=mesh)
        service._write_cached_result(path.parent, doc_id, doc, result, 1)
        run = subprocess.run([sys.executable, "-m", "particraft_cad", str(tmp_path), "--read-worker"],
                             input=b"".join(json.dumps(r).encode() + b"\n" for r in requests),
                             timeout=15, capture_output=True, check=True)
        first, rest = run.stdout.split(b"\n", 1)
        assert json.loads(first)["error"]["code"] == "invalid_mesh"
        assert rest[:4] == b"MPB1"
        size, length = struct.unpack_from("<II", rest, 4)
        assert length == 0 and json.loads(rest[12:12 + size])["error"]["code"] == "invalid_mesh"
        assert json.loads(rest[12 + size:])["ok"]
        assert not list(path.parent.glob(".cache/*.mesh.bin"))
        assert not list(path.parent.glob(".cache/*.meta.json"))
