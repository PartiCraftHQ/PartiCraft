import json
import math
from pathlib import Path

import pytest

from tianix_solver_mcp.feature_graph import FeatureGraphError, _constraint_combination_diagnostics, build_feature_mesh, normalize_feature_graph
from tianix_solver_mcp.compute_tools import ComputeTools
from tianix_solver_mcp.studio_mcp import (
    StudioAdapter, _abaqus_instance_placement, _mesh_manifest,
    EXTRA_TOOLS, _format_gmsh_worker_error, _render_abaqus_preview_deck, _topology_migration_candidates,
)
from tianix_solver_mcp.gmsh_worker import CadImportDiagnostic, run as run_gmsh


def box_with_cut():
    return {
        "schema_version": "particraft-feature/v1",
        "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [1, 1, 1]}},
            {"id": "tool", "kind": "cylinder", "parameters": {"radius": 0.2, "height": 1.2, "center": [0.5, 0.5, 0.5]}},
            {"id": "result", "kind": "difference", "inputs": ["base", "tool"]},
        ],
        "result": "result",
        "named_regions": [{"name": "固定底面", "feature": "result", "contact": "base-contact"}],
    }


def test_feature_graph_is_deterministic_and_tracks_named_regions():
    graph = normalize_feature_graph(box_with_cut())
    same = normalize_feature_graph(json.loads(json.dumps(box_with_cut(), ensure_ascii=False)))
    assert graph.revision == same.revision
    assert graph.result == "result"
    assert graph.named_regions[0]["name"] == "固定底面"
    assert [node.id for node in graph.features] == ["base", "tool", "result"]


@pytest.mark.parametrize("feature", [
    {"id": "body", "type": "box", "size": [0.1, 0.1, 0.1]},
    {"id": "body", "feature_type": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
    {"id": "body", "op": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
    {"id": "body", "kind": "box", "size": [0.1, 0.1, 0.1]},
])
def test_agent_feature_graph_spellings_are_canonicalized(feature):
    """Real model providers commonly flatten this object or call the type field differently."""
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [feature], "result": "body",
    })
    assert graph.features[0].kind == "box"
    assert graph.features[0].parameters["size"] == [0.1, 0.1, 0.1]


def test_agent_feature_graph_reports_repairable_box_example():
    with pytest.raises(FeatureGraphError, match="parameters.*size"):
        normalize_feature_graph({
            "schema_version": "particraft-feature/v1", "units": "m",
            "features": [{"id": "body", "kind": "box"}],
        })


def test_agent_feature_graph_rejects_conflicting_compatibility_fields():
    with pytest.raises(FeatureGraphError, match="参数字段冲突"):
        normalize_feature_graph({
            "schema_version": "particraft-feature/v1", "units": "m",
            "features": [{"id": "body", "kind": "box",
                          "parameters": {"size": [0.1, 0.1, 0.1]},
                          "params": {"size": [0.2, 0.2, 0.2]}}],
        })


def test_saved_transform_feature_graph_can_be_reopened():
    source = {
        "schema_version": "particraft-feature/v1",
        "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [1, 1, 1]}},
            {"id": "scaled", "kind": "transform", "input": "base", "parameters": {
                "matrix": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 0.5, 0], [0, 0, 0, 1]]}},
        ],
        "result": "scaled",
    }
    saved = normalize_feature_graph(source).as_dict()
    reopened = normalize_feature_graph(saved)
    assert reopened.result == "scaled"
    assert reopened.features[-1].inputs == ("base",)


def test_transform_and_instance_copy_reused_source_geometry(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "shifted", "kind": "transform", "input": "base", "parameters": {
                "matrix": [[1, 0, 0, 0.3], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]}},
            {"id": "copy", "kind": "instance", "input": "base", "parameters": {
                "label": "支架实例", "matrix": [[1, 0, 0, 0], [0, 1, 0, 0.3], [0, 0, 1, 0], [0, 0, 0, 1]]}},
            {"id": "assembly", "kind": "compound", "inputs": ["base", "shifted", "copy"]},
        ],
        "result": "assembly",
    }
    graph = normalize_feature_graph(model)
    assert graph.features[2].parameters["label"] == "支架实例"
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05, "output_msh": str(tmp_path / "assembly.msh")})["mesh"]
    x = [node[1] for node in mesh["nodes"]]
    y = [node[2] for node in mesh["nodes"]]
    assert min(x) <= 1e-12 and max(x) >= 0.3
    assert min(y) <= 1e-12 and max(y) >= 0.3
    assert mesh["quality"]["non_positive"] == 0
    assembly = mesh["abaqus_assembly"]
    assert {part["source_feature"] for part in assembly["parts"]} == {"base", "shifted"}
    assert assembly["instances"][0]["name"] == "PARTICRAFT_INSTANCE_COPY"
    assert assembly["instances"][0]["part"] == "PARTICRAFT_PART_BASE"
    assert assembly["instances"][0]["matrix"][0][3] == 0


def test_mesh_exposes_exact_occ_geometry_metrics_for_agent_review(tmp_path):
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {
            "size": [0.2, 0.1, 0.05], "origin": [0.3, -0.1, 0.02],
        }}],
        "result": "body",
    })
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05,
                     "output_msh": str(tmp_path / "metrics.msh")})["mesh"]
    metrics = mesh["geometry_metrics"]
    assert metrics["solid_count"] == 1
    assert metrics["solid_volume"] == pytest.approx(0.001, rel=1e-8)
    assert metrics["bbox"] == pytest.approx([0.3, -0.1, 0.02, 0.5, 0.0, 0.07], abs=1e-8)
    assert metrics["bbox_dimensions"] == pytest.approx([0.2, 0.1, 0.05], abs=1e-8)
    assert metrics["center_of_mass"] == pytest.approx([0.4, -0.05, 0.045], abs=1e-8)
    assert metrics["zero_extent_axes"] == []


def test_assembly_manifest_excludes_instances_outside_result_dependency_closure(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "unused", "kind": "instance", "input": "base", "parameters": {
                "label": "unused", "matrix": [[1, 0, 0, 0.5], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]}},
        ],
        "result": "base",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05,
                     "output_msh": str(tmp_path / "unused-instance.msh")})["mesh"]
    assert {item["id"] for item in mesh["abaqus_assembly"]["instances"]} == {"base-identity"}
    assert all(item["id"] != "unused" for item in mesh["abaqus_assembly"]["instances"])
    assert mesh["quality"]["non_positive"] == 0


def test_assembly_manifest_keeps_standalone_instance_as_meshable_part(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "copy", "kind": "instance", "input": "body", "parameters": {
                "matrix": [[1, 0, 0, 0.3], [0, 1, 0, 0.2], [0, 0, 1, 0.1], [0, 0, 0, 1]]}},
        ],
        "result": "copy",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05,
                     "output_msh": str(tmp_path / "standalone-instance.msh")})["mesh"]
    assembly = mesh["abaqus_assembly"]
    assert {part["source_feature"] for part in assembly["parts"]} == {"copy"}
    instance = next(item for item in assembly["instances"] if item["id"] == "copy")
    assert instance["part_source_feature"] == "copy"
    assert instance["matrix"][0][3] == pytest.approx(0.3)
    assert instance["source_chain"] == ["body", "copy"]
    assert len(mesh["feature_element_tags"]["copy"]) > 0
    assert mesh["quality"]["non_positive"] == 0


def test_assembly_manifest_adds_identity_occurrence_for_plain_result(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
        ],
        "result": "body",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05,
                     "output_msh": str(tmp_path / "plain-result.msh")})["mesh"]
    assembly = mesh["abaqus_assembly"]
    assert {part["source_feature"] for part in assembly["parts"]} == {"body"}
    assert {item["id"] for item in assembly["instances"]} == {"body-identity"}
    assert assembly["instances"][0]["part"] == "PARTICRAFT_GEOMETRY"
    assert mesh["quality"]["non_positive"] == 0


def test_assembly_manifest_preserves_transform_for_transformed_result(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "shifted", "kind": "transform", "input": "body", "parameters": {
                "matrix": [[1, 0, 0, 0.4], [0, 1, 0, 0.2], [0, 0, 1, 0.1], [0, 0, 0, 1]]}},
        ],
        "result": "shifted",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05,
                     "output_msh": str(tmp_path / "transformed-result.msh")})["mesh"]
    assembly = mesh["abaqus_assembly"]
    assert {part["source_feature"] for part in assembly["parts"]} == {"shifted"}
    instance = assembly["instances"][0]
    assert instance["id"] == "shifted-identity"
    assert instance["matrix"][0][3] == 0.4
    assert instance["matrix"][1][3] == 0.2
    assert instance["matrix"][2][3] == 0.1
    assert instance["source_matrix"][0][3] == 0.4
    assert mesh["quality"]["non_positive"] == 0


def test_assembly_manifest_composes_nested_instance_and_transform_matrices(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "copy", "kind": "instance", "input": "body", "parameters": {
                "matrix": [[1, 0, 0, 0], [0, 1, 0, 0.2], [0, 0, 1, 0], [0, 0, 0, 1]]}},
            {"id": "shifted", "kind": "transform", "input": "copy", "parameters": {
                "matrix": [[1, 0, 0, 0.4], [0, 1, 0, 0], [0, 0, 1, 0.1], [0, 0, 0, 1]]}},
        ],
        "result": "shifted",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05,
                     "output_msh": str(tmp_path / "nested-transformed-result.msh")})["mesh"]
    instance = next(item for item in mesh["abaqus_assembly"]["instances"] if item["id"] == "shifted-identity")
    assert instance["id"] == "shifted-identity"
    assert instance["matrix"][0][3] == pytest.approx(0.4)
    assert instance["matrix"][1][3] == pytest.approx(0.2)
    assert instance["matrix"][2][3] == pytest.approx(0.1)
    assert instance["source_chain"] == ["body", "copy", "shifted"]
    assert mesh["quality"]["non_positive"] == 0


def test_part_asset_localizes_transformed_result_before_instance_placement(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.workflow = lambda *args, **kwargs: {"solver": {"adapter": "abaqus", "id": "abaqus-test"}}

    class FakeCompute:
        def upload_model(self, payload):
            return {"file_id": "file-transformed-result"}

        def validate_model(self, file_id, installation_id):
            return {"validation_id": "validation-transformed-result", "node_count": 8, "element_count": 5}

    adapter.compute_client = lambda: FakeCompute()
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "body", "kind": "box", "parameters": {"size": [0.12, 0.1, 0.08]}},
            {"id": "shifted", "kind": "transform", "input": "body", "parameters": {
                "matrix": [[1, 0, 0, 0.35], [0, 1, 0, 0.15], [0, 0, 1, 0.05], [0, 0, 0, 1]]}},
        ], "result": "shifted",
    }
    result = adapter.create_cad_feature_graph({"model": model, "title": "变换结果装配", "mesh_size": 0.04})
    text = (tmp_path / result["part_asset_file"]).read_text(encoding="utf8")
    node_block = text.split("*NODE\n", 1)[1].split("*ELEMENT", 1)[0]
    x_values = [float(line.split(",")[1].strip()) for line in node_block.splitlines() if line.strip()]
    assert min(x_values) >= -1e-9
    assert max(x_values) <= 0.12 + 1e-9
    assert "0.35, 0.15, 0.05" in text


def test_part_asset_localizes_standalone_instance_before_placement(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.workflow = lambda *args, **kwargs: {"solver": {"adapter": "abaqus", "id": "abaqus-test"}}

    class FakeCompute:
        def upload_model(self, payload):
            return {"file_id": "file-standalone-instance"}

        def validate_model(self, file_id, installation_id):
            return {"validation_id": "validation-standalone-instance", "node_count": 8, "element_count": 5}

    adapter.compute_client = lambda: FakeCompute()
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "copy", "kind": "instance", "input": "body", "parameters": {
                "matrix": [[1, 0, 0, 0.3], [0, 1, 0, 0.2], [0, 0, 1, 0.1], [0, 0, 0, 1]]}},
        ], "result": "copy",
    }
    result = adapter.create_cad_feature_graph({"model": model, "title": "独立实例结果", "mesh_size": 0.05})
    text = (tmp_path / result["part_asset_file"]).read_text(encoding="utf8")
    node_block = text.split("*NODE\n", 1)[1].split("*ELEMENT", 1)[0]
    x_values = [float(line.split(",")[1].strip()) for line in node_block.splitlines() if line.strip()]
    assert min(x_values) >= -1e-9
    assert max(x_values) <= 0.1 + 1e-9
    assert "0.3, 0.2, 0.1" in text


def test_part_asset_bakes_positive_affine_transform_for_transformed_result(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.workflow = lambda *args, **kwargs: {"solver": {"adapter": "abaqus", "id": "abaqus-test"}}

    class FakeCompute:
        def upload_model(self, payload):
            return {"file_id": "file-scaled-result"}

        def validate_model(self, file_id, installation_id):
            return {"validation_id": "validation-scaled-result", "node_count": 8, "element_count": 5}

    adapter.compute_client = lambda: FakeCompute()
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "scaled", "kind": "transform", "input": "body", "parameters": {
                "matrix": [[2, 0, 0, 0.3], [0, 2, 0, 0.2], [0, 0, 2, 0.1], [0, 0, 0, 1]]}},
        ], "result": "scaled",
    }
    result = adapter.create_cad_feature_graph({"model": model, "title": "缩放结果装配", "mesh_size": 0.04})
    text = (tmp_path / result["part_asset_file"]).read_text(encoding="utf8")
    part = text.split("*PART, NAME=PARTICRAFT_GEOMETRY", 1)[1].split("*END PART", 1)[0]
    node_block = part.split("*NODE\n", 1)[1].split("*ELEMENT", 1)[0]
    x_values = [float(line.split(",")[1].strip()) for line in node_block.splitlines() if line.strip()]
    y_values = [float(line.split(",")[2].strip()) for line in node_block.splitlines() if line.strip()]
    assert min(x_values) >= 0.3 - 1e-9
    assert max(x_values) <= 0.5 + 1e-9
    assert min(y_values) >= 0.2 - 1e-9
    assert max(y_values) <= 0.4 + 1e-9
    assert "Positive-determinant affine transform baked into PART node coordinates." in part
    assert "Transform retained in abaqus_assembly" not in text
    assert "*INSTANCE, NAME=PARTICRAFT_INSTANCE_GEOMETRY, PART=PARTICRAFT_GEOMETRY" in text


