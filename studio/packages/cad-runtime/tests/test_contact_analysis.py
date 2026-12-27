import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

from particraft_cad.contact_analysis import query_contact_forces


class ContactForceAnalysisTest(unittest.TestCase):
    def _build_two_body_run(self, workspace: Path) -> Path:
        run_dir = workspace / "runs" / "run_001"
        out_dir = run_dir / "output"
        asset_dir = workspace / "inputs" / "cad-assets-pile"
        asset_dir.mkdir(parents=True)
        out_dir.mkdir(parents=True)

        # Body 0 ("pile"): 2 triangles:
        #   tri 0 (face_id=0, "桩尖锥头"): z=0 bottom horizontal face with outward normal (0, 0, -1), area = 0.5 m^2
        #   tri 1 (face_id=1, "螺旋叶片1"): z=1.0 upper face with outward normal (0, 0, -1), area = 0.5 m^2
        # Body 1 ("wall"): 1 triangle:
        #   tri 2 (face_id=0): x=2.0 vertical face with outward normal (-1, 0, 0), area = 1.0 m^2
        verts_local = np.array(
            [
                # tri 0 (outward normal = (0,0,-1): v0=(0,0,0), v1=(0,1,0), v2=(1,0,0))
                [0.0, 0.0, 0.0],
                [0.0, 1.0, 0.0],
                [1.0, 0.0, 0.0],
                # tri 1 (z=1.0, outward normal = (0,0,-1))
                [0.0, 0.0, 1.0],
                [0.0, 1.0, 1.0],
                [1.0, 0.0, 1.0],
                # tri 2 (body 1 wall at x=2.0, outward normal = (-1,0,0): v6=(2,0,0), v7=(2,0,2), v8=(2,1,0) -> area=1.0)
                [2.0, 0.0, 0.0],
                [2.0, 0.0, 2.0],
                [2.0, 1.0, 0.0],
            ],
            dtype=np.float32,
        )
        triangles = np.array([[0, 1, 2], [3, 4, 5], [6, 7, 8]], dtype=np.int32)
        point_body = np.array([0, 0, 0, 0, 0, 0, 1, 1, 1], dtype=np.int32)
        tri_body = np.array([0, 0, 1], dtype=np.int32)

        # Save pile CAD metadata (2 triangles matching body 0)
        np.savez_compressed(
            asset_dir / "rigid_surface.npz",
            version=np.int32(1),
            vertices=verts_local[:6].astype(np.float64),
            triangles=np.array([[0, 1, 2], [3, 4, 5]], dtype=np.int32),
            face_ids=np.array([0, 1], dtype=np.int32),
        )
        (asset_dir / "rigid_surface.meta.json").write_text(
            json.dumps(
                {
                    "format": "mpm.rigid_surface.meta/v1",
                    "triangle_count": 2,
                    "face_groups": [
                        {"face_id": 0, "part_id": "tip", "part_label": "桩尖锥头", "normal_tag": "-z"},
                        {"face_id": 1, "part_id": "helix1", "part_label": "螺旋叶片1", "normal_tag": "-z"},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        np.savez(
            out_dir / "static_topology.npz",
            rigid_vertices_local=verts_local,
            rigid_triangles=triangles,
            rigid_point_body_index=point_body,
            rigid_triangle_body_index=tri_body,
            rigid_body_names=np.array(["pile", "wall"]),
        )

        for k, (step_no, t_s, dz, scale) in enumerate(((0, 0.0, 0.0, 1.0), (10, 0.5, -0.2, 2.0))):
            sdir = out_dir / f"step_{step_no:06d}"
            sdir.mkdir()
            poses = np.array(
                [
                    [0.0, 0.0, dz, 1.0, 0.0, 0.0, 0.0],  # pile moves down by dz
                    [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0],  # wall stays fixed
                ],
                dtype=np.float64,
            )
            # Soil pushes UP (+Z) on pile bottom & helix (normal force opposing outward normal -Z),
            # and exerts +X/+Y shear on pile; pushes +X normal and -Z shear on wall:
            fn = (
                np.array(
                    [
                        [0.0, 0.0, 3000.0],  # tri 0 (tip): +3000 N normal
                        [0.0, 0.0, 5000.0],  # tri 1 (helix1): +5000 N normal
                        [4000.0, 0.0, 0.0],  # tri 2 (wall): +4000 N normal
                    ],
                    dtype=np.float32,
                )
                * scale
            )
            ft = (
                np.array(
                    [
                        [600.0, 0.0, 0.0],   # tri 0: +600 N tangent
                        [0.0, 1200.0, 0.0],  # tri 1: +1200 N tangent
                        [0.0, 0.0, -900.0],  # tri 2: -900 N vertical wall friction
                    ],
                    dtype=np.float32,
                )
                * scale
            )
            np.savez(
                sdir / "rigid_state.npz",
                body_poses=poses,
                contact_normal_force=fn,
                contact_tangent_force=ft,
                step=np.int32(step_no),
                time=np.float32(t_s),
            )
        return run_dir

    def test_per_body_summary_and_subpart_face_point_profile_queries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            self._build_two_body_run(ws)

            # 1. Default summary_time_series separates rigid bodies ("pile" vs "wall")
            summary = query_contact_forces(ws, {"mode": "summary_time_series"})
            self.assertEqual(summary["frame_count"], 2)
            by_name = {g["body_name"]: g for g in summary["groups"]}
            self.assertEqual(set(by_name.keys()), {"pile", "wall"})
            # At step 10 (scale=2): pile Fn_z = (3000+5000)*2 = 16000 N; Ft surface integral = (600+1200)*2 = 3600 N
            self.assertAlmostEqual(by_name["pile"]["final_fn_vec_n"][2], 16000.0, places=3)
            self.assertAlmostEqual(by_name["pile"]["final_ft_surface_integral_n"], 3600.0, places=3)
            # Wall Fn_x = 8000 N, Ft_z = -1800 N
            self.assertAlmostEqual(by_name["wall"]["final_fn_vec_n"][0], 8000.0, places=3)
            self.assertAlmostEqual(by_name["wall"]["final_ft_vec_n"][2], -1800.0, places=3)
            self.assertTrue((ws / summary["csv_path"]).is_file())

            # 2. Extract specific CAD sub-part ("螺旋叶片1") normal & tangential force!
            helix_only = query_contact_forces(
                ws,
                {
                    "mode": "summary_time_series",
                    "group_by": "part_label",
                    "part_labels": ["螺旋叶片1"],
                },
            )
            self.assertEqual(len(helix_only["groups"]), 1)
            hg = helix_only["groups"][0]
            self.assertEqual(hg["part_label"], "螺旋叶片1")
            self.assertAlmostEqual(hg["final_fn_vec_n"][2], 10000.0, places=3)
            self.assertAlmostEqual(hg["final_ft_vec_n"][1], 2400.0, places=3)

            # 3. Face breakdown on "pile" at final step
            breakdown = query_contact_forces(
                ws,
                {"mode": "face_breakdown", "bodies": ["pile"]},
            )
            self.assertEqual(breakdown["face_count"], 2)
            self.assertEqual(breakdown["faces"][0]["part_label"], "螺旋叶片1")
            self.assertEqual(breakdown["faces"][1]["part_label"], "桩尖锥头")

            # 4. Moving-body point_probe attached to helix1 (initial z=1.0 -> moves to z=0.8 at step 10)
            probe = query_contact_forces(
                ws,
                {
                    "mode": "point_probe",
                    "bodies": ["pile"],
                    "point_m": [0.3, 0.3, 1.0],
                    "follow_body": True,
                },
            )
            self.assertEqual(len(probe["series"]), 2)
            self.assertAlmostEqual(probe["series"][0]["probe_z_m"], 1.0, places=4)
            self.assertAlmostEqual(probe["series"][1]["probe_z_m"], 0.8, places=4)
            # Helix area = 0.5 m^2; at step 10, Fn = 10000 N => normal_traction_pa = 20000 Pa; Ft = 2400 N => tangent_traction = 4800 Pa
            self.assertAlmostEqual(probe["series"][1]["normal_traction_pa"], 20000.0, places=2)
            self.assertAlmostEqual(probe["series"][1]["tangent_traction_mag_pa"], 4800.0, places=2)

            # 5. Spatial Z-elevation profile on "pile" via CLI action="query_contact_forces"
            cli_out = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "particraft_cad", str(ws)],
                input=json.dumps(
                    {
                        "action": "query_contact_forces",
                        "mode": "profile",
                        "bodies": ["pile"],
                        "axis": "z",
                        "bins": 2,
                    }
                ).encode("utf-8"),
                capture_output=True,
                timeout=30,
                check=True,
            )
            reply = json.loads(cli_out.stdout)
            self.assertTrue(reply["ok"], reply)
            prof = reply["result"]
            self.assertEqual(prof["bins"], 2)
            # Lower bin has tip (Fn=6000 N), upper bin has helix1 (Fn=10000 N)
            self.assertAlmostEqual(prof["profile"][0]["fn_surface_integral_n"], 6000.0, places=2)
            self.assertAlmostEqual(prof["profile"][1]["fn_surface_integral_n"], 10000.0, places=2)
            csv_file = ws / prof["csv_path"]
            self.assertTrue(csv_file.is_file())
            with csv_file.open("r", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 2)


if __name__ == "__main__":
    unittest.main()
