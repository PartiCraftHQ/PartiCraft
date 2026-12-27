"""Synthetic solid with the complete 33-column display catalog."""
import json
import struct

import numpy as np
import pytest

from particraft_cad import result_preview as reader
from particraft_cad.__main__ import result_frame_binary, result_frame, _write_binary_packet


def frame(root, count=256):
    folder = root / "results/imported-test"
    step = folder / "output/snapshots/step-000001"
    step.mkdir(parents=True)
    (folder / "frames").mkdir()
    rng = np.random.default_rng(71)
    np.savez_compressed(step / "solid.npz", coordinates=rng.random((count, 3)),
                        velocity=rng.random((count, 3)), displacement=rng.random((count, 3)),
                        stress=rng.random((count, 6)), strain=rng.random((count, 6)),
                        plastic_strain=rng.random((count, 6)), ep_eq=rng.random(count), volume=rng.random(count),
                        pressure=np.ones((4, 3, 3)))
    np.savez(folder / "output/static_topology.npz", solid_mass=rng.random(count))
    path = folder / "frames/0.json"
    path.write_text(json.dumps({"phases": {"solid": "output/snapshots/step-000001/solid.npz"}}))
    return path.relative_to(root).as_posix()


def test_npz_rejected_before_decoding_or_json_expansion(tmp_path, monkeypatch):
    path = frame(tmp_path)
    monkeypatch.setattr(np, "load", lambda *a, **kw: pytest.fail("read array before budget check"))
    req = dict(source_path=path, max_packet_bytes=8192)
    reply, payload = result_frame_binary(tmp_path, req)
    assert not payload and reply["error"]["code"] == "result_too_large"
    assert result_frame(tmp_path, req)["error"]["code"] == "result_too_large"


def test_project_each_column_exactly_without_decoding_unrelated_members(tmp_path, monkeypatch):
    path = frame(tmp_path)
    header, original = reader.load_result_frame_binary(tmp_path, path)
    full = header["phases"]["solid"]
    # The catalog includes three on-demand scalars omitted from the default packet.
    deferred = {"mass", "volume", "stress_mean"}
    assert {f["key"] for f in full["fields"]} - set(full["ranges"]) == deferred
    assert len(full["fields"]) == 33 and len(original) == 256 * 136
    expected = {}
    with np.load(tmp_path / "results/imported-test/output/snapshots/step-000001/solid.npz") as source:
        expected["volume"] = source["volume"]
        expected["stress_mean"] = source["stress"][:, :3].mean(axis=1)
    with np.load(tmp_path / "results/imported-test/output/static_topology.npz") as source:
        expected["mass"] = source["solid_mass"]
    reads = []
    getter = np.lib.npyio.NpzFile.__getitem__

    def getitem(self, key):
        reads.append(key)
        return getter(self, key)

    monkeypatch.setattr(np.lib.npyio.NpzFile, "__getitem__", getitem)
    for index, field in enumerate(full["fields"]):
        reads.clear()
        key = field["key"]
        req = dict(phase_fields={"solid": key}, max_packet_bytes=10000)
        meta, raw = reader.load_result_frame_binary(tmp_path, path, **req)
        part = meta["phases"]["solid"]
        assert len(raw) == 256 * 20
        assert part["fields"] == full["fields"]
        if key in deferred:
            np.testing.assert_allclose(np.frombuffer(raw, dtype="<f4", offset=256 * 16), expected[key], rtol=1e-6)
            continue
        assert part["ranges"] == {key: full["ranges"][key]}
        start, size = full["binary_views"]["scalars"][key]
        assert raw == original[:256 * 16] + original[start:start + size * 4]
        assert "pressure" not in reads
        if key == "velocity_x":
            assert reads == ["coordinates", "velocity"]
    for field in ("", "not-present"):
        meta, _ = reader.load_result_frame_binary(tmp_path, path, phase_fields={"solid": field})
        assert list(meta["ranges"]) == [full["fields"][0]["key"]]


