from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest

from particraft_cad.errors import CadError
from particraft_cad.preprocess import _closed_union, _tessellate_solid_m, preprocess
from particraft_cad.result_preview import _quat_to_rot
from particraft_cad.sdk import (
    Scene,
    box,
    common,
    cut,
    cylinder,
    fuse,
    helical_blade,
    loft_sections,
    revolve_polygon,
)


def _signed_volume_m3(vertices: np.ndarray, triangles: np.ndarray) -> float:
    tri = vertices[triangles]
    return float(np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum() / 6.0)


def test_complex_cad_publish_and_solver_assets_in_chinese_space_dir(tmp_path: Path) -> None:
    project_dir = tmp_path / "测试 工程_A"
    project_dir.mkdir(parents=True, exist_ok=True)

    # Helical pile: shaft + conical tip + helical blade (embedded by 5 mm for watertight union)
    shaft = cylinder(radius=60.0, height=600.0, origin=(0.0, 0.0, 115.0))
    cone_tip = revolve_polygon([(0.0, 0.0), (60.0, 120.0), (0.0, 120.0)], angle_deg=360.0)
    blade = helical_blade(
        inner_radius=55.0,
        outer_radius=160.0,
        pitch=220.0,
        turns=1.5,
        thickness=16.0,
        z_start=180.0,
        handedness="right",
        steps_per_turn=18,
    )
    helical_pile = fuse(shaft, cone_tip, blade)

    # Grooved retaining wall via chained fuse + cut
    wall_base = box(800.0, 140.0, 500.0, origin=(-400.0, 260.0, 0.0))
    wall_buttress = box(120.0, 120.0, 420.0, origin=(-60.0, 390.0, 0.0))
    groove_a = box(140.0, 60.0, 360.0, origin=(-280.0, 250.0, 80.0))
    groove_b = box(140.0, 60.0, 360.0, origin=(140.0, 250.0, 80.0))
    grooved_wall = cut(fuse(wall_base, wall_buttress), groove_a, groove_b)

    # Variable-section chute via loft_sections
    chute = loft_sections(
        [
            (0.0, [(-120.0, 0.0), (120.0, 0.0), (100.0, 90.0), (-100.0, 90.0)]),
            (320.0, [(-80.0, 40.0), (80.0, 40.0), (65.0, 110.0), (-65.0, 110.0)]),
        ],
        axis="x",
        ruled=True,
        solid=True,
        closed=True,
    ).moved(dx=350.0, dy=-250.0, dz=60.0)

    scene = Scene("螺旋桩挡土墙复合工程", workspace=project_dir)
    p1 = scene.add(helical_pile, label="螺旋桩主体", material="steel", phase="rigid", color="#475569")
    p2 = scene.add(
        helical_pile.rotated(axis="z", angle_deg=45.0).moved(dx=-520.0, dy=-180.0, dz=0.0),
        label="副螺旋桩",
        material="steel",
        phase="rigid",
        color=(90, 110, 135),
    )
    w1 = scene.add(grooved_wall, label="带槽挡土墙", material="concrete", phase="solid", color="gray")
    c1 = scene.add(chute, label="变截面导槽", material="water", phase="fluid", color="#0ea5e9")
    pub = scene.publish(export_step=True)
    doc_id = pub["document"]["id"]
    rev = pub["document"]["revision"]
    assert (project_dir / pub["export_path"]).is_file()

    # 1. Rigid multi-object surface export
    rig_env = preprocess(
        str(project_dir),
        {
            "action": "prepare_solver_assets",
            "operation_id": str(uuid4()),
            "document_id": doc_id,
            "expected_revision": rev,
            "feature_ids": [p1, p2],
            "role": "rigid",
            "deflection_mm": 1.2,
        },
    )
    assert rig_env["ok"] is True, rig_env
    rig_res = rig_env["result"]
    assert rig_res["is_closed"] is True
    npz_path = project_dir / rig_res["asset_path"]
    meta_path = project_dir / rig_res["meta_path"]
    assert npz_path.is_file() and meta_path.is_file()
    with np.load(npz_path, allow_pickle=False) as data:
        verts = data["vertices"]
        tris = data["triangles"]
        fids = data["face_ids"]
    # Verify mm -> SI meter conversion (~0.715 m height, not 715 mm)
    span_m = verts.max(axis=0) - verts.min(axis=0)
    assert 0.5 < float(span_m[2]) < 1.0
    assert _signed_volume_m3(verts, tris) > 1.0e-4
    # Zero degenerate triangles
    tri_pts = verts[tris]
    areas = 0.5 * np.linalg.norm(np.cross(tri_pts[:, 1] - tri_pts[:, 0], tri_pts[:, 2] - tri_pts[:, 0]), axis=1)
    assert float(areas.min()) > 0.0
    meta = json.loads(meta_path.read_text("utf-8"))
    assert len(meta["face_groups"]) == int(fids.max()) + 1
    part_labels = {fg.get("part_label") for fg in meta["face_groups"]}
    assert "螺旋桩主体" in part_labels and "副螺旋桩" in part_labels

    # 2. Deformable particle seeding export
    def_env = preprocess(
        str(project_dir),
        {
            "action": "prepare_solver_assets",
            "operation_id": str(uuid4()),
            "document_id": doc_id,
            "expected_revision": rev,
            "feature_ids": [w1],
            "role": "deformable",
            "allow_analytic": False,
            "spacing_mm": 50.0,
            "particles_per_axis": 2,
        },
    )
    assert def_env["ok"] is True
    def_res = def_env["result"]
    assert def_res["particle_count"] > 100
    with np.load(project_dir / def_res["asset_path"], allow_pickle=False) as pdata:
        assert pdata["positions"].shape == (def_res["particle_count"], 3)
        assert float(pdata["volume"].sum()) > 0.02

    # 3. Fluid particle seeding export
    flu_env = preprocess(
        str(project_dir),
        {
            "action": "prepare_solver_assets",
            "operation_id": str(uuid4()),
            "document_id": doc_id,
            "expected_revision": rev,
            "feature_ids": [c1],
            "role": "fluid",
            "allow_analytic": False,
            "spacing_mm": 30.0,
            "particles_per_axis": 2,
        },
    )
    assert flu_env["ok"] is True
    flu_res = flu_env["result"]
    assert flu_res["particle_count"] > 50