def test_part_asset_clones_positive_affine_instance_without_corrupting_source_part(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.workflow = lambda *args, **kwargs: {"solver": {"adapter": "abaqus", "id": "abaqus-test"}}

    class FakeCompute:
        def upload_model(self, payload):
            return {"file_id": "file-scaled-instance"}

        def validate_model(self, file_id, installation_id):
            return {"validation_id": "validation-scaled-instance", "node_count": 8, "element_count": 5}

    adapter.compute_client = lambda: FakeCompute()
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "scaled", "kind": "instance", "input": "base", "parameters": {
                "label": "scaled", "matrix": [[2, 0, 0, 0.3], [0, 2, 0, 0.0], [0, 0, 2, 0.0], [0, 0, 0, 1]]}},
            {"id": "assembly", "kind": "compound", "inputs": ["base", "scaled"]},
        ], "result": "assembly",
    }
    result = adapter.create_cad_feature_graph({"model": model, "title": "缩放实例装配", "mesh_size": 0.04})
    text = (tmp_path / result["part_asset_file"]).read_text(encoding="utf8")
    base_part = text.split("*PART, NAME=PARTICRAFT_PART_BASE", 1)[1].split("*END PART", 1)[0]
    clone_name = "PARTICRAFT_PART_BASE_AFFINE_PARTICRAFT_INSTANCE_SCALED"
    clone_part = text.split(f"*PART, NAME={clone_name}", 1)[1].split("*END PART", 1)[0]
    base_nodes = base_part.split("*NODE\n", 1)[1].split("*ELEMENT", 1)[0]
    clone_nodes = clone_part.split("*NODE\n", 1)[1].split("*ELEMENT", 1)[0]
    base_x = [float(line.split(",")[1].strip()) for line in base_nodes.splitlines() if line.strip()]
    clone_x = [float(line.split(",")[1].strip()) for line in clone_nodes.splitlines() if line.strip()]
    assert min(base_x) >= -1e-9
    assert max(base_x) <= 0.1 + 1e-9
    assert min(clone_x) >= 0.3 - 1e-9
    assert max(clone_x) <= 0.5 + 1e-9
    assert f"*INSTANCE, NAME=PARTICRAFT_INSTANCE_SCALED, PART={clone_name}" in text
    assert "Transform retained in abaqus_assembly" not in text


def test_part_asset_reorients_mirrored_instance_connectivity(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.workflow = lambda *args, **kwargs: {"solver": {"adapter": "abaqus", "id": "abaqus-test"}}

    class FakeCompute:
        def upload_model(self, payload):
            return {"file_id": "file-mirrored-instance"}

        def validate_model(self, file_id, installation_id):
            return {"validation_id": "validation-mirrored-instance", "node_count": 8, "element_count": 5}

    adapter.compute_client = lambda: FakeCompute()
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "mirrored", "kind": "instance", "input": "base", "parameters": {
                "matrix": [[-1, 0, 0, 0.3], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]}},
            {"id": "assembly", "kind": "compound", "inputs": ["base", "mirrored"]},
        ], "result": "assembly",
        "named_regions": [{"name": "base_bottom", "feature": "base", "entity": "surface",
                            "where": {"axis": 2, "side": "min"}}],
    }
    result = adapter.create_cad_feature_graph({"model": model, "title": "镜像实例装配", "mesh_size": 0.04})
    text = (tmp_path / result["part_asset_file"]).read_text(encoding="utf8")
    clone_name = "PARTICRAFT_PART_BASE_AFFINE_PARTICRAFT_INSTANCE_MIRRORED"
    clone = text.split(f"*PART, NAME={clone_name}", 1)[1].split("*END PART", 1)[0]
    assert "Mirror/affine transform baked into PART node coordinates." in clone
    assert "** Named region: base_bottom" in clone
    assert "*SURFACE, TYPE=ELEMENT" in clone
    assert "*INSTANCE, NAME=PARTICRAFT_INSTANCE_MIRRORED, PART=" + clone_name in text


def test_datum_frame_applies_local_instance_transform_and_round_trips(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "frames": [{"id": "fixture", "origin": [0.2, 0, 0], "x_axis": [0, 1, 0], "normal": [0, 0, 1]}],
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "local_copy", "kind": "instance", "input": "base", "parameters": {
                "label": "局部坐标实例", "frame": "fixture",
                "matrix": [[1, 0, 0, 0.3], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]}},
            {"id": "assembly", "kind": "compound", "inputs": ["base", "local_copy"]},
        ],
        "result": "assembly",
    }
    graph = normalize_feature_graph(model)
    reopened = normalize_feature_graph(graph.as_dict())
    assert reopened.frames[0]["id"] == "fixture"
    assert reopened.features[1].parameters["frame"] == "fixture"
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05, "output_msh": str(tmp_path / "frame.msh")})["mesh"]
    y = [node[2] for node in mesh["nodes"]]
    assert max(y) >= 0.3
    assert mesh["feature_revision"] == graph.revision


def test_datum_frame_rejects_non_orthogonal_axes_or_missing_reference():
    base = {"schema_version": "particraft-feature/v1", "units": "m",
            "features": [{"id": "body", "kind": "box", "parameters": {"size": [1, 1, 1]}}],
            "result": "body"}
    non_orthogonal = dict(base, frames=[{"id": "bad", "origin": [0, 0, 0], "x_axis": [1, 0, 0], "normal": [1, 0, 0]}])
    with pytest.raises(FeatureGraphError, match="垂直"):
        normalize_feature_graph(non_orthogonal)
    missing = dict(base, features=[base["features"][0], {"id": "copy", "kind": "instance", "input": "body",
        "parameters": {"frame": "missing", "matrix": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]}}], result="copy")
    with pytest.raises(FeatureGraphError, match="不存在的 frame"):
        normalize_feature_graph(missing)


def test_coordinate_system_alias_accepts_xy_axes_and_derives_normal():
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "coordinate_systems": [{"id": "local", "origin": [0.1, 0.2, 0.3],
                                "x_axis": [0, 1, 0], "y_axis": [0, 0, 1]}],
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [1, 1, 1]}}],
        "result": "body",
    })
    assert graph.frames[0]["normal"] == [1.0, 0.0, 0.0]
    assert graph.frames[0]["y_axis"] == [0.0, 0.0, 1.0]
    reopened = normalize_feature_graph(graph.as_dict())
    assert reopened.frames == graph.frames


def test_normal_only_coordinate_system_gets_stable_in_plane_axes():
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "frames": [{"id": "normal_only", "origin": [0, 0, 0], "normal": [1, 0, 0]}],
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [1, 1, 1]}}],
        "result": "body",
    })
    frame = graph.frames[0]
    assert abs(sum(frame["x_axis"][index] * frame["normal"][index] for index in range(3))) < 1e-9
    assert abs(sum(frame["y_axis"][index] * frame["normal"][index] for index in range(3))) < 1e-9


def test_coordinate_system_rejects_inconsistent_normal_with_xy_axes():
    with pytest.raises(FeatureGraphError, match="normal 与 x_axis/y_axis"):
        normalize_feature_graph({
            "schema_version": "particraft-feature/v1", "units": "m",
            "frames": [{"id": "bad", "x_axis": [1, 0, 0], "y_axis": [0, 1, 0],
                        "normal": [0, 0, -1]}],
            "features": [{"id": "body", "kind": "box", "parameters": {"size": [1, 1, 1]}}],
            "result": "body",
        })


def test_constrained_sketch_can_be_extruded_and_meshed(tmp_path):
    sketch = {
        "id": "profile", "kind": "sketch", "parameters": {
            "closed": True,
            "geometry": [
                {"id": "bottom", "type": "line", "start": [0, 0], "end": [0.1, 0]},
                {"id": "right", "type": "line", "start": [0.1, 0], "end": [0.1, 0.06]},
                {"id": "top", "type": "line", "start": [0.1, 0.06], "end": [0, 0.06]},
                {"id": "left", "type": "line", "start": [0, 0.06], "end": [0, 0]},
            ],
            "constraints": [
                {"type": "horizontal", "geometry": "bottom"},
                {"type": "vertical", "geometry": "right"},
                {"type": "length", "geometry": "bottom", "value": 0.1},
            ],
        },
    }
    model = {"schema_version": "particraft-feature/v1", "units": "m", "features": [
        sketch, {"id": "solid", "kind": "extrude", "input": "profile", "parameters": {"direction": [0, 0, 0.02]}}
    ], "result": "solid"}
    graph = normalize_feature_graph(model)
    status = graph.features[0].parameters["constraint_status"]
    assert status["status"] == "underconstrained_estimate"
    assert status["initial_dof"] == 16
    assert status["remaining_dof"] == 13
    display, summary = build_feature_mesh(graph)
    assert display.n_points > 0
    assert summary["result"] == "solid"
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.01, "output_msh": str(tmp_path / "sketch.msh")})["mesh"]
    assert mesh["element_blocks"]
    assert mesh["quality"]["non_positive"] == 0


def test_extrude_accepts_direction_with_distance_and_canonicalizes_delta(tmp_path):
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m", "features": [
            {"id": "profile", "kind": "rectangle", "parameters": {
                "origin": [0, 0, 0], "size": [0.1, 0.05]
            }},
            {"id": "solid", "kind": "extrude", "input": "profile",
             "parameters": {"direction": [0, 0, 1], "distance": 0.02}},
        ], "result": "solid",
    })
    params = graph.features[1].parameters
    assert params["direction"] == [0.0, 0.0, 0.02]
    assert params["distance"] == 0.02
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.02,
                     "output_msh": str(tmp_path / "extrude-distance.msh")})["mesh"]
    assert math.isclose(mesh["geometry_metrics"]["solid_volume"], 0.1 * 0.05 * 0.02, rel_tol=1e-8)


def test_sketch_dimensional_solver_moves_geometry_and_reports_solution():
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "profile", "kind": "sketch", "parameters": {
            "closed": False,
            "solve_constraints": True,
            "geometry": [{"id": "edge", "type": "line", "start": [0, 0.02], "end": [0.1, 0.03]}],
            "constraints": [
                {"type": "horizontal", "geometry": "edge"},
                {"type": "length", "geometry": "edge", "value": 0.2},
            ],
        }}], "result": "profile",
    })
    parameters = graph.features[0].parameters
    edge = parameters["geometry"][0]
    assert edge["start"] == [0.0, 0.02]
    assert edge["end"] == [0.2, 0.02]
    assert parameters["constraint_status"]["solved"] is True
    assert parameters["constraint_status"]["exact_solver"] is True
    assert parameters["constraint_solution"]["converged"] is True
    assert parameters["constraint_solution"]["moved_geometry"] == ["edge"]


def test_sketch_segment_alias_is_normalized_for_constraint_solver():
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "profile", "kind": "sketch", "parameters": {
            "closed": False,
            "solve_constraints": True,
            "geometry": [{"id": "edge", "type": "segment", "start": [0, 0], "end": [0.1, 0.02]}],
            "constraints": [{"type": "horizontal", "geometry": "edge"},
                            {"type": "length", "geometry": "edge", "value": 0.2}],
        }}], "result": "profile",
    })
    parameters = graph.features[0].parameters
    assert parameters["geometry"][0]["type"] == "line"
    assert parameters["geometry"][0]["end"] == [0.2, 0.0]
    assert parameters["constraint_solution"]["converged"] is True


def test_sketch_relation_solver_handles_parallel_perpendicular_equal_and_coincident():
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "profile", "kind": "sketch", "parameters": {
            "closed": False,
            "solve_constraints": True,
            "geometry": [
                {"id": "base", "type": "line", "start": [0, 0], "end": [1, 0]},
                {"id": "parallel", "type": "line", "start": [0, 1], "end": [0.5, 1.2]},
                {"id": "perpendicular", "type": "line", "start": [2, 0], "end": [2.4, 0.5]},
                {"id": "equal", "type": "line", "start": [3, 0], "end": [3.4, 0]},
                {"id": "joined", "type": "line", "start": [4, 1], "end": [5, 1]},
            ],
            "constraints": [
                {"type": "parallel", "geometry1": "base", "geometry2": "parallel"},
                {"type": "perpendicular", "geometry1": "base", "geometry2": "perpendicular"},
                {"type": "equal", "geometry1": "base", "geometry2": "equal"},
                {"type": "coincident", "geometry1": "base", "geometry2": "joined"},
            ],
        }}], "result": "profile",
    })
    parameters = graph.features[0].parameters
    geometry = {item["id"]: item for item in parameters["geometry"]}
    assert geometry["parallel"]["end"][1] == geometry["parallel"]["start"][1]
    assert geometry["perpendicular"]["end"][0] == geometry["perpendicular"]["start"][0]
    assert math.isclose(math.dist(geometry["equal"]["start"], geometry["equal"]["end"]), 1.0)
    assert geometry["joined"]["start"] == geometry["base"]["end"]
    assert parameters["constraint_solution"]["exact_solver"] is True


def test_sketch_relation_solver_reports_unsupported_ambiguous_relation_without_moving():
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "profile", "kind": "sketch", "parameters": {
            "closed": False,
            "solve_constraints": True,
            "geometry": [{"id": "a", "type": "line", "start": [0, 0], "end": [1, 0]},
                         {"id": "b", "type": "line", "start": [0, 1], "end": [1, 1]}],
            "constraints": [{"type": "concentric", "geometry1": "a", "geometry2": "b"}],
        }}], "result": "profile",
    })
    solution = graph.features[0].parameters["constraint_solution"]
    assert solution["converged"] is True
    assert solution["exact_solver"] is False
    assert solution["unsupported_constraints"] == ["concentric"]