def test_worker_chunk_bound_and_inclusive_wire_budget(tmp_path):
    path = frame(tmp_path, 92000)
    req = dict(source_path=path, phase_fields={"solid": "velocity_magnitude"})
    reply, chunks = result_frame_binary(tmp_path, req, parts=True)
    assert reply["ok"] and all(isinstance(part, memoryview) for part in chunks)
    writes = []

    class Sink:
        def write(self, data):
            assert len(data) <= 1024 * 1024
            writes.append(bytes(data))

        def flush(self):
            pass

    _write_binary_packet(Sink(), reply, chunks)
    magic, metadata, payload = struct.unpack("<4sII", writes[0])
    assert magic == b"MPB1" and payload == 92000 * 20
    total = 12 + metadata + payload
    assert sum(map(len, writes)) == total
    assert result_frame_binary(tmp_path, dict(req, max_packet_bytes=total))[0]["ok"]
    assert not result_frame_binary(tmp_path, dict(req, max_packet_bytes=total - 1))[0]["ok"]


def test_native_ids_survive_projection_active_mask_and_json(tmp_path):
    source = frame(tmp_path, 4)
    path = tmp_path / "results/imported-test/output/snapshots/step-000001/solid.npz"
    def write(last):
        np.savez(path, coordinates=np.zeros((4, 3)), velocity=np.ones((4, 3)),
                 particle_id=np.array([31, 40, 9, last], dtype=np.int64), active=[1, 0, 1, 1])

    write(2**32 - 1)
    req = dict(source_path=source, phase_fields={"solid": "velocity_x"})
    reply, binary = result_frame_binary(tmp_path, req)
    offset, count = reply["result"]["result_frame"]["phases"]["solid"]["binary_views"]["particle_ids"]
    expected = [31, 9, 2**32 - 1]
    assert np.frombuffer(binary, "<u4", count=count, offset=offset).tolist() == expected
    assert result_frame(tmp_path, req)["result"]["result_frame"]["phases"]["solid"]["particle_ids"] == expected
    write(2**32)
    assert result_frame_binary(tmp_path, req)[0]["error"]["code"] == "unsupported_particle_id"


def test_large_projected_columns_match_native_data_and_legacy_has_no_identity(tmp_path):
    source = frame(tmp_path, 4)
    path = tmp_path / "results/imported-test/output/snapshots/step-000001/solid.npz"
    count = 140_000
    rng = np.random.default_rng(72)
    pos = rng.standard_normal((count, 3), dtype=np.float32)
    velocity = rng.standard_normal((count, 3), dtype=np.float32)
    ids = rng.permutation(count).astype("<i8")
    np.savez_compressed(path, coordinates=pos, velocity=velocity, particle_id=ids, active=np.ones(count))
    req = dict(source_path=source, phase_fields={"solid": "velocity_magnitude"})
    reply, data = result_frame_binary(tmp_path, req)
    meta = reply["result"]["result_frame"]
    assert "job_id" not in meta and "manifest_revision" not in meta
    speed = np.linalg.norm(velocity.astype("f8"), axis=1)
    assert data == pos.astype("<f4").tobytes() + ids.astype("<u4").tobytes() + speed.astype("<f4").tobytes()
    assert meta["bounding_box"] == [pos.min(axis=0).tolist(), pos.max(axis=0).tolist()]
    locked = dict(req, job_id="invented", manifest_revision="invented")
    rejection, data = result_frame_binary(tmp_path, locked)
    assert not data and rejection["error"]["code"] == "frame_identity_mismatch"
    assert result_frame(tmp_path, locked)["error"]["code"] == "frame_identity_mismatch"


