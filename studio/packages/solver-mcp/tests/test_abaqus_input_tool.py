from types import SimpleNamespace
import base64
import hashlib
import json
import pytest

import tianix_solver_mcp.compute_tools as compute_tools
from tianix_solver_mcp.compute_tools import ComputeTools


def test_create_abaqus_input_tool_keeps_full_deck_and_saves_project_copy(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    calls = []
    client = SimpleNamespace(
        state=lambda: {},
        upload_model=lambda payload: calls.append(("upload", payload)) or {"file_id": "file-1"},
        validate_model=lambda file_id, installation: calls.append(("validate", file_id, installation)) or {
            "validation_id": "validation-1",
            "node_count": 0,
            "element_count": 0,
            "prepared": {"schema_version": "abaqus-deck/v1", "keywords": ["AMPLITUDE"]},
        },
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    deck = "*HEADING\n*AMPLITUDE,NAME=RAMP\n0.,0.,1.,1.\n"
    result = adapter.native_invoke("create_abaqus_input", {"deck": deck, "filename": "custom.inp"}, {"solver": {"adapter": "abaqus", "id": "abq"}})
    assert result["ok"]
    assert (tmp_path / "inputs" / "custom.inp").read_text(encoding="utf8") == deck
    assert calls[0][1]["schema_version"] == "abaqus-deck/v1"
    assert calls[0][1]["deck"] == deck
    assert (tmp_path / "reports" / "abaqus前处理.json").is_file()


def test_edit_abaqus_input_returns_post_edit_inspection(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "abaqus前处理.json").write_text(json.dumps({"input_file": "inputs/model.inp"}), encoding="utf8")
    inspection = {"block_count": 3, "semantic": {"steps": [{"name": "LOAD"}], "sets": []}}
    client = SimpleNamespace(
        state=lambda: {"validation_id": "validation-old"},
        edit_abaqus=lambda validation_id, operations, title: {
            "validation_id": "validation-new", "revision_of": validation_id,
            "summary": inspection, "diff": {"schema_version": "abaqus-deck-diff/v1", "changed": True},
            "prepared": {},
        },
        download_validation_input=lambda validation_id, target: target.parent.mkdir(parents=True, exist_ok=True) or target.write_text("*HEADING\n", encoding="utf8"),
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    result = adapter.native_invoke("edit_abaqus_input", {
        "operations": [{"action": "replace", "keyword": "STATIC", "text": "*STATIC\n0.02, 2.0"}],
    }, {"solver": {"adapter": "abaqus", "id": "abq"}, "validation_id": "validation-old"})
    assert result["ok"] is True
    assert result["validation_id"] == "validation-new"
    assert result["inspection"] == inspection
    assert result["diff"]["schema_version"] == "abaqus-deck-diff/v1"


def test_edit_abaqus_input_preserves_and_recomputes_cad_binding_report(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "abaqus前处理.json").write_text(json.dumps({
        "input_file": "inputs/model.inp", "title": "绑定编辑回归", "mesh_asset": "models/plate.mesh.inp",
        "cad_semantics": {
            "schema_version": "particraft-cad-semantics/v1",
            "regions": [{"name": "top", "feature": "body", "entity": "surface",
                         "abaqus_surface": "PARTICRAFT_SURFACE_FACE_1", "contact": "wall"}],
            "semantic_candidates": {"contact_pairs": [], "coupling_pairs": []},
        },
    }, ensure_ascii=False), encoding="utf8")
    client = SimpleNamespace(
        state=lambda: {"validation_id": "validation-old"},
        edit_abaqus=lambda validation_id, operations, title: {
            "validation_id": "validation-new", "revision_of": validation_id,
            "summary": {"block_count": 2}, "diff": {"schema_version": "abaqus-deck-diff/v1"}, "prepared": {},
        },
        download_validation_input=lambda validation_id, target: target.parent.mkdir(parents=True, exist_ok=True) or target.write_text(
            "*HEADING\n*BOUNDARY\nPARTICRAFT_SURFACE_FACE_1,1,1\n", encoding="utf8"
        ),
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    result = adapter.native_invoke("edit_abaqus_input", {
        "operations": [{"action": "append", "text": "*USER KEYWORD\n"}],
    }, {"solver": {"adapter": "abaqus", "id": "abq"}, "validation_id": "validation-old"})
    assert result["cad_semantics"]["schema_version"] == "particraft-cad-semantics/v1"
    assert result["cad_deck_binding"]["region_bindings"][0]["referenced"] is True
    persisted = json.loads((tmp_path / "reports" / "abaqus前处理.json").read_text(encoding="utf8"))
    assert persisted["cad_deck_binding"]["schema_version"] == "particraft-cad-deck-binding/v1"
    assert persisted["mesh_asset"] == "models/plate.mesh.inp"


def test_edit_abaqus_input_marks_removed_confirmed_binding_as_invalid(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "abaqus前处理.json").write_text(json.dumps({
        "input_file": "inputs/model.inp", "title": "绑定失效回归", "mesh_asset": "models/plate.mesh.inp",
        "cad_semantics": {
            "schema_version": "particraft-cad-semantics/v1",
            "regions": [{"name": "top", "feature": "body", "entity": "surface",
                         "abaqus_surface": "PARTICRAFT_SURFACE_FACE_1"}],
            "semantic_candidates": {"contact_pairs": [], "coupling_pairs": []},
        },
        "semantic_bindings": [{"region": "top", "abaqus_name": "PARTICRAFT_SURFACE_FACE_1", "status": "confirmed"}],
    }, ensure_ascii=False), encoding="utf8")
    client = SimpleNamespace(
        state=lambda: {"validation_id": "validation-old"},
        edit_abaqus=lambda validation_id, operations, title: {
            "validation_id": "validation-new", "revision_of": validation_id,
            "summary": {"block_count": 2}, "diff": {"schema_version": "abaqus-deck-diff/v1"}, "prepared": {},
        },
        download_validation_input=lambda validation_id, target: target.parent.mkdir(parents=True, exist_ok=True) or target.write_text(
            "*HEADING\n*STEP\n*END STEP\n", encoding="utf8"
        ),
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    result = adapter.native_invoke("edit_abaqus_input", {
        "operations": [{"action": "remove", "keyword": "SURFACE"}],
    }, {"solver": {"adapter": "abaqus", "id": "abq"}, "validation_id": "validation-old"})
    assert "semantic_binding_error" in result
    persisted = json.loads((tmp_path / "reports" / "abaqus前处理.json").read_text(encoding="utf8"))
    assert "semantic_binding_error" in persisted
    assert persisted["cad_deck_binding"]["confirmed_bindings"] == []


def test_get_results_reports_raw_odb_when_no_viewer_frames_exist(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    client = SimpleNamespace(
        state=lambda: {"job_id": "run-1"},
        results=lambda job_id: {
            "fields": [], "frames": [], "raw_results_only": True,
            "notes": ["原始 ODB 可下载"], "artifacts": [{"filename": "model.odb"}],
        },
        call=lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("不应读取不存在的帧")),
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    result = adapter.native_invoke("get_results", {}, {"solver": {"adapter": "abaqus", "id": "abq"}})
    assert result["ok"] is True
    assert result["raw_results_only"] is True
    assert result["frame_count"] == 0
    assert result["artifacts"][0]["filename"] == "model.odb"


def test_create_abaqus_input_can_attach_generated_mesh_without_copying_nodes_into_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    mesh = b"*NODE\n1,0,0,0\n*ELEMENT,TYPE=C3D4\n1,1,1,1,1\n"
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "plate.mesh.inp").write_bytes(mesh)
    calls = []
    client = SimpleNamespace(
        state=lambda: {},
        upload_model=lambda payload: calls.append(payload) or {"file_id": "file-1"},
        validate_model=lambda file_id, installation: {"validation_id": "validation-1", "node_count": 1, "element_count": 1},
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    result = adapter.native_invoke("create_abaqus_input", {
        "deck": "*HEADING\n*INCLUDE, INPUT=plate.mesh.inp\n", "mesh_asset": "models/plate.mesh.inp",
    }, {"solver": {"adapter": "abaqus", "id": "abq"}})
    assert result["ok"]
    asset = next(item for item in calls[0]["assets"] if item["path"] == "plate.mesh.inp")
    assert base64.b64decode(asset["content_base64"]) == mesh


def test_create_abaqus_input_rejects_attached_mesh_that_is_not_included(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "plate.mesh.inp").write_text("*NODE\n1,0,0,0\n", encoding="utf8")
    client = SimpleNamespace(
        state=lambda: {},
        upload_model=lambda payload: (_ for _ in ()).throw(AssertionError("未引用网格不应上传")),
        validate_model=lambda *args: (_ for _ in ()).throw(AssertionError("未引用网格不应校验")),
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    with pytest.raises(ValueError, match="deck 没有用 \\*INCLUDE"):
        adapter.native_invoke("create_abaqus_input", {
            "deck": "*HEADING\n*PART, NAME=USER_DEFINED\n*END PART\n",
            "mesh_asset": "models/plate.mesh.inp",
        }, {"solver": {"adapter": "abaqus", "id": "abq"}})


def test_create_abaqus_input_uses_project_reference_for_large_mesh(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(compute_tools, "EXTERNAL_ASSET_THRESHOLD", 1)
    mesh = b"*NODE\n1,0,0,0\n"
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "large.mesh.inp").write_bytes(mesh)
    calls = []
    client = SimpleNamespace(
        state=lambda: {},
        upload_model=lambda payload: calls.append(payload) or {"file_id": "file-1"},
        validate_model=lambda file_id, installation: {"validation_id": "validation-1", "node_count": 1, "element_count": 1},
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    result = adapter.native_invoke("create_abaqus_input", {
        "deck": "*HEADING\n*INCLUDE, INPUT=large.mesh.inp\n", "mesh_asset": "models/large.mesh.inp",
    }, {"solver": {"adapter": "abaqus", "id": "abq"}})
    assert result["ok"]
    assert calls[0]["asset_refs"] == [{"source": "models/large.mesh.inp", "path": "large.mesh.inp"}]
    assert calls[0]["assets"] == []


def test_create_abaqus_input_rejects_mesh_from_stale_feature_revision(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    models = tmp_path / "models"
    models.mkdir()
    mesh_path = models / "plate.mesh.inp"
    mesh_path.write_text("*NODE\n1,0,0,0\n", encoding="utf8")
    feature_path = models / "plate.feature.json"
    feature_path.write_text(json.dumps({
        "schema_version": "particraft-feature/v1", "revision": "rev-current",
        "units": "m", "features": [{"id": "body", "kind": "box", "parameters": {"size": [1, 1, 1]}}],
        "result": "body",
    }), encoding="utf8")
    (models / "plate.mesh.manifest.json").write_text(json.dumps({
        "schema_version": "particraft-mesh-manifest/v1", "feature_revision": "rev-old",
        "assets": {
            "feature_graph": {"path": "models/plate.feature.json",
                              "sha256": hashlib.sha256(feature_path.read_bytes()).hexdigest()},
            "mesh_input": {"path": "models/plate.mesh.inp",
                           "sha256": hashlib.sha256(mesh_path.read_bytes()).hexdigest()},
        },
    }), encoding="utf8")
    client = SimpleNamespace(
        state=lambda: {},
        upload_model=lambda payload: (_ for _ in ()).throw(AssertionError("旧网格不应上传")),
        validate_model=lambda *args: (_ for _ in ()).throw(AssertionError("旧网格不应校验")),
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    with pytest.raises(ValueError, match="属于特征修订 rev-old.*rev-current"):
        adapter.native_invoke("create_abaqus_input", {
            "deck": "*HEADING\n*INCLUDE, INPUT=plate.mesh.inp\n",
            "mesh_asset": "models/plate.mesh.inp",
        }, {"solver": {"adapter": "abaqus", "id": "abq"}})


def test_create_abaqus_input_rejects_mesh_hash_mismatch_before_upload(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    models = tmp_path / "models"
    models.mkdir()
    mesh_path = models / "plate.mesh.inp"
    mesh_path.write_text("*NODE\n1,0,0,0\n", encoding="utf8")
    (models / "plate.mesh.manifest.json").write_text(json.dumps({
        "schema_version": "particraft-mesh-manifest/v1", "feature_revision": "rev-1",
        "assets": {"mesh_input": {"path": "models/plate.mesh.inp", "sha256": "0" * 64}},
    }), encoding="utf8")
    client = SimpleNamespace(
        state=lambda: {},
        upload_model=lambda payload: (_ for _ in ()).throw(AssertionError("损坏网格不应上传")),
        validate_model=lambda *args: (_ for _ in ()).throw(AssertionError("损坏网格不应校验")),
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    with pytest.raises(ValueError, match="内容哈希与语义清单不一致"):
        adapter.native_invoke("create_abaqus_input", {
            "deck": "*HEADING\n*INCLUDE, INPUT=plate.mesh.inp\n",
            "mesh_asset": "models/plate.mesh.inp",
        }, {"solver": {"adapter": "abaqus", "id": "abq"}})


def test_create_abaqus_input_keeps_draft_when_validation_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    client = SimpleNamespace(
        state=lambda: {},
        upload_model=lambda payload: {"file_id": "file-1"},
        validate_model=lambda file_id, installation: (_ for _ in ()).throw(RuntimeError("missing *INCLUDE parts/mesh.inc")),
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    with pytest.raises(RuntimeError, match="missing \\*INCLUDE"):
        adapter.native_invoke("create_abaqus_input", {
            "deck": "*HEADING\n*INCLUDE, INPUT=parts/mesh.inc\n", "filename": "failed.inp",
        }, {"solver": {"adapter": "abaqus", "id": "abq"}})
    assert (tmp_path / "inputs" / "failed.inp").read_text(encoding="utf8").startswith("*HEADING")
    report = json.loads((tmp_path / "reports" / "abaqus前处理.json").read_text(encoding="utf8"))
    assert report["status"] == "validation_failed"
    assert "missing *INCLUDE" in report["error"]


def test_inspect_cad_semantics_returns_compact_solver_bindings(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    models = tmp_path / "models"
    models.mkdir()
    (models / "plate.mesh.inp").write_text("*NODE\n1,0,0,0\n", encoding="utf8")
    (models / "plate.mesh.manifest.json").write_text(json.dumps({
        "schema_version": "particraft-mesh-manifest/v1",
        "title": "语义桥回归", "units": "m", "feature_revision": "rev-1",
        "result_feature": "body", "counts": {"node_count": 1, "element_count": 1},
        "mesh": {"size": 0.01},
        "named_region_signatures": {
            "top": {"name": "top", "feature": "body", "entity": "surface",
                    "role": "load", "where": {"axis": 2, "side": "max"},
                    "material": "steel", "section": "solid", "contact": "pair-1"},
        },
        "physical_groups": [{"name": "top", "abaqus_surface": "PARTICRAFT_SURFACE_FACE_1",
                              "surface_face_count": 4, "element_count": 4, "node_count": 8}],
        "feature_sets": {"body": {"name": "PARTICRAFT_FEATURE_BODY", "element_labels": [1, 2, 3]}},
        "semantic_candidates": {"contact_pairs": [{"contact": "pair-1", "regions": ["top"], "status": "needs_pairing"}],
                                 "coupling_pairs": [], "coupling_regions": []},
        "assembly": {"parts": [{"name": "PARTICRAFT_PART_BODY", "source_feature": "body"}],
                     "instances": [{"id": "body-identity", "name": "PARTICRAFT_INSTANCE_BODY",
                                     "part": "PARTICRAFT_PART_BODY", "label": "body"}]},
        "assets": {}, "import_reports": [],
    }, ensure_ascii=False), encoding="utf8")
    client = SimpleNamespace(state=lambda: {})
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    result = adapter.native_invoke("inspect_cad_semantics", {"mesh_asset": "models/plate.mesh.inp"},
                                   {"solver": {"adapter": "abaqus", "id": "abq"}})
    assert result["ok"] is True
    assert result["schema_version"] == "particraft-cad-semantics/v1"
    assert result["regions"][0]["abaqus_surface"] == "PARTICRAFT_SURFACE_FACE_1"
    assert result["feature_sets"][0]["element_count"] == 3
    assert result["assembly"]["instances"][0]["part"] == "PARTICRAFT_PART_BODY"
    assert result["deck_guidance"]["physical_properties_in_mesh_asset"] is False


def test_inspect_cad_semantics_rejects_missing_manifest(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    models = tmp_path / "models"
    models.mkdir()
    (models / "plate.mesh.inp").write_text("*NODE\n1,0,0,0\n", encoding="utf8")
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: SimpleNamespace(state=lambda: {})
    with pytest.raises(ValueError, match="缺少语义清单"):
        adapter.native_invoke("inspect_cad_semantics", {"mesh_asset": "models/plate.mesh.inp"},
                              {"solver": {"adapter": "abaqus", "id": "abq"}})


def test_cad_deck_binding_report_is_advisory_and_preserves_full_deck_freedom():
    semantics = {
        "regions": [{"name": "top", "feature": "body", "entity": "surface",
                     "abaqus_surface": "PARTICRAFT_SURFACE_FACE_1", "contact": "wall"},
                    {"name": "bottom", "feature": "body", "entity": "surface",
                     "abaqus_surface": "PARTICRAFT_SURFACE_FACE_2", "contact": "wall"}],
        "semantic_candidates": {"contact_pairs": [{"contact": "wall", "regions": ["top", "bottom"], "status": "ready"}],
                                 "coupling_pairs": []},
    }
    report = ComputeTools._cad_deck_binding_report(
        "*SURFACE, NAME=PARTICRAFT_SURFACE_FACE_1\n*USER KEYWORD\n", semantics
    )
    assert report["schema_version"] == "particraft-cad-deck-binding/v1"
    top = next(item for item in report["region_bindings"] if item["name"] == "top")
    assert top["referenced"] is True
    assert report["unreferenced_named_regions"] == ["bottom"]
    assert report["contact_candidates"][0]["status"] == "ready"
    assert "不会自动补写" in report["notes"][1]


def test_create_abaqus_input_returns_cad_binding_report_without_restricting_deck(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    models = tmp_path / "models"
    models.mkdir()
    (models / "plate.mesh.inp").write_text("*NODE\n1,0,0,0\n", encoding="utf8")
    (models / "plate.mesh.manifest.json").write_text(json.dumps({
        "schema_version": "particraft-mesh-manifest/v1",
        "title": "绑定回归", "feature_revision": "rev-1", "units": "m",
        "named_region_signatures": {
            "load_face": {"name": "load_face", "feature": "body", "entity": "surface",
                           "where": {"axis": 2, "side": "max"}},
        },
        "physical_groups": [{"name": "load_face", "abaqus_surface": "PARTICRAFT_SURFACE_FACE_1"}],
        "feature_sets": {"body": {"name": "PARTICRAFT_FEATURE_BODY", "element_labels": [1]}},
        "semantic_candidates": {"contact_pairs": [], "coupling_pairs": [], "coupling_regions": []},
        "assembly": {"parts": [], "instances": []}, "assets": {},
    }, ensure_ascii=False), encoding="utf8")
    calls = []
    client = SimpleNamespace(
        state=lambda: {},
        upload_model=lambda payload: calls.append(payload) or {"file_id": "file-1"},
        validate_model=lambda file_id, installation: {"validation_id": "validation-1", "node_count": 1, "element_count": 1},
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    result = adapter.native_invoke("create_abaqus_input", {
        "deck": "*HEADING\n*USER KEYWORD, FOO=BAR\n*INCLUDE, INPUT=plate.mesh.inp\n*BOUNDARY\nPARTICRAFT_SURFACE_FACE_1,1,1\n",
        "mesh_asset": "models/plate.mesh.inp", "title": "绑定回归",
    }, {"solver": {"adapter": "abaqus", "id": "abq"}})
    assert result["cad_semantics"]["schema_version"] == "particraft-cad-semantics/v1"
    assert result["cad_deck_binding"]["schema_version"] == "particraft-cad-deck-binding/v1"
    assert result["cad_deck_binding"]["region_bindings"][0]["referenced"] is True
    assert (tmp_path / "reports" / "abaqus前处理.json").is_file()
    assert "*USER KEYWORD, FOO=BAR" in calls[0]["deck"]


def test_create_abaqus_input_accepts_explicit_cad_semantic_binding(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    models = tmp_path / "models"
    models.mkdir()
    (models / "plate.mesh.inp").write_text("*NODE\n1,0,0,0\n", encoding="utf8")
    (models / "plate.mesh.manifest.json").write_text(json.dumps({
        "schema_version": "particraft-mesh-manifest/v1", "feature_revision": "rev-1",
        "named_region_signatures": {
            "top": {"name": "top", "feature": "body", "entity": "surface"},
        },
        "physical_groups": [{"name": "top", "abaqus_surface": "PARTICRAFT_SURFACE_FACE_1"}],
        "semantic_candidates": {"contact_pairs": [], "coupling_pairs": [], "coupling_regions": []},
        "assembly": {}, "assets": {},
    }, ensure_ascii=False), encoding="utf8")
    calls = []
    client = SimpleNamespace(
        state=lambda: {},
        upload_model=lambda payload: calls.append(payload) or {"file_id": "file-1"},
        validate_model=lambda *args: {"validation_id": "validation-1", "node_count": 1, "element_count": 1},
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    result = adapter.native_invoke("create_abaqus_input", {
        "deck": "*HEADING\n*INCLUDE, INPUT=plate.mesh.inp\n*SURFACE, NAME=PARTICRAFT_SURFACE_FACE_1\n",
        "mesh_asset": "models/plate.mesh.inp",
        "semantic_bindings": [{"region": "top", "abaqus_name": "PARTICRAFT_SURFACE_FACE_1", "purpose": "加载面"}],
    }, {"solver": {"adapter": "abaqus", "id": "abq"}})
    assert result["semantic_bindings"][0]["status"] == "confirmed"
    assert result["cad_deck_binding"]["confirmed_bindings"][0]["region"] == "top"
    assert json.loads((tmp_path / "reports" / "abaqus前处理.json").read_text(encoding="utf8"))["semantic_bindings"][0]["purpose"] == "加载面"


def test_create_abaqus_input_validates_instance_qualified_binding(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    models = tmp_path / "models"
    models.mkdir()
    (models / "assembly.mesh.inp").write_text("*NODE\n1,0,0,0\n", encoding="utf8")
    (models / "assembly.mesh.manifest.json").write_text(json.dumps({
        "schema_version": "particraft-mesh-manifest/v1", "feature_revision": "rev-1",
        "named_region_signatures": {
            "top": {"name": "top", "feature": "body", "entity": "surface"},
        },
        "physical_groups": [{"name": "top", "abaqus_surface": "PARTICRAFT_SURFACE_FACE_1"}],
        "semantic_candidates": {"contact_pairs": [], "coupling_pairs": [], "coupling_regions": []},
        "assembly": {"instances": [{"name": "PARTICRAFT_INSTANCE_BODY", "part": "PARTICRAFT_PART_BODY"}]},
        "assets": {},
    }, ensure_ascii=False), encoding="utf8")
    client = SimpleNamespace(
        state=lambda: {},
        upload_model=lambda payload: {"file_id": "file-1"},
        validate_model=lambda *args: {"validation_id": "validation-1", "node_count": 1, "element_count": 1},
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    deck = "*HEADING\n*INCLUDE, INPUT=assembly.mesh.inp\n*SURFACE, NAME=PARTICRAFT_SURFACE_FACE_1\n** INSTANCE USE: PARTICRAFT_INSTANCE_BODY.PARTICRAFT_SURFACE_FACE_1\n"
    result = adapter.native_invoke("create_abaqus_input", {
        "deck": deck,
        "mesh_asset": "models/assembly.mesh.inp",
        "semantic_bindings": [{
            "region": "top", "abaqus_name": "PARTICRAFT_SURFACE_FACE_1",
            "instance": "PARTICRAFT_INSTANCE_BODY",
        }],
    }, {"solver": {"adapter": "abaqus", "id": "abq"}})
    assert result["semantic_bindings"][0]["instance"] == "PARTICRAFT_INSTANCE_BODY"
    with pytest.raises(ValueError, match="实例 .* 不存在"):
        adapter.native_invoke("create_abaqus_input", {
            "deck": deck,
            "mesh_asset": "models/assembly.mesh.inp",
            "semantic_bindings": [{
                "region": "top", "abaqus_name": "PARTICRAFT_SURFACE_FACE_1",
                "instance": "MISSING_INSTANCE",
            }],
        }, {"solver": {"adapter": "abaqus", "id": "abq"}})


def test_cad_manifest_integrity_rejects_broken_instance_reference():
    with pytest.raises(ValueError, match="引用了不存在的 PART"):
        ComputeTools._cad_manifest_integrity({
            "named_region_signatures": {},
            "physical_groups": [],
            "assembly": {
                "parts": [{"name": "PART_A"}],
                "instances": [{"name": "INSTANCE_B", "part": "PART_MISSING"}],
            },
        })


def test_cad_manifest_integrity_reports_legacy_region_gap_as_warning():
    result = ComputeTools._cad_manifest_integrity({
        "named_region_signatures": {"top": {"name": "top"}},
        "physical_groups": [],
        "assembly": {"parts": [], "instances": []},
    })
    assert result["status"] == "warning"
    assert result["warnings"]


def test_create_abaqus_input_rejects_unknown_or_unreferenced_cad_binding(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    models = tmp_path / "models"
    models.mkdir()
    (models / "plate.mesh.inp").write_text("*NODE\n1,0,0,0\n", encoding="utf8")
    (models / "plate.mesh.manifest.json").write_text(json.dumps({
        "schema_version": "particraft-mesh-manifest/v1", "feature_revision": "rev-1",
        "named_region_signatures": {
            "top": {"name": "top", "feature": "body", "entity": "surface"},
        },
        "physical_groups": [{"name": "top", "abaqus_surface": "PARTICRAFT_SURFACE_FACE_1"}],
        "semantic_candidates": {"contact_pairs": [], "coupling_pairs": [], "coupling_regions": []},
        "assembly": {}, "assets": {},
    }, ensure_ascii=False), encoding="utf8")
    client = SimpleNamespace(
        state=lambda: {},
        upload_model=lambda payload: (_ for _ in ()).throw(AssertionError("无效绑定不应上传")),
        validate_model=lambda *args: (_ for _ in ()).throw(AssertionError("无效绑定不应校验")),
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    with pytest.raises(ValueError, match="未在 deck 中找到"):
        adapter.native_invoke("create_abaqus_input", {
            "deck": "*HEADING\n*INCLUDE, INPUT=plate.mesh.inp\n",
            "mesh_asset": "models/plate.mesh.inp",
            "semantic_bindings": [{"region": "top", "abaqus_name": "PARTICRAFT_SURFACE_FACE_1"}],
        }, {"solver": {"adapter": "abaqus", "id": "abq"}})
    with pytest.raises(ValueError, match="不存在"):
        adapter.native_invoke("create_abaqus_input", {
            "deck": "*HEADING\n*INCLUDE, INPUT=plate.mesh.inp\n",
            "mesh_asset": "models/plate.mesh.inp",
            "semantic_bindings": [{"region": "missing", "abaqus_name": "PARTICRAFT_SURFACE_FACE_1"}],
        }, {"solver": {"adapter": "abaqus", "id": "abq"}})


def test_create_abaqus_input_requires_reconfirmation_after_topology_migration(tmp_path, monkeypatch):
    monkeypatch.setenv("MPM_PROJECT_ROOT", str(tmp_path))
    models = tmp_path / "models"
    models.mkdir()
    (models / "plate.mesh.inp").write_text("*NODE\n1,0,0,0\n", encoding="utf8")
    (models / "plate.mesh.manifest.json").write_text(json.dumps({
        "schema_version": "particraft-mesh-manifest/v1", "feature_revision": "rev-2",
        "topology_migration": {"requires_agent_or_user_confirmation": True},
        "named_region_signatures": {
            "top": {"name": "top", "feature": "body", "entity": "surface"},
        },
        "physical_groups": [{"name": "top", "abaqus_surface": "PARTICRAFT_SURFACE_FACE_1"}],
        "semantic_candidates": {"contact_pairs": [], "coupling_pairs": [], "coupling_regions": []},
        "assembly": {}, "assets": {},
    }, ensure_ascii=False), encoding="utf8")
    client = SimpleNamespace(
        state=lambda: {},
        upload_model=lambda payload: (_ for _ in ()).throw(AssertionError("未确认拓扑不应上传")),
        validate_model=lambda *args: (_ for _ in ()).throw(AssertionError("未确认拓扑不应校验")),
    )
    adapter = ComputeTools.__new__(ComputeTools)
    adapter.compute_client = lambda: client
    with pytest.raises(ValueError, match="必须先重新确认当前命名区域"):
        adapter.native_invoke("create_abaqus_input", {
            "deck": "*HEADING\n*INCLUDE, INPUT=plate.mesh.inp\n*SURFACE, NAME=PARTICRAFT_SURFACE_FACE_1\n",
            "mesh_asset": "models/plate.mesh.inp",
        }, {"solver": {"adapter": "abaqus", "id": "abq"}})
