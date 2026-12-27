"""HUB-025 WP-H S4 regression tests: deferred dynamic AMR topology_digest and zero-level degenerate grid_kind."""
from __future__ import annotations

import json
from pathlib import Path
import struct
import subprocess
import sys

import numpy as np

from particraft_cad import result_preview


def _write_water_npz(path: Path, points: list[list[float]], *, step: int = 0, time: float = 0.0, **extra) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pts = np.asarray(points, dtype=np.float64)
    n = len(pts)
    np.savez_compressed(
        path,
        x=pts,
        v=np.zeros((n, 3), dtype=np.float64),
        p=np.zeros(n, dtype=np.float64),
        particle_id=np.arange(n, dtype=np.int64),
        time=np.asarray(time, dtype=np.float64),
        step=np.asarray(step, dtype=np.int64),
        **extra,
    )


def _decode_mpb1_stream(buf: bytes, count: int) -> list[tuple[dict, bytes]]:
    cursor = 0
    out: list[tuple[dict, bytes]] = []
    for _ in range(count):
        assert buf[cursor : cursor + 4] == b"MPB1"
        mlen, blen = struct.unpack("<II", buf[cursor + 4 : cursor + 12])
        meta = json.loads(buf[cursor + 12 : cursor + 12 + mlen].decode("utf-8"))
        raw = buf[cursor + 12 + mlen : cursor + 12 + mlen + blen]
        cursor += 12 + mlen + blen
        out.append((meta, raw))
    return out


def test_dynamic_amr_include_grid_false_never_spoofs_static_digest_and_on_demand_grid_returns_2_and_4_leaves(
    tmp_path: Path,
) -> None:
    result_preview._OCTREE_WIREFRAME_CACHE.clear()
    result_preview._OCTREE_LEAF_BOXES_CACHE.clear()
    result_preview._STATIC_TOPOLOGY_CACHE.clear()

    imp = tmp_path / "results" / "imported-aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
    out = imp / "output"
    frames = imp / "frames"
    out.mkdir(parents=True)
    frames.mkdir(parents=True)

    # Static / step-000000 octree topology: 2 leaves splitting [0, 1] x [0, 1] x [0, 1] along X
    lo_0 = np.array([[0.0, 0.0, 0.0], [0.5, 0.0, 0.0]], dtype=np.float32)
    sz_0 = np.array([[0.5, 1.0, 1.0], [0.5, 1.0, 1.0]], dtype=np.float32)
    static_digest = result_preview._octree_topology_digest(lo_0, sz_0)
    np.savez_compressed(
        out / "static_topology.npz",
        format_version=np.asarray(1, dtype=np.int32),
        grid_kind=np.asarray("octree"),
        grid_axes_x_m=np.array([0.0, 0.5, 1.0], dtype=np.float64),
        grid_axes_y_m=np.array([0.0, 1.0], dtype=np.float64),
        grid_axes_z_m=np.array([0.0, 1.0], dtype=np.float64),
        octree_leaf_lower_m=lo_0,
        octree_leaf_size_m=sz_0,
        octree_max_level=np.asarray(1, dtype=np.int32),
    )

    # step-000000: 2 leaves
    _write_water_npz(
        out / "step-000000" / "water_state.npz",
        [[0.25, 0.5, 0.5]],
        step=0,
        time=0.0,
    )

    # step-000001: dynamic AMR refines into 4 leaves
    lo_1 = np.array(
        [
            [0.0, 0.0, 0.0],
            [0.25, 0.0, 0.0],
            [0.5, 0.0, 0.0],
            [0.75, 0.0, 0.0],
        ],
        dtype=np.float32,
    )
    sz_1 = np.array(
        [
            [0.25, 1.0, 1.0],
            [0.25, 1.0, 1.0],
            [0.25, 1.0, 1.0],
            [0.25, 1.0, 1.0],
        ],
        dtype=np.float32,
    )
    step1_digest = result_preview._octree_topology_digest(lo_1, sz_1)
    assert step1_digest != static_digest
    _write_water_npz(
        out / "step-000001" / "water_state.npz",
        [[0.125, 0.5, 0.5]],
        step=1,
        time=0.05,
        octree_leaf_lower_m=lo_1,
        octree_leaf_size_m=sz_1,
        octree_max_level=np.asarray(2, dtype=np.int32),
    )

    rel0 = "results/imported-aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa/frames/000000.json"
    rel1 = "results/imported-aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa/frames/000001.json"
    (frames / "000000.json").write_text(
        json.dumps({"step": 0, "time": 0.0, "phases": {"water": "output/step-000000/water_state.npz"}}),
        encoding="utf-8",
    )
    (frames / "000001.json").write_text(
        json.dumps({"step": 1, "time": 0.05, "phases": {"water": "output/step-000001/water_state.npz"}}),
        encoding="utf-8",
    )

    # 1. Direct & worker get_result_frame(..., include_grid=False) MUST NOT leak static_digest onto step-000001
    frame1_json = result_preview.load_result_frame(tmp_path, rel1, include_grid=False)
    grid1_json = frame1_json["computational_domain"]["grid"]
    assert grid1_json["kind"] == "octree"
    assert grid1_json.get("topology_digest") is None
    assert grid1_json.get("grid_deferred") is True

    reqs = (
        json.dumps({"action": "get_result_frame", "source_path": rel1, "include_grid": False, "binary": True}) + "\n"
        + json.dumps({"action": "get_result_octree_grid", "source_path": rel0}) + "\n"
        + json.dumps({"action": "get_result_octree_grid", "source_path": rel1}) + "\n"
    ).encode("utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "particraft_cad", str(tmp_path), "--result-worker"],
        input=reqs,
        capture_output=True,
        timeout=20,
        check=True,
    )
    packets = _decode_mpb1_stream(proc.stdout, 3)

    worker_frame1 = packets[0][0]["result"]["result_frame"]
    worker_grid1_meta = worker_frame1["computational_domain"]["grid"]
    assert worker_grid1_meta.get("topology_digest") is None
    assert worker_grid1_meta.get("topology_digest") != static_digest
    assert worker_grid1_meta.get("grid_deferred") is True

    # 2. get_result_octree_grid returns 2 leaves for step-000000 and 4 leaves for step-000001 with distinct digests
    g0, raw0 = packets[1][0]["result"]["octree_grid"], packets[1][1]
    g1, raw1 = packets[2][0]["result"]["octree_grid"], packets[2][1]
    assert g0["grid_kind"] == "octree"
    assert g1["grid_kind"] == "octree"
    assert g0["leaf_count"] == 2 and g0["cell_count"] == 2
    assert g1["leaf_count"] == 4 and g1["cell_count"] == 4
    assert g0["topology_digest"] == static_digest
    assert g1["topology_digest"] == step1_digest
    assert g0["topology_digest"] != g1["topology_digest"]

    boxes0 = np.frombuffer(raw0, dtype="<f4").reshape(2, 6)
    boxes1 = np.frombuffer(raw1, dtype="<f4").reshape(4, 6)
    assert np.allclose(boxes0[:, :3], lo_0) and np.allclose(boxes0[:, 3:], sz_0)
    assert np.allclose(boxes1[:, :3], lo_1) and np.allclose(boxes1[:, 3:], sz_1)