def test_sketch_relation_solver_handles_line_circle_and_circle_circle_tangency():
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "profile", "kind": "sketch", "parameters": {
            "closed": False,
            "solve_constraints": True,
            "geometry": [
                {"id": "edge", "type": "line", "start": [0, 0], "end": [0.5, 0]},
                {"id": "round", "type": "circle", "center": [0.4, 0.8], "radius": 0.2},
                {"id": "round2", "type": "circle", "center": [0.8, 0], "radius": 0.1},
            ],
            "constraints": [
                {"type": "tangent", "geometry1": "edge", "geometry2": "round"},
                {"type": "tangent_to", "geometry1": "round", "geometry2": "round2", "mode": "external"},
            ],
        }}], "result": "profile",
    })
    geometry = {item["id"]: item for item in graph.features[0].parameters["geometry"]}
    assert math.isclose(geometry["round"]["center"][1], 0.2)
    assert math.isclose(math.dist(geometry["round"]["center"], geometry["round2"]["center"]), 0.3)
    solution = graph.features[0].parameters["constraint_solution"]
    assert solution["converged"] is True
    assert solution["exact_solver"] is True
    assert solution["unsupported_constraints"] == []


def test_sketch_relation_solver_supports_arc_endpoint_combinations():
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "profile", "kind": "sketch", "parameters": {
            "closed": False,
            "solve_constraints": True,
            "geometry": [
                {"id": "edge", "type": "line", "start": [0, 0], "end": [0.5, 0]},
                {"id": "round", "type": "arc", "center": [0.5, 0.5], "radius": 0.5,
                 "start_angle_degrees": 180, "end_angle_degrees": 90},
            ],
            "constraints": [{"type": "coincident", "geometry1": "edge", "geometry2": "round",
                             "point1": "end", "point2": "start"}],
        }}], "result": "profile",
    })
    geometry = {item["id"]: item for item in graph.features[0].parameters["geometry"]}
    assert geometry["round"]["start_angle_degrees"] == 270.0
    solution = graph.features[0].parameters["constraint_solution"]
    assert solution["converged"] is True
    assert solution["exact_solver"] is True


def test_implicit_closed_sketch_rejects_disconnected_segments_before_saving():
    with pytest.raises(FeatureGraphError, match="不是闭合连接轮廓"):
        normalize_feature_graph({
            "schema_version": "particraft-feature/v1", "units": "m",
            "features": [{"id": "profile", "kind": "sketch", "parameters": {
                "geometry": [
                    {"id": "a", "type": "line", "start": [0, 0], "end": [1, 0]},
                    {"id": "b", "type": "line", "start": [2, 0], "end": [3, 0]},
                ],
            }}], "result": "profile",
        })


def test_open_constraint_sketch_can_be_reloaded_without_changing_revision():
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "profile", "kind": "sketch", "parameters": {
            "closed": False, "solve_constraints": True,
            "geometry": [{"id": "a", "type": "line", "start": [0, 0], "end": [1, 0]}],
            "constraints": [{"type": "fixed", "geometry": "a"}],
        }}], "result": "profile",
    })
    assert normalize_feature_graph(graph.as_dict()).revision == graph.revision


@pytest.mark.parametrize("explicit_loops", [False, True])
def test_sketch_rejects_disconnected_cycles_in_one_loop(explicit_loops):
    geometry = []
    for prefix, offset in (("a", 0), ("b", 3)):
        points = [[offset, 0], [offset + 1, 0], [offset, 1]]
        geometry.extend({"id": f"{prefix}{i}", "type": "line", "start": points[i],
                         "end": points[(i + 1) % 3]} for i in range(3))
    parameters = {"geometry": geometry}
    if explicit_loops:
        parameters["loops"] = [[item["id"] for item in geometry]]
    with pytest.raises(FeatureGraphError, match="互不连接的闭环"):
        normalize_feature_graph({
            "schema_version": "particraft-feature/v1", "units": "m",
            "features": [{"id": "profile", "kind": "sketch", "parameters": parameters}],
            "result": "profile",
        })


def test_sketch_fixed_geometry_is_not_moved_by_relations():
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "profile", "kind": "sketch", "parameters": {
            "closed": False,
            "solve_constraints": True,
            "geometry": [
                {"id": "base", "type": "line", "start": [0, 0], "end": [1, 0.1]},
                {"id": "locked", "type": "line", "start": [2, 1], "end": [2.5, 1.5]},
            ],
            "constraints": [
                {"type": "fixed", "geometry": "locked"},
                {"type": "parallel", "geometry1": "base", "geometry2": "locked"},
            ],
        }}], "result": "profile",
    })
    geometry = {item["id"]: item for item in graph.features[0].parameters["geometry"]}
    assert geometry["locked"]["end"] == [2.5, 1.5]
    assert math.isclose(geometry["base"]["end"][1], geometry["base"]["end"][0])
    solution = graph.features[0].parameters["constraint_solution"]
    assert solution["converged"] is True
    assert solution["exact_solver"] is True


def test_sketch_coincident_rejects_invalid_point_combination():
    with pytest.raises(FeatureGraphError, match="point1=center 不适用于几何 edge"):
        normalize_feature_graph({
            "schema_version": "particraft-feature/v1", "units": "m",
            "features": [{"id": "profile", "kind": "sketch", "parameters": {
                "geometry": [
                    {"id": "edge", "type": "line", "start": [0, 0], "end": [1, 0]},
                    {"id": "round", "type": "circle", "center": [0, 0], "radius": 0.2},
                ],
                "constraints": [{"type": "coincident", "geometry1": "edge", "geometry2": "round",
                                 "point1": "center", "point2": "center"}],
            }}], "result": "profile",
        })


def test_sketch_constraint_combination_diagnostics_reports_only_proven_conflicts():
    diagnostics = _constraint_combination_diagnostics([
        {"type": "parallel", "geometry": "a", "geometry2": "b"},
        {"type": "perpendicular", "geometry": "a", "geometry2": "b"},
        {"type": "length", "geometry": "a", "value": 1.0},
        {"type": "length", "geometry": "a", "value": 2.0},
    ])
    assert diagnostics["has_conflict"] is True
    assert diagnostics["conflict_count"] == 2


def test_sketch_constraint_combination_diagnostics_reports_redundant_and_self_coincident_constraints():
    diagnostics = _constraint_combination_diagnostics([
        {"type": "horizontal", "geometry": "edge"},
        {"type": "horizontal", "geometry": "edge"},
        {"type": "coincident", "geometry1": "edge", "geometry2": "edge",
         "point1": "start", "point2": "end"},
    ])
    assert diagnostics["has_redundant"] is True
    assert diagnostics["redundant_count"] == 1
    assert diagnostics["has_conflict"] is True
    assert any("同一几何" in item["reason"] for item in diagnostics["conflicts"])


def test_sketch_relation_aliases_entities_and_points_are_canonicalized():
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "profile", "kind": "sketch", "parameters": {
            "closed": False,
            "solve_constraints": True,
            "geometry": [{"id": "base", "type": "line", "start": [0, 0], "end": [1, 0]},
                         {"id": "joined", "type": "line", "start": [2, 1], "end": [3, 1]}],
            "constraints": [{"type": "coincident", "entities": ["base", "joined"],
                             "points": ["end", "start"]}],
        }}], "result": "profile",
    })
    parameters = graph.features[0].parameters
    constraint = parameters["constraints"][0]
    assert constraint["geometry"] == "base"
    assert constraint["geometry2"] == "joined"
    assert constraint["point1"] == "end"
    assert constraint["point2"] == "start"
    assert parameters["geometry"][1]["start"] == [1.0, 0.0]
    assert parameters["constraint_solution"]["exact_solver"] is True


def test_sketch_circle_and_arc_are_supported_by_open_cascade(tmp_path):
    model = {"schema_version": "particraft-feature/v1", "units": "m", "features": [
        {"id": "profile", "kind": "sketch", "parameters": {"geometry": [
            {"id": "ring", "type": "circle", "center": [0, 0], "radius": 0.05}
        ]}},
        {"id": "solid", "kind": "extrude", "input": "profile", "parameters": {"direction": [0, 0, 0.1]}}
    ], "result": "solid"}
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03, "output_msh": str(tmp_path / "circle-sketch.msh")})["mesh"]
    assert mesh["element_blocks"]


def test_sketch_rotated_ellipse_extrudes_with_exact_brep_metrics(tmp_path):
    model = {"schema_version": "particraft-feature/v1", "units": "m", "features": [
        {"id": "profile", "kind": "sketch", "parameters": {"geometry": [
            {"id": "oval", "type": "ellipse", "center": [0.2, -0.1],
             "major_radius": 0.08, "minor_radius": 0.03, "rotation_degrees": 27}
        ]}},
        {"id": "solid", "kind": "extrude", "input": "profile", "parameters": {"direction": [0, 0, 0.02]}}
    ], "result": "solid"}
    graph = normalize_feature_graph(model)
    geometry = graph.features[0].parameters["geometry"][0]
    assert geometry["type"] == "ellipse"
    assert graph.features[0].parameters["constraint_status"]["initial_dof"] == 5
    result = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.015,
                       "output_msh": str(tmp_path / "ellipse-sketch.msh")})["mesh"]
    assert result["element_blocks"]
    assert result["geometry_metrics"]["solid_count"] == 1
    assert math.isclose(result["geometry_metrics"]["solid_volume"], math.pi * 0.08 * 0.03 * 0.02, rel_tol=1e-8)


def test_sketch_multiple_loops_extrudes_an_inner_hole(tmp_path):
    model = {"schema_version": "particraft-feature/v1", "units": "m", "features": [
        {"id": "profile", "kind": "sketch", "parameters": {
            "geometry": [
                {"id": "e1", "type": "line", "start": [0, 0], "end": [1, 0]},
                {"id": "e2", "type": "line", "start": [1, 0], "end": [1, 1]},
                {"id": "e3", "type": "line", "start": [1, 1], "end": [0, 1]},
                {"id": "e4", "type": "line", "start": [0, 1], "end": [0, 0]},
                {"id": "hole", "type": "circle", "center": [0.5, 0.5], "radius": 0.2},
            ],
            "loops": [["e1", "e2", "e3", "e4"], ["hole"]],
        }},
        {"id": "solid", "kind": "extrude", "input": "profile", "parameters": {"direction": [0, 0, 0.2]}},
    ], "result": "solid"}
    graph = normalize_feature_graph(model)
    assert graph.features[0].parameters["loops"] == [["e1", "e2", "e3", "e4"], ["hole"]]
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.15,
                     "output_msh": str(tmp_path / "multi-loop.msh")})["mesh"]
    assert mesh["element_blocks"]
    assert mesh["feature_entity_counts"]["solid"] >= 1


def test_sketch_loops_must_cover_each_geometry_once():
    with pytest.raises(FeatureGraphError, match="不能同时属于多个轮廓"):
        normalize_feature_graph({"schema_version": "particraft-feature/v1", "units": "m", "features": [
            {"id": "profile", "kind": "sketch", "parameters": {
                "geometry": [
                    {"id": "a", "type": "line", "start": [0, 0], "end": [1, 0]},
                    {"id": "b", "type": "line", "start": [1, 0], "end": [0, 0]},
                ], "loops": [["a", "b"], ["a"]],
            }},
        ], "result": "profile"})


def test_closed_sketch_reports_disconnected_loop_before_occ_evaluation():
    with pytest.raises(FeatureGraphError, match="不是闭合连接轮廓"):
        normalize_feature_graph({
            "schema_version": "particraft-feature/v1", "units": "m",
            "features": [{"id": "profile", "kind": "sketch", "parameters": {
                "geometry": [
                    {"id": "a", "type": "line", "start": [0, 0], "end": [1, 0]},
                    {"id": "b", "type": "line", "start": [1, 0], "end": [1, 1]},
                    {"id": "c", "type": "line", "start": [2, 0], "end": [3, 0]},
                    {"id": "d", "type": "line", "start": [3, 0], "end": [3, 1]},
                ],
                "loops": [["a", "b", "c", "d"]],
            }}], "result": "profile",
        })


