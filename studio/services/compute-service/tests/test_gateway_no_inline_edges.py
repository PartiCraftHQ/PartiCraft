"""HUB-025 WP-H regression tests: zero inline edges_m, dirty index auto-slim, GET /v1/jobs/{id}/grid MPB1 & PCBF v1."""
from __future__ import annotations

import hashlib
from http.server import ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import struct
import threading
from types import SimpleNamespace
from urllib.request import Request, urlopen

import numpy as np

from tianix_compute.protocol_gateway import ProtocolGateway, unpack_pcbf_v1
from tianix_compute.server import handler
from tianix_compute.store import read, write


def _pack_pcbf_v1(header_obj: dict, arrays: list[tuple[str, np.ndarray]]) -> bytes:
    bufs = []
    offset = 0
    raw_chunks = []
    for name, arr in arrays:
        pad = (4 - (offset % 4)) % 4
        if pad:
            raw_chunks.append(b"\x00" * pad)
            offset += pad
        contig = np.ascontiguousarray(arr)
        raw = contig.tobytes()
        bufs.append(
            {
                "name": name,
                "dtype": contig.dtype.str,
                "shape": list(contig.shape),
                "offset": offset,
                "nbytes": len(raw),
            }
        )
        raw_chunks.append(raw)
        offset += len(raw)
    full_header = dict(header_obj, buffers=bufs)
    raw_json = json.dumps(full_header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    pad_len = (16 - ((12 + len(raw_json)) % 16)) % 16
    padded_json = raw_json + (b" " * pad_len)
    return struct.pack("<4sHHI", b"PCBF", 1, 0, len(padded_json)) + padded_json + b"".join(raw_chunks)


def test_startup_strips_dirty_inline_edges_from_index(tmp_path: Path) -> None:
    svc_root = tmp_path / "service"
    svc_root.mkdir()
    dirty_index = {
        "workspaces": {},
        "validations": {},
        "descriptors": [],
        "jobs": {
            "job-dirty-1": {
                "workspace_id": "ws-1",
                "title": "脏索引测试",
                "response": {"job_id": "job-dirty-1", "workspace_id": "ws-1", "status": "succeeded"},
                "input_summary": {
                    "computational_domain": {
                        "grid": {
                            "kind": "octree",
                            "leaf_count": 8,
                            "edges_m": [0.0] * 12000,
                        }
                    }
                },
            }
        },
    }
    write(svc_root / "solver-public-index.json", dirty_index)
    gw = ProtocolGateway(svc_root, "http://127.0.0.1:1", "tok")
    assert "edges_m" not in gw.index["jobs"]["job-dirty-1"]["input_summary"]["computational_domain"]["grid"]
    reloaded = read(svc_root / "solver-public-index.json", {})
    assert "edges_m" not in reloaded["jobs"]["job-dirty-1"]["input_summary"]["computational_domain"]["grid"]


def test_gateway_grid_endpoint_pcbf_and_full_binary_frame(tmp_path: Path, monkeypatch) -> None:
    svc_root = tmp_path / "service"
    svc_root.mkdir()
    job_id = "job-" + "c" * 32

    # Build PCBF v1 octree_topology payload (15 leaves)
    lo = np.array([[i * 0.1, 0.0, 0.0] for i in range(15)], dtype="<f4")
    sz = np.full((15, 3), 0.1, dtype="<f4")
    lvl = np.ones(15, dtype=np.uint8)
    pcbf_oct = _pack_pcbf_v1(
        {
            "format": "mpm.octree-leaves.binary",
            "version": "1.0.0",
            "leaf_count": 15,
            "max_level": 2,
            "domain_bounds_m": [0.0, 0.0, 0.0, 1.5, 0.1, 0.1],
            "topology_digest": "0123456789abcdef",
        },
        [("leaf_lower_m", lo), ("leaf_size_m", sz), ("leaf_level", lvl)],
    )
    oct_sha = hashlib.sha256(pcbf_oct).hexdigest()

    # Build PCBF v1 point cloud payload with 250,000 points (> old 200,000 cap!)
    n_pts = 250_000
    pts = np.zeros((n_pts, 3), dtype="<f4")
    pts[:, 0] = np.linspace(0.0, 1.0, n_pts, dtype="<f4")
    eids = np.arange(n_pts, dtype="<u4")
    pres = np.linspace(1.0, 100.0, n_pts, dtype="<f4")
    pcbf_cloud = _pack_pcbf_v1(
        {
            "format": "mpm.point-cloud.binary",
            "version": "1.0.0",
            "lossy": False,
            "ranges": {"water.pressure": {"min": 1.0, "max": 100.0}},
        },
        [("positions", pts), ("entity_ids", eids), ("water.pressure", pres)],
    )
    cloud_sha = hashlib.sha256(pcbf_cloud).hexdigest()

    # Verify unpack_pcbf_v1 directly
    hdr_chk, arr_chk = unpack_pcbf_v1(pcbf_oct)
    assert hdr_chk["leaf_count"] == 15
    assert np.allclose(arr_chk["leaf_lower_m"], lo)

    manifest = {
        "protocol_version": "1.0.0",
        "job_id": job_id,
        "revision": "r" * 64,
        "complete": True,
        "artifacts": [],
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
                        "data_type": "float32",
                        "shape": [],
                        "components": ["scalar"],
                        "association": {"kind": "particle", "spatial": True, "entity_set": "water"},
                        "semantics": {"source_key": "pressure"},
                    }
                ],
                "sample_index": {
                    "count": 1,
                    "inline": [
                        {
                            "id": "frame-0",
                            "coordinates": {"time": 0.0},
                            "topology_revision": "t" * 64,
                            "field_ids": ["water.pressure"],
                            "representations": [],
                        }
                    ],
                },
            },
            {
                "id": "octree_topology",
                "label": "八叉树拓扑",
                "axes": [{"id": "time", "kind": "time", "label": "时间", "unit": "s"}],
                "fields": [],
                "sample_index": {
                    "count": 1,
                    "inline": [
                        {
                            "id": "oct-0",
                            "coordinates": {"time": 0.0},
                            "field_ids": [],
                            "representations": [],
                        }
                    ],
                },
            },
        ],
    }

    artifacts = {"art-oct-pcbf": pcbf_oct, "art-cloud-pcbf": pcbf_cloud}
    preview_reqs: list[dict] = []

    class FakeClient:
        def protocol(self):
            return {
                "limits": {
                    "max_preview_entities": 200_000,
                    "max_preview_bytes": 8 * 1024 * 1024,
                    "max_binary_preview_entities": 25_000_000,
                    "max_binary_preview_bytes": 536_870_912,
                }
            }

        def results(self, _job_id, revision=None):
            return manifest

        def preview(self, _job_id, req):
            preview_reqs.append(req)
            if req["dataset_id"] == "octree_topology":
                return {
                    "dataset_id": "octree_topology",
                    "sample_id": req["sample_id"],
                    "source_count": 15,
                    "display_count": 15,
                    "size_bytes": len(pcbf_oct),
                    "reduction": {"method": "none", "range_scope": "full"},
                    "representation": {
                        "format_id": "mpm.octree-leaves.binary",
                        "format_version": "1.0.0",
                        "artifact": {"artifact_id": "art-oct-pcbf", "sha256": oct_sha},
                    },
                }
            return {
                "dataset_id": "water",
                "sample_id": req["sample_id"],
                "source_count": n_pts,
                "display_count": n_pts,
                "size_bytes": len(pcbf_cloud),
                "reduction": {"method": "none", "range_scope": "full"},
                "representation": {
                    "format_id": "mpm.point-cloud.binary",
                    "format_version": "1.0.0",
                    "artifact": {"artifact_id": "art-cloud-pcbf", "sha256": cloud_sha},
                },
            }

        def artifact_content(self, artifact_id, expected_sha=None):
            return artifacts[artifact_id]

    gw = ProtocolGateway(svc_root, "http://127.0.0.1:1", "tok")
    gw.index["jobs"][job_id] = {
        "workspace_id": "ws-1",
        "title": "PCBF 测试",
        "response": {"job_id": job_id, "workspace_id": "ws-1", "status": "succeeded"},
    }
    monkeypatch.setattr(gw, "client", lambda workspace="", **kw: FakeClient())

    # 1. results() excludes octree_topology from particle phases & never contains edges_m
    res_doc = gw.results(job_id)
    assert res_doc["phases"] == ["water"]
    assert res_doc["computational_domain"] is None or "edges_m" not in (res_doc["computational_domain"].get("grid") or {})

    # 2. grid() unpacks PCBF octree_topology and emits MPB1 (15, 6) <f4 leaf_boxes
    mpb1_grid = gw.grid(job_id, 0, binary=True)
    assert mpb1_grid[:4] == b"MPB1"
    mlen, blen = struct.unpack("<II", mpb1_grid[4:12])
    gmeta = json.loads(mpb1_grid[12 : 12 + mlen].decode("utf-8"))
    assert gmeta["leaf_count"] == 15
    assert gmeta["max_level"] == 2
    assert gmeta["topology_digest"] == "0123456789abcdef"
    assert blen == 15 * 6 * 4
    boxes = np.frombuffer(mpb1_grid[12 + mlen : 12 + mlen + blen], dtype="<f4").reshape(15, 6)
    assert np.allclose(boxes[:, :3], lo)
    assert np.allclose(boxes[:, 3:], sz)

    # 3. frame(binary=True) negotiates PCBF mpm.point-cloud.binary and delivers all 250,000 points!
    frame_buf = gw.frame(job_id, 0, binary=True)
    assert frame_buf[:4] == b"MPM1"
    hdr_sz = struct.unpack("<I", frame_buf[4:8])[0]
    fhdr = json.loads(frame_buf[8 : 8 + hdr_sz].decode("utf-8"))
    assert fhdr["count"] == n_pts
    assert fhdr["total_points"] == n_pts
    assert fhdr["sampled"] is False
    assert fhdr["grid_edges_floats"] == 0
    water_req = [r for r in preview_reqs if r["dataset_id"] == "water"][0]
    assert water_req["accepted_formats"][0]["id"] == "mpm.point-cloud.binary"
    assert water_req["budget"]["max_entities"] == 25_000_000

    # 4. Verify HTTP route GET /v1/jobs/{job_id}/grid?frame=0&format=binary
    store = SimpleNamespace(root=svc_root, installations=lambda: [])
    orig_init = ProtocolGateway.__init__

    def _patched_gw_cls(*_args, **_kwargs):
        return gw

    monkeypatch.setattr("tianix_compute.server.ProtocolGateway", _patched_gw_cls)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler(store, "test-secret-key-1234", "http://127.0.0.1:1", "tok"))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        req = Request(
            f"http://127.0.0.1:{srv.server_port}/v1/jobs/{job_id}/grid?frame=0&format=binary",
            headers={"Authorization": "Bearer test-secret-key-1234"},
        )
        with urlopen(req, timeout=5) as resp:
            assert resp.headers.get("Content-Type") == "application/octet-stream"
            body = resp.read()
        assert body[:4] == b"MPB1"
        assert body == mpb1_grid
    finally:
        srv.shutdown()
        srv.server_close()
        _ = orig_init


