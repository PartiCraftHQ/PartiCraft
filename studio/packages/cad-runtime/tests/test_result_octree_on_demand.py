"""HUB-025 WP-H regression tests: on-demand postprocessing octree MPB1, include_grid=False, LRU cache, full VTU MPB1."""
from __future__ import annotations

import json
from pathlib import Path
import struct
import subprocess
import sys

import numpy as np
import pytest

from particraft_cad import result_preview
from particraft_cad.errors import CadError


def _write_water_npz(path: Path, points: list[list[float]], **extra) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pts = np.asarray(points, dtype=np.float64)
    n = len(pts)
    np.savez_compressed(
        path,
        x=pts,
        v=np.zeros((n, 3), dtype=np.float64),
        p=np.zeros(n, dtype=np.float64),
        particle_id=np.arange(n, dtype=np.int64),
        time=np.asarray(0.0, dtype=np.float64),
        step=np.asarray(0, dtype=np.int64),
        **extra,
    )


def test_result_frame_default_omits_grid_and_on_demand_octree_grid_returns_dynamic_amr(tmp_path: Path) -> None:
    imp = tmp_path / "results" / "imported-11111111-1111-4111-8111-111111111111"
    out = imp / "output"
    frames = imp / "frames"
    out.mkdir(parents=True)
    frames.mkdir(parents=True)

    lo_0 = np.array([[ix * 0.5, iy * 0.5, iz * 0.5] for ix in range(2) for iy in range(2) for iz in range(2)], dtype=np.float32)
    sz_0 = np.full((8, 3), 0.5, dtype=np.float32)
    np.savez_compressed(
        out / "static_topology.npz",
        format_version=np.asarray(1, dtype=np.int32),
        grid_kind=np.asarray("octree"),
        grid_axes_x_m=np.array([0.0, 0.5, 1.0], dtype=np.float64),
        grid_axes_y_m=np.array([0.0, 0.5, 1.0], dtype=np.float64),
        grid_axes_z_m=np.array([0.0, 0.5, 1.0], dtype=np.float64),
        octree_leaf_lower_m=lo_0,
        octree_leaf_size_m=sz_0,
        octree_max_level=np.asarray(1, dtype=np.int32),
    )
    _write_water_npz(out / "step-000000" / "water_state.npz", [[0.25, 0.25, 0.25]])

    sub_lo = np.array([[ix * 0.25, iy * 0.25, iz * 0.25] for ix in range(2) for iy in range(2) for iz in range(2)], dtype=np.float32)
    sub_sz = np.full((8, 3), 0.25, dtype=np.float32)
    lo_1 = np.vstack([sub_lo, lo_0[1:]])
    sz_1 = np.vstack([sub_sz, sz_0[1:]])
    _write_water_npz(
        out / "step-000010" / "water_state.npz",
        [[0.125, 0.125, 0.125]],
        octree_leaf_lower_m=lo_1,
        octree_leaf_size_m=sz_1,
        octree_max_level=np.asarray(2, dtype=np.int32),
    )

    rel0 = "results/imported-11111111-1111-4111-8111-111111111111/frames/000000.json"
    rel1 = "results/imported-11111111-1111-4111-8111-111111111111/frames/000001.json"
    (frames / "000000.json").write_text(
        json.dumps({"step": 0, "time": 0.0, "phases": {"water": "output/step-000000/water_state.npz"}}),
        encoding="utf-8",
    )
    (frames / "000001.json").write_text(
        json.dumps({"step": 10, "time": 0.1, "phases": {"water": "output/step-000010/water_state.npz"}}),
        encoding="utf-8",
    )

    # 1. Default load_result_frame_binary(include_grid=False) omits grid edges & static digest from payload
    meta1, payload1 = result_preview.load_result_frame_binary(tmp_path, rel1)
    dom_grid = meta1["computational_domain"]["grid"]
    assert dom_grid["kind"] == "octree"
    assert "edges_binary_view" not in dom_grid
    assert "edges_m" not in dom_grid
    assert dom_grid.get("topology_digest") is None
    assert dom_grid.get("grid_deferred") is True
    _ = payload1

    # 2. On-demand get_result_octree_grid via resident worker returns 100% dynamic AMR leaf_boxes_m
    reqs = (
        json.dumps({"action": "get_result_octree_grid", "source_path": rel0, "binary": True}) + "\n"
        + json.dumps({"action": "get_result_octree_grid", "source_path": rel1, "binary": True}) + "\n"
    ).encode("utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "particraft_cad", str(tmp_path), "--result-worker"],
        input=reqs,
        capture_output=True,
        timeout=20,
        check=True,
    )
    out_bytes = proc.stdout
    cursor = 0
    decoded = []
    for _ in range(2):
        assert out_bytes[cursor : cursor + 4] == b"MPB1"
        mlen, blen = struct.unpack("<II", out_bytes[cursor + 4 : cursor + 12])
        meta = json.loads(out_bytes[cursor + 12 : cursor + 12 + mlen].decode("utf-8"))
        raw = out_bytes[cursor + 12 + mlen : cursor + 12 + mlen + blen]
        cursor += 12 + mlen + blen
        decoded.append((meta, raw))

    g0 = decoded[0][0]["result"]["octree_grid"]
    g1 = decoded[1][0]["result"]["octree_grid"]
    assert g0["leaf_count"] == 8 and g0["max_level"] == 1
    assert g1["leaf_count"] == 15 and g1["max_level"] == 2
    assert g0["topology_digest"] != g1["topology_digest"]
    b1 = np.frombuffer(decoded[1][1], dtype="<f4").reshape(15, 6)
    assert np.allclose(b1[:, :3], lo_1)
    assert np.allclose(b1[:, 3:], sz_1)


