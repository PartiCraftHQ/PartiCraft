from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.STEPControl import STEPControl_Reader
import pytest

from particraft_cad import service
from particraft_cad.errors import CadError
from particraft_cad.exchange import exchange, export_committed_step
from particraft_cad.naming import sanitize_semantic_stem
from particraft_cad.sdk import Scene, box, cylinder, publish_parts, publish_shape


def _volume(path: Path) -> float:
    reader = STEPControl_Reader()
    reader.ReadFile(str(path))
    assert reader.TransferRoots() > 0
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(reader.OneShape(), props, True)
    return props.Mass()


def _publish(workspace, mode, width, *, name="forced", **options):
    shape = box(width, 5, 5)
    if mode == "parts":
        return publish_parts([("box", shape)], name=name, workspace=workspace, **options)
    return publish_shape(shape, name=name, workspace=workspace, **options)


@pytest.mark.parametrize("mode", ["parts", "shape"])
@pytest.mark.parametrize("pause", ["snapshot", "replace"])
def test_older_publication_keeps_its_step_after_newer_export(tmp_path, mode, pause):
    cad_dir = tmp_path / ".particraft/cad"
    cad_dir.mkdir(parents=True)
    turn_path = cad_dir / "active-turn.json"
    turn_path.write_text('{"turn_id":"test-turn"}', encoding="utf-8")
    older_waiting = Event()
    release_older = Event()

    def wait_for_newer():
        older_waiting.set()
        assert release_older.wait(15)

    snapshot = service.document_snapshot
    replace = Path.replace

    def ordered_snapshot(workspace, doc_id, expected_revision=None, *, revision=None):
        if (revision if revision is not None else expected_revision) == 1:
            wait_for_newer()
        return snapshot(workspace, doc_id, expected_revision, revision=revision)

    def ordered_replace(self, target):
        # Pause the revision file before alias promotion. On the old publisher
        # both revisions raced to replace the named file at this point.
        if self.name.startswith(".exchange-") and (
            Path(target).name.endswith("-r1.step") or (Path(target).name == "forced.step" and not older_waiting.is_set())
        ):
            wait_for_newer()
        return replace(self, target)

    hook = (
        patch.object(service, "document_snapshot", ordered_snapshot) if pause == "snapshot"
        else patch.object(Path, "replace", ordered_replace)
    )
    with hook, ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(_publish, tmp_path, mode, 5)
        try:
            assert older_waiting.wait(15)
            newer = _publish(tmp_path, mode, 15)
            assert _volume(tmp_path / newer["export_path"]) == pytest.approx(375)
        finally:
            release_older.set()
        older = pending.result(timeout=15)

    assert older["document"]["id"] == newer["document"]["id"]
    assert (older["document"]["revision"], newer["document"]["revision"]) == (1, 2)
    assert older["export_path"] != newer["export_path"]
    assert _volume(tmp_path / older["export_path"]) == pytest.approx(125)
    assert _volume(tmp_path / "models/forced.step") == pytest.approx(375)
    state = service.dispatch(tmp_path, {"action": "workspace_state"})["result"]
    assert state["documents"][0]["revision"] == state["live_status"]["revision"] == 2
    turn = json.loads(turn_path.read_text(encoding="utf-8"))
    assert turn["document_revision"] == 2
    assert turn["last_export_path"] == newer["export_path"]


