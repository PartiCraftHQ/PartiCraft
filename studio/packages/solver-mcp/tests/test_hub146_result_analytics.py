"""Unabridged quantitative result queries and lazy static topology."""
import csv
import json
from pathlib import Path

import numpy as np
import pytest

from tianix_solver_mcp import integration_tools as tools, result_analytics as analytics, unified_results


def _write_run(root, frames):
    files = []
    for i, (values, active) in enumerate(frames):
        path = root / f"output/snapshots/step-{i:06d}/water_state.npz"
        path.parent.mkdir(parents=True)
        xyz = np.zeros((len(values), 3), dtype="f8")
        xyz[:, 0] = np.arange(len(values))
        np.savez_compressed(path, x=xyz, pressure=values, active=active, step=i, time_s=i * 0.25)
        files.append(path.relative_to(root).as_posix())
    (root / "result.json").write_text(json.dumps(dict(schema_version="1.1", solver="coupled", state="completed",
                                                       files=dict(snapshots=files))), encoding="utf8")


def _query(root, query, **options):
    return tools.invoke(root, "get_solver_results", dict(run_result_path="result.json", phase="water",
                                                        field_id="pressure", query=query, **options))


@pytest.mark.parametrize("values,active,reason", [([], [], "空相"), ([7], [0], "失活"),
                                                  ([np.nan, np.inf], [1, 1], "非有限")])
@pytest.mark.parametrize("query,options", [
    ("stats", {}), ("probe", {"particle_ids": [0]}), ("probe", {"point_m": [0, 0, 0]}),
    ("time_series", {"metric": "all"}), ("time_series", {"particle_ids": [0]}),
    ("time_series", {"point_m": [0, 0, 0]}),
])
def test_empty_inactive_and_nonfinite_samples_are_explicit(tmp_path, values, active, reason, query, options):
    _write_run(tmp_path, [(np.array(values, dtype="f4"), active)])
    result = _query(tmp_path, query, **options)
    assert result["active_count"] == sum(active)
    assert result["valid_frame_count"] == result["finite_count"] == 0
    assert result["has_valid_samples"] is False
    assert "无有效有限样本" in result["summary"] and reason in result["summary"]
    assert result["source_dtype"] == "float32" and result["computation_dtype"] == "float64"
    assert "原始 float64" not in result["summary"] and "None" not in result["summary"]
    if query == "stats":
        assert result["min"] is None and result["max"] is None
    elif query == "time_series":
        assert result["global_min"] is None and result["series"][0][2] is None
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("options", [{}, {"particle_ids": [0]}, {"point_m": [0, 0, 0]}])
def test_missing_frames_and_mixed_source_precision(tmp_path, options):
    exact = 1.000000000001
    _write_run(tmp_path, [(np.array([1], "f4"), [1]), (np.empty(0), []), (np.array([exact]), [1])])
    series = _query(tmp_path, "time_series", **options)
    assert series["evaluated_count"] == 3 and series["valid_frame_count"] == 2
    assert series["active_count"] == series["finite_count"] == 2
    assert series["has_valid_samples"] and series["series"][1] == [0.25, 1, None]
    assert series["global_max"]["value"] == exact and "2/3" in series["summary"]
    assert series["source_dtype"] == "mixed" and series["source_dtypes"] == ["float32", "float64"]


def test_vtu_source_dtype_is_taken_before_float64_reduction(tmp_path):
    path = tmp_path / "points.vtu"
    path.write_text("""<VTKFile type="UnstructuredGrid"><UnstructuredGrid><Piece NumberOfPoints="1">
    <Points><DataArray type="Float64" NumberOfComponents="3">1 2 3</DataArray></Points>
    <PointData><DataArray type="Float32" Name="velocity" NumberOfComponents="3">3 4 0</DataArray></PointData>
    </Piece></UnstructuredGrid></VTKFile>""", encoding="utf8")
    frame = analytics._load_frame_vtu(path, "velocity", "magnitude", {}, need_positions=True,
                                      need_pids=True, need_vectors=False)
    assert frame["values"].tolist() == [5.] and frame["values"].dtype == np.float64
    assert frame["source_dtypes"] == {"float32"}