def test_magnitude_scratch_is_bounded_and_preserves_float64_order():
    import tracemalloc

    rng = np.random.default_rng(420)
    xyz = rng.normal(size=(260013, 3)).astype("f4")
    x, y, z = xyz.astype("f8").T
    expected = np.sqrt(x * x + y * y + z * z)
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        actual = reader._vector_magnitude(xyz)
        extra = tracemalloc.get_traced_memory()[1] - base - actual.nbytes
    finally:
        if not tracing:
            tracemalloc.stop()
    assert np.array_equal(actual, expected)
    assert extra < 512 * 1024


def test_large_unmasked_columns_reduce_before_join(tmp_path, monkeypatch):
    import threading

    path = frame(tmp_path, 4)
    file = tmp_path / "results/imported-test/output/snapshots/step-000001/solid.npz"
    n = 140001
    rng = np.random.default_rng(77)
    xyz = np.asfortranarray(rng.random((n, 3), dtype=np.float32))
    speed = rng.random((n, 3)).astype(">f8")
    ids = rng.permutation(n).astype(">i8")
    np.savez_compressed(file, coordinates=xyz, velocity=speed, particle_ids=ids)
    reductions = []
    original = reader._coordinate_bounds

    def bounds(array):
        reductions.append(threading.get_ident())
        return original(array)

    monkeypatch.setattr(reader, "_coordinate_bounds", bounds)
    request = dict(source_path=path, phase_fields={"solid": "velocity_y"})
    reply, raw = result_frame_binary(tmp_path, request)
    assert reply["ok"]
    assert raw == xyz.tobytes() + ids.astype("<u4").tobytes() + speed[:, 1].astype("<f4").tobytes()
    assert len(reductions) == 1 and reductions[0] != threading.get_ident()
    monkeypatch.setattr(reader, "_cad_deflate", lambda: None)
    assert result_frame_binary(tmp_path, request) == (reply, raw)

    xyz[0, 2] = np.inf
    ids[0] = -1
    active = np.ones(n, dtype=bool)
    active[0] = False
    np.savez_compressed(file, coordinates=xyz, velocity=speed, particle_ids=ids, active=active)
    reply, raw = result_frame_binary(tmp_path, request)
    assert reply["ok"] and len(raw) == (n - 1) * 20
    assert reductions[-1] == threading.get_ident()
    np.savez_compressed(file, coordinates=xyz, velocity=speed)
    reply, raw = result_frame_binary(tmp_path, request)
    assert not raw and reply["error"]["code"] == "invalid_result"


def test_bundled_decoder_checks_crc_and_releases_mapping(tmp_path, monkeypatch):
    if reader._cad_deflate() is None:
        pytest.skip("CAD runtime codec not installed")
    path = frame(tmp_path, 4)
    file = tmp_path / "results/imported-test/output/snapshots/step-000001/solid.npz"
    xyz = np.arange(300000, dtype=np.float32).reshape(-1, 3)
    np.savez_compressed(file, coordinates=xyz, velocity=xyz, pressure=xyz)
    request = dict(source_path=path, phase_fields={"solid": "velocity_x"})
    calls = []
    inflate = reader._inflate_column

    def observed(lib, mapping, offset, member):
        calls.append(member.filename)
        return inflate(lib, mapping, offset, member)

    monkeypatch.setattr(reader, "_inflate_column", observed)
    good = file.read_bytes()
    damaged = bytearray(good)
    # Corrupt the central directory CRC without altering the preflight header.
    damaged[good.index(b"PK\x01\x02") + 16] ^= 1
    file.write_bytes(damaged)
    reply, raw = result_frame_binary(tmp_path, request)
    assert not raw and reply["error"]["code"] == "invalid_result"
    assert "coordinates.npy" in calls
    calls.clear()
    file.unlink()
    file.write_bytes(good)
    reply, raw = result_frame_binary(tmp_path, request)
    assert reply["ok"] and len(raw) == len(xyz) * 20
    assert sorted(calls) == ["coordinates.npy", "velocity.npy"]
    file.unlink()