def test_gateway_grid_zero_level_degenerate_orthogonal_preserves_grid_kind(tmp_path: Path, monkeypatch) -> None:
    svc_root = tmp_path / "service"
    svc_root.mkdir()
    job_id = "job-" + "d" * 32

    # Non-uniform orthogonal axes [0.0, 0.2, 1.0] x [0.0, 1.0] x [0.0, 1.0] -> 2 zero-level degenerate leaves
    lo_orth = np.array([[0.0, 0.0, 0.0], [0.2, 0.0, 0.0]], dtype="<f4")
    sz_orth = np.array([[0.2, 1.0, 1.0], [0.8, 1.0, 1.0]], dtype="<f4")
    st_buf = BytesIO()
    np.savez_compressed(
        st_buf,
        format_version=np.asarray(1, dtype=np.int32),
        grid_kind=np.asarray("orthogonal"),
        grid_axes_x_m=np.array([0.0, 0.2, 1.0], dtype=np.float64),
        grid_axes_y_m=np.array([0.0, 1.0], dtype=np.float64),
        grid_axes_z_m=np.array([0.0, 1.0], dtype=np.float64),
        octree_leaf_lower_m=lo_orth,
        octree_leaf_size_m=sz_orth,
        octree_max_level=np.asarray(0, dtype=np.int32),
    )
    st_bytes = st_buf.getvalue()
    st_sha = hashlib.sha256(st_bytes).hexdigest()

    manifest = {
        "protocol_version": "1.0.0",
        "job_id": job_id,
        "revision": "e" * 64,
        "complete": True,
        "artifacts": [
            {
                "artifact_id": "art-static-orth",
                "sha256": st_sha,
                "role": "static-topology",
                "display_name": "output/static_topology.npz",
            }
        ],
        "datasets": [
            {
                "id": "water",
                "label": "水相",
                "axes": [{"id": "time", "kind": "time", "label": "时间", "unit": "s"}],
                "fields": [],
                "sample_index": {
                    "count": 1,
                    "inline": [
                        {
                            "id": "frame-0",
                            "coordinates": {"time": 0.0, "step": 0},
                            "field_ids": [],
                            "representations": [],
                        }
                    ],
                },
            }
        ],
    }

    class FakeOrthClient:
        def protocol(self):
            return {"limits": {"max_preview_entities": 200_000, "max_preview_bytes": 8 * 1024 * 1024}}

        def results(self, _job_id, revision=None):
            return manifest

        def artifact_content(self, artifact_id, expected_sha=None):
            assert artifact_id == "art-static-orth"
            return st_bytes

    gw = ProtocolGateway(svc_root, "http://127.0.0.1:1", "tok")
    gw.index["jobs"][job_id] = {
        "workspace_id": "ws-orth",
        "title": "零层退化正交网格测试",
        "response": {"job_id": job_id, "workspace_id": "ws-orth", "status": "succeeded"},
    }
    monkeypatch.setattr(gw, "client", lambda workspace="", **kw: FakeOrthClient())

    # 1. Artifact-backed static_topology.npz path (cold + cache hit) preserves grid_kind == "orthogonal"
    for _ in range(2):
        mpb1_art = gw.grid(job_id, 0, binary=True)
        assert mpb1_art[:4] == b"MPB1"
        mlen, blen = struct.unpack("<II", mpb1_art[4:12])
        gmeta_art = json.loads(mpb1_art[12 : 12 + mlen].decode("utf-8"))
        assert gmeta_art["grid_kind"] == "orthogonal"
        assert gmeta_art["max_level"] == 0
        assert gmeta_art["leaf_count"] == 2
        assert blen == 2 * 6 * 4
        boxes_art = np.frombuffer(mpb1_art[12 + mlen : 12 + mlen + blen], dtype="<f4").reshape(2, 6)
        assert np.allclose(boxes_art[:, :3], lo_orth)
        assert np.allclose(boxes_art[:, 3:], sz_orth)

    res_doc = gw.results(job_id)
    assert res_doc["computational_domain"]["grid"]["kind"] == "orthogonal"
    assert res_doc["computational_domain"]["grid"]["max_level"] == 0

    # 2. Local output directory static_topology.npz path (Priority 1, cold + cache hit) also preserves "orthogonal"
    local_out = svc_root / "workspaces" / "ws-orth" / "jobs" / job_id / "output"
    local_out.mkdir(parents=True)
    (local_out / "static_topology.npz").write_bytes(st_bytes)
    gw._octree_boxes_cache.clear()
    for _ in range(2):
        g_local = gw.grid(job_id, 0, binary=False)
        assert g_local["grid_kind"] == "orthogonal"
        assert g_local["max_level"] == 0
        assert g_local["leaf_count"] == 2