def test_nonempty_phase_can_still_miss_probe(tmp_path):
    _write_run(tmp_path, [(np.ones(2), [1, 0])])
    for query in ("probe", "time_series"):
        result = _query(tmp_path, query, particle_ids=[1, 99])
        assert result["active_count"] == result["finite_count"] == 1
        assert result["has_valid_samples"] is False and "未命中" in result["summary"]


@pytest.mark.parametrize("query,options", [("stats", {}), ("probe", {"particle_ids": [1, 5],
                                            "point_m": [0, 0, 0], "radius_m": 2})])
def test_single_frame_exports_are_real_normalized_and_contained(tmp_path, query, options):
    values = np.array([0.1, 1.25, np.nan], dtype="f4")
    _write_run(tmp_path, [(values, [1, 1, 1])])
    result = _query(tmp_path, query, save_csv_path=f"报告/{query}", **options)
    assert result["csv_path"] == f"results/报告/{query}.csv"
    assert result["source_dtype"] == "float32" and result["has_valid_samples"]
    with (tmp_path / result["csv_path"]).open(encoding="utf8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["source_dtype"] == "float32" and rows[0]["finite_count"] == "2"
    if query == "stats":
        assert float(rows[0]["min"]) == float(values[0]) and rows[0]["argmax_particle_id"] == "1"
        assert float(rows[0]["p50"]) == result["quantiles"]["p50"]
    else:
        assert [r["probe"] for r in rows] == ["particle", "particle", "nearest"]
        assert float(rows[0]["value"]) == 1.25 and rows[1]["value"] == ""
        assert rows[1]["found"] == "False" and float(rows[2]["idw_value"]) == float(values[0])
    with pytest.raises(ValueError):
        _query(tmp_path, query, save_csv_path="results/../escape.csv", **options)
    assert not (tmp_path / "escape.csv").exists()


@pytest.mark.parametrize("open_run", [unified_results.open_run, analytics._open_shared_project_run_readonly])
def test_index_never_inflates_topology_and_query_only_reads_requested_column(tmp_path, monkeypatch, open_run):
    _write_run(tmp_path, [(np.ones(2), [1, 1])] * 2)
    np.savez_compressed(tmp_path / "output/static_topology.npz", water_mass=np.array([1.5, 2.5], "f4"),
                        rigid_vertices_local=np.zeros((50000, 3)), rigid_triangles=np.zeros((8, 3), "i4"))
    rigid = tmp_path / "output/snapshots/step-000000/rigid_state.npz"
    np.savez(rigid, body_poses=[[0., 0., 0., 1., 0., 0., 0.]], time_s=0.)
    path = tmp_path / "result.json"
    document = json.loads(path.read_bytes())
    document["files"]["snapshots"].append(rigid.relative_to(tmp_path).as_posix())
    path.write_text(json.dumps(document), encoding="utf8")
    reads = []
    original = np.lib.npyio.NpzFile.__getitem__

    def observe(self, key):
        if Path(self.zip.filename).name == "static_topology.npz":
            reads.append(key)
        return original(self, key)

    monkeypatch.setattr(np.lib.npyio.NpzFile, "__getitem__", observe)
    client = open_run(tmp_path, "result.json")
    assert not reads
    assert {d["id"] for d in client.manifest["datasets"]} == {"water", "rigid_surface"}
    result = analytics.execute_query(tmp_path, client, client, client.manifest,
                                     dict(query="time_series", field_id="mass", phase="water"))
    assert reads == ["water_mass"] and result["source_dtype"] == "float32"
    assert result["valid_frame_count"] == 2 and result["global_max"]["value"] == 2.5
