"""HUB-017 Package A tests: dynamic octree MPM1 frame delivery, static_topology fallback, and <20ms terminal jobs."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
from io import BytesIO
import json
from pathlib import Path
import struct
import threading
import time

import numpy as np

from tianix_compute.protocol_gateway import ProtocolGateway, _octree_topology_digest
from tianix_compute.store import write
from tianix_solver_sdk.integration import SolverIntegrationError


def _make_npz_bytes(**arrays) -> bytes:
    buf = BytesIO()
    np.savez(buf, **arrays)
    return buf.getvalue()


def test_dynamic_octree_mpm1_frames_static_fallback_and_direct_results_domain(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "compute-state"
    root.mkdir()
    gw = ProtocolGateway(root, "http://127.0.0.1:1", "fixture-token")

    job_id = "job-" + "c" * 32
    ws_id = "ws-octree"
    gw.index["workspaces"][ws_id] = {"workspace_id": ws_id, "local_directory": str(tmp_path / "proj")}
    gw.index["jobs"][job_id] = {
        "workspace_id": ws_id,
        "title": "自适应八叉树溃坝",
        "response": {
            "job_id": job_id,
            "workspace_id": ws_id,
            "status": "succeeded",
            "result_revision": "rev-1",
            "solver": {"id": "mpm.unified.implicit", "version": "2.1.0", "build": "b1"},
            "created_at": "2026-12-07T01:00:00Z",
            "completed_at": "2026-12-07T01:02:00Z",
        },
    }
    write(gw.path, gw.index)

    # Initial t=0 octree in static_topology.npz: 1 root leaf [0,0,0] -> [1,1,1] (12 edges => 72 floats)
    lo_static = np.array([[0.0, 0.0, 0.0]], dtype=np.float32)
    sz_static = np.array([[1.0, 1.0, 1.0]], dtype=np.float32)
    ports_fixture = [{"id": "inlet_0", "kind": "inlet", "plane": "x_min", "bounds_m": [0.0, 0.2, 0.2, 0.0, 0.8, 0.8]}]
    static_topo_bytes = _make_npz_bytes(
        format_version=np.asarray(1, dtype=np.int32),
        grid_kind=np.asarray("octree"),
        grid_axes_x_m=np.array([0.0, 1.0], dtype=np.float64),
        grid_axes_y_m=np.array([0.0, 1.0], dtype=np.float64),
        grid_axes_z_m=np.array([0.0, 1.0], dtype=np.float64),
        octree_leaf_lower_m=lo_static,
        octree_leaf_size_m=sz_static,
        octree_max_level=np.asarray(2, dtype=np.int32),
        boundary_ports_json=np.asarray(json.dumps(ports_fixture)),
    )

    # Frame 0 snapshot omits octree_leaf_* (unchanged from t=0 -> must fall back to static_topology.npz)
    snap0_bytes = _make_npz_bytes(
        coordinates=np.array([[0.2, 0.2, 0.2], [0.4, 0.2, 0.2]], dtype=np.float32),
        pressure=np.array([100.0, 200.0], dtype=np.float32),
        time=np.asarray(0.0, dtype=np.float32),
    )

    # Frame 1 snapshot refines into 8 octants of size 0.5 (54 unique edges => 324 floats)
    lo_step1 = np.array(
        [[ix * 0.5, iy * 0.5, iz * 0.5] for ix in (0, 1) for iy in (0, 1) for iz in (0, 1)],
        dtype=np.float32,
    )
    sz_step1 = np.full((8, 3), 0.5, dtype=np.float32)
    snap1_bytes = _make_npz_bytes(
        coordinates=np.array([[0.25, 0.25, 0.25], [0.75, 0.25, 0.25]], dtype=np.float32),
        pressure=np.array([150.0, 250.0], dtype=np.float32),
        octree_leaf_lower_m=lo_step1,
        octree_leaf_size_m=sz_step1,
        octree_max_level=np.asarray(2, dtype=np.int32),
        time=np.asarray(0.05, dtype=np.float32),
    )

    # Frame 2 snapshot refines only octant (0,0,0) into 8 level-2 leaves + 7 level-1 leaves = 15 leaves
    lo_lvl2 = np.array(
        [[ix * 0.25, iy * 0.25, iz * 0.25] for ix in (0, 1) for iy in (0, 1) for iz in (0, 1)],
        dtype=np.float32,
    )
    sz_lvl2 = np.full((8, 3), 0.25, dtype=np.float32)
    lo_step2 = np.vstack([lo_lvl2, lo_step1[1:]])
    sz_step2 = np.vstack([sz_lvl2, sz_step1[1:]])
    snap2_bytes = _make_npz_bytes(
        coordinates=np.array([[0.1, 0.1, 0.1], [0.8, 0.3, 0.2]], dtype=np.float32),
        pressure=np.array([180.0, 260.0], dtype=np.float32),
        octree_leaf_lower_m=lo_step2,
        octree_leaf_size_m=sz_step2,
        octree_max_level=np.asarray(2, dtype=np.int32),
        time=np.asarray(0.10, dtype=np.float32),
    )

    cloud_bytes = json.dumps(
        {
            "format": "mpm.point-cloud.json",
            "version": "1.0.0",
            "dataset_id": "water",
            "sample_id": "s",
            "entity_ids": [0, 1],
            "positions": [[0.2, 0.2, 0.2], [0.4, 0.2, 0.2]],
            "fields": {"water.pressure": [100.0, 200.0]},
            "ranges": {"water.pressure": {"min": 100.0, "max": 200.0}},
        }
    ).encode("utf-8")

    artifacts = {
        "art-static-topo": static_topo_bytes,
        "art-snap-0": snap0_bytes,
        "art-snap-1": snap1_bytes,
        "art-snap-2": snap2_bytes,
        "art-cloud": cloud_bytes,
    }
    sha_of = {k: hashlib.sha256(v).hexdigest() for k, v in artifacts.items()}
    download_counts: dict[str, int] = {}

    manifest = {
        "protocol_version": "1.0.0",
        "job_id": job_id,
        "revision": "rev-1",
        "complete": True,
        "artifacts": [
            {
                "artifact_id": "art-static-topo",
                "display_name": "output/static_topology.npz",
                "role": "static-topology",
                "sha256": sha_of["art-static-topo"],
                "size_bytes": len(static_topo_bytes),
            }
        ],
        "datasets": [
            {
                "id": "water",
                "label": "水相",
                "axes": [{"id": "time", "kind": "time", "label": "时间", "unit": "s"}],
                "fields": [
                    {
                        "id": "water.pressure",
                        "label": "压力",
                        "unit": "Pa",
                        "shape": [],
                        "components": ["scalar"],
                        "association": {"kind": "particle", "spatial": True},
                        "semantics": {"source_key": "pressure"},
                    }
                ],
                "sample_index": {
                    "count": 3,
                    "inline": [
                        {
                            "id": f"frame-{idx}",
                            "coordinates": {"time": idx * 0.05},
                            "topology_revision": f"topo-{idx}",
                            "field_ids": ["water.pressure"],
                            "representations": [
                                {
                                    "format_id": "mpm.unified.snapshot.npz",
                                    "format_version": "1.0.0",
                                    "artifact": {"artifact_id": f"art-snap-{idx}", "sha256": sha_of[f"art-snap-{idx}"]},
                                }
                            ],
                        }
                        for idx in range(3)
                    ],
                },
            }
        ],
    }

    class FakeClient:
        def results(self, _identity: str, revision=None) -> dict:
            return manifest

        def protocol(self) -> dict:
            return {"limits": {"max_preview_entities": 200_000, "max_preview_bytes": 8 * 1024 * 1024}}

        def preview(self, _identity: str, req: dict) -> dict:
            return {
                "dataset_id": req["dataset_id"],
                "sample_id": req["sample_id"],
                "source_count": 2,
                "display_count": 2,
                "size_bytes": len(cloud_bytes),
                "reduction": {"method": "none", "range_scope": "full"},
                "representation": {
                    "format_id": "mpm.point-cloud.json",
                    "format_version": "1.0.0",
                    "artifact": {"artifact_id": "art-cloud", "sha256": sha_of["art-cloud"]},
                },
            }

        def artifact_content(self, artifact_id: str, expected_sha256: str | None = None) -> bytes:
            download_counts[artifact_id] = download_counts.get(artifact_id, 0) + 1
            data = artifacts[artifact_id]
            assert expected_sha256 is None or hashlib.sha256(data).hexdigest() == expected_sha256
            return data

    monkeypatch.setattr(gw, "client", lambda workspace="", **kw: FakeClient())

    # 1. Calling results() directly WITHOUT calling detail() first still returns full computational_domain!
    assert gw.index["jobs"][job_id].get("input_summary") is None
    res_doc = gw.results(job_id)
    init_dom = res_doc["computational_domain"]
    assert init_dom is not None
    assert init_dom["bounds_m"] == [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]
    assert init_dom["boundary_ports"] == ports_fixture
    assert init_dom["outlet_planes"] == []
    assert init_dom["grid"]["kind"] == "octree"
    assert init_dom["grid"]["cells"] == [1, 1, 1]
    assert init_dom["grid"]["leaf_count"] == 1
    assert init_dom["grid"]["max_level"] == 2
    assert init_dom["grid"]["topology_digest"] == _octree_topology_digest(lo_static, sz_static)
    assert "edges_m" not in init_dom["grid"]

    # 2. Default frame(include_grid=False) does NOT probe per-frame NPZs or inline grid edges
    def decode_mpm1(buf: bytes) -> tuple[dict, np.ndarray]:
        assert buf[:4] == b"MPM1"
        hdr_size = struct.unpack("<I", buf[4:8])[0]
        assert hdr_size <= 65536 and hdr_size % 4 == 0
        hdr = json.loads(buf[8 : 8 + hdr_size].decode("utf-8"))
        n_pts = hdr["count"]
        n_fields = len(hdr["fields"])
        particle_bytes = n_pts * (12 + 4 + 4 * n_fields)
        edge_floats = hdr["grid_edges_floats"]
        assert len(buf) == 8 + hdr_size + particle_bytes + edge_floats * 4
        edges = np.frombuffer(buf, dtype="<f4", count=edge_floats, offset=8 + hdr_size + particle_bytes)
        return hdr, edges

    hdr0_lite, edges0_lite = decode_mpm1(gw.frame(job_id, 0, binary=True))
    assert hdr0_lite["grid_edges_floats"] == 0 and len(edges0_lite) == 0
    assert "edges_m" not in hdr0_lite["computational_domain"]["grid"]

    # Explicit include_grid=True streams dynamic octree edges per frame
    hdr0, edges0 = decode_mpm1(gw.frame(job_id, 0, binary=True, include_grid=True))
    hdr1, edges1 = decode_mpm1(gw.frame(job_id, 1, binary=True, include_grid=True))
    hdr2, edges2 = decode_mpm1(gw.frame(job_id, 2, binary=True, include_grid=True))

    # Header must NEVER inline edges_m array
    for hdr in (hdr0, hdr1, hdr2):
        assert "edges_m" not in hdr["computational_domain"]["grid"]
        assert hdr["computational_domain"]["bounds_m"] == [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]

    # Frame 0 fell back to static_topology.npz (12 edges * 6 = 72 floats)
    assert hdr0["grid_edges_floats"] == 72 and len(edges0) == 72
    assert hdr0["computational_domain"]["grid"]["leaf_count"] == 1
    assert hdr0["computational_domain"]["grid"]["topology_digest"] == _octree_topology_digest(lo_static, sz_static)

    # Frame 1 & Frame 2 have distinct dynamic octree topologies and exact edge float buffers
    assert hdr1["grid_edges_floats"] == 54 * 6 and len(edges1) == 324
    assert hdr1["computational_domain"]["grid"]["leaf_count"] == 8
    assert hdr2["grid_edges_floats"] > hdr1["grid_edges_floats"]
    assert hdr2["computational_domain"]["grid"]["leaf_count"] == 15
    assert hdr1["computational_domain"]["grid"]["topology_digest"] != hdr2["computational_domain"]["grid"]["topology_digest"]
    assert hdr0["computational_domain"]["grid"]["topology_digest"] != hdr1["computational_domain"]["grid"]["topology_digest"]
    assert np.all((edges2 >= 0.0) & (edges2 <= 1.0))

    # Replay frames 0, 1, 2 -> LRU cache hits, zero extra downloads of static_topology or step snapshots!
    before_snaps = {k: download_counts.get(k, 0) for k in ("art-static-topo", "art-snap-0", "art-snap-1", "art-snap-2")}
    for idx in (0, 1, 2):
        gw.frame(job_id, idx, binary=True, include_grid=True)
    after_snaps = {k: download_counts.get(k, 0) for k in ("art-static-topo", "art-snap-0", "art-snap-1", "art-snap-2")}
    assert after_snaps == before_snaps

    # JSON mode (binary=False) never inlines edges_m JSON array
    json_frame1 = gw.frame(job_id, 1, binary=False)
    assert "edges_m" not in json_frame1["computational_domain"]["grid"]


def test_jobs_terminal_240_history_sub_20ms_zero_repeated_iterdir_and_coalescing(tmp_path: Path, monkeypatch) -> None:
    service_root = tmp_path / "service"
    service_root.mkdir()
    legacy_dir = tmp_path / "solver"
    legacy_dir.mkdir()
    ws_storage = tmp_path / "proj" / ".solver-service" / "workspaces"
    for w_idx in range(6):
        (ws_storage / f"ws-{w_idx}").mkdir(parents=True)

    # Write 20 legacy jobs into solver/state.json
    legacy_jobs = {
        f"job-legacy-{i:04d}": {
            "job_id": f"job-legacy-{i:04d}",
            "workspace_id": "ws-old",
            "title": f"历史算例 {i}",
            "status": "completed",
            "created_at": f"2026-10-{(i % 28) + 1:02d}T00:00:00Z",
            "finished_at": f"2026-10-{(i % 28) + 1:02d}T00:10:00Z",
        }
        for i in range(20)
    }
    write(legacy_dir / "state.json", {"workspaces": {"ws-old": {"path": str(tmp_path / "proj")}}, "jobs": legacy_jobs})

    # Populate 230 historical terminal jobs (WITHOUT validation_id, previously causing O(N) workspace iterdir!)
    # plus 2 active jobs whose upstream is slow/offline.
    solver_meta = {"id": "mpm.unified.implicit", "version": "2.1.0", "build": "b1"}
    jobs_index: dict[str, dict] = {}
    for i in range(230):
        jid = f"job-{i:032x}"
        jobs_index[jid] = {
            "workspace_id": "ws-main",
            "title": f"三维边坡流固耦合任务 #{i}",
            "response": {
                "job_id": jid,
                "workspace_id": "ws-main",
                "status": "succeeded",
                "solver": solver_meta,
                "created_at": f"2026-11-{(i % 28) + 1:02d}T12:{i % 60:02d}:00Z",
                "completed_at": f"2026-11-{(i % 28) + 1:02d}T13:{i % 60:02d}:00Z",
            },
        }
    for a_idx in range(2):
        aid = f"job-active-{a_idx:025x}"
        jobs_index[aid] = {
            "workspace_id": "ws-main",
            "title": f"活跃计算 #{a_idx}",
            "response": {
                "job_id": aid,
                "workspace_id": "ws-main",
                "validation_id": "val-active",
                "status": "running",
                "solver": solver_meta,
                "created_at": "2026-12-07T08:00:00Z",
            },
        }

    write(
        service_root / "solver-public-index.json",
        {
            "workspaces": {"ws-main": {"workspace_id": "ws-main", "local_directory": str(tmp_path / "proj" / "conv1")}},
            "validations": {},
            "jobs": jobs_index,
            "descriptors": [],
        },
    )

    gw = ProtocolGateway(service_root, "http://127.0.0.1:9", "unused-token", legacy_root=legacy_dir)

    upstream_calls = []

    class SlowUnreachableClient:
        def job(self, identity: str):
            upstream_calls.append(identity)
            time.sleep(0.15)
            raise SolverIntegrationError(503, {"code": "SERVICE_UNAVAILABLE", "message": "offline", "retryable": True})

    monkeypatch.setattr(gw, "client", lambda workspace="", **kw: SlowUnreachableClient())

    orig_iterdir = Path.iterdir
    ws_iterdir_count = 0

    def tracked_iterdir(self_path: Path):
        nonlocal ws_iterdir_count
        if self_path.name == "workspaces":
            ws_iterdir_count += 1
        return orig_iterdir(self_path)

    monkeypatch.setattr(Path, "iterdir", tracked_iterdir)

    orig_legacy_jobs = gw.legacy.jobs
    legacy_read_count = 0

    def tracked_legacy_jobs():
        nonlocal legacy_read_count
        legacy_read_count += 1
        return orig_legacy_jobs()

    monkeypatch.setattr(gw.legacy, "jobs", tracked_legacy_jobs)

    # First call warms workspace subdirs & legacy state.json cache; zero upstream network wait!
    page1 = gw.jobs({"status": ["terminal"], "limit": ["20"], "offset": ["0"], "archived": ["all"]})
    assert page1["total"] == 250
    assert len(page1["jobs"]) == 20
    assert page1["active_count"] == 2
    assert upstream_calls == []
    assert ws_iterdir_count <= 1
    assert legacy_read_count == 1

    # Subsequent terminal query: < 20ms, 0 iterdir(), 0 legacy state.json reads, 0 upstream HTTP calls!
    ws_iterdir_count = 0
    t0 = time.perf_counter()
    page2 = gw.jobs({"status": ["terminal"], "limit": ["20"], "offset": ["0"], "archived": ["all"]})
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 20.0, f"Expected < 20ms for 250 historical jobs, took {elapsed_ms:.2f}ms"
    assert page2["total"] == 250 and len(page2["jobs"]) == 20
    assert ws_iterdir_count == 0
    assert legacy_read_count == 1
    assert upstream_calls == []

    # Concurrent active queries coalesce via single-flight + 1.5s TTL cache
    active_hits = 0
    hit_lock = threading.Lock()

    class FastActiveClient:
        def job(self, identity: str) -> dict:
            nonlocal active_hits
            time.sleep(0.03)
            with hit_lock:
                active_hits += 1
            return dict(jobs_index[identity]["response"], progress={"fraction": 0.5})

    monkeypatch.setattr(gw, "client", lambda workspace="", **kw: FastActiveClient())
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: gw.jobs({"status": ["active"]}), range(6)))
    assert all(r["active_count"] == 2 for r in results)
    # 2 active jobs refreshed once across all 6 concurrent requests!
    assert active_hits == 2
    # Immediate follow-up within 1.5s hits TTL cache (zero extra upstream hits)
    gw.jobs({"status": ["active"]})
    assert active_hits == 2
