import json
import struct
import threading
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pytest
from tianix_solver_api.pointcloud import cached_cloud, read_preview, sample_indices, MAX_PREVIEW_POINTS


def unpack(payload):
    assert payload[:4] == b"MPM1"
    length = struct.unpack("<I", payload[4:8])[0]
    header = json.loads(payload[8 : 8 + length])
    return header, 8 + length


def test_full_transport_preserves_every_particle_and_order_across_frames(tmp_path):
    count = 210001
    x = np.zeros((count, 3), dtype=np.float32)
    x[:, 0] = np.arange(count)
    for frame in (0, 1):
        path = tmp_path / f'frame-{frame}.npz'
        np.savez(path, x=x + frame, pressure=np.arange(count), time=float(frame))
        raw = cached_cloud([(path, '', 'x', 1., {'pressure': 'pressure'})], 0)
        header, start = unpack(raw)
        assert header['count'] == header['total_points'] == count
        assert not header['sampled'] and header['sampling'] == 'none'
        assert np.array_equal(np.frombuffer(raw, dtype='<u4', count=count, offset=start+count*12), np.arange(count))
        assert np.array_equal(np.frombuffer(raw, dtype='<f4', count=count*3, offset=start).reshape(-1,3), x+frame)


def test_binary_budget_global_extrema_and_source_identity(tmp_path):
    count = 400003
    x = np.zeros((count, 3), dtype=np.float32)
    x[:, 0] = np.arange(count)
    pressure = np.arange(count, dtype=np.float32) % 90
    pressure[234561] = -777
    pressure[99999] = 999
    path = tmp_path / "frame.npz"
    np.savez(path, x=x, pressure=pressure, time=0.2)
    raw = cached_cloud([(path, "", "x", 1.0, {"pressure": "pressure"})], 1000)
    header, start = unpack(raw)
    assert (
        header["count"] == 1000
        and header["total_points"] == count
        and header["sampled"]
    )
    assert header["field_ranges"]["pressure"] == [-777, 999]
    assert header["bounding_box"] == [[0, 0, 0], [count - 1, 0, 0]]
    positions = np.frombuffer(raw, dtype="<f4", count=3000, offset=start).reshape(-1, 3)
    ids = np.frombuffer(raw, dtype="<u4", count=1000, offset=start + 12000)
    assert np.array_equal(positions, x[ids])
    assert np.array_equal(
        np.frombuffer(raw, dtype="<f4", count=1000, offset=start + 16000), pressure[ids]
    )
    assert cached_cloud([(path, "", "x", 1.0, {"pressure": "pressure"})], 1000) is raw
    assert len(set(sample_indices(10_000_000, 200000))) == 200000
    assert len(sample_indices(10_000_000, 10000000)) == MAX_PREVIEW_POINTS


def test_preview_keeps_units_and_invalid_values_fail(tmp_path):
    path = tmp_path / "frame.npz"
    np.savez(path, positions=[[0.01, 0.02, 0.03]], time=0)
    assert read_preview(path, position_key="positions", scale=100)[
        "positions"
    ].tolist() == [[1, 2, 3]]
    np.savez(path, x=[[0.0, 0.0, 0.0]], pressure=[np.nan])
    with pytest.raises(ValueError, match="无效"):
        read_preview(path, fields={"pressure": "pressure"})


def test_concurrent_identical_reads_singleflight(tmp_path, monkeypatch):
    from tianix_solver_api import pointcloud

    path = tmp_path / "frame.npz"
    np.savez(path, x=[[0.0, 0.0, 0.0]], time=0)
    original = pointcloud.read_preview
    calls = []
    entered = threading.Event()
    release = threading.Event()

    def slow(*args, **kwargs):
        calls.append(1)
        entered.set()
        release.wait(3)
        return original(*args, **kwargs)

    monkeypatch.setattr(pointcloud, "read_preview", slow)
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(cached_cloud, [(path, "", "x", 1.0, {})])
        entered.wait(2)
        b = pool.submit(cached_cloud, [(path, "", "x", 1.0, {})])
        release.set()
        assert a.result() == b.result()
    assert len(calls) == 1