def test_studio_can_load_saved_feature_source_for_further_editing(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    models = tmp_path / "models"
    models.mkdir()
    source = box_with_cut()
    source["title"] = "带孔底座"
    (models / "带孔底座.feature.json").write_text(json.dumps(source, ensure_ascii=False), encoding="utf8")
    (models / "带孔底座.mesh.json").write_text(json.dumps({
        "feature_revision": normalize_feature_graph(source).revision,
        "feature_entity_counts": {"base": 1, "tool": 1, "result": 4},
        "feature_entities": {"result": [
            {"dimension": 2, "tag": 8, "bbox": [0, 0, 0, 1, 1, 0]},
            {"dimension": 2, "tag": 9, "bbox": [0, 0, 1, 1, 1, 1]},
            {"dimension": 3, "tag": 7, "bbox": [0, 0, 0, 1, 1, 1]},
        ]},
        "quality": {"non_positive": 0}, "geometry_metrics": {
            "solid_count": 1, "solid_volume": 1.0,
            "bbox_dimensions": [1.0, 1.0, 1.0], "center_of_mass": [0.5, 0.5, 0.5],
            "zero_extent_axes": [], "degenerate_bbox": False,
        }, "mesh_size": 0.1, "element_order": 1, "units": "m",
    }, ensure_ascii=False), encoding="utf8")
    adapter = StudioAdapter.__new__(StudioAdapter)
    result = adapter.load_cad_feature_graph({"filename": "带孔底座.feature.json"})
    assert result["feature_revision"] == normalize_feature_graph(source).revision
    assert result["model"]["result"] == "result"
    assert result["mesh_info"]["feature_entity_counts"]["result"] == 4
    assert result["mesh_info"]["geometry_metrics"]["solid_volume"] == 1.0
    assert result["mesh_info"]["stale"] is False
    assert result["mesh_info"]["feature_entities"]["result"][2]["bbox"] == [0, 0, 0, 1, 1, 1]
    selected = adapter.select_cad_topology({"filename": "带孔底座.feature.json", "feature_id": "result", "dimension": 3,
                                            "axis": 0, "value": 0.5, "tolerance": 0.6,
                                            "expected_revision": result["feature_revision"]})
    assert selected["status"] == "matched"
    assert selected["matches"][0]["tag"] == 7
    top = adapter.select_cad_topology({"filename": "带孔底座.mesh.json", "feature_id": "result", "dimension": 2,
                                       "axis": 2, "side": "max", "tolerance": 1e-8,
                                       "expected_revision": result["feature_revision"]})
    assert top["status"] == "matched"
    assert [match["tag"] for match in top["matches"]] == [9]
    stale = adapter.select_cad_topology({"filename": "带孔底座.mesh.json", "expected_revision": "old-revision"})
    assert stale["status"] == "stale"
    assert stale["matches"] == []


def test_retired_feature_graph_retains_its_asset_compatibility_schema():
    tools = {name: (description, schema) for name, description, schema in EXTRA_TOOLS}
    assert "load_cad_feature_graph" in tools
    description, schema = tools["load_cad_feature_graph"]
    assert "已退役" in description and "现有资产兼容" in description
    assert schema["required"] == ["filename"]
    assert schema["properties"]["filename"]["type"] == "string"


def test_feature_graph_builds_a_real_boolean_display_mesh():
    graph = normalize_feature_graph(box_with_cut())
    mesh, summary = build_feature_mesh(graph)
    assert mesh.n_points > 0
    assert mesh.n_cells > 0
    assert summary["result"] == "result"
    assert summary["bounds"] == [[0.0, 1.0], [0.0, 1.0], [0.0, 1.0]]


def test_topology_key_selects_revision_local_entity_without_occ_tag(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}}],
        "result": "body",
    })
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03,
                     "output_msh": str(tmp_path / "body.msh")})["mesh"]
    mesh_path = tmp_path / "models" / "body.mesh.json"
    mesh_path.parent.mkdir()
    mesh_path.write_text(json.dumps(mesh), encoding="utf8")
    key = mesh["feature_entities"]["body"][0]["topology_key"]
    record = mesh["feature_entities"]["body"][0]
    assert record["entity_type"] == "body"
    assert record["semantic_key"] == key
    assert len(record["center"]) == 3
    assert "adjacent_entities" in record
    adapter = StudioAdapter.__new__(StudioAdapter)
    selected = adapter.select_cad_topology({"filename": "body.mesh.json", "topology_key": key,
                                            "expected_revision": graph.revision})
    assert selected["count"] == 1
    assert selected["matches"][0]["topology_key"] == key
    assert selected["matches"][0]["entity_type"] == "body"
    assert selected["matches"][0]["geometry_type"] == "volume"
    assert selected["matches"][0]["semantic_key"] == key
    top = adapter.select_cad_topology({"filename": "body.mesh.json", "feature_id": "body",
                                       "dimension": 2, "geometry_type": "plane",
                                       "axis": 2, "side": "max", "expected_revision": graph.revision})
    assert top["status"] == "matched"
    assert len(top["matches"]) == 1
    assert top["matches"][0]["geometry_type"] == "plane"
    normal_top = adapter.select_cad_topology({"filename": "body.mesh.json", "feature_id": "body",
                                              "dimension": 2, "geometry_type": "plane",
                                              "normal": [0, 0, 1], "expected_revision": graph.revision})
    assert normal_top["status"] == "matched"
    assert len(normal_top["matches"]) == 1
    assert normal_top["matches"][0]["normal"][2] > 0.99
    edges = adapter.select_cad_topology({"filename": "body.mesh.json", "feature_id": "body",
                                         "dimension": 1, "geometry_type": "line",
                                         "adjacent_geometry_type": "plane", "adjacent_relation": "upward",
                                         "expected_revision": graph.revision})
    assert edges["status"] == "matched"
    assert len(edges["matches"]) == 12
    assert all(any(item.get("geometry_type") == "plane" for item in match["adjacent_semantics"])
               for match in edges["matches"])


def test_topology_migration_scores_adjacent_semantic_geometry(tmp_path):
    old = {
        "feature_revision": "old",
        "feature_entities": {"body": [{
            "feature_id": "body", "dimension": 1, "entity_type": "edge",
            "geometry_type": "line", "topology_key": "old-edge", "semantic_key": "old-edge",
            "center": [0.5, 0.0, 0.0], "bbox": [0.0, 0.0, 0.0, 1.0, 0.0, 0.0],
            "adjacent_semantics": [
                {"relation": "upward", "dimension": 2, "entity_type": "face", "geometry_type": "plane"},
                {"relation": "downward", "dimension": 0, "entity_type": "vertex", "geometry_type": "point"},
            ],
        }]},
    }
    current = {
        "feature_revision": "new",
        "feature_entities": {"body": [
            {
                "feature_id": "body", "dimension": 1, "entity_type": "edge",
                "geometry_type": "line", "topology_key": "new-edge-good", "semantic_key": "new-edge-good",
                "center": [0.5, 0.0, 0.0], "bbox": [0.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                "adjacent_semantics": [
                    {"relation": "upward", "dimension": 2, "entity_type": "face", "geometry_type": "plane"},
                    {"relation": "downward", "dimension": 0, "entity_type": "vertex", "geometry_type": "point"},
                ],
            },
            {
                "feature_id": "body", "dimension": 1, "entity_type": "edge",
                "geometry_type": "line", "topology_key": "new-edge-wrong", "semantic_key": "new-edge-wrong",
                "center": [0.5, 0.0, 0.0], "bbox": [0.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                "adjacent_semantics": [
                    {"relation": "upward", "dimension": 2, "entity_type": "face", "geometry_type": "cylinder"},
                    {"relation": "downward", "dimension": 0, "entity_type": "vertex", "geometry_type": "point"},
                ],
            },
        ]},
    }
    migration = _topology_migration_candidates(old, current)
    candidate = migration["candidates"][0]
    assert candidate["status"] in {"candidate", "ambiguous"}
    assert candidate["candidates"][0]["topology_key"] == "new-edge-good"
    assert candidate["candidates"][0]["adjacency_status"] == "unchanged"
    assert "adjacency_signature_equal" in candidate["candidates"][0]["reasons"]


def test_topology_migration_proposes_renamed_feature_candidate():
    old = {
        "feature_revision": "old",
        "feature_entities": {"old_body": [{
            "feature_id": "old_body", "dimension": 3, "entity_type": "body",
            "geometry_type": "volume", "topology_key": "old-body", "semantic_key": "old-body",
            "center": [0.5, 0.5, 0.5], "bbox": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
            "adjacent_semantics": [],
        }]},
    }
    current = {
        "feature_revision": "new",
        "feature_entities": {"renamed_body": [{
            "feature_id": "renamed_body", "dimension": 3, "entity_type": "body",
            "geometry_type": "volume", "topology_key": "new-body", "semantic_key": "new-body",
            "center": [0.5, 0.5, 0.5], "bbox": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
            "adjacent_semantics": [],
        }]},
    }
    migration = _topology_migration_candidates(old, current)
    candidate = migration["candidates"][0]
    assert candidate["status"] == "candidate"
    assert candidate["current_feature_id"] == "renamed_body"
    assert candidate["candidates"][0]["feature_id"] == "renamed_body"
    assert candidate["candidates"][0]["old_feature_id"] == "old_body"
    assert "feature_id_changed" in candidate["candidates"][0]["reasons"]


def test_topology_migration_scores_boolean_source_provenance():
    old = {
        "feature_revision": "old",
        "feature_entities": {"old_cut": [{
            "feature_id": "old_cut", "dimension": 2, "entity_type": "face",
            "geometry_type": "plane", "topology_key": "old-face", "semantic_key": "old-face",
            "center": [0.5, 0.5, 0.0], "bbox": [0.0, 0.0, 0.0, 1.0, 1.0, 0.0],
            "source_features": ["base", "tool"], "adjacent_semantics": [],
        }]},
    }
    current = {
        "feature_revision": "new",
        "feature_entities": {"new_cut": [{
            "feature_id": "new_cut", "dimension": 2, "entity_type": "face",
            "geometry_type": "plane", "topology_key": "new-face", "semantic_key": "new-face",
            "center": [0.5, 0.5, 0.0], "bbox": [0.0, 0.0, 0.0, 1.0, 1.0, 0.0],
            "source_features": ["base", "new_tool"], "adjacent_semantics": [],
        }]},
    }
    migration = _topology_migration_candidates(old, current)
    candidate = migration["candidates"][0]["candidates"][0]
    assert candidate["feature_id"] == "new_cut"
    assert candidate["old_source_features"] == ["base", "tool"]
    assert candidate["source_features"] == ["base", "new_tool"]
    assert "source_features_overlap" in candidate["reasons"]


def test_topology_migration_prioritizes_current_result_branch():
    def record(feature_id, topology_key, center):
        return {"feature_id": feature_id, "dimension": 3, "entity_type": "body",
                "geometry_type": "volume", "topology_key": topology_key,
                "semantic_key": topology_key, "center": center,
                "bbox": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0], "adjacent_semantics": []}
    old = {"feature_revision": "old", "result_feature": "cut",
           "feature_entities": {"base": [record("base", "old-base", [0.5, 0.5, 0.5])],
                                 "cut": [record("cut", "old-cut", [0.5, 0.5, 0.5])]}}
    current = {"feature_revision": "new", "result_feature": "cut",
               "feature_entities": {"base": [record("base", "new-base", [0.5, 0.5, 0.5])],
                                     "cut": [record("cut", "new-cut", [0.5, 0.5, 0.5])]}}
    migration = _topology_migration_candidates(old, current)
    assert migration["candidates"][0]["feature_id"] == "cut"
    assert migration["current_result_feature"] == "cut"


def test_feature_mesh_control_applies_local_size_to_feature_boundary(tmp_path):
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.2, 0.1, 0.1]}}],
        "result": "body", "mesh_controls": [{"feature": "body", "size": 0.02}],
    })
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05,
                     "output_msh": str(tmp_path / "controlled.msh")})["mesh"]
    assert mesh["mesh_controls"] == [{"feature": "body", "size": 0.02, "point_count": 8, "entity_count": 1}]


def test_feature_mesh_control_can_select_semantic_surface(tmp_path):
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.2, 0.1, 0.1]}}],
        "result": "body",
        "mesh_controls": [{"feature": "body", "size": 0.02, "entity": "surface",
                            "where": {"axis": 2, "side": "max", "geometry_type": "plane"}}],
    })
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05,
                     "output_msh": str(tmp_path / "surface-controlled.msh")})["mesh"]
    assert mesh["mesh_controls"][0]["entity"] == "surface"
    assert mesh["mesh_controls"][0]["where"] == {"axis": 2, "tolerance": 1e-8, "side": "max", "geometry_type": "plane"}
    assert mesh["mesh_controls"][0]["entity_count"] == 1
    assert mesh["quality"]["non_positive"] == 0


def test_feature_mesh_control_can_select_edges_by_adjacent_surface(tmp_path):
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.2, 0.1, 0.1]}}],
        "result": "body",
        "mesh_controls": [{"feature": "body", "size": 0.02, "entity": "edge",
                            "where": {"adjacent_geometry_type": "plane", "adjacent_relation": "upward"}}],
    })
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05,
                     "output_msh": str(tmp_path / "edge-controlled.msh")})["mesh"]
    assert mesh["mesh_controls"][0]["entity"] == "edge"
    assert mesh["mesh_controls"][0]["where"]["adjacent_geometry_type"] == "plane"
    assert mesh["mesh_controls"][0]["entity_count"] > 0
    assert mesh["quality"]["non_positive"] == 0


def test_feature_mesh_control_rejects_empty_semantic_selection(tmp_path):
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.2, 0.1, 0.1]}}],
        "result": "body",
        "mesh_controls": [{"feature": "body", "size": 0.02, "entity": "surface",
                            "where": {"geometry_type": "sphere"}}],
    })
    with pytest.raises(ValueError, match="mesh_controls feature body.*没有匹配到当前结果实体"):
        run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05,
                  "output_msh": str(tmp_path / "surface-missing.msh")})


def test_named_surface_region_selects_by_geometry_type_and_normal(tmp_path):
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.2, 0.1, 0.1]}}],
        "result": "body",
        "named_regions": [{"name": "top_plane", "feature": "body", "entity": "surface",
                            "where": {"geometry_type": "plane", "normal": [0, 0, 1]}}],
    })
    assert graph.named_regions[0]["where"]["geometry_type"] == "plane"
    assert graph.named_regions[0]["where"]["normal"] == [0.0, 0.0, 1.0]
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05,
                     "output_msh": str(tmp_path / "semantic-region.msh")})["mesh"]
    group = next(item for item in mesh["physical_groups"] if item["name"] == "top_plane")
    assert group["dimension"] == 2
    assert group["surface_face_count"] > 0


def test_named_region_is_carried_into_abaqus_element_set(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}}],
        "result": "body", "named_regions": [{"name": "固定底面", "feature": "body", "entity": "volume",
                                                   "where": {"geometry_type": "volume", "adjacent_geometry_type": "plane", "adjacent_relation": "downward",
                                                             "axis": 0, "side": "min"}}],
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03, "element_order": 2, "output_msh": str(tmp_path / "body.msh")})["mesh"]
    deck = _render_abaqus_preview_deck(mesh, "region-test")
    assert mesh["element_blocks"][0]["type"] == "C3D10"
    assert mesh["quality"]["non_positive"] == 0
    assert mesh["feature_revision"] == graph.revision
    assert mesh["feature_entity_counts"]["body"] >= 1
    assert "** Named region: 固定底面 -> PARTICRAFT_REGION_1" in deck
    assert "*ELSET, ELSET=PARTICRAFT_REGION_1" in deck


def test_surface_named_region_is_carried_into_abaqus_node_set(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}}],
        "result": "body", "named_regions": [{"name": "左侧面", "feature": "body", "entity": "surface",
                                                     "where": {"axis": 0, "value": 0, "tolerance": 1e-8}}],
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03, "output_msh": str(tmp_path / "body.msh")})["mesh"]
    deck = _render_abaqus_preview_deck(mesh, "surface-region-test")
    assert "** Named region: 左侧面 -> PARTICRAFT_SURFACE_1" in deck
    assert "*SURFACE, TYPE=ELEMENT, NAME=PARTICRAFT_SURFACE_FACE_1" in deck
    assert "*NSET, NSET=PARTICRAFT_SURFACE_1" in deck


