"""Preview budgets apply to the selected columns and the active display population."""
import json
from zipfile import ZipFile

import numpy as np
import pytest

from particraft_cad import result_preview as preview
from particraft_cad.errors import CadError


def _frame(root, **arrays):
    folder = root / "results/imported-budget"
    path = folder / "frames/000000.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"phases": {"solid": "solid_state.npz"}}), encoding="utf-8")
    np.savez_compressed(folder / "solid_state.npz", **arrays)
    return path.relative_to(root).as_posix()


def test_selected_columns_only_and_total_inflate_budget(tmp_path, monkeypatch):
    n = 2500
    path = _frame(tmp_path, x=np.zeros((n, 3), "f4"), pressure=np.ones(n, "f4"),
                  stress=np.zeros((n, 6), "f4"), velocity=np.ones((n, 3), "f4"))
    monkeypatch.setattr(preview, "MAX_SOURCE_BYTES", 51200)
    reads = []
    original = np.lib.npyio.NpzFile.__getitem__

    def observe(self, key):
        reads.append(key)
        return original(self, key)

    monkeypatch.setattr(np.lib.npyio.NpzFile, "__getitem__", observe)
    for field in ("position", "positions", "pressure"):
        meta, packet = preview.load_result_frame_binary(tmp_path, path, phase_fields={"solid": field})
        assert meta["total_points"] == n and len(packet) == n * (20 if field == "pressure" else 16)
    assert set(reads) == {"x", "pressure"}
    reads.clear()
    for field in ("stress_xx", "velocity_y"):
        with pytest.raises(CadError) as err:
            preview.load_result_frame_binary(tmp_path, path, phase_fields={"solid": field})
        assert err.value.code == "result_too_large" and not reads


def test_sample_active_strata_align_ids_fields_and_respect_full_request(tmp_path, monkeypatch):
    monkeypatch.setattr(preview, "MAX_POINTS", 7)
    rows = np.arange(70)
    active = (rows % 4 != 0)
    path = _frame(tmp_path, coordinates=np.column_stack([rows, rows, rows]), particle_id=rows + 100,
                  active=active, pressure=rows * 3)
    options = dict(phase_fields={"solid": "pressure"})
    meta, payload = preview.load_result_frame_binary(tmp_path, path, **options)
    assert (meta, payload) == preview.load_result_frame_binary(tmp_path, path, **options)
    phase = preview.load_result_frame(tmp_path, path, **options)["phases"]["solid"]
    for item in (meta, phase):
        assert item["sampled"] and item["original_point_count"] == len(rows)
        assert item["displayed_point_count"] == item["total_points"] == 7
    indices = np.array(phase["particle_ids"]) - 100
    np.testing.assert_array_equal(indices, np.array(phase["positions"]).reshape(-1, 3)[:, 0])
    np.testing.assert_array_equal(indices * 3, phase["scalars"]["pressure"])
    edges = np.arange(8) * active.sum() // 7
    assert all(i in rows[active][a:b] for i, a, b in zip(indices, edges, edges[1:]))
    assert phase["bounding_box"] == [[1] * 3, [69] * 3]
    with pytest.raises(CadError) as err:
        preview.load_result_frame_binary(tmp_path, path, full_resolution=True, **options)
    assert err.value.code == "point_budget_exceeded"
    assert err.value.details == {"phase": "solid", "actual_points": 70, "max_points": 7}


@pytest.mark.parametrize("shape,dtype", [((20, 2), "f4"), ((20, 3), "U2"), ((20, 3), "complex64")])
def test_invalid_coordinates_are_not_a_display_limit(tmp_path, monkeypatch, shape, dtype):
    monkeypatch.setattr(preview, "MAX_POINTS", 2)
    path = _frame(tmp_path, x=np.zeros(shape, dtype))
    with pytest.raises(CadError) as err:
        preview.load_result_frame_binary(tmp_path, path)
    assert err.value.code == "invalid_result"


@pytest.mark.parametrize("corruption", ["object", "duplicate", "alias", "overflow", "truncated", "oversize_header"])
def test_even_unselected_headers_are_validated(tmp_path, corruption):
    path = _frame(tmp_path, x=np.zeros((3, 3)), stress=np.zeros((3, 6), "O" if corruption == "object" else "f4"))
    snapshot = (tmp_path / path).parent.parent / "solid_state.npz"
    with ZipFile(snapshot, "a") as archive:
        if corruption == "duplicate":
            archive.writestr("stress.npy", archive.read("stress.npy"))
        elif corruption == "alias":
            archive.writestr("stress", archive.read("stress.npy"))
        elif corruption == "oversize_header":
            archive.writestr("unused.npy", np.lib.format.magic(2, 0) + (2**31).to_bytes(4, "little"))
        elif corruption in ("overflow", "truncated"):
            with archive.open("unused.npy", "w") as out:
                shape = (2**63, 0) if corruption == "overflow" else (1,)
                np.lib.format.write_array_header_1_0(out, dict(shape=shape, fortran_order=False, descr="<f4"))
    with pytest.raises(CadError) as err:
        preview.load_result_frame_binary(tmp_path, path, phase_fields={"solid": "position"})
    assert err.value.code == "invalid_result"
