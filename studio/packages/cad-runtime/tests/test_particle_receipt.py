import json
import os
from uuid import uuid4

import numpy as np
import pytest

from particraft_cad import preprocess as cad, service


@pytest.mark.parametrize("names", [("a", "z"), ("z", "a")])
def test_receipt_pins_phase_across_publications(tmp_path, monkeypatch, names):
    monkeypatch.setattr(service, "document_shape", lambda *_: ({}, None))
    doc = str(uuid4())

    def publish(name, count, role="deformable"):
        folder = tmp_path / "inputs" / ("cad-assets-" + name)
        folder.mkdir(parents=True)
        np.savez(folder / "initial_particles.npz", positions=np.full((count, 3), count))
        receipt = folder / "receipt.json"
        result = dict(source=dict(document_id=doc, revision=1), role=role, particle_count=count,
                      representation="particle_distribution_npz", world_bounds_m=[0, 0, 0, count, count, count])
        receipt.write_text(json.dumps(dict(result=result)))
        os.utime(receipt, (100 + count, 100 + count))
        return dict(document_id=doc, expected_revision=1, manifest_path=receipt.relative_to(tmp_path).as_posix())

    old = publish(names[0], 2)
    publish("water", 1, "fluid")
    new = publish(names[1], 3)
    for req, count in [(new, 3), (old, 2), (new, 3)]:
        meta, buf = cad.load_discretization_layer_binary(tmp_path, dict(req, layer="particles", phase="solid"))
        np.testing.assert_array_equal(np.frombuffer(buf, "<f4").reshape(-1, 3), np.full((count, 3), count))
        for metadata_only in (False, True):
            view = cad._preview(tmp_path, dict(req, metadata_only=metadata_only))["preview"]
            assert view["total_particles"] == count + 1
            assert view["bounds_mm"][1] == [count * 1000] * 3
        meta, _ = cad.load_discretization_layer_binary(tmp_path, dict(req, layer="particles"))
        assert meta["total_particles"] == count + 1
    latest, = cad.published_datasets(tmp_path, {doc: {"head": 1}})
    assert latest["manifest_path"] == new["manifest_path"]
    assert latest["particle_count"] == 4
    with pytest.raises(cad.CadError):
        cad._preview(tmp_path, dict(old, expected_revision=2))
    receipt = tmp_path / old["manifest_path"]
    receipt.with_name("initial_particles.npz").write_bytes(b"bad")
    with pytest.raises(cad.CadError):
        cad.load_discretization_layer_binary(tmp_path, dict(old, layer="particles", phase="solid"))
    receipt.unlink()
    with pytest.raises(cad.CadError):
        cad._preview(tmp_path, old)


def test_corrupt_complement_is_reported_without_replacing_pinned_phase(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "document_shape", lambda *_: ({}, None))
    doc = str(uuid4())
    for n, role in enumerate(("fluid", "fluid", "solid"), 1):
        folder = tmp_path / "inputs" / f"solver-assets-{n}"
        folder.mkdir(parents=True)
        np.savez_compressed(folder / "initial_particles.npz", positions=np.ones((n, 3)))
        receipt = folder / "receipt.json"
        result = dict(source=dict(document_id=doc, revision=1), role=role, particle_count=99,
                      representation="particle_distribution_npz")
        receipt.write_text(json.dumps(dict(result=result)))
        os.utime(receipt, (100 + n, 100 + n))
    req = dict(document_id=doc, expected_revision=1, manifest_path=receipt.relative_to(tmp_path).as_posix())
    meta = dict(req, metadata_only=True)
    assert cad._preview(tmp_path, meta)["preview"]["total_particles"] == 5
    with monkeypatch.context() as patch:
        patch.setattr(np, "load", lambda *_a, **_kw: pytest.fail("repeated decompression"))
        assert cad._preview(tmp_path, meta)["preview"]["total_particles"] == 5
    broken = folder.parent / "solver-assets-2" / "initial_particles.npz"
    broken.write_bytes(b"bad")
    for _ in range(2):
        for phase in ("fluid", "all"):
            with pytest.raises(cad.CadError, match="fluid"):
                cad.load_discretization_layer_binary(tmp_path, dict(req, layer="particles", phase=phase))
        with pytest.raises(cad.CadError, match="fluid"):
            cad._preview(tmp_path, meta)
        view, _ = cad.load_discretization_layer_binary(tmp_path, dict(req, layer="particles", phase="solid"))
        assert view["total_particles"] == 3
        broken.unlink(missing_ok=True)
