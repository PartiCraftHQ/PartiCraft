import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

import numpy as np

from particraft_cad.errors import CadError
from particraft_cad.result_preview import load_result_frame, load_result_frame_binary


class ResultPreviewTests(unittest.TestCase):
    def _create_dual_phase_workspace(self, workspace: Path) -> str:
        imp = workspace / "results" / "imported-11111111-1111-4111-8111-111111111111"
        step_dir = imp / "output" / "snapshots" / "step-000144"
        frames_dir = imp / "frames"
        step_dir.mkdir(parents=True)
        frames_dir.mkdir(parents=True)

        np.savez(
            step_dir / "solid_state.npz",
            coordinates=np.array([[1.0, 0.0125, 0.5], [1.5, 0.0125, 0.6]]),
            velocity=np.array([[0.3, 0.0, 0.4], [0.0, 0.0, 0.0]]),
            displacement=np.array([[0.1, 0.0, 0.0], [0.0, 0.3, 0.4]]),
            stress=np.array([[100.0, 100.0, 100.0, 0.0, 0.0, 0.0], [200.0, 0.0, 0.0, 0.0, 0.0, 0.0]]),
            mass=np.array([1.2, 1.3]),
            volume=np.array([0.001, 0.001]),
            time_s=np.array(0.25),
            step=np.array(144),
        )
        np.savez(
            step_dir / "water_state.npz",
            coordinates=np.array([[0.2, 0.0125, 0.1], [99.0, 99.0, 99.0], [0.4, 0.0125, 0.2]]),
            velocity=np.array([[0.5, 0.0, 0.0], [99.0, 99.0, 99.0], [0.0, 0.0, 1.2]]),
            mass=np.array([0.5, 99.0, 0.6]),
            active=np.array([1, 0, 1], dtype=np.uint8),
            pressure=np.zeros((4, 1, 4), dtype=np.float64),
            pressure_valid=np.ones((4, 1, 4), dtype=bool),
            surface_phi=np.zeros((4, 1, 4), dtype=np.float64),
            time_s=np.array(0.25),
            step=np.array(144),
        )

        frame_file = frames_dir / "000001.json"
        frame_file.write_text(
            json.dumps(
                {
                    "schema": "particraft.unified-dual-phase-frame/1",
                    "step": 144,
                    "time": 0.25,
                    "time_unit": "s",
                    "phases": {
                        "solid": "output/snapshots/step-000144/solid_state.npz",
                        "water": "output/snapshots/step-000144/water_state.npz",
                    },
                }
            ),
            encoding="utf-8",
        )
        return "results/imported-11111111-1111-4111-8111-111111111111/frames/000001.json"

    def test_loads_dual_phase_npz_frame_and_filters_inactive_and_grid_arrays(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            rel = self._create_dual_phase_workspace(workspace)
            result = load_result_frame(workspace, rel)

            self.assertEqual(result["total_points"], 4)
            self.assertAlmostEqual(result["time"], 0.25)
            self.assertEqual(result["step"], 144)
            solid = result["phases"]["solid"]
            water = result["phases"]["water"]

            self.assertEqual(solid["total_points"], 2)
            self.assertAlmostEqual(solid["scalars"]["velocity_magnitude"][0], 0.5)
            self.assertAlmostEqual(solid["scalars"]["displacement_magnitude"][1], 0.5)
            self.assertAlmostEqual(solid["scalars"]["stress_von_mises"][0], 0.0)
            self.assertAlmostEqual(solid["scalars"]["stress_von_mises"][1], 200.0)

            self.assertEqual(water["total_points"], 2)
            self.assertEqual(water["particle_ids"], [0, 2])
            self.assertAlmostEqual(water["scalars"]["velocity_magnitude"][1], 1.2)
            self.assertNotIn("pressure", water["scalars"])
            self.assertNotIn("surface_phi", water["scalars"])
            self.assertEqual(result["bounding_box"], [[0.2, 0.0125, 0.1], [1.5, 0.0125, 0.6]])

    def test_load_result_frame_binary_matches_json_values_and_4byte_alignment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            rel = self._create_dual_phase_workspace(workspace)
            expected = load_result_frame(workspace, rel)
            meta, payload = load_result_frame_binary(workspace, rel)

            self.assertEqual(len(payload) % 4, 0)
            self.assertEqual(meta["total_points"], expected["total_points"])

            for phase_key in ("solid", "water"):
                exp_phase = expected["phases"][phase_key]
                bin_phase = meta["phases"][phase_key]
                views = bin_phase["binary_views"]

                pos_off, pos_len = views["positions"]
                self.assertEqual(pos_off % 4, 0)
                pos_arr = np.frombuffer(payload, dtype="<f4", count=pos_len, offset=pos_off)
                np.testing.assert_allclose(pos_arr, np.asarray(exp_phase["positions"], dtype=np.float32), rtol=1e-6, atol=1e-6)

                ids_off, ids_len = views["particle_ids"]
                self.assertEqual(ids_off % 4, 0)
                ids_arr = np.frombuffer(payload, dtype="<u4", count=ids_len, offset=ids_off)
                np.testing.assert_array_equal(ids_arr, np.asarray(exp_phase["particle_ids"], dtype=np.uint32))

                for scalar_key, scalar_view in views["scalars"].items():
                    s_off, s_len = scalar_view
                    self.assertEqual(s_off % 4, 0)
                    s_arr = np.frombuffer(payload, dtype="<f4", count=s_len, offset=s_off)
                    np.testing.assert_allclose(
                        s_arr,
                        np.asarray(exp_phase["scalars"][scalar_key], dtype=np.float32),
                        rtol=1e-6,
                        atol=1e-6,
                    )

    def test_persistent_worker_emits_valid_mpb1_packets_and_exits_cleanly_on_eof(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            rel = self._create_dual_phase_workspace(workspace)
            src_root = str(Path(__file__).resolve().parents[1] / "src")
            env = {**os.environ, "PYTHONPATH": src_root + (os.pathsep + os.environ["PYTHONPATH"] if "PYTHONPATH" in os.environ else "")}
            req_line = (json.dumps({"action": "get_result_frame", "source_path": rel, "binary": True}) + "\n").encode("utf-8")

            proc = subprocess.run(
                [sys.executable, "-m", "particraft_cad", str(workspace), "--worker"],
                input=req_line * 2,
                capture_output=True,
                env=env,
                timeout=20,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))

            stdout = proc.stdout
            cursor = 0
            packets = 0
            while cursor < len(stdout):
                self.assertEqual(stdout[cursor : cursor + 4], b"MPB1")
                meta_len, bin_len = struct.unpack_from("<II", stdout, cursor + 4)
                cursor += 12
                meta = json.loads(stdout[cursor : cursor + meta_len].decode("utf-8"))
                cursor += meta_len
                payload = stdout[cursor : cursor + bin_len]
                cursor += bin_len
                self.assertTrue(meta["ok"])
                frame = meta["result"]["result_frame"]
                self.assertEqual(frame["total_points"], 4)
                solid_views = frame["phases"]["solid"]["binary_views"]
                pos_off, pos_len = solid_views["positions"]
                pos_arr = np.frombuffer(payload, dtype="<f4", count=pos_len, offset=pos_off)
                self.assertEqual(pos_len, 6)
                self.assertAlmostEqual(float(pos_arr[0]), 1.0, places=5)
                packets += 1

            self.assertEqual(packets, 2)
            self.assertEqual(cursor, len(stdout))

    def test_rejects_path_traversal_in_dual_phase_descriptor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            imp = workspace / "results" / "imported-11111111-1111-4111-8111-111111111111"
            frames_dir = imp / "frames"
            frames_dir.mkdir(parents=True)
            (frames_dir / "000000.json").write_text(
                json.dumps({"phases": {"solid": "../outside.npz"}}),
                encoding="utf-8",
            )
            with self.assertRaises(CadError):
                load_result_frame(
                    workspace,
                    "results/imported-11111111-1111-4111-8111-111111111111/frames/000000.json",
                )

    def test_loads_mixed_deformable_rigid_and_water_frame_json_and_binary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            imp = workspace / "results" / "imported-22222222-2222-4222-8222-222222222222"
            step_dir = imp / "output" / "snapshots" / "step-000010"
            frames_dir = imp / "frames"
            step_dir.mkdir(parents=True)
            frames_dir.mkdir(parents=True)

            np.savez(
                step_dir / "solid_state.npz",
                coordinates=np.array([[0.0, 0.0, 0.0], [0.5, 0.0, 0.0]]),
                displacement=np.array([[0.0, 0.0, 0.0], [0.1, 0.0, 0.0]]),
                velocity=np.array([[0.0, 0.0, 0.0], [0.2, 0.0, 0.0]]),
                time_s=np.array(0.1),
                step=np.array(10),
            )
            np.savez(
                step_dir / "rigid_state.npz",
                coordinates=np.array([[1.0, 0.0, 0.0], [1.5, 0.0, 0.0], [1.25, 0.5, 0.0]]),
                triangles=np.array([[0, 1, 2]], dtype=np.int32),
                displacement=np.array([[0.4, 0.0, 0.0], [0.4, 0.0, 0.0], [0.4, 0.0, 0.0]]),
                velocity=np.array([[1.5, 0.0, 0.0], [1.5, 0.0, 0.0], [1.5, 0.0, 0.0]]),
                time_s=np.array(0.1),
                step=np.array(10),
            )
            np.savez(
                step_dir / "water_state.npz",
                coordinates=np.array([[0.2, 0.2, 0.2]]),
                velocity=np.array([[0.8, 0.0, 0.0]]),
                time_s=np.array(0.1),
                step=np.array(10),
            )

            rel = "results/imported-22222222-2222-4222-8222-222222222222/frames/000001.json"
            (frames_dir / "000001.json").write_text(
                json.dumps(
                    {
                        "schema": "particraft.unified-dual-phase-frame/1",
                        "step": 10,
                        "time": 0.1,
                        "time_unit": "s",
                        "phases": {
                            "solid": "output/snapshots/step-000010/solid_state.npz",
                            "rigid": "output/snapshots/step-000010/rigid_state.npz",
                            "water": "output/snapshots/step-000010/water_state.npz",
                        },
                    }
                ),
                encoding="utf-8",
            )

            result = load_result_frame(workspace, rel)
            self.assertEqual(set(result["phases"].keys()), {"solid", "rigid", "water"})
            self.assertEqual(result["total_points"], 6)
            self.assertEqual(result["phases"]["rigid"]["label"], "刚体")
            self.assertEqual(result["phases"]["rigid"]["representation"], "mesh")
            self.assertAlmostEqual(result["phases"]["rigid"]["scalars"]["velocity_magnitude"][0], 1.5)

            meta, payload = load_result_frame_binary(workspace, rel)
            self.assertEqual(set(meta["phases"].keys()), {"solid", "rigid", "water"})
            rigid_views = meta["phases"]["rigid"]["binary_views"]
            tri_off, tri_len = rigid_views["triangles"]
            tri_arr = np.frombuffer(payload, dtype="<u4", count=tri_len, offset=tri_off)
            np.testing.assert_array_equal(tri_arr, np.array([0, 1, 2], dtype=np.uint32))

    def test_loads_mixed_solid_npz_rigid_vtu_and_water_npz(self) -> None:
        import struct

        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            imp = workspace / "results" / "imported-33333333-3333-4333-8333-333333333333"
            step_dir = imp / "output" / "snapshots" / "step-000050"
            frames_dir = imp / "frames"
            step_dir.mkdir(parents=True)
            frames_dir.mkdir(parents=True)

            np.savez(
                step_dir / "solid_state.npz",
                coordinates=np.array([[0.1, 0.1, 0.0], [0.5, 0.1, 0.0]]),
                displacement=np.array([[0.0, 0.0, -0.1], [0.0, 0.0, -0.2]]),
                time_s=np.array(0.25),
                step=np.array(50),
            )
            np.savez(
                step_dir / "water_state.npz",
                coordinates=np.array([[0.2, 0.2, 0.2]]),
                velocity=np.array([[0.0, 0.0, -0.5]]),
                time_s=np.array(0.25),
                step=np.array(50),
            )

            # Build a real VTK XML UnstructuredGrid v1.0 UInt64 raw-appended rigid_state.vtu (matching UnifiedMPM)
            time_bytes = np.array([0.25], dtype="<f8").tobytes()
            coords_bytes = np.array(
                [[-0.5, -0.5, 1.0], [0.5, -0.5, 1.0], [0.0, 0.5, 1.0], [0.0, 0.0, 0.0]],
                dtype="<f8",
            ).tobytes()
            conn_bytes = np.array([0, 1, 2, 0, 1, 3], dtype="<i4").tobytes()
            off_bytes = np.array([3, 6], dtype="<i4").tobytes()
            types_bytes = np.array([5, 5], dtype="<u1").tobytes()

            appended = bytearray()
            offsets: list[int] = []
            for blob in (time_bytes, coords_bytes, conn_bytes, off_bytes, types_bytes):
                offsets.append(len(appended))
                appended.extend(struct.pack("<Q", len(blob)))
                appended.extend(blob)

            vtu_header = (
                "<?xml version='1.0' encoding='utf-8'?>\n"
                '<VTKFile type="UnstructuredGrid" version="1.0" byte_order="LittleEndian" header_type="UInt64">'
                "<UnstructuredGrid>"
                "<FieldData>"
                f'<DataArray Name="TimeValue" type="Float64" NumberOfComponents="1" NumberOfTuples="1" format="appended" offset="{offsets[0]}" />'
                "</FieldData>"
                '<Piece NumberOfPoints="4" NumberOfCells="2">'
                "<Points>"
                f'<DataArray Name="Coordinates" type="Float64" NumberOfComponents="3" NumberOfTuples="4" format="appended" offset="{offsets[1]}" />'
                "</Points>"
                "<Cells>"
                f'<DataArray Name="connectivity" type="Int32" NumberOfComponents="1" NumberOfTuples="6" format="appended" offset="{offsets[2]}" />'
                f'<DataArray Name="offsets" type="Int32" NumberOfComponents="1" NumberOfTuples="2" format="appended" offset="{offsets[3]}" />'
                f'<DataArray Name="types" type="UInt8" NumberOfComponents="1" NumberOfTuples="2" format="appended" offset="{offsets[4]}" />'
                "</Cells>"
                "</Piece>"
                "</UnstructuredGrid>"
                '<AppendedData encoding="raw">\n_'
            ).encode("utf-8")
            (step_dir / "rigid_state.vtu").write_bytes(
                vtu_header + bytes(appended) + b"\n</AppendedData></VTKFile>"
            )

            rel = "results/imported-33333333-3333-4333-8333-333333333333/frames/000001.json"
            (frames_dir / "000001.json").write_text(
                json.dumps(
                    {
                        "schema": "particraft.unified-dual-phase-frame/1",
                        "step": 50,
                        "time": 0.25,
                        "time_unit": "s",
                        "phases": {
                            "solid": "output/snapshots/step-000050/solid_state.npz",
                            "rigid": "output/snapshots/step-000050/rigid_state.vtu",
                            "water": "output/snapshots/step-000050/water_state.npz",
                        },
                    }
                ),
                encoding="utf-8",
            )

            result = load_result_frame(workspace, rel)
            self.assertEqual(set(result["phases"].keys()), {"solid", "rigid", "water"})
            self.assertEqual(result["total_points"], 7)
            rigid = result["phases"]["rigid"]
            self.assertEqual(rigid["label"], "刚体")
            self.assertEqual(rigid["representation"], "mesh")
            self.assertEqual(rigid["triangle_count"], 2)
            self.assertEqual(rigid["triangles"], [0, 1, 2, 0, 1, 3])
            self.assertEqual(rigid["fields"], [])

            meta, payload = load_result_frame_binary(workspace, rel)
            rigid_views = meta["phases"]["rigid"]["binary_views"]
            tri_off, tri_len = rigid_views["triangles"]
            tri_arr = np.frombuffer(payload, dtype="<u4", count=tri_len, offset=tri_off)
            np.testing.assert_array_equal(tri_arr, np.array([0, 1, 2, 0, 1, 3], dtype=np.uint32))

    def test_zero_copy_source_run_dir_links_external_snapshots_and_blocks_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_ws, tempfile.TemporaryDirectory() as tmp_ext:
            workspace = Path(tmp_ws)
            ext_run = Path(tmp_ext) / "external_solver_run"
            step_dir = ext_run / "output" / "snapshots" / "step-000020"
            step_dir.mkdir(parents=True)

            np.savez(
                step_dir / "solid_state.npz",
                coordinates=np.array([[0.2, 0.3, 0.4], [0.6, 0.7, 0.8]]),
                displacement=np.array([[0.0, 0.0, 0.0], [0.03, 0.04, 0.0]]),
                velocity=np.array([[0.0, 0.0, 0.0], [0.6, 0.8, 0.0]]),
                time_s=np.array(0.05),
                step=np.array(20),
            )
            np.savez(
                step_dir / "water_state.npz",
                coordinates=np.array([[0.1, 0.1, 0.1]]),
                velocity=np.array([[0.0, 0.0, -1.5]]),
                active=np.array([1], dtype=np.uint8),
                time_s=np.array(0.05),
                step=np.array(20),
            )

            imp = workspace / "results" / "imported-44444444-4444-4444-8444-444444444444"
            frames_dir = imp / "frames"
            frames_dir.mkdir(parents=True)
            (imp / "series.json").write_text(
                json.dumps(
                    {
                        "schema": "particraft.result-series/1",
                        "link_mode": "source_run_dir",
                        "source_run_dir": str(ext_run),
                    }
                ),
                encoding="utf-8",
            )
            (frames_dir / "000001.json").write_text(
                json.dumps(
                    {
                        "schema": "particraft.unified-dual-phase-frame/1",
                        "step": 20,
                        "time": 0.05,
                        "time_unit": "s",
                        "phases": {
                            "solid": "output/snapshots/step-000020/solid_state.npz",
                            "water": "output/snapshots/step-000020/water_state.npz",
                        },
                    }
                ),
                encoding="utf-8",
            )
            rel = "results/imported-44444444-4444-4444-8444-444444444444/frames/000001.json"
            self.assertFalse((imp / "output").exists())

            loaded = load_result_frame(workspace, rel)
            self.assertEqual(loaded["total_points"], 3)
            self.assertAlmostEqual(loaded["phases"]["solid"]["scalars"]["displacement_magnitude"][1], 0.05)
            self.assertAlmostEqual(loaded["phases"]["water"]["scalars"]["velocity_magnitude"][0], 1.5)

            meta, payload = load_result_frame_binary(workspace, rel)
            self.assertEqual(meta["total_points"], 3)
            self.assertGreater(len(payload), 0)

            # Verify traversal outside source_run_dir is strictly blocked
            (frames_dir / "000002.json").write_text(
                json.dumps({"phases": {"solid": "../secret.npz"}}),
                encoding="utf-8",
            )
            with self.assertRaises(CadError):
                load_result_frame(
                    workspace,
                    "results/imported-44444444-4444-4444-8444-444444444444/frames/000002.json",
                )

    def test_float32_static_topology_default_fields_and_rigid_motion_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            imp = workspace / "results" / "imported-55555555-5555-4555-8555-555555555555"
            out_dir = imp / "output"
            step_dir = out_dir / "step_000010"
            frames_dir = imp / "frames"
            step_dir.mkdir(parents=True)
            frames_dir.mkdir(parents=True)

            # Static topology saved once at output/static_topology.npz
            np.savez(
                out_dir / "static_topology.npz",
                rigid_vertices_local=np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32),
                rigid_triangles=np.array([[0, 1, 2]], dtype=np.int32),
                rigid_point_body_index=np.array([0, 0, 0], dtype=np.int32),
                rigid_body_names=np.array(["pile"]),
            )

            # Solid float32 snapshot with default fields: displacement, velocity, stress, strain, plastic_strain
            np.savez(
                step_dir / "solid_state.npz",
                coordinates=np.array([[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]], dtype=np.float32),
                displacement=np.array([[0.0, 0.0, -0.02], [0.0, 0.0, -0.04]], dtype=np.float32),
                velocity=np.array([[0.0, 0.0, -0.2], [0.0, 0.0, -0.4]], dtype=np.float32),
                stress=np.array(
                    [[-100e3, -50e3, -200e3, 10e3, 0.0, 0.0], [-120e3, -60e3, -240e3, 15e3, 0.0, 0.0]],
                    dtype=np.float32,
                ),
                strain=np.array(
                    [[-0.001, -0.0005, -0.002, 0.0003, 0.0, 0.0], [-0.002, -0.001, -0.004, 0.0006, 0.0, 0.0]],
                    dtype=np.float32,
                ),
                plastic_strain=np.array(
                    [[0.0, 0.0, -0.0008, 0.0002, 0.0, 0.0], [0.0, 0.0, -0.0016, 0.0004, 0.0, 0.0]],
                    dtype=np.float32,
                ),
                equiv_plastic_strain=np.array([0.0009, 0.0018], dtype=np.float32),
                time=np.array(0.2, dtype=np.float32),
                step=np.array(10, dtype=np.int32),
            )

            # Fluid float32 snapshot with default fields: velocity, displacement, 1D particle pressure (+ pressure_valid)
            np.savez(
                step_dir / "water_state.npz",
                coordinates=np.array([[0.2, 0.2, 0.1], [0.3, 0.2, 0.05]], dtype=np.float32),
                velocity=np.array([[0.1, 0.0, -0.3], [0.2, 0.0, -0.1]], dtype=np.float32),
                displacement=np.array([[0.01, 0.0, -0.03], [0.02, 0.0, -0.01]], dtype=np.float32),
                pressure=np.array([9810.0, 14715.0], dtype=np.float32),
                pressure_valid=np.array([1, 1], dtype=np.uint8),
                time=np.array(0.2, dtype=np.float32),
                step=np.array(10, dtype=np.int32),
            )

            # Rigid pose-only snapshot + per-triangle normal & tangent contact forces (area = 0.5 m^2)
            # Pose translates +0.5 m along Z with identity quaternion [w=1, x=0, y=0, z=0]
            np.savez(
                step_dir / "rigid_state.npz",
                body_poses=np.array([[0.0, 0.0, 0.5, 1.0, 0.0, 0.0, 0.0]], dtype=np.float64),
                contact_normal_force=np.array([[0.0, 0.0, -5000.0]], dtype=np.float32),
                contact_tangent_force=np.array([[1500.0, 0.0, 0.0]], dtype=np.float32),
                time=np.array(0.2, dtype=np.float32),
                step=np.array(10, dtype=np.int32),
            )

            rel = "results/imported-55555555-5555-4555-8555-555555555555/frames/000001.json"
            (frames_dir / "000001.json").write_text(
                json.dumps(
                    {
                        "schema": "particraft.unified-dual-phase-frame/1",
                        "step": 10,
                        "time": 0.2,
                        "time_unit": "s",
                        "phases": {
                            "solid": "output/step_000010/solid_state.npz",
                            "water": "output/step_000010/water_state.npz",
                            "rigid": "output/step_000010/rigid_state.npz",
                        },
                    }
                ),
                encoding="utf-8",
            )

            res = load_result_frame(workspace, rel)
            solid_s = res["phases"]["solid"]["scalars"]
            water_s = res["phases"]["water"]["scalars"]
            rigid_p = res["phases"]["rigid"]

            self.assertIn("stress_von_mises", solid_s)
            self.assertNotIn("stress_mean", solid_s)
            self.assertIn("stress_mean", {f["key"] for f in res["phases"]["solid"]["fields"]})
            motion = {f"displacement_{axis}" for axis in ("magnitude", "x", "y", "z")}
            self.assertEqual({f["key"] for f in rigid_p["fields"]}, motion)
            self.assertEqual(set(rigid_p["scalars"]), motion)
            explicit = load_result_frame(workspace, rel, phase_fields={
                "solid": "stress_mean", "rigid": "contact_normal_traction", "water": "position",
            })["phases"]
            self.assertEqual(set(explicit["solid"]["scalars"]), {"stress_mean"})
            self.assertEqual(explicit["water"]["scalars"], {})
            self.assertIn("strain_equivalent", solid_s)
            self.assertIn("strain_volumetric", solid_s)
            self.assertIn("equiv_plastic_strain", solid_s)
            self.assertIn("plastic_strain_zz", solid_s)
            self.assertAlmostEqual(solid_s["strain_volumetric"][0], -0.0035, places=6)
            self.assertAlmostEqual(solid_s["equiv_plastic_strain"][1], 0.0018, places=6)

            self.assertIn("pressure", water_s)
            self.assertIn("displacement_magnitude", water_s)
            self.assertAlmostEqual(water_s["pressure"][0], 9810.0, places=2)
            self.assertAlmostEqual(water_s["pressure"][1], 14715.0, places=2)

            # Reconstructed rigid world Z should be +0.5 m and displacement_magnitude = 0.5 m
            self.assertAlmostEqual(rigid_p["positions"][2], 0.5, places=5)
            self.assertAlmostEqual(rigid_p["scalars"]["displacement_magnitude"][0], 0.5, places=5)
            self.assertEqual(explicit["rigid"]["scalars"], {})
            self.assertEqual(explicit["rigid"]["triangles"], rigid_p["triangles"])

    def test_hub017_octree_wireframe_cache_64_slots_byte_budget_and_topology_digest(self) -> None:
        from particraft_cad import result_preview as rp

        rp._OCTREE_WIREFRAME_CACHE.clear()
        rp._STATIC_TOPOLOGY_CACHE.clear()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                workspace = Path(tmp)
                imp = workspace / "results" / "imported-77777777-7777-4777-8777-777777777777"
                out_dir = imp / "output"
                step0_dir = out_dir / "step_000000"
                step1_dir = out_dir / "step_000001"
                frames_dir = imp / "frames"
                step0_dir.mkdir(parents=True)
                step1_dir.mkdir(parents=True)
                frames_dir.mkdir(parents=True)

                # Static topology: 1 coarse root leaf [0,0,0] -> [1,1,1]
                lo_coarse = np.array([[0.0, 0.0, 0.0]], dtype=np.float32)
                sz_coarse = np.array([[1.0, 1.0, 1.0]], dtype=np.float32)
                np.savez(
                    out_dir / "static_topology.npz",
                    grid_kind=np.asarray("octree"),
                    grid_axes_x_m=np.array([0.0, 1.0], dtype=np.float64),
                    grid_axes_y_m=np.array([0.0, 1.0], dtype=np.float64),
                    grid_axes_z_m=np.array([0.0, 1.0], dtype=np.float64),
                    octree_leaf_lower_m=lo_coarse,
                    octree_leaf_size_m=sz_coarse,
                    octree_max_level=np.asarray(1, dtype=np.int32),
                )

                # Step 0 omits in-step octree -> falls back to static_topology.npz
                np.savez(
                    step0_dir / "water_state.npz",
                    coordinates=np.array([[0.25, 0.25, 0.25]], dtype=np.float32),
                    velocity=np.array([[0.1, 0.0, 0.0]], dtype=np.float32),
                    pressure=np.array([1000.0], dtype=np.float32),
                    time=np.array(0.0, dtype=np.float32),
                    step=np.array(0, dtype=np.int32),
                )

                # Step 1 refines into 8 octants of size 0.5
                lo_refined = np.array(
                    [[ix * 0.5, iy * 0.5, iz * 0.5] for ix in (0, 1) for iy in (0, 1) for iz in (0, 1)],
                    dtype=np.float32,
                )
                sz_refined = np.full((8, 3), 0.5, dtype=np.float32)
                np.savez(
                    step1_dir / "water_state.npz",
                    coordinates=np.array([[0.25, 0.25, 0.25]], dtype=np.float32),
                    velocity=np.array([[0.2, 0.0, 0.0]], dtype=np.float32),
                    pressure=np.array([1200.0], dtype=np.float32),
                    octree_leaf_lower_m=lo_refined,
                    octree_leaf_size_m=sz_refined,
                    octree_max_level=np.asarray(1, dtype=np.int32),
                    time=np.array(0.1, dtype=np.float32),
                    step=np.array(1, dtype=np.int32),
                )

                for idx_f, sname in enumerate(("step_000000", "step_000001")):
                    (frames_dir / f"00000{idx_f}.json").write_text(
                        json.dumps({"phases": {"water": f"output/{sname}/water_state.npz"}}),
                        encoding="utf-8",
                    )

                f0_lite = load_result_frame(
                    workspace, "results/imported-77777777-7777-4777-8777-777777777777/frames/000000.json"
                )
                self.assertNotIn("edges_m", f0_lite["computational_domain"]["grid"])

                f0 = load_result_frame(
                    workspace,
                    "results/imported-77777777-7777-4777-8777-777777777777/frames/000000.json",
                    include_grid=True,
                )
                f1 = load_result_frame(
                    workspace,
                    "results/imported-77777777-7777-4777-8777-777777777777/frames/000001.json",
                    include_grid=True,
                )
                g0 = f0["computational_domain"]["grid"]
                g1 = f1["computational_domain"]["grid"]
                self.assertEqual(g0["kind"], "octree")
                self.assertEqual(g1["kind"], "octree")
                self.assertEqual(len(g0["topology_digest"]), 16)
                self.assertEqual(len(g1["topology_digest"]), 16)
                self.assertNotEqual(g0["topology_digest"], g1["topology_digest"])
                self.assertEqual(g0["cell_count"], 1)
                self.assertEqual(g1["cell_count"], 8)
                self.assertEqual(g0["total_edges"], 12)
                self.assertEqual(g1["total_edges"], 54)

            # Verify 64-slot capacity (retains 64 distinct frames, evicts beyond 64)
            rp._OCTREE_WIREFRAME_CACHE.clear()
            self.assertEqual(rp.OCTREE_WIREFRAME_CACHE_SLOTS, 64)
            self.assertEqual(rp.OCTREE_WIREFRAME_CACHE_MAX_BYTES, 64 * 1024 * 1024)
            for slot in range(70):
                lo_s = np.array([[float(slot), 0.0, 0.0]], dtype=np.float32)
                sz_s = np.array([[1.0, 1.0, 1.0]], dtype=np.float32)
                rp._cached_octree_wireframe_with_digest(f"frame-{slot}", slot, lo_s, sz_s)
            self.assertEqual(len(rp._OCTREE_WIREFRAME_CACHE), 64)

            # Verify 64 MiB byte-budget eviction protection
            rp._OCTREE_WIREFRAME_CACHE.clear()
            orig_max_bytes = rp.OCTREE_WIREFRAME_CACHE_MAX_BYTES
            try:
                # 1 cube wireframe = 12 edges * 6 floats * 4 bytes = 288 bytes -> budget 600 bytes fits at most 2 entries
                rp.OCTREE_WIREFRAME_CACHE_MAX_BYTES = 600
                for slot in range(5):
                    lo_s = np.array([[float(slot), 0.0, 0.0]], dtype=np.float32)
                    sz_s = np.array([[1.0, 1.0, 1.0]], dtype=np.float32)
                    rp._cached_octree_wireframe_with_digest(f"budget-{slot}", slot, lo_s, sz_s)
                self.assertLessEqual(rp._octree_wireframe_cache_bytes(), 600)
                self.assertEqual(len(rp._OCTREE_WIREFRAME_CACHE), 2)
            finally:
                rp.OCTREE_WIREFRAME_CACHE_MAX_BYTES = orig_max_bytes
        finally:
            rp._OCTREE_WIREFRAME_CACHE.clear()


if __name__ == "__main__":
    unittest.main()