def test_edge_and_vertex_named_regions_map_to_abaqus_node_sets(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}}],
        "result": "body",
        "named_regions": [
            {"name": "外轮廓边", "feature": "body", "entity": "edge",
             "where": {"geometry_type": "line", "adjacent_geometry_type": "plane", "adjacent_relation": "upward", "axis": 2, "side": "min"}},
            {"name": "角点", "feature": "body", "entity": "vertex",
             "where": {"geometry_type": "point", "adjacent_geometry_type": "line", "adjacent_relation": "upward", "axis": 0, "side": "min"}},
        ],
    }
    graph = normalize_feature_graph(model)
    assert graph.named_regions[0]["where"]["adjacent_geometry_type"] == "plane"
    assert graph.named_regions[0]["where"]["adjacent_relation"] == "upward"
    assert graph.named_regions[1]["where"]["adjacent_geometry_type"] == "line"
    assert graph.named_regions[1]["where"]["adjacent_relation"] == "upward"
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03,
                     "output_msh": str(tmp_path / "edge-vertex.msh")})["mesh"]
    groups = {group["name"]: group for group in mesh["physical_groups"]}
    edge = groups["外轮廓边"]
    vertex = groups["角点"]
    assert edge["dimension"] == 1
    assert edge["node_tags"]
    assert edge["element_tags"] == []
    assert edge["abaqus_nset"] == "PARTICRAFT_REGION_1"
    assert vertex["dimension"] == 0
    assert vertex["node_tags"]
    assert vertex["element_tags"] == []
    assert vertex["abaqus_nset"] == "PARTICRAFT_REGION_2"
    deck = _render_abaqus_preview_deck(mesh, "edge-vertex-region-test")
    assert "** Named region: 外轮廓边 -> PARTICRAFT_REGION_1" in deck
    assert "*NSET, NSET=PARTICRAFT_REGION_1" in deck
    assert "** Named region: 角点 -> PARTICRAFT_REGION_2" in deck
    assert "*NSET, NSET=PARTICRAFT_REGION_2" in deck


def test_named_region_can_filter_only_by_adjacent_relation(tmp_path):
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}}],
        "result": "body", "named_regions": [{"name": "所有外边", "feature": "body", "entity": "edge",
                                                   "where": {"adjacent_relation": "upward"}}],
    })
    assert graph.named_regions[0]["where"] == {"adjacent_relation": "upward"}
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03,
                     "output_msh": str(tmp_path / "relation-only.msh")})["mesh"]
    group = next(item for item in mesh["physical_groups"] if item["name"] == "所有外边")
    assert group["dimension"] == 1
    assert group["node_tags"]


def test_boolean_boundary_roles_select_outer_walls_and_inner_cavity(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {
                "origin": [0, 0, 0], "size": [0.2, 0.2, 0.2]}},
            {"id": "tool", "kind": "box", "parameters": {
                "origin": [0.06, 0.06, -0.02], "size": [0.08, 0.08, 0.24]}},
            {"id": "cut", "kind": "difference", "inputs": ["base", "tool"]},
        ],
        "result": "cut",
        "named_regions": [
            {"name": "外壁", "feature": "cut", "entity": "surface",
             "where": {"boundary_role": "outer"}},
            {"name": "孔壁", "feature": "cut", "entity": "surface",
             "where": {"boundary_role": "inner"}},
        ],
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.1,
                     "output_msh": str(tmp_path / "boundary-roles.msh")})["mesh"]
    groups = {group["name"]: group for group in mesh["physical_groups"]}
    assert groups["外壁"]["dimension"] == 2
    assert groups["孔壁"]["dimension"] == 2
    assert groups["外壁"]["surface_face_count"] > 0
    assert groups["孔壁"]["surface_face_count"] > 0
    roles = {record.get("boundary_role") for record in mesh["feature_entities"]["cut"]
             if record.get("dimension") == 2}
    assert {"outer", "inner"}.issubset(roles)


def test_surface_named_region_maps_quadratic_volume_faces(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}}],
        "result": "body", "named_regions": [{"name": "顶面", "feature": "body", "entity": "surface",
                                             "where": {"axis": 2, "value": 0.1, "tolerance": 1e-8}}],
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03, "element_order": 2,
                     "output_msh": str(tmp_path / "quadratic.msh")})["mesh"]
    group = mesh["physical_groups"][0]
    assert group["surface_face_count"] > 0
    assert group["abaqus_surface"] == "PARTICRAFT_SURFACE_FACE_1"
    assert group["abaqus_nset"] == "PARTICRAFT_SURFACE_1"
    deck = _render_abaqus_preview_deck(mesh, "quadratic-surface")
    assert "*ELEMENT, TYPE=C3D10" in deck
    assert "*SURFACE, TYPE=ELEMENT, NAME=PARTICRAFT_SURFACE_FACE_1" in deck


def test_surface_named_region_can_select_minimum_axis_side(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}}],
        "result": "body", "named_regions": [{"name": "左侧面", "feature": "body", "entity": "surface",
                                             "where": {"axis": 0, "side": "min", "tolerance": 1e-8}}],
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03,
                     "output_msh": str(tmp_path / "side.msh")})["mesh"]
    group = mesh["physical_groups"][0]
    assert group["surface_face_count"] > 0
    assert len(group["entities"]) == 1


def test_named_region_failure_is_actionable_instead_of_silent(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}}],
        "result": "body",
        "named_regions": [{"name": "不存在的顶面", "feature": "body", "entity": "surface",
                           "where": {"axis": 2, "side": "min", "geometry_type": "sphere"}}],
    }
    graph = normalize_feature_graph(model)
    with pytest.raises(ValueError, match="命名区域 不存在的顶面 没有匹配到实体.*select_cad_topology"):
        run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03,
                  "output_msh": str(tmp_path / "missing-region.msh")})


def test_named_region_preserves_fem_semantics_for_abaqus(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}}],
        "result": "body",
        "named_regions": [
            {"name": "钢材体", "feature": "body", "material": "Steel", "section": "SolidSteel", "role": "body"},
            {"name": "固定底面", "feature": "body", "entity": "surface",
             "where": {"axis": 2, "side": "min", "tolerance": 1e-8}, "contact": "rigid-wall"},
        ],
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03,
                     "output_msh": str(tmp_path / "semantic.msh")})["mesh"]
    groups = {group["name"]: group for group in mesh["physical_groups"]}
    assert groups["钢材体"]["material"] == "Steel"
    assert groups["钢材体"]["section"] == "SolidSteel"
    assert groups["钢材体"]["role"] == "body"
    assert groups["固定底面"]["contact"] == "rigid-wall"
    deck = _render_abaqus_preview_deck(mesh, "semantic-region-test")
    assert "** FE semantic material: Steel" in deck
    assert "** FE semantic section: SolidSteel" in deck
    assert "** FE semantic contact: rigid-wall" in deck


def test_mesh_manifest_groups_two_contact_surfaces_as_ready_pair(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}}],
        "result": "body", "named_regions": [
            {"name": "底面", "feature": "body", "entity": "surface",
             "where": {"axis": 2, "side": "min", "tolerance": 1e-8}, "contact": "pair"},
            {"name": "顶面", "feature": "body", "entity": "surface",
             "where": {"axis": 2, "side": "max", "tolerance": 1e-8}, "contact": "pair"},
        ],
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03,
                     "output_msh": str(tmp_path / "pair.msh")})["mesh"]
    _render_abaqus_preview_deck(mesh, "pair")
    files = {}
    for name in ("feature_graph", "mesh_json", "mesh_msh", "part_asset", "mesh_input"):
        path = tmp_path / f"{name}.asset"
        path.write_text(name, encoding="utf8")
        files[name] = path
    manifest = _mesh_manifest(mesh, graph, "pair", files, tmp_path)
    pair = manifest["semantic_candidates"]["contact_pairs"][0]
    assert pair["contact"] == "pair"
    assert pair["regions"] == ["底面", "顶面"]
    assert pair["status"] == "ready"
    assert len(pair["abaqus_surfaces"]) == 2


def test_mesh_manifest_groups_control_and_surface_coupling_candidate(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}}],
        "result": "body", "named_regions": [
            {"name": "控制点候选", "feature": "body", "entity": "surface",
             "where": {"axis": 2, "side": "max", "tolerance": 1e-8},
             "role": "control", "coupling": "plate-coupling", "coupling_role": "control"},
            {"name": "耦合面", "feature": "body", "entity": "surface",
             "where": {"axis": 2, "side": "min", "tolerance": 1e-8},
             "role": "coupled", "coupling": "plate-coupling", "coupling_role": "surface"},
        ],
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03,
                     "output_msh": str(tmp_path / "coupling.msh")})["mesh"]
    _render_abaqus_preview_deck(mesh, "coupling")
    files = {}
    for name in ("feature_graph", "mesh_json", "mesh_msh", "part_asset", "mesh_input"):
        path = tmp_path / f"{name}.asset"
        path.write_text(name, encoding="utf8")
        files[name] = path
    manifest = _mesh_manifest(mesh, graph, "coupling", files, tmp_path)
    candidate = manifest["semantic_candidates"]["coupling_pairs"][0]
    assert candidate["coupling"] == "plate-coupling"
    assert candidate["status"] == "ready"
    assert candidate["control_regions"] == ["控制点候选"]
    assert candidate["surface_regions"] == ["耦合面"]


def test_cad_semantic_review_subject_is_stable_and_lists_candidates(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    models = tmp_path / "models"
    models.mkdir()
    mesh_asset = models / "plate.mesh.inp"
    mesh_asset.write_text("*NODE\n1,0,0,0\n", encoding="utf8")
    (models / "plate.mesh.manifest.json").write_text(json.dumps({
        "feature_revision": "rev-1",
        "semantic_candidates": {
            "contact_pairs": [{"contact": "wall", "regions": ["bottom"], "status": "needs_pairing"}],
            "coupling_pairs": [{"coupling": "plate", "regions": ["control", "surface"], "status": "ready"}],
        },
    }, ensure_ascii=False), encoding="utf8")
    adapter = ComputeTools()
    first = adapter._cad_semantic_review(tmp_path, "models/plate.mesh.inp")
    second = adapter._cad_semantic_review(tmp_path, "models/plate.mesh.inp")
    assert first is not None and second is not None
    assert first["subject"] == second["subject"]
    assert first["manifest_file"] == "models/plate.mesh.manifest.json"
    assert "接触 wall" in first["description"]
    assert "耦合 plate" in first["description"]


def test_step_import_is_meshed_by_the_isolated_cad_worker(tmp_path):
    import gmsh
    (tmp_path / "models").mkdir()
    gmsh.initialize([], False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("source")
        gmsh.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.1)
        gmsh.model.occ.synchronize()
        gmsh.write(str(tmp_path / "models" / "box.step"))
    finally:
        gmsh.finalize()
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "cad", "kind": "import_cad", "parameters": {"path": "models/box.step"}}],
        "result": "cad",
    })
    mesh = run_gmsh({"graph": graph.as_dict(), "project_root": str(tmp_path), "mesh_size": 0.03,
                     "output_msh": str(tmp_path / "models" / "box.msh")})["mesh"]
    assert mesh["nodes"]
    assert mesh["element_blocks"][0]["type"] == "C3D4"
    report = mesh["import_reports"][0]
    assert report["schema_version"] == "particraft-cad-import-report/v1"
    assert report["path"] == "models/box.step"
    assert report["declared_units"] == "m"
    assert report["unit_status"] == "declared_model_units_only"
    assert report["status"] == "closed_solid"
    assert report["entity_counts"]["3"] == 1
    assert report["repair"]["required"] is False
    assert report["solids"][0]["mass"] > 0
    assert report["geometry_metrics"]["solid_count"] == 1
    assert report["geometry_metrics"]["bbox_dimensions"] == pytest.approx([0.1, 0.1, 0.1], abs=1e-6)
    assert report["geometry_metrics"]["solid_volume"] == pytest.approx(0.001, rel=1e-5)
    assert report["geometry_metrics"]["zero_extent_axes"] == []


def test_step_import_applies_explicit_source_units_and_reports_scale(tmp_path):
    import gmsh
    (tmp_path / "models").mkdir()
    gmsh.initialize([], False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("millimetre-source")
        gmsh.model.occ.addBox(0, 0, 0, 100, 80, 60)
        gmsh.model.occ.synchronize()
        gmsh.write(str(tmp_path / "models" / "millimetre.step"))
    finally:
        gmsh.finalize()
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "cad", "kind": "import_cad", "parameters": {
            "path": "models/millimetre.step", "source_units": "mm",
        }}], "result": "cad",
    })
    mesh = run_gmsh({"graph": graph.as_dict(), "project_root": str(tmp_path), "mesh_size": 0.03,
                     "output_msh": str(tmp_path / "models" / "millimetre.msh")})["mesh"]
    report = mesh["import_reports"][0]
    assert report["source_units"] == "mm"
    assert report["unit_scale"] == 0.001
    assert report["unit_status"] == "explicit_source_units"
    assert report["bounds"] == pytest.approx([0.0, 0.0, 0.0, 0.1, 0.08, 0.06], abs=1e-6)
    assert report["geometry_metrics"]["bbox_dimensions"] == pytest.approx([0.1, 0.08, 0.06], abs=1e-6)
    assert report["geometry_metrics"]["solid_volume"] == pytest.approx(0.00048, rel=1e-5)


