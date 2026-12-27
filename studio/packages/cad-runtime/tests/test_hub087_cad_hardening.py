"""HUB-087 J2 CAD runtime hardening tests: P1-5 live_status PID liveness & PARTICRAFT_CAD_BINARY_DOC=0."""
from __future__ import annotations

from contextlib import nullcontext
import json
import os
import subprocess
import sys
from uuid import uuid4

from particraft_cad import service


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=10)
    return proc.pid


def test_read_live_status_marks_stale_when_owner_pid_exited(tmp_path):
    service.append_live_step(tmp_path, "正在生成特征", status="running", title="CAD 构建")
    alive = service.read_live_status(tmp_path)
    assert alive is not None
    assert alive["status"] == "running"
    assert alive["owner_pid"] == os.getpid()

    dead = _dead_pid()
    live_file = tmp_path / ".particraft" / "cad" / "live-status.json"
    data = json.loads(live_file.read_text(encoding="utf-8"))
    data["owner_pid"] = dead
    live_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    stale = service.read_live_status(tmp_path)
    assert stale is not None
    assert stale["status"] == "interrupted"
    assert stale["stale"] is True
    assert all(step["status"] != "running" for step in stale["steps"])


def test_read_live_status_ignores_dead_python_task_pid(tmp_path):
    dead = _dead_pid()
    tid = "python-" + "e" * 32
    py_dir = tmp_path / ".particraft" / "python"
    task_dir = py_dir / "tasks" / tid
    task_dir.mkdir(parents=True)
    (py_dir / "current.json").write_text(json.dumps({"task_id": tid}), encoding="utf-8")
    (task_dir / "task.json").write_text(
        json.dumps({"task_id": tid, "status": "running", "pid": dead}),
        encoding="utf-8",
    )
    assert service.read_live_status(tmp_path) is None


def test_binary_doc_env_fallback_disables_mpb_packet(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTICRAFT_CAD_BINARY_DOC", "0")
    doc_id = str(uuid4())
    doc = {"head": 1, "revisions": {"1": {}}}
    state = {"documents": {doc_id: doc}}
    monkeypatch.setattr(service, "locked_state", lambda _: nullcontext((tmp_path / "workspace-v1.json", state)))
    result = {
        "document": service._document_info(doc_id, doc, 1),
        "measurements": {},
        "mesh": {
            "vertices": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
            "triangles": [[0, 1, 2]],
            "face_ids": ["top"],
        },
    }
    service._write_cached_result(tmp_path, doc_id, doc, result, 1)

    reply, payload = service.document_packet(tmp_path, {"action": "get_document", "document_id": doc_id, "revision": 1})
    assert reply["ok"] is True
    assert payload == b""
    assert reply["result"]["mesh"] == result["mesh"]
    assert "mesh_binary_views" not in reply["result"]
    assert not list((tmp_path / ".cache").glob("*.mesh.bin"))

    compact = service.dispatch(
        tmp_path,
        {"action": "get_document", "document_id": doc_id, "revision": 1, "include_mesh": False},
    )
    assert compact["ok"] is True
    assert compact["result"]["face_ids"] == ["top"]
    assert "mesh" not in compact["result"]
    assert not list((tmp_path / ".cache").glob("*.meta.json"))