def test_legacy_run_domain_cache_bounded_lru_eviction() -> None:
    result_preview._LEGACY_RUN_DOMAIN_CACHE.clear()
    result_preview._LEGACY_RUN_DOMAIN_CACHE_BYTES.clear()
    for i in range(15):
        result_preview._legacy_domain_cache_set(f"run-{i}", ({"idx": i}, None))
    assert len(result_preview._LEGACY_RUN_DOMAIN_CACHE) <= result_preview.LEGACY_RUN_DOMAIN_CACHE_SLOTS
    assert "run-0" not in result_preview._LEGACY_RUN_DOMAIN_CACHE
    assert "run-14" in result_preview._LEGACY_RUN_DOMAIN_CACHE


def test_standalone_vtu_binary_returns_full_12000_points_without_8000_cap(tmp_path: Path, monkeypatch) -> None:
    vtu_path = tmp_path / "results" / "imported-22222222-2222-4222-8222-222222222222" / "frame.vtu"
    vtu_path.parent.mkdir(parents=True)
    vtu_path.write_bytes(b"<VTKFile/>")
    rel = "results/imported-22222222-2222-4222-8222-222222222222/frame.vtu"

    n_pts = 12_000
    pts = np.linspace(0.0, 1.0, n_pts * 3, dtype=np.float64).reshape(n_pts, 3)
    pressure = np.linspace(-5.0, 25.0, n_pts, dtype=np.float64)

    class _FakeErr(Exception):
        pass

    def fake_meta(_src):
        return {
            "count": n_pts,
            "cell_count": 0,
            "point_arrays": {"pressure": {"components": 1, "component_names": []}},
            "cell_arrays": {},
        }

    def fake_read(_src):
        return pts, {"pressure": pressure}

    monkeypatch.setattr(result_preview, "_reader", lambda: (fake_meta, fake_read, _FakeErr))

    meta, raw = result_preview.load_result_frame_binary(tmp_path, rel)
    assert meta["total_points"] == n_pts
    pos_off, pos_len = meta["phases"]["solid"]["binary_views"]["positions"]
    ids_off, ids_len = meta["phases"]["solid"]["binary_views"]["particle_ids"]
    assert pos_len == n_pts * 3
    assert ids_len == n_pts
    decoded_pos = np.frombuffer(raw, dtype="<f4", count=pos_len, offset=pos_off).reshape(n_pts, 3)
    assert np.allclose(decoded_pos, pts.astype(np.float32))

    # Budget guard raises result_too_large cleanly
    with pytest.raises(CadError) as exc_info:
        result_preview.load_result_frame_binary(tmp_path, rel, max_packet_bytes=1024)
    assert exc_info.value.code == "result_too_large"