def test_inverted_occt_solid_recovers_positive_outward_normals() -> None:
    inv_box = box(200.0, 150.0, 100.0, origin=(10.0, 20.0, 30.0)).Reversed()
    united = _closed_union(inv_box)
    mesh = _tessellate_solid_m(united)
    assert mesh["is_closed"] is True
    vol = _signed_volume_m3(mesh["vertices"], mesh["triangles"])
    assert abs(vol - 0.2 * 0.15 * 0.1) < 1.0e-5

    direct_mesh = _tessellate_solid_m(inv_box)
    assert direct_mesh["is_closed"] is True
    assert _signed_volume_m3(direct_mesh["vertices"], direct_mesh["triangles"]) > 0.0


def test_empty_boolean_errors_and_quaternion_rotation() -> None:
    a = box(100.0, 100.0, 100.0, origin=(0.0, 0.0, 0.0))
    b = box(100.0, 100.0, 100.0, origin=(500.0, 0.0, 0.0))
    with pytest.raises(CadError) as exc_common:
        common(a, b)
    assert exc_common.value.code == "empty_geometry"
    assert "重叠" in exc_common.value.message

    enclosing = box(300.0, 300.0, 300.0, origin=(-50.0, -50.0, -50.0))
    with pytest.raises(CadError) as exc_cut:
        cut(a, enclosing)
    assert exc_cut.value.code == "empty_geometry"
    assert "完全切除" in exc_cut.value.message

    rot = _quat_to_rot([0.70710678, 0.0, 0.0, 0.70710678])
    assert rot.shape == (3, 3)
    assert np.allclose(rot @ rot.T, np.eye(3), atol=1.0e-6)