def test_step_failure_reports_saved_revision_and_retry_reuses_it(tmp_path):
    original = _publish(tmp_path, "parts", 5)
    identifier = original["document"]["id"]
    operation = str(uuid4())
    replace = Path.replace

    def fail_named_replace(self, target):
        if Path(target).name == "forced.step":
            raise OSError("Injected STEP alias write failure")
        return replace(self, target)

    with patch.object(Path, "replace", fail_named_replace), pytest.raises(CadError) as caught:
        _publish(tmp_path, "parts", 10, document_id=identifier, operation_id=operation)
    assert caught.value.code == "exchange_failed"
    assert caught.value.details == {"document_id": identifier, "revision": 2, "operation_id": operation}
    assert _volume(tmp_path / "models/forced.step") == pytest.approx(125)
    saved = service.dispatch(tmp_path, {"action": "workspace_state"})["result"]
    assert saved["documents"][0]["revision"] == 2
    assert saved["live_status"]["revision"] == 1

    retried = _publish(tmp_path, "parts", 10, document_id=identifier, operation_id=operation)
    assert retried["document"]["revision"] == 2
    assert _volume(tmp_path / retried["export_path"]) == pytest.approx(250)
    assert _volume(tmp_path / "models/forced.step") == pytest.approx(250)
    _publish(tmp_path, "parts", 15)
    assert _publish(tmp_path, "parts", 10, document_id=identifier, operation_id=operation) == retried
    assert _volume(tmp_path / "models/forced.step") == pytest.approx(375)

    reply = exchange(str(tmp_path), {
        "action": "export_model", "document_id": identifier, "expected_revision": 2,
        "format": "step", "filename": "forced",
    })
    assert reply["error"]["code"] == "revision_conflict"
    assert _volume(tmp_path / "models/forced.step") == pytest.approx(375)


def test_normalized_step_alias_collision_preserves_both_documents(tmp_path):
    token = str(uuid4())
    earlier = Event()
    release = Event()
    replace = Path.replace

    def ordered_replace(self, target):
        if Path(target).parent.name == ".revisions" and not earlier.is_set():
            earlier.set()
            assert release.wait(15)
        return replace(self, target)

    with patch.object(Path, "replace", ordered_replace), ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(_publish, tmp_path, "parts", 5, name="same.step", operation_id=token)
        try:
            assert earlier.wait(15)
            second = _publish(tmp_path, "parts", 15, name="same")
        finally:
            release.set()
        first = pending.result(timeout=15)
    assert first["document"]["id"] != second["document"]["id"]
    assert first["document"]["revision"] == second["document"]["revision"] == 1
    assert first["export_path"] == "models/.revisions/same-r1.step"
    assert second["export_path"] == "models/.revisions/same-2-r1.step"
    assert _volume(tmp_path / first["export_path"]) == pytest.approx(125)
    assert _volume(tmp_path / second["export_path"]) == pytest.approx(375)
    assert _volume(tmp_path / "models/same.step") == pytest.approx(375)
    assert _publish(tmp_path, "parts", 5, name="same.step", operation_id=token) == first
    assert _volume(tmp_path / "models/same.step") == pytest.approx(375)


def test_semantic_naming_default_scene_parts_and_upgrade(tmp_path):
    scene = Scene(workspace=tmp_path)
    scene.add("part_1", box(20, 10, 5), label="货船船体")
    scene.add("part_2", box(40, 20, 4, origin=(0, 0, -4)), label="水域")
    scene.add("part_3", box(5, 5, 5, origin=(0, 0, 5)), label="集装箱")
    published = scene.publish()
    assert published["export_path"] == "models/.revisions/货船船体-水域-r1.step"
    assert (tmp_path / "models/货船船体-水域.step").is_file()
    assert published["document"]["id"] not in published["export_path"]

    # Upgrade from generic kind fallback stem once a later revision gains a semantic part label.
    ws2 = tmp_path / "upgrade"
    ws2.mkdir()
    s2 = Scene(workspace=ws2)
    s2.add("part_1", box(10, 10, 10), step="第一步")
    s2.add("wall", box(30, 5, 15), label="挡土墙")
    pub2 = s2.publish()
    assert pub2["document"]["revision"] == 2
    assert pub2["export_path"] == "models/.revisions/挡土墙-r2.step"
    assert (ws2 / "models/挡土墙.step").is_file()


