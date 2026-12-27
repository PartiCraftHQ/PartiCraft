"""Historical NPZ/state reading remains available without a numerical runtime."""
import json

import numpy as np
import pytest

from tianix_solver_api.legacy_results import LegacyResults, frame_groups


def historical_store(tmp_path, status="completed"):
    state_root = tmp_path / "saved-service"
    run = state_root / "runs" / "saved-job"
    run.mkdir(parents=True)
    state = {
        "jobs": {"saved-job": {"status": status, "run_dir": str(run)}},
        "workspaces": {},
        "files": {},
    }
    state_path = state_root / "state.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    return LegacyResults(state_root), run, state_path


def test_frame_paths_support_solid_particle_results(tmp_path):
    """Preserved from the retired worker-boundary tests using only the reader."""
    frame = tmp_path / "solid_00000000.npz"
    np.savez(frame, x=[[1.0, 2.0, 3.0]], time=0.0)
    assert frame_groups(tmp_path) == [[frame]]


def test_saved_completed_frames_and_artifacts_are_read_without_mutation(tmp_path):
    reader, run, state_path = historical_store(tmp_path)
    for index in range(2):
        np.savez(run / f"water_{index:06d}.npz", x=[[index, 0.0, 0.0]],
                 v=[[3.0, 4.0, 0.0]], pressure=[2.0], time=index * 0.001)
        np.savez(run / f"solid_{index:06d}.npz", x=[[-1.0, 0.0, 0.0]],
                 v=[[0.0, 0.0, 0.0]], time=index * 0.001)
    before = {path: path.read_bytes() for path in run.iterdir()}
    state_before = state_path.read_bytes()
    manifest = reader.results("saved-job")
    assert manifest["frame_count"] == 2
    assert len(manifest["artifacts"]) == 4
    assert manifest["phases"] == ["water", "solid"]
    assert manifest["legacy_read_only"] is True
    assert "pressure" not in [item["key"] for item in manifest["fields"]]
    frame = reader.frame("saved-job", 1, binary=False, limit=0)
    assert frame["total_points"] == 2
    assert frame["time"] == 0.001
    assert {point["phase"] for point in frame["points"]} == {"water", "solid"}
    assert reader.frame("saved-job", 1, limit=0).startswith(b"MPM1")
    assert state_path.read_bytes() == state_before
    assert {path: path.read_bytes() for path in run.iterdir()} == before


def test_old_running_job_is_unknown_and_never_claimed_completed(tmp_path):
    reader, run, state_path = historical_store(tmp_path, "running")
    before = state_path.read_bytes()
    job = reader.detail("saved-job")
    assert job["status"] == "unknown"
    assert job["results_available"] is False
    assert job["legacy_read_only"] is True
    with pytest.raises(ValueError, match="没有已完成"):
        reader.results("saved-job")
    with pytest.raises(ValueError, match="没有已完成"):
        reader.frame("saved-job", 0)
    assert state_path.read_bytes() == before
    assert list(run.iterdir()) == []


def test_historical_artifact_resolution_stays_inside_owned_results(tmp_path):
    reader, run, state_path = historical_store(tmp_path)
    result = run / "压力曲线.csv"
    result.write_text("time,pressure\n0,2\n", encoding="utf-8")
    outside = run.parent / "unrelated.csv"
    outside.write_text("unrelated", encoding="utf-8")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["files"]["outside"] = {"path": str(outside)}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    assert reader.file("result-saved-job-压力曲线.csv") == result.resolve()
    for identity in ("outside", "result-saved-job-../unrelated.csv"):
        with pytest.raises(KeyError):
            reader.file(identity)


def test_saved_manifest_is_preserved_by_read_compatibility(tmp_path):
    reader, run, _ = historical_store(tmp_path)
    saved = {"frames": [{"frame_id": 0, "time": 0.0}], "fields": [],
             "artifacts": [], "summary": {"pressure_max": 2.0}}
    path = run / "manifest.json"
    path.write_text(json.dumps(saved), encoding="utf-8")
    before = path.read_bytes()
    result = reader.results("saved-job")
    assert result == dict(saved, local_directory=str(run.resolve()), legacy_read_only=True)
    assert path.read_bytes() == before