def test_zero_level_degenerate_uniform_static_topology_preserves_grid_kind(tmp_path: Path) -> None:
    result_preview._OCTREE_LEAF_BOXES_CACHE.clear()
    result_preview._STATIC_TOPOLOGY_CACHE.clear()

    imp = tmp_path / "results" / "imported-bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
    out = imp / "output"
    frames = imp / "frames"
    out.mkdir(parents=True)
    frames.mkdir(parents=True)

    # Zero-level degenerate uniform grid saved by unified single-kernel solver
    lo_u = np.array([[0.0, 0.0, 0.0], [0.5, 0.0, 0.0]], dtype=np.float32)
    sz_u = np.array([[0.5, 1.0, 1.0], [0.5, 1.0, 1.0]], dtype=np.float32)
    np.savez_compressed(
        out / "static_topology.npz",
        format_version=np.asarray(1, dtype=np.int32),
        grid_kind=np.asarray("uniform"),
        grid_axes_x_m=np.array([0.0, 0.5, 1.0], dtype=np.float64),
        grid_axes_y_m=np.array([0.0, 1.0], dtype=np.float64),
        grid_axes_z_m=np.array([0.0, 1.0], dtype=np.float64),
        octree_leaf_lower_m=lo_u,
        octree_leaf_size_m=sz_u,
        octree_max_level=np.asarray(0, dtype=np.int32),
    )
    _write_water_npz(out / "step-000000" / "water_state.npz", [[0.25, 0.5, 0.5]], step=0, time=0.0)

    rel0 = "results/imported-bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb/frames/000000.json"
    (frames / "000000.json").write_text(
        json.dumps({"step": 0, "time": 0.0, "phases": {"water": "output/step-000000/water_state.npz"}}),
        encoding="utf-8",
    )

    # Send two requests in the same worker session to verify both cold load and LRU cache hit preserve grid_kind
    reqs = (
        json.dumps({"action": "get_result_octree_grid", "source_path": rel0}) + "\n"
        + json.dumps({"action": "get_result_octree_grid", "source_path": rel0}) + "\n"
    ).encode("utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "particraft_cad", str(tmp_path), "--result-worker"],
        input=reqs,
        capture_output=True,
        timeout=20,
        check=True,
    )
    packets = _decode_mpb1_stream(proc.stdout, 2)
    for pkt_meta, pkt_raw in packets:
        g_doc = pkt_meta["result"]["octree_grid"]
        assert g_doc["grid_kind"] == "uniform"
        assert g_doc["max_level"] == 0
        assert g_doc["leaf_count"] == 2
        boxes = np.frombuffer(pkt_raw, dtype="<f4").reshape(2, 6)
        assert np.allclose(boxes[:, :3], lo_u)
        assert np.allclose(boxes[:, 3:], sz_u)

    frame_doc = result_preview.load_result_frame(tmp_path, rel0, include_grid=False)
    assert frame_doc["computational_domain"]["grid"]["kind"] == "uniform"
    assert frame_doc["computational_domain"]["grid"]["max_level"] == 0