def test_step_import_rejects_conflicting_source_units_and_explicit_scale(tmp_path):
    import gmsh
    (tmp_path / "models").mkdir()
    gmsh.initialize([], False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("unit-conflict-source")
        gmsh.model.occ.addBox(0, 0, 0, 120, 80, 60)
        gmsh.model.occ.synchronize()
        gmsh.write(str(tmp_path / "models" / "conflict.step"))
    finally:
        gmsh.finalize()
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "cad", "kind": "import_cad", "parameters": {
            "path": "models/conflict.step", "source_units": "mm", "unit_scale": 1.0,
        }}], "result": "cad",
    })
    with pytest.raises(CadImportDiagnostic, match="source_units=.*unit_scale=.*冲突") as error:
        run_gmsh({"graph": graph.as_dict(), "project_root": str(tmp_path), "mesh_size": 0.03,
                  "output_msh": str(tmp_path / "conflict.msh")})
    assert error.value.diagnostic == {
        "kind": "cad_unit_conflict",
        "feature_id": "cad",
        "source_units": "mm",
        "target_units": "m",
        "provided_scale": 1.0,
        "expected_scale": 0.001,
        "action": "只保留 source_units，或将 unit_scale 改为 expected_scale",
    }
    assert "正确换算比例应为 0.001" in _format_gmsh_worker_error(
        {"error": str(error.value), "diagnostic": error.value.diagnostic}
    )


def test_cad_heal_requires_explicit_confirmation():
    with pytest.raises(FeatureGraphError, match="repair_confirmed"):
        normalize_feature_graph({
            "schema_version": "particraft-feature/v1", "units": "m",
            "features": [{"id": "cad", "kind": "import_cad", "parameters": {
                "path": "models/shape.step", "repair": {"mode": "heal"},
            }}], "result": "cad",
        })


def test_cad_heal_repair_options_must_be_boolean():
    with pytest.raises(FeatureGraphError, match="repair.fix_small_edges 必须是布尔值"):
        normalize_feature_graph({
            "schema_version": "particraft-feature/v1", "units": "m",
            "features": [{"id": "cad", "kind": "import_cad", "parameters": {
                "path": "models/shape.step",
                "repair": {"mode": "heal", "confirmed": True, "fix_small_edges": "yes"},
            }}], "result": "cad",
        })


def test_gmsh_import_repair_options_are_not_coerced_from_strings(tmp_path):
    import gmsh
    (tmp_path / "models").mkdir()
    gmsh.initialize([], False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("repair-option-source")
        gmsh.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.1)
        gmsh.model.occ.synchronize()
        gmsh.write(str(tmp_path / "models" / "shape.step"))
    finally:
        gmsh.finalize()
    graph = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "cad", "kind": "import_cad", "parameters": {
            "path": "models/shape.step",
            "repair": {"mode": "heal", "confirmed": True, "fix_small_edges": "false"},
        }}], "result": "cad",
    }
    with pytest.raises(ValueError, match="repair\\.fix_small_edges 必须是布尔值"):
        run_gmsh({"graph": graph, "project_root": str(tmp_path),
                  "mesh_size": 0.03, "output_msh": str(tmp_path / "models" / "shape.msh")})


def test_cad_heal_is_recorded_when_explicitly_confirmed(tmp_path):
    import gmsh
    (tmp_path / "models").mkdir()
    gmsh.initialize([], False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("heal-source")
        gmsh.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.1)
        gmsh.model.occ.synchronize()
        gmsh.write(str(tmp_path / "models" / "heal.step"))
    finally:
        gmsh.finalize()
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "cad", "kind": "import_cad", "parameters": {
            "path": "models/heal.step", "repair": {"mode": "heal", "confirmed": True,
                                                       "fix_small_edges": False, "sew_faces": True},
        }}], "result": "cad",
    })
    mesh = run_gmsh({"graph": graph.as_dict(), "project_root": str(tmp_path), "mesh_size": 0.03,
                     "output_msh": str(tmp_path / "models" / "heal.msh")})["mesh"]
    repair = mesh["import_reports"][0]["repair"]
    assert repair["mode"] == "heal"
    assert repair["confirmed"] is True
    assert repair["performed"] is True
    assert repair["options"]["fix_small_edges"] is False
    assert repair["options"]["sew_faces"] is True
    assert repair["options"]["make_solids"] is True
    assert repair["before_counts"]["3"] == 1
    assert repair["after_counts"]["3"] == 1
    assert repair["geometry_changed"] is False
    assert repair["topology_reconfirmation_required"] is False
    assert repair["topology_reconfirmation_reasons"] == []
    assert len(repair["before_geometry"]) >= 1
    assert len(repair["after_geometry"]) >= 1
    assert any("几何指纹未改变" in item for item in repair["suggested_actions"])


def test_cad_deduplicate_removes_coincident_imported_solids_and_reports_counts(tmp_path):
    import gmsh
    (tmp_path / "models").mkdir()
    gmsh.initialize([], False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("duplicate-source")
        gmsh.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.1)
        gmsh.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.1)
        gmsh.model.occ.synchronize()
        gmsh.write(str(tmp_path / "models" / "duplicate.step"))
    finally:
        gmsh.finalize()

    base = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "cad", "kind": "import_cad", "parameters": {
            "path": "models/duplicate.step",
        }}], "result": "cad",
    }
    unchanged = run_gmsh({
        "graph": normalize_feature_graph(base).as_dict(),
        "project_root": str(tmp_path), "mesh_size": 0.03,
        "output_msh": str(tmp_path / "models" / "duplicate-raw.msh"),
    })["mesh"]["import_reports"][0]
    assert unchanged["entity_counts"]["3"] == 2

    repaired = dict(base)
    repaired["features"] = [{"id": "cad", "kind": "import_cad", "parameters": {
        "path": "models/duplicate.step",
        "repair": {"mode": "deduplicate", "confirmed": True},
    }}]
    report = run_gmsh({
        "graph": normalize_feature_graph(repaired).as_dict(),
        "project_root": str(tmp_path), "mesh_size": 0.03,
        "output_msh": str(tmp_path / "models" / "duplicate-clean.msh"),
    })["mesh"]["import_reports"][0]
    assert report["entity_counts"]["3"] == 1
    assert report["repair"]["mode"] == "deduplicate"
    assert report["repair"]["performed"] is True
    assert report["repair"]["before_counts"]["3"] == 2
    assert report["repair"]["after_counts"]["3"] == 1
    assert report["repair"]["geometry_changed"] is True
    assert report["repair"]["topology_reconfirmation_required"] is True
    assert "geometry_changed" in report["repair"]["topology_reconfirmation_reasons"]
    assert "entity_counts_changed" in report["repair"]["topology_reconfirmation_reasons"]
    assert len(report["repair"]["before_geometry"]) == 2
    assert len(report["repair"]["after_geometry"]) == 1
    assert any("重新确认" in item for item in report["repair"]["suggested_actions"])


def test_cad_deduplicate_must_be_the_first_geometry_node(tmp_path):
    import gmsh
    (tmp_path / "models").mkdir()
    gmsh.initialize([], False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("duplicate-after-base")
        gmsh.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.1)
        gmsh.model.occ.addBox(0, 0, 0, 0.1, 0.1, 0.1)
        gmsh.model.occ.synchronize()
        gmsh.write(str(tmp_path / "models" / "duplicate-after-base.step"))
    finally:
        gmsh.finalize()
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [0.2, 0.2, 0.2]}},
            {"id": "cad", "kind": "import_cad", "parameters": {
                "path": "models/duplicate-after-base.step",
                "repair": {"mode": "deduplicate", "confirmed": True},
            }},
        ], "result": "cad",
    })
    with pytest.raises(ValueError, match="第一个几何节点"):
        run_gmsh({"graph": graph.as_dict(), "project_root": str(tmp_path), "mesh_size": 0.03,
                  "output_msh": str(tmp_path / "models" / "duplicate-after-base.msh")})


def test_profile_extrude_and_fillet_are_exact_solid_operations(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "profile", "kind": "rectangle", "parameters": {"origin": [0, 0, 0], "size": [0.1, 0.1]}},
            {"id": "solid", "kind": "extrude", "input": "profile", "parameters": {"direction": [0, 0, 0.1]}},
            {"id": "round", "kind": "fillet", "input": "solid", "parameters": {"radius": 0.01}},
        ],
        "result": "round",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03, "output_msh": str(tmp_path / "round.msh")})["mesh"]
    assert mesh["nodes"]
    assert mesh["quality"]["non_positive"] == 0


def test_chamfer_is_an_exact_open_cascade_operation(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "bevel", "kind": "chamfer", "input": "body", "parameters": {"distance": 0.01}},
        ],
        "result": "bevel",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03, "output_msh": str(tmp_path / "bevel.msh")})["mesh"]
    assert mesh["element_blocks"]
    assert mesh["quality"]["non_positive"] == 0


def test_partition_creates_conformal_base_regions_and_excludes_tools(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [1.0, 1.0, 1.0]}},
            {"id": "divider", "kind": "box", "parameters": {
                "origin": [0.4, 0.0, 0.0], "size": [0.2, 1.0, 1.0]}},
            {"id": "partitioned", "kind": "partition", "inputs": ["base", "divider"]},
        ],
        "result": "partitioned",
        "named_regions": [
            {"name": "左分区", "feature": "partitioned", "entity": "volume",
             "where": {"axis": 0, "side": "min"}, "section": "left"},
            {"name": "右分区", "feature": "partitioned", "entity": "volume",
             "where": {"axis": 0, "side": "max"}, "section": "right"},
        ],
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.25,
                     "output_msh": str(tmp_path / "partition.msh")})["mesh"]
    assert sum(1 for item in mesh["feature_entities"]["partitioned"] if item["dimension"] == 3) == 3
    assert mesh["quality"]["non_positive"] == 0
    groups = {item["name"]: item for item in mesh["physical_groups"]}
    assert groups["左分区"]["dimension"] == 3
    assert groups["右分区"]["dimension"] == 3
    assert len(groups["左分区"]["entities"]) == 1
    assert len(groups["右分区"]["entities"]) == 1


def test_partition_can_explicitly_keep_tool_regions(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [1.0, 1.0, 1.0]}},
            {"id": "insert", "kind": "box", "parameters": {
                "origin": [0.4, 0.0, 0.0], "size": [0.2, 1.0, 1.0]}},
            {"id": "partitioned", "kind": "partition", "inputs": ["base", "insert"],
             "parameters": {"keep_tools": True}},
        ],
        "result": "partitioned",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.25,
                     "output_msh": str(tmp_path / "partition-with-tool.msh")})["mesh"]
    # The overlapping tool is deduplicated by OCC correspondence; keeping it
    # explicit must not create duplicate physical solids or invalid cells.
    assert sum(1 for item in mesh["feature_entities"]["partitioned"] if item["dimension"] == 3) == 3
    assert mesh["quality"]["non_positive"] == 0


def test_partition_handles_multiple_tools_in_one_fragment_operation(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [1.0, 1.0, 1.0]}},
            {"id": "left_cut", "kind": "box", "parameters": {
                "origin": [0.2, 0.0, 0.0], "size": [0.1, 1.0, 1.0]}},
            {"id": "right_cut", "kind": "box", "parameters": {
                "origin": [0.7, 0.0, 0.0], "size": [0.1, 1.0, 1.0]}},
            {"id": "tools", "kind": "compound", "inputs": ["left_cut", "right_cut"]},
            {"id": "partitioned", "kind": "partition", "inputs": ["base", "tools"]},
        ],
        "result": "partitioned",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.25,
                     "output_msh": str(tmp_path / "multi-partition.msh")})["mesh"]
    assert sum(1 for item in mesh["feature_entities"]["partitioned"] if item["dimension"] == 3) == 5
    assert mesh["quality"]["non_positive"] == 0


def test_partition_rejects_disjoint_tool_instead_of_silently_returning_base(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [1.0, 1.0, 1.0]}},
            {"id": "tool", "kind": "box", "parameters": {
                "origin": [2.0, 0.0, 0.0], "size": [0.2, 1.0, 1.0]}},
            {"id": "partitioned", "kind": "partition", "inputs": ["base", "tool"]},
        ],
        "result": "partitioned",
    }
    graph = normalize_feature_graph(model)
    with pytest.raises(ValueError, match="与基体包围盒不相交"):
        run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.25,
                  "output_msh": str(tmp_path / "disjoint-partition.msh")})


def test_datum_plane_is_a_real_surface_and_can_partition_a_solid(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [0.2, 0.1, 0.1]}},
            {"id": "mid_plane", "kind": "datum_plane", "parameters": {
                "origin": [0.1, 0.05, 0.05], "normal": [1, 0, 0], "size": [0.2, 0.2]}},
            {"id": "partitioned", "kind": "partition", "inputs": ["base", "mid_plane"]},
        ],
        "result": "partitioned",
    }
    graph = normalize_feature_graph(model)
    assert graph.features[1].parameters["normal"] == [1.0, 0.0, 0.0]
    display, summary = build_feature_mesh(graph)
    assert display.n_cells > 0
    for actual, expected in zip(summary["bounds"], [[0.0, 0.2], [0.0, 0.1], [0.0, 0.1]]):
        assert actual == pytest.approx(expected)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05,
                     "output_msh": str(tmp_path / "datum-plane-partition.msh")})["mesh"]
    assert sum(1 for item in mesh["feature_entities"]["mid_plane"] if item["dimension"] == 2) == 1
    assert sum(1 for item in mesh["feature_entities"]["partitioned"] if item["dimension"] == 3) == 2
    assert mesh["quality"]["non_positive"] == 0


def test_datum_plane_rejects_an_in_plane_axis_parallel_to_normal():
    with pytest.raises(FeatureGraphError, match="x_direction"):
        normalize_feature_graph({
            "schema_version": "particraft-feature/v1", "units": "m",
            "features": [{"id": "plane", "kind": "datum_plane", "parameters": {
                "normal": [0, 0, 1], "x_direction": [0, 0, 2], "size": [1, 1]}}],
            "result": "plane",
        })


def test_partition_rejects_a_non_solid_base_with_actionable_message(tmp_path):
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "profile", "kind": "rectangle", "parameters": {"size": [1.0, 1.0]}},
            {"id": "cut", "kind": "box", "parameters": {"size": [0.2, 1.0, 1.0]}},
            {"id": "bad", "kind": "partition", "inputs": ["profile", "cut"]},
        ],
        "result": "bad",
    })
    with pytest.raises(ValueError, match="分区特征 bad 的第一个输入必须包含实体体"):
        run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.2,
                  "output_msh": str(tmp_path / "invalid-partition.msh")})


