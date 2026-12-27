import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

import numpy as np


class SolverAssetPreparationTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory(dir=os.environ.get("PARTICRAFT_CAD_TEST_ROOT"))
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)

    def send(self, action: str, **arguments):
        child = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-m", "particraft_cad", str(self.workspace)],
            input=json.dumps({"action": action, **arguments}).encode("utf-8"),
            capture_output=True,
            timeout=30,
            check=True,
        )
        return json.loads(child.stdout)

    def result(self, action: str, **arguments):
        reply = self.send(action, **arguments)
        self.assertTrue(reply["ok"], reply)
        return reply["result"]

    def test_analytic_box_passthrough_skips_file_generation(self) -> None:
        doc = self.result(
            "create_model",
            operation_id=str(uuid4()),
            features=[
                {
                    "id": "soil_box",
                    "kind": "box",
                    "width_mm": 2000.0,
                    "depth_mm": 1000.0,
                    "height_mm": 500.0,
                    "origin_mm": [100.0, 200.0, 0.0],
                }
            ],
        )
        prepared = self.result(
            "prepare_solver_assets",
            document_id=doc["document"]["id"],
            expected_revision=1,
            operation_id=str(uuid4()),
            role="deformable",
            spacing_mm=100.0,
        )
        self.assertEqual(prepared["representation"], "analytic")
        self.assertEqual(prepared["analytic"]["kind"], "box")
        self.assertEqual(prepared["analytic"]["bounds_m"], [0.1, 0.2, 0.0, 2.1, 1.2, 0.5])
        self.assertFalse((self.workspace / "inputs").exists())

    def test_rigid_surface_mesh_satisfies_unified_solver_triangle_mesh_contract(self) -> None:
        plate = self.result(
            "create_plate",
            operation_id=str(uuid4()),
            width_mm=400.0,
            depth_mm=300.0,
            thickness_mm=100.0,
            hole_radius_mm=40.0,
        )
        prepared = self.result(
            "prepare_solver_assets",
            document_id=plate["document"]["id"],
            expected_revision=1,
            operation_id=str(uuid4()),
            role="rigid",
            deflection_mm=2.0,
        )
        self.assertEqual(prepared["representation"], "rigid_surface_npz")
        npz_path = self.workspace / prepared["asset_path"]
        self.assertTrue(npz_path.is_file())

        with np.load(npz_path, allow_pickle=False) as data:
            self.assertEqual(set(data.files), {"version", "vertices", "triangles", "face_ids"})
            self.assertEqual(int(data["version"]), 1)
            vertices = data["vertices"]
            triangles = data["triangles"]
            face_ids = data["face_ids"]

            self.assertEqual(vertices.dtype, np.float64)
            self.assertEqual(vertices.ndim, 2)
            self.assertEqual(vertices.shape[1], 3)
            self.assertTrue(np.all(np.isfinite(vertices)))

            self.assertEqual(triangles.dtype, np.int32)
            self.assertEqual(triangles.ndim, 2)
            self.assertEqual(triangles.shape[1], 3)
            self.assertEqual(face_ids.dtype, np.int32)
            self.assertEqual(face_ids.shape, (triangles.shape[0],))

            # Every vertex must be referenced (no orphan vertices)
            used = np.unique(triangles.reshape(-1))
            self.assertEqual(used.size, vertices.shape[0])

            # Contiguous face_ids 0..K-1
            unique_faces = np.unique(face_ids)
            np.testing.assert_array_equal(unique_faces, np.arange(unique_faces.size, dtype=np.int32))

            # Closed 2-manifold check: every undirected edge has exactly 2 incident triangles
            e01 = np.sort(triangles[:, [0, 1]], axis=1)
            e12 = np.sort(triangles[:, [1, 2]], axis=1)
            e20 = np.sort(triangles[:, [2, 0]], axis=1)
            all_edges = np.vstack([e01, e12, e20])
            _, counts = np.unique(all_edges, axis=0, return_counts=True)
            self.assertTrue(np.all(counts == 2), f"Non-closed or non-manifold edges: counts={np.unique(counts)}")

            # Positive signed volume (outward normals)
            v0 = vertices[triangles[:, 0]]
            v1 = vertices[triangles[:, 1]]
            v2 = vertices[triangles[:, 2]]
            signed_vol = float(np.sum(np.einsum("ij,ij->i", v0, np.cross(v1, v2))) / 6.0)
            self.assertGreater(signed_vol, 0.0)

    def test_deformable_initial_particles_satisfy_unified_solver_distribution_contract(self) -> None:
        plate = self.result(
            "create_plate",
            operation_id=str(uuid4()),
            width_mm=40.0,
            depth_mm=30.0,
            thickness_mm=10.0,
            hole_radius_mm=3.0,
        )
        prepared = self.result(
            "prepare_solver_assets",
            document_id=plate["document"]["id"],
            expected_revision=1,
            operation_id=str(uuid4()),
            role="deformable",
            spacing_mm=5.0,
            particles_per_axis=2,
            density=2000.0,
            domain_origin_m=[0.0, 0.0, 0.0],
        )
        self.assertEqual(prepared["representation"], "particle_distribution_npz")
        self.assertEqual(prepared["particle_count"], 752)
        self.assertEqual(prepared["containment_method"], "exact_brep")
        self.assertEqual(prepared["no_strict_interior_solid_count"], 0)

        npz_path = self.workspace / prepared["asset_path"]
        with np.load(npz_path, allow_pickle=False) as data:
            self.assertEqual(
                set(data.files),
                {"version", "positions", "domain_sizes", "mass", "volume", "particle_id", "domain_origin_m", "coordinate_frame"},
            )
            self.assertEqual(data["coordinate_frame"].item(), "world")
            np.testing.assert_allclose(data["domain_origin_m"], [0.0, 0.0, 0.0], atol=0.0)
            self.assertEqual(int(data["version"]), 1)
            positions = data["positions"]
            domain_sizes = data["domain_sizes"]
            mass = data["mass"]
            volume = data["volume"]
            particle_id = data["particle_id"]

            self.assertEqual(positions.shape, (752, 3))
            self.assertEqual(domain_sizes.shape, (752, 3))
            self.assertEqual(mass.shape, (752,))
            self.assertEqual(volume.shape, (752,))
            self.assertEqual(particle_id.shape, (752,))
            self.assertEqual(particle_id.dtype, np.int64)
            self.assertEqual(np.unique(particle_id).size, 752)

            np.testing.assert_allclose(np.prod(domain_sizes, axis=1), volume, rtol=1e-12, atol=0.0)
            np.testing.assert_allclose(mass, 2000.0 * volume, rtol=1e-12, atol=0.0)
            # Hole at (0.020 m, 0.015 m) with radius 0.003 m must be empty
            r2 = (positions[:, 0] - 0.020) ** 2 + (positions[:, 1] - 0.015) ** 2
            self.assertTrue(np.all(r2 >= 0.003 ** 2 - 1e-12))

    def test_rigid_assembly_emits_face_groups_with_subpart_labels(self) -> None:
        doc = self.result(
            "create_model",
            operation_id=str(uuid4()),
            features=[
                {
                    "id": "shaft",
                    "kind": "cylinder",
                    "label": "桩身钢管",
                    "radius_mm": 50.0,
                    "height_mm": 600.0,
                    "origin_mm": [0.0, 0.0, 0.0],
                },
                {
                    "id": "flange",
                    "kind": "cylinder",
                    "label": "螺旋叶片1",
                    "radius_mm": 150.0,
                    "height_mm": 20.0,
                    "origin_mm": [0.0, 0.0, 200.0],
                },
                {
                    "id": "pile_union",
                    "kind": "boolean",
                    "operation": "fuse",
                    "left": "shaft",
                    "right": "flange",
                },
            ],
        )
        prepared = self.result(
            "prepare_solver_assets",
            document_id=doc["document"]["id"],
            expected_revision=1,
            operation_id=str(uuid4()),
            role="rigid",
            deflection_mm=3.0,
        )
        self.assertIn("meta_path", prepared)
        self.assertIn("face_groups", prepared)
        meta_file = self.workspace / prepared["meta_path"]
        self.assertTrue(meta_file.is_file())
        meta = json.loads(meta_file.read_text("utf-8"))
        self.assertEqual(meta["format"], "mpm.rigid_surface.meta/v1")
        part_labels = {fg.get("part_label") for fg in meta["face_groups"]}
        self.assertIn("桩身钢管", part_labels)
        self.assertIn("螺旋叶片1", part_labels)


    def test_nonzero_origin_still_stores_world_coordinates_and_exposes_preview(self) -> None:
        doc = self.result(
            "create_model",
            operation_id=str(uuid4()),
            features=[
                {
                    "id": "cyl",
                    "kind": "cylinder",
                    "radius_mm": 30.0,
                    "height_mm": 60.0,
                    "origin_mm": [0.0, 0.0, 0.0],
                }
            ],
        )
        prepared = self.result(
            "prepare_solver_assets",
            document_id=doc["document"]["id"],
            expected_revision=1,
            operation_id=str(uuid4()),
            role="fluid",
            spacing_mm=10.0,
            particles_per_axis=2,
            density=1000.0,
            domain_origin_m=[-0.08, -0.08, 0.0],
        )
        npz_path = self.workspace / prepared["asset_path"]
        with np.load(npz_path, allow_pickle=False) as data:
            self.assertEqual(data["coordinate_frame"].item(), "world")
            np.testing.assert_allclose(data["domain_origin_m"], [0.0, 0.0, 0.0], atol=0.0)
            pts = data["positions"]
            self.assertTrue(np.all(np.hypot(pts[:, 0], pts[:, 1]) <= 0.03 + 1e-9))
        ws = self.result("workspace_state")
        disc = [d for d in ws["datasets"] if d["kind"] == "discretization" and d["document_id"] == doc["document"]["id"]]
        self.assertEqual(len(disc), 1)
        prev = self.result(
            "get_discretization_preview",
            document_id=doc["document"]["id"],
            expected_revision=1,
            manifest_path=disc[0]["manifest_path"],
        )["preview"]
        self.assertGreater(prev["total_particles"], 0)
        self.assertIn("fluid", prev["phases"])

    def test_create_model_with_multiple_unreferenced_solids_preserves_all_parts(self) -> None:
        doc = self.result(
            "create_model",
            operation_id=str(uuid4()),
            features=[
                {"id": "water", "kind": "box", "width_mm": 200.0, "depth_mm": 100.0, "height_mm": 40.0, "origin_mm": [-100.0, -50.0, -40.0]},
                {"id": "hull", "kind": "box", "width_mm": 80.0, "depth_mm": 30.0, "height_mm": 20.0, "origin_mm": [-40.0, -15.0, -10.0]},
                {"id": "cargo", "kind": "box", "width_mm": 40.0, "depth_mm": 20.0, "height_mm": 15.0, "origin_mm": [-20.0, -10.0, 10.0]},
            ],
        )
        expected_vol_mm3 = 200.0 * 100.0 * 40.0 + 80.0 * 30.0 * 20.0 + 40.0 * 20.0 * 15.0
        self.assertAlmostEqual(doc["measurements"]["volume_mm3"], expected_vol_mm3, places=2)


if __name__ == "__main__":
    unittest.main()