def test_semantic_naming_sanitization_and_windows_reserved_names(tmp_path):
    assert sanitize_semantic_stem("货船 船体 / 水域:A*B?") == "货船-船体-水域-AB"
    assert sanitize_semantic_stem("  ...same.step  ") == "same"
    assert sanitize_semantic_stem("a.!.b") == "a-b"
    assert sanitize_semantic_stem("a.@.b") == "a-b"
    assert ".." not in sanitize_semantic_stem("a.!.@.#.b")
    assert sanitize_semantic_stem("CON") == ""
    assert sanitize_semantic_stem("CON .step") == ""
    assert sanitize_semantic_stem("CON.a-r1.step") == ""
    assert sanitize_semantic_stem("CON .a-r1.step") == "CON-.a-r1"
    assert sanitize_semantic_stem("com1.txt") == ""
    assert sanitize_semantic_stem("LPT9") == ""
    assert sanitize_semantic_stem("COM¹") == ""
    assert sanitize_semantic_stem("com¹.step") == ""
    assert sanitize_semantic_stem("LPT²") == ""
    assert sanitize_semantic_stem("LPT³.v1") == ""
    assert sanitize_semantic_stem("..") == ""
    assert len(sanitize_semantic_stem("甲" * 100)) == 60

    res = publish_shape(box(10, 10, 10), name="CON", workspace=tmp_path)
    assert res["export_path"] == "models/.revisions/长方体模型-r1.step"
    assert (tmp_path / "models/长方体模型.step").is_file()

    ws_sup = tmp_path / "sup_reserved"
    ws_sup.mkdir()
    res_sup = publish_shape(box(10, 10, 10), name="COM¹", workspace=ws_sup)
    assert res_sup["export_path"] == "models/.revisions/长方体模型-r1.step"
    assert (ws_sup / "models/长方体模型.step").is_file()


def test_semantic_naming_plate_feature_kind_turn_hint_and_collision(tmp_path):
    plate1 = service.dispatch(tmp_path, {
        "action": "create_plate", "operation_id": str(uuid4()),
        "width_mm": 40, "depth_mm": 30, "thickness_mm": 10, "hole_radius_mm": 3,
    })["result"]
    p1_path = export_committed_step(tmp_path, plate1["document"]["id"], 1, None)
    assert p1_path == "models/.revisions/三维板件-r1.step"
    assert (tmp_path / "models/三维板件.step").is_file()

    exported = exchange(str(tmp_path), {
        "action": "export_model", "document_id": plate1["document"]["id"],
        "expected_revision": 1, "format": "step", "step_mode": "flattened",
    })["result"]
    assert exported["export_path"] == "models/三维板件-r1-flat.step"

    plate2 = service.dispatch(tmp_path, {
        "action": "create_plate", "operation_id": str(uuid4()),
        "width_mm": 50, "depth_mm": 30, "thickness_mm": 10, "hole_radius_mm": 3,
    })["result"]
    p2_path = export_committed_step(tmp_path, plate2["document"]["id"], 1, None)
    assert p2_path == "models/.revisions/三维板件-2-r1.step"
    assert (tmp_path / "models/三维板件-2.step").is_file()

    cyl_pub = publish_shape(cylinder(5, 12), workspace=tmp_path)
    assert cyl_pub["export_path"] == "models/.revisions/圆柱体模型-r1.step"

    # Active-turn title fallback when raw OCCT shape has no modeling_kind or label.
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeTorus

    ws_turn = tmp_path / "turn_hint"
    (ws_turn / ".particraft/cad").mkdir(parents=True)
    (ws_turn / ".particraft/cad/active-turn.json").write_text(
        json.dumps({"turn_id": "t-1", "title": "环面构件"}, ensure_ascii=False), encoding="utf-8",
    )
    torus_pub = publish_shape(BRepPrimAPI_MakeTorus(10.0, 2.0).Shape(), workspace=ws_turn)
    assert torus_pub["export_path"] == "models/.revisions/环面构件-r1.step"

    ws_fallback = tmp_path / "fallback_only"
    ws_fallback.mkdir()
    bare_pub = publish_shape(BRepPrimAPI_MakeTorus(10.0, 2.0).Shape(), workspace=ws_fallback)
    assert bare_pub["export_path"] == "models/.revisions/三维几何模型-r1.step"