def test_fillet_and_chamfer_can_select_edges_by_semantic_side(tmp_path):
    for kind, parameter_name in (("fillet", "radius"), ("chamfer", "distance")):
        model = {
            "schema_version": "particraft-feature/v1", "units": "m",
            "features": [
                {"id": "body", "kind": "box", "parameters": {"size": [0.2, 0.2, 0.2]}},
                {"id": "edge_edit", "kind": kind, "input": "body", "parameters": {
                    parameter_name: 0.01,
                    "edge_selectors": [{"axis": 2, "side": "max", "geometry_type": "line"}],
                }},
            ],
            "result": "edge_edit",
        }
        graph = normalize_feature_graph(model)
        mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03,
                         "output_msh": str(tmp_path / f"{kind}-semantic.msh")})["mesh"]
        assert mesh["element_blocks"]
        assert mesh["quality"]["non_positive"] == 0


def test_edge_edit_failure_reports_actionable_geometry_diagnostics(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "round", "kind": "fillet", "input": "body", "parameters": {"radius": 0.2}},
        ],
        "result": "round",
    }
    graph = normalize_feature_graph(model)
    with pytest.raises(ValueError, match="圆角特征 round 无法生成.*缩小 radius") as error:
        run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03,
                  "output_msh": str(tmp_path / "invalid-round.msh")})
    message = str(error.value)
    assert "edge_diagnostics=" in message
    assert "geometry_type" in message
    assert "length_range" in message


def test_edge_selector_mismatch_reports_candidate_edge_diagnostics(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "body", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "round", "kind": "fillet", "input": "body", "parameters": {
                "radius": 0.01,
                "edge_selectors": [{"geometry_type": "circle", "axis": 2, "side": "max"}],
            }},
        ],
        "result": "round",
    }
    graph = normalize_feature_graph(model)
    with pytest.raises(ValueError, match="edge_selectors 没有匹配到输入边") as error:
        run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03,
                  "output_msh": str(tmp_path / "selector-mismatch.msh")})
    message = str(error.value)
    assert "edge_diagnostics=" in message
    assert '"edge_count":12' in message
    assert '"adjacent_face_geometry_types"' in message


def test_thicken_creates_exact_hollow_solid_and_removes_selected_face(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "body", "kind": "box", "parameters": {"size": [0.2, 0.2, 0.2]}},
            {"id": "shell", "kind": "thicken", "input": "body", "parameters": {
                "thickness": 0.02,
                "remove_faces": [{"axis": 2, "side": "max"}],
            }},
        ],
        "result": "shell",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.08,
                     "output_msh": str(tmp_path / "shell.msh")})["mesh"]
    assert mesh["element_blocks"]
    assert mesh["quality"]["non_positive"] == 0
    assert mesh["feature_entity_counts"]["shell"] > 0


def test_thicken_handles_multiple_independent_compound_solids(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "left", "kind": "box", "parameters": {"size": [0.2, 0.2, 0.2]}},
            {"id": "right", "kind": "box", "parameters": {
                "origin": [0.3, 0, 0], "size": [0.2, 0.2, 0.2]}},
            {"id": "assembly", "kind": "compound", "inputs": ["left", "right"]},
            {"id": "shell", "kind": "thicken", "input": "assembly", "parameters": {
                "thickness": 0.02, "remove_faces": [{"axis": 2, "side": "max"}]}},
        ],
        "result": "shell",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.08,
                     "output_msh": str(tmp_path / "compound-shell.msh")})["mesh"]
    assert mesh["element_blocks"]
    assert mesh["quality"]["non_positive"] == 0
    assert mesh["feature_entity_counts"]["shell"] > 100


def test_thicken_rejects_ambiguous_open_face_selector():
    with pytest.raises(FeatureGraphError, match="axis 时还必须提供 side 或 value"):
        normalize_feature_graph({
            "schema_version": "particraft-feature/v1", "units": "m",
            "features": [
                {"id": "body", "kind": "box", "parameters": {"size": [0.2, 0.2, 0.2]}},
                {"id": "shell", "kind": "thicken", "input": "body", "parameters": {
                    "thickness": 0.02, "remove_faces": [{"axis": 2}],
                }},
            ],
            "result": "shell",
        })


def test_edge_and_shell_selector_aliases_reject_conflicting_values():
    with pytest.raises(FeatureGraphError, match="edge_selectors 与 edges 参数冲突"):
        normalize_feature_graph({
            "schema_version": "particraft-feature/v1", "units": "m",
            "features": [
                {"id": "body", "kind": "box", "parameters": {"size": [0.2, 0.2, 0.2]}},
                {"id": "round", "kind": "fillet", "input": "body", "parameters": {
                    "radius": 0.01,
                    "edge_selectors": [{"axis": 2, "side": "max"}],
                    "edges": [{"axis": 0, "side": "min"}],
                }},
            ],
            "result": "round",
        })
    with pytest.raises(FeatureGraphError, match="remove_faces 与 open_faces 参数冲突"):
        normalize_feature_graph({
            "schema_version": "particraft-feature/v1", "units": "m",
            "features": [
                {"id": "body", "kind": "box", "parameters": {"size": [0.2, 0.2, 0.2]}},
                {"id": "shell", "kind": "thicken", "input": "body", "parameters": {
                    "thickness": 0.02,
                    "remove_faces": [{"axis": 2, "side": "max"}],
                    "open_faces": [{"axis": 0, "side": "min"}],
                }},
            ],
            "result": "shell",
        })


def test_compound_keeps_multiple_solids_separate(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "left", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "right", "kind": "box", "parameters": {"origin": [0.2, 0, 0], "size": [0.1, 0.1, 0.1]}},
            {"id": "assembly", "kind": "compound", "inputs": ["left", "right"]},
        ],
        "result": "assembly",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03, "output_msh": str(tmp_path / "assembly.msh")})["mesh"]
    assert len(mesh["nodes"]) > 200
    assert mesh["quality"]["non_positive"] == 0


def test_nested_compound_manifest_flattens_leaf_parts_and_preserves_instances(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "copy", "kind": "instance", "input": "base", "parameters": {
                "label": "copy", "matrix": [[1, 0, 0, 0.3], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]}},
            {"id": "nested", "kind": "compound", "inputs": ["base", "copy"]},
            {"id": "other", "kind": "box", "parameters": {"origin": [0.6, 0, 0], "size": [0.1, 0.1, 0.1]}},
            {"id": "assembly", "kind": "compound", "inputs": ["nested", "other"]},
        ],
        "result": "assembly",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05,
                     "output_msh": str(tmp_path / "nested-assembly.msh")})["mesh"]
    assembly = mesh["abaqus_assembly"]
    assert {part["source_feature"] for part in assembly["parts"]} == {"base", "other"}
    assert not any(part["source_feature"] == "nested" for part in assembly["parts"])
    assert {item["id"] for item in assembly["instances"]} == {"copy", "base-identity", "other-identity"}
    assert mesh["quality"]["non_positive"] == 0


def test_mirror_and_linear_pattern_are_exact_recomputable_features(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "body", "kind": "box", "parameters": {"origin": [0.1, 0, 0], "size": [0.1, 0.1, 0.1]}},
            {"id": "mirrored", "kind": "mirror", "input": "body", "parameters": {"point": [0, 0, 0], "normal": [1, 0, 0]}},
            {"id": "array", "kind": "pattern_linear", "input": "mirrored", "parameters": {"direction": [1, 0, 0], "spacing": 0.3, "count": 3}},
        ],
        "result": "array",
    }
    graph = normalize_feature_graph(model)
    display, _ = build_feature_mesh(graph)
    assert display.n_points > 0
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05, "output_msh": str(tmp_path / "array.msh")})["mesh"]
    coordinates = [node[1] for node in mesh["nodes"]]
    assert min(coordinates) < 0
    assert max(coordinates) - min(coordinates) > 0.6
    assert mesh["quality"]["non_positive"] == 0


def test_circular_pattern_keeps_independent_solid_instances(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "body", "kind": "box", "parameters": {"origin": [0.2, 0, 0], "size": [0.1, 0.1, 0.1]}},
            {"id": "array", "kind": "pattern_circular", "input": "body", "parameters": {
                "axis_origin": [0, 0, 0], "axis_direction": [0, 0, 1], "angle_degrees": 360, "count": 4,
            }},
        ],
        "result": "array",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05, "output_msh": str(tmp_path / "circular.msh")})["mesh"]
    assert len(mesh["nodes"]) > 20
    assert mesh["quality"]["non_positive"] == 0


def test_coplanar_polygon_profile_can_be_extruded_and_meshed(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "profile", "kind": "polygon", "parameters": {"points": [[0, 0, 0], [0.2, 0, 0], [0.25, 0.1, 0], [0.1, 0.2, 0], [0, 0.1, 0]]}},
            {"id": "solid", "kind": "extrude", "input": "profile", "parameters": {"direction": [0, 0, 0.1]}},
        ],
        "result": "solid",
    }
    graph = normalize_feature_graph(model)
    display, _ = build_feature_mesh(graph)
    assert display.n_points > 0
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05, "output_msh": str(tmp_path / "polygon.msh")})["mesh"]
    assert mesh["element_blocks"]
    assert mesh["quality"]["non_positive"] == 0


def test_polygon_rejects_duplicate_or_non_coplanar_points():
    base = {"schema_version": "particraft-feature/v1", "units": "m", "features": [], "result": "profile"}
    duplicate = dict(base, features=[{"id": "profile", "kind": "polygon", "parameters": {
        "points": [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 0, 0]]}}])
    with pytest.raises(FeatureGraphError, match="重复点"):
        normalize_feature_graph(duplicate)
    non_coplanar = dict(base, features=[{"id": "profile", "kind": "polygon", "parameters": {
        "points": [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0.1]]}}])
    with pytest.raises(FeatureGraphError, match="共面"):
        normalize_feature_graph(non_coplanar)

    self_intersecting = dict(base, features=[{"id": "profile", "kind": "polygon", "parameters": {
        "points": [[0, 0, 0], [1, 1, 0], [0, 1, 0], [1, 0, 0]]}}])
    with pytest.raises(FeatureGraphError, match="自相交"):
        normalize_feature_graph(self_intersecting)


def test_profile_sweep_follows_a_polyline_with_open_cascade(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "profile", "kind": "disk", "parameters": {"center": [0, 0, 0], "radius": 0.05}},
            {"id": "path", "kind": "polyline", "parameters": {"points": [[0, 0, 0], [0, 0, 0.2]]}},
            {"id": "solid", "kind": "sweep", "inputs": ["profile", "path"], "parameters": {"trihedron": "DiscreteTrihedron"}},
        ],
        "result": "solid",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.04, "output_msh": str(tmp_path / "sweep.msh")})["mesh"]
    assert mesh["element_blocks"]
    assert mesh["quality"]["non_positive"] == 0


def test_abaqus_mesh_rejects_surface_only_result_with_actionable_error(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [{"id": "surface", "kind": "rectangle", "parameters": {
            "origin": [0, 0, 0], "size": [0.2, 0.1],
        }}],
        "result": "surface",
    }
    graph = normalize_feature_graph(model)
    with pytest.raises(ValueError, match="当前结果没有三维实体体") as error:
        run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.03,
                  "output_msh": str(tmp_path / "surface.msh")})
    assert "thicken/shell" in str(error.value)


def test_sweep_handles_a_sharp_polyline_with_segment_fusion(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "profile", "kind": "disk", "parameters": {"center": [0, 0, 0], "radius": 0.05}},
            {"id": "path", "kind": "polyline", "parameters": {"points": [[0, 0, 0], [0, 0, 0.2], [0.2, 0, 0.2]]}},
            {"id": "solid", "kind": "sweep", "inputs": ["profile", "path"]},
        ],
        "result": "solid",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.04,
                     "output_msh": str(tmp_path / "corner-sweep.msh")})["mesh"]
    assert mesh["element_blocks"]
    assert mesh["quality"]["non_positive"] == 0


def test_sweep_fuses_three_path_segments_without_losing_the_profile(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "profile", "kind": "disk", "parameters": {"center": [0, 0, 0], "radius": 0.01}},
            {"id": "path", "kind": "polyline", "parameters": {"points": [[0, 0, 0], [0, 0, 0.04], [0.04, 0, 0.04], [0.04, 0.04, 0.04]]}},
            {"id": "solid", "kind": "sweep", "inputs": ["profile", "path"], "parameters": {"trihedron": "DiscreteTrihedron"}},
        ],
        "result": "solid",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.02,
                     "output_msh": str(tmp_path / "three-segment-sweep.msh")})["mesh"]
    assert mesh["element_blocks"]
    assert mesh["quality"]["non_positive"] == 0


def test_multi_section_loft_generates_a_solid(tmp_path):
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "lower", "kind": "rectangle", "parameters": {"origin": [-0.05, -0.05, 0], "size": [0.1, 0.1]}},
            {"id": "upper", "kind": "rectangle", "parameters": {"origin": [-0.1, -0.1, 0.3], "size": [0.2, 0.2]}},
            {"id": "solid", "kind": "loft", "inputs": ["lower", "upper"], "parameters": {"make_solid": True, "make_ruled": False}},
        ],
        "result": "solid",
    }
    graph = normalize_feature_graph(model)
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.05, "output_msh": str(tmp_path / "loft.msh")})["mesh"]
    assert mesh["element_blocks"]
    assert mesh["quality"]["non_positive"] == 0


def test_feature_graph_evaluates_dependencies_even_when_declared_out_of_order():
    value = box_with_cut()
    value["features"] = [value["features"][2], value["features"][0], value["features"][1]]
    graph = normalize_feature_graph(value)
    mesh, _ = build_feature_mesh(graph)
    assert mesh.n_points > 0


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda value: value["features"].append({"id": "base", "kind": "sphere", "parameters": {"radius": 1}}), "重复"),
        (lambda value: value["features"].__setitem__(0, {"id": "base", "kind": "unknown", "parameters": {}}), "不支持"),
        (lambda value: value["features"].__getitem__(2)["inputs"].__setitem__(0, "missing"), "不存在"),
    ],
)
def test_invalid_feature_graph_never_silently_downgrades(mutate, message):
    value = box_with_cut()
    mutate(value)
    with pytest.raises(FeatureGraphError, match=message):
        normalize_feature_graph(value)


