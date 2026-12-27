"""Regression tests for v1.8.4 solver-mcp fixes (Rows 4, 5, 11)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from tianix_solver_mcp import integration_tools, native_geometry, precision_cad


def test_long_windows_path_atomic_json_and_short_cache_run_dir(tmp_path: Path):
    # Create a path exceeding 265 characters on Windows to verify \\?\ handling
    deep_dir = tmp_path
    for idx in range(6):
        deep_dir = deep_dir / f"portable-mount-segment-{idx:02d}-abcdefghij1234567890"
    target = deep_dir / "catalog-extremely-long-leaf-filename-verification.json"
    assert len(str(target)) > 265

    payload = {"ok": True, "job_id": "job-" + "b" * 32, "frames": [1, 2, 3]}
    native_geometry.atomic_json(target, payload)
    loaded = native_geometry.read_json(target)
    assert loaded == payload

    # Verify _resolve_cache_run_dir uses compact .particraft/cs/<16hex> for new materializations
    cache_dir = precision_cad._resolve_cache_run_dir(tmp_path, "job-" + "c" * 32, "d" * 64)
    assert cache_dir.parent.name == "cs"
    assert len(cache_dir.name) == 16

    # Verify legacy .particraft/contact-sources/<job>-<rev16> is still honored if present
    legacy_dir = tmp_path / ".particraft" / "contact-sources" / ("job-" + "e" * 32 + "-" + "f" * 16)
    legacy_dir.mkdir(parents=True)
    assert precision_cad._resolve_cache_run_dir(tmp_path, "job-" + "e" * 32, "f" * 64) == legacy_dir


def test_ensure_workspace_job_results_materializes_bound_job_for_sidebar_restore(tmp_path: Path, monkeypatch):
    job_id = "job-" + "1" * 32
    revision = "2" * 64
    snap_src = tmp_path / "mock_snap" / "water_state.npz"
    snap_src.parent.mkdir(parents=True)
    np.savez(
        snap_src,
        time_s=np.float64(0.05),
        coordinates=np.array([[0.0, 0.0, 0.0], [0.1, 0.0, 0.0]], dtype=np.float32),
        velocity=np.array([[1.0, 0.0, 0.0], [1.0, 0.0, 0.0]], dtype=np.float32),
    )
    import hashlib

    sha = hashlib.sha256(snap_src.read_bytes()).hexdigest()

    class FakeClient:
        def results(self, jid):
            assert jid == job_id
            return {
                "job_id": job_id,
                "revision": revision,
                "complete": True,
                "datasets": [
                    {
                        "id": "water",
                        "fields": [{"id": "position", "association": {"spatial": True}}],
                        "sample_index": {
                            "count": 1,
                            "inline": [
                                {
                                    "id": "step-000005",
                                    "coordinates": {"time": 0.05},
                                    "field_ids": ["position", "velocity"],
                                    "representations": [
                                        {
                                            "format_id": "mpm.unified.snapshot.npz",
                                            "lossy": False,
                                            "artifact": {"artifact_id": "art-w0", "sha256": sha},
                                        }
                                    ],
                                }
                            ],
                        },
                    }
                ],
                "artifacts": [
                    {"artifact_id": "art-w0", "sha256": sha, "display_name": "output/snapshots/step-000005/water_state.npz"}
                ],
            }

        def local_artifact_location(self, ref):
            return snap_src if ref.get("artifact_id") == "art-w0" else None

    ws_root = tmp_path / "project"
    (ws_root / ".mpm-studio").mkdir(parents=True)
    (ws_root / ".mpm-studio" / "state.json").write_text(json.dumps({"job_id": job_id}), encoding="utf-8")
    integration_tools._save(ws_root, {"workspace_id": "ws-1", "job_id": job_id, "jobs": {job_id: {"title": "Dam Break"}}})

    monkeypatch.setattr(
        integration_tools,
        "_result_context",
        lambda root_p, arg: (FakeClient(), integration_tools._load(root_p), job_id, None),
    )

    ensured = precision_cad.ensure_workspace_job_results(ws_root)
    assert ensured is not None
    assert ensured["materialized"] is True
    assert ensured["job_id"] == job_id
    assert Path(ensured["series_path"]).is_file()

    # Second call sees cached series and avoids redundant materialization
    second = precision_cad.ensure_workspace_job_results(ws_root)
    assert second is not None
    assert second["materialized"] is False


def test_complete_in_turn_continuation_marks_waiting_intent_completed(tmp_path: Path):
    job_id = "job-" + "9" * 32
    state = {"jobs": {job_id: {"status": "succeeded"}}}
    cont_dir = tmp_path / ".particraft" / "continuations"
    cont_dir.mkdir(parents=True)
    cont_file = cont_dir / f"{job_id}.json"
    cont_file.write_text(json.dumps({"id": "c1", "job_id": job_id, "state": "waiting"}), encoding="utf-8")

    integration_tools._complete_in_turn_continuation(tmp_path, state, job_id)
    updated = json.loads(cont_file.read_text(encoding="utf-8"))
    assert updated["state"] == "completed"
    assert updated["completed_in_turn"] is True