def test_feature_graph_cycle_is_reported():
    value = {
        "schema_version": "particraft-feature/v1",
        "features": [
            {"id": "a", "kind": "transform", "input": "b", "parameters": {"matrix": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]}},
            {"id": "b", "kind": "transform", "input": "a", "parameters": {"matrix": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]}},
        ],
    }
    with pytest.raises(FeatureGraphError, match="循环"):
        normalize_feature_graph(value)


def test_studio_tool_saves_parametric_source_and_display_mesh_for_native_solver(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.workflow = lambda *args, **kwargs: {"solver": {"adapter": "abaqus", "id": "abaqus-test"}}
    class FakeCompute:
        def upload_model(self, payload):
            self.payload = payload
            return {"file_id": "file-preview"}
        def validate_model(self, file_id, installation_id):
            return {"validation_id": "validation-preview", "node_count": 8, "element_count": 5}
    adapter.compute_client = lambda: FakeCompute()
    result = adapter.create_cad_feature_graph({"model": box_with_cut(), "title": "带孔底座", "mesh_size": 0.2})
    assert result["ok"] is True
    assert (tmp_path / result["feature_file"]).is_file()
    assert (tmp_path / result["geometry_file"]).is_file()
    assert (tmp_path / result["mesh_file"]).is_file()
    assert (tmp_path / result["mesh_asset_file"]).is_file()
    assert all(ord(char) < 128 for char in Path(result["mesh_asset_file"]).name), "Abaqus 网格资产文件名必须是 ASCII"
    assert (tmp_path / result["mesh_manifest_file"]).is_file()
    mesh_manifest = json.loads((tmp_path / result["mesh_manifest_file"]).read_text(encoding="utf8"))
    assert mesh_manifest["schema_version"] == "particraft-mesh-manifest/v1"
    assert mesh_manifest["mesh"]["mesh_controls"] == []
    assert mesh_manifest["feature_signatures"]["base"]["sha256"]
    assert mesh_manifest["semantic_candidates"]["contact_pairs"] == [{
        "contact": "base-contact", "regions": ["固定底面"],
        "abaqus_surfaces": ["PARTICRAFT_REGION_1"], "status": "needs_pairing",
    }]
    assert mesh_manifest["assets"]["mesh_json"]["sha256"]
    assert mesh_manifest["assets"]["mesh_input"]["sha256"]
    part_asset = tmp_path / result["part_asset_file"]
    assert part_asset.is_file()
    part_text = part_asset.read_text(encoding="utf8")
    assert "*PART, NAME=PARTICRAFT_GEOMETRY" in part_text
    assert "*ASSEMBLY, NAME=PARTICRAFT_ASSEMBLY" in part_text
    assert "*INSTANCE, NAME=PARTICRAFT_INSTANCE_GEOMETRY, PART=PARTICRAFT_GEOMETRY" in part_text
    assert "** Named region: 固定底面" in part_text
    assert "*ELSET, ELSET=PARTICRAFT_REGION_1" in part_text
    assert result["mesh"]["volume_nodes"] > 0
    assert result["mesh"]["quality"]["non_positive"] == 0
    assert result["validation_id"] == "validation-preview"
    assert result["abaqus_feature_sets"]["result"]["name"] == "PARTICRAFT_FEATURE_RESULT"
    assert result["abaqus_feature_sets"]["result"]["element_labels"]
    mesh_json = json.loads((tmp_path / result["mesh_data_file"]).read_text(encoding="utf8"))
    assert mesh_json["abaqus_feature_sets"]["result"]["name"] == "PARTICRAFT_FEATURE_RESULT"
    cached = adapter.create_cad_feature_graph({"model": box_with_cut(), "title": "带孔底座", "mesh_size": 0.2})
    assert cached["mesh"]["mesh_cache"]["status"] == "hit"
    assert cached["mesh"]["mesh_cache"]["key"] == result["mesh"]["mesh_cache"]["key"]

    edited = adapter.edit_cad_feature_graph({"filename": result["feature_file"], "operations": [
        {"action": "replace_parameters", "feature_id": "base", "parameters": {"size": [1.2, 1, 1]}},
    ]})
    impact = edited["change_impact"]
    assert impact["schema_version"] == "particraft-mesh-impact/v1"
    assert impact["stale"] is True
    assert impact["modified_features"] == ["base"]
    assert "result" in impact["affected_features"]
    assert impact["recompute_plan"]["changed_features"] == ["base"]
    assert impact["recompute_plan"]["dependency_closure"] == impact["affected_features"]
    assert impact["recompute_plan"]["reusable_assets_are_candidates_only"] is True
    assert any(item["name"] == "固定底面" for item in impact["affected_regions"])
    assert impact["affected_contact_candidates"][0]["status"] == "needs_pairing"
    assert impact["needs_mesh_regeneration"] is True
    assert impact["topology_selection_allowed"] is False
    recomputed = adapter.create_cad_feature_graph({
        "model": edited["model"], "title": "带孔底座", "mesh_size": 0.2,
    })
    migration = recomputed["topology_migration"]
    assert migration["schema_version"] == "particraft-topology-migration/v1"
    assert migration["source_feature_revision"] != migration["current_feature_revision"]
    assert migration["candidate_count"] > 0
    assert migration["requires_agent_or_user_confirmation"] is True


def test_studio_reuses_mesh_for_unreferenced_construction_edit(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.workflow = lambda *args, **kwargs: {"solver": {"adapter": "abaqus", "id": "abaqus-test"}}

    class FakeCompute:
        def upload_model(self, payload):
            return {"file_id": "file-preview"}

        def validate_model(self, file_id, installation_id):
            return {"validation_id": "validation-preview", "node_count": 8, "element_count": 5}

    adapter.compute_client = lambda: FakeCompute()
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "construction", "kind": "sketch", "parameters": {
                "geometry": [{"id": "edge", "type": "line", "start": [0, 0], "end": [0.1, 0]}],
                "closed": False,
            }},
        ],
        "result": "base",
    }
    first = adapter.create_cad_feature_graph({"model": model, "title": "增量构造线", "mesh_size": 0.2})
    edited = adapter.edit_cad_feature_graph({"filename": first["feature_file"], "operations": [
        {"action": "replace_parameters", "feature_id": "construction", "parameters": {
            "geometry": [{"id": "edge", "type": "line", "start": [0, 0], "end": [0.2, 0]}],
            "closed": False,
        }},
    ]})
    assert edited["change_impact"]["affected_features"] == ["construction"]
    reused = adapter.create_cad_feature_graph({
        "model": edited["model"], "title": "增量构造线", "mesh_size": 0.2,
        "reuse_manifest": first["mesh_manifest_file"], "incremental_recompute": True,
    })
    assert reused["mesh"]["mesh_cache"]["status"] == "incremental_hit"
    assert reused["incremental_recompute"]["scope"] == "unreferenced_features_without_volume_elements"
    assert reused["incremental_recompute"]["changed_features"] == ["construction"]
    assert reused["mesh"]["volume_nodes"] == first["mesh"]["volume_nodes"]


def test_studio_partially_recomputes_changed_compound_component(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.workflow = lambda *args, **kwargs: {"solver": {"adapter": "abaqus", "id": "abaqus-test"}}

    class FakeCompute:
        def upload_model(self, payload):
            return {"file_id": "file-partial"}

        def validate_model(self, file_id, installation_id):
            return {"validation_id": "validation-partial", "node_count": 16, "element_count": 2}

    adapter.compute_client = lambda: FakeCompute()
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "left", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "right", "kind": "box", "parameters": {"origin": [0.3, 0, 0], "size": [0.1, 0.1, 0.1]}},
            {"id": "assembly", "kind": "compound", "inputs": ["left", "right"]},
        ],
        "result": "assembly",
    }
    first = adapter.create_cad_feature_graph({"model": model, "title": "局部装配重算", "mesh_size": 0.08})
    edited = adapter.edit_cad_feature_graph({"filename": first["feature_file"], "operations": [
        {"action": "replace_parameters", "feature_id": "right", "parameters": {
            "origin": [0.5, 0, 0], "size": [0.1, 0.1, 0.1],
        }},
    ]})
    assert edited["change_impact"]["affected_features"] == ["assembly", "right"]
    partial = adapter.create_cad_feature_graph({
        "model": edited["model"], "title": "局部装配重算", "mesh_size": 0.08,
        "reuse_manifest": first["mesh_manifest_file"], "incremental_recompute": True,
    })
    assert partial["mesh"]["mesh_cache"]["status"] == "partial_incremental_hit"
    assert partial["incremental_recompute"]["scope"] == "compound_independent_components"
    assert partial["incremental_recompute"]["changed_components"] == ["right"]
    assert partial["incremental_recompute"]["reused_components"] == ["left"]
    assert partial["mesh"]["volume_elements"] > 0
    assert partial["mesh"]["quality"]["non_positive"] == 0
    assert partial["topology_migration"]["requires_agent_or_user_confirmation"] is True


def test_studio_partially_recomputes_changed_compound_instance_transform(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.workflow = lambda *args, **kwargs: {"solver": {"adapter": "abaqus", "id": "abaqus-test"}}

    class FakeCompute:
        def upload_model(self, payload):
            return {"file_id": "file-partial-instance"}

        def validate_model(self, file_id, installation_id):
            return {"validation_id": "validation-partial-instance", "node_count": 16, "element_count": 2}

    adapter.compute_client = lambda: FakeCompute()
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "copy", "kind": "instance", "input": "base", "parameters": {
                "label": "可移动副本", "matrix": [[1, 0, 0, 0.3], [0, 1, 0, 0],
                                                        [0, 0, 1, 0], [0, 0, 0, 1]],
            }},
            {"id": "assembly", "kind": "compound", "inputs": ["base", "copy"]},
        ],
        "result": "assembly",
    }
    first = adapter.create_cad_feature_graph({"model": model, "title": "局部实例重算", "mesh_size": 0.08})
    edited = adapter.edit_cad_feature_graph({"filename": first["feature_file"], "operations": [
        {"action": "replace_parameters", "feature_id": "copy", "parameters": {
            "label": "可移动副本", "matrix": [[1, 0, 0, 0.5], [0, 1, 0, 0],
                                                    [0, 0, 1, 0], [0, 0, 0, 1]],
        }},
    ]})
    partial = adapter.create_cad_feature_graph({
        "model": edited["model"], "title": "局部实例重算", "mesh_size": 0.08,
        "reuse_manifest": first["mesh_manifest_file"], "incremental_recompute": True,
    })
    assert partial["mesh"]["mesh_cache"]["status"] == "partial_incremental_hit"
    instances = partial["abaqus_assembly"]["instances"]
    copy_instances = [item for item in instances if item.get("id") == "copy"]
    assert copy_instances and copy_instances[0]["matrix"][0][3] == 0.5


def test_gmsh_meshes_only_result_volume_and_ignores_unused_solid_branch(tmp_path):
    graph = normalize_feature_graph({
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "unused", "kind": "sphere", "parameters": {"center": [1, 1, 1], "radius": 0.2}},
        ],
        "result": "base",
    })
    mesh = run_gmsh({"graph": graph.as_dict(), "mesh_size": 0.2, "output_msh": str(tmp_path / "result-only.msh")})["mesh"]
    assert "base" in mesh["feature_element_tags"]
    assert "unused" not in mesh["feature_element_tags"]
    assert set(mesh["feature_entities"]) == {"base"}


def test_part_asset_splits_compound_instances_and_emits_translation(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.workflow = lambda *args, **kwargs: {"solver": {"adapter": "abaqus", "id": "abaqus-test"}}

    class FakeCompute:
        def upload_model(self, payload):
            return {"file_id": "file-preview"}

        def validate_model(self, file_id, installation_id):
            return {"validation_id": "validation-preview", "node_count": 16, "element_count": 2}

    adapter.compute_client = lambda: FakeCompute()
    model = {
        "schema_version": "particraft-feature/v1", "units": "m",
        "features": [
            {"id": "base", "kind": "box", "parameters": {"size": [0.1, 0.1, 0.1]}},
            {"id": "copy", "kind": "instance", "input": "base", "parameters": {
                "label": "translated copy", "matrix": [[1, 0, 0, 0.3], [0, 1, 0, 0],
                                                            [0, 0, 1, 0], [0, 0, 0, 1]]}},
            {"id": "assembly", "kind": "compound", "inputs": ["base", "copy"]},
        ], "result": "assembly",
    }
    result = adapter.create_cad_feature_graph({"model": model, "title": "装配骨架", "mesh_size": 0.08})
    text = (tmp_path / result["part_asset_file"]).read_text(encoding="utf8")
    assert "*PART, NAME=PARTICRAFT_PART_BASE" in text
    assert "*INSTANCE, NAME=PARTICRAFT_INSTANCE_TRANSLATED_COPY, PART=PARTICRAFT_PART_BASE" in text
    assert "*INSTANCE, NAME=PARTICRAFT_INSTANCE_BASE, PART=PARTICRAFT_PART_BASE" in text
    assert "0.3, 0, 0" in text


def test_abaqus_instance_placement_decomposes_rigid_rotation_and_rejects_scale():
    rotation = _abaqus_instance_placement([
        [0, -1, 0, 0.2], [1, 0, 0, -0.1], [0, 0, 1, 0.0], [0, 0, 0, 1]
    ])
    assert rotation["supported"] is True
    assert rotation["angle_degrees"] == pytest.approx(90.0)
    assert rotation["axis"] == pytest.approx([0.0, 0.0, 1.0])
    assert rotation["translation"] == pytest.approx([0.2, -0.1, 0.0])
    scaled = _abaqus_instance_placement([
        [2, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]
    ])
    assert scaled["supported"] is False
