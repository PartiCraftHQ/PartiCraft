"""HUB-061: Verification of all 7 welcome showcase engineering cases.

Architecture guarantee (open-host / closed-solver decoupling):
- ZERO imports from closed-source solver internals (`coupled_solver`, `mpmgpu`, `mpm`,
  `simhub`, `agent_interface`).
- Default mode (`PARTICRAFT_RUN_HEAVY_SHOWCASE_GPU != "1"`): fast contract & asset
  verification (< 15s total) running the full CAD -> `Scene.publish(export_step=False)`
  -> shared `mpm-solver.exe serve` -> `compose_solver_case(..., validate=True)`
  `/solver/v1` pipeline, watertight rigid `.npz` & particle discretization checks,
  and `validation_id` issuance without multi-step GPU solving.
- Heavy GPU mode (`PARTICRAFT_RUN_HEAVY_SHOWCASE_GPU=1`): additionally executes
  `submit_solver_job` + `get_solver_job` + `show_solver_result` + binary viewport
  preview frame checks.
"""
from __future__ import annotations

import csv
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import time
from uuid import uuid4

import numpy as np
import pytest

from particraft_cad import result_preview
from particraft_cad.exchange import EXCHANGE_ACTIONS, exchange as cad_exchange
from particraft_cad.preprocess import PREPROCESS_ACTIONS, preprocess as cad_preprocess
from particraft_cad.sdk import Scene, box, cone, cylinder, extrude_polygon, fuse, helical_blade
from particraft_cad.service import dispatch as cad_dispatch
from tianix_solver_mcp import integration_tools as tools, precision_cad
from tianix_solver_sdk.solver_discovery import (
    build_solver_subprocess_env,
    build_unified_solver_command,
    diagnose_local_cuda_runtime,
    discover_unified_solver_entry,
)


RUN_HEAVY_GPU = os.environ.get("PARTICRAFT_RUN_HEAVY_SHOWCASE_GPU") == "1"


def _check_finite_array(values, label: str) -> np.ndarray:
    arr = np.asarray(values, dtype=np.float64)
    assert arr.size > 0, f"{label} is empty"
    assert np.all(np.isfinite(arr)), f"{label} contains NaN/Inf"
    return arr


def _start_solver_http_service(storage_root: Path, token: str):
    entry = discover_unified_solver_entry()
    if entry is None:
        pytest.skip("No unified solver executable or dev entry found")
    if RUN_HEAVY_GPU:
        cuda = diagnose_local_cuda_runtime()
        if not cuda.get("ready"):
            pytest.skip(f"Local CUDA runtime is not ready: {cuda.get('status')}")

    env_token_var = "PARTICRAFT_HUB061_SOLVER_TOKEN"
    cmd = build_unified_solver_command(
        entry,
        ["serve", "--root", str(storage_root), "--port", "0", "--token-env", env_token_var],
    )
    proc_env = build_solver_subprocess_env(extra={env_token_var: token})
    proc = subprocess.Popen(
        cmd,
        env=proc_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    ready_url = None
    deadline = time.monotonic() + 30.0
    assert proc.stdout is not None
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                stderr_txt = proc.stderr.read() if proc.stderr else ""
                raise RuntimeError(f"Solver HTTP service exited prematurely ({proc.returncode}): {stderr_txt}")
            time.sleep(0.05)
            continue
        text = line.strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and payload.get("event") == "ready" and payload.get("url"):
            ready_url = str(payload["url"])
            break
    if not ready_url:
        proc.terminate()
        raise RuntimeError("Timed out waiting for local solver HTTP service readiness")
    return proc, ready_url


def _kill_process_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    else:
        proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


@pytest.fixture(scope="module")
def solver_service():
    """Start one real local `mpm-solver.exe serve` process shared across the module."""
    pytest.importorskip("OCP")
    ascii_base = Path(os.environ.get("PARTICRAFT_TEST_TMPDIR") or tempfile.gettempdir())
    ascii_base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hub061_svc_", dir=ascii_base, ignore_cleanup_errors=True) as tmp:
        root = Path(tmp) / "storage"
        root.mkdir(parents=True, exist_ok=True)
        token = f"hub061-{uuid4().hex}"
        proc, url = _start_solver_http_service(root, token)
        try:
            yield {"url": url, "token": token, "storage_root": root}
        finally:
            _kill_process_tree(proc)


def _configure_workspace(tmp_path: Path, name: str, solver_service: dict, monkeypatch: pytest.MonkeyPatch) -> Path:
    ws = tmp_path / name
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SOLVER_API_URL", solver_service["url"])
    monkeypatch.setenv("SOLVER_API_KEY", solver_service["token"])
    monkeypatch.setattr(precision_cad, "independent", lambda: True)
    if not RUN_HEAVY_GPU:
        orig_run = precision_cad.subprocess.run

        def _fast_cad_subprocess_run(command, *args, **kwargs):
            if (
                isinstance(command, (list, tuple))
                and len(command) >= 3
                and "-m" in command
                and "particraft_cad" in command
                and isinstance(kwargs.get("input"), str)
            ):
                workspace_arg = str(command[-1])
                req = json.loads(kwargs["input"])
                action = req.get("action") if isinstance(req, dict) else None
                if isinstance(action, str) and action in PREPROCESS_ACTIONS:
                    reply = cad_preprocess(workspace_arg, req)
                elif isinstance(action, str) and action in EXCHANGE_ACTIONS:
                    reply = cad_exchange(workspace_arg, req)
                else:
                    reply = cad_dispatch(workspace_arg, req)
                return subprocess.CompletedProcess(
                    command,
                    0,
                    stdout=json.dumps(reply, ensure_ascii=False, allow_nan=False),
                    stderr="",
                )
            return orig_run(command, *args, **kwargs)

        monkeypatch.setattr(precision_cad.subprocess, "run", _fast_cad_subprocess_run)
    return ws


def _wait_for_job(ws: Path, job_id: str, timeout_s: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last = None
    while time.monotonic() < deadline:
        res = tools.invoke(ws, "get_solver_job", {"job_id": job_id, "wait_seconds": 15})
        assert res.get("ok"), res
        last = res
        status = (res.get("job") or {}).get("status")
        if status in {"succeeded", "failed", "cancelled", "interrupted"}:
            return res
    # Always cancel a timed-out job so subsequent tests are never blocked by device_busy
    try:
        tools.invoke(ws, "cancel_solver_job", {"job_id": job_id})
        for _ in range(10):
            pol = tools.invoke(ws, "get_solver_job", {"job_id": job_id, "wait_seconds": 2})
            if ((pol.get("job") or {}).get("status")) in {"succeeded", "failed", "cancelled", "interrupted"}:
                break
    except Exception:
        pass
    raise AssertionError(f"Job {job_id} did not finish within {timeout_s}s; last={last}")


def _read_contact_csv(ws: Path, job_id: str) -> list[dict]:
    listing = tools.invoke(ws, "get_solver_results", {"job_id": job_id, "query": "artifacts", "limit": 200})
    assert listing.get("ok"), listing
    artifacts = listing.get("artifacts") or []
    cand = [a for a in artifacts if "rigid_contact_summary.csv" in str(a.get("display_name") or a.get("name") or "")]
    if not cand:
        return []
    dl = tools.invoke(
        ws,
        "download_solver_artifacts",
        {"job_id": job_id, "artifact_ids": [cand[0]["artifact_id"]]},
    )
    assert dl.get("ok"), dl
    csv_path = Path(dl["files"][0]["path"])
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _extract_series_frame_path(show_res: dict) -> tuple[str, int]:
    series = show_res.get("dual_phase_series")
    if isinstance(series, dict) and series.get("selected_frame_path"):
        return str(series["selected_frame_path"]), int(series.get("frame_count") or len(series.get("frames") or []))
    if show_res.get("frame_path"):
        return str(show_res["frame_path"]), len(show_res.get("frames") or [])
    raise AssertionError(f"Missing dual_phase_series.selected_frame_path in show_solver_result: {show_res}")


def _decode_binary_frame(meta: dict, payload: bytes) -> dict:
    """Decode `load_result_frame_binary` header + binary buffers into numpy arrays per phase."""
    buf = memoryview(payload)
    phases_out: dict[str, dict] = {}
    for phase_name, pdata in (meta.get("phases") or {}).items():
        views = pdata.get("binary_views") or {}
        pos_off, pos_count = views["positions"]
        pos = np.frombuffer(buf, dtype="<f4", count=int(pos_count), offset=int(pos_off)).astype(np.float64)
        scalars_out: dict[str, np.ndarray] = {}
        for skey, sview in (views.get("scalars") or {}).items():
            s_off, s_count = sview
            scalars_out[skey] = np.frombuffer(buf, dtype="<f4", count=int(s_count), offset=int(s_off)).astype(np.float64)
        phases_out[phase_name] = {
            **pdata,
            "positions": pos,
            "scalars": scalars_out,
        }
    return {**meta, "phases": phases_out}


def _load_preview_frame(ws: Path, rel: str, phase_fields: dict[str, str] | None = None) -> dict:
    """Load frame through the real Studio 3D binary viewport pipeline and verify JSON single-field path."""
    opts = {"phase_fields": phase_fields} if phase_fields else {}
    meta, payload = result_preview.load_result_frame_binary(ws, rel, **opts)
    assert payload and len(payload) > 0, f"Empty binary frame payload for {rel}"
    decoded = _decode_binary_frame(meta, payload)
    assert decoded.get("phases"), f"Empty phases in decoded binary frame: {decoded.keys()}"
    for phase_name, pdata in decoded["phases"].items():
        pos = _check_finite_array(pdata["positions"], f"{rel}.{phase_name}.positions")
        assert pos.size % 3 == 0
        for skey, svals in (pdata.get("scalars") or {}).items():
            _check_finite_array(svals, f"{rel}.{phase_name}.{skey}")
    return decoded


def _load_first_and_last_preview_frames(
    ws: Path, job_id: str, phase_fields: dict[str, str] | None = None
) -> tuple[dict, dict, int]:
    first_show = tools.invoke(ws, "show_solver_result", {"job_id": job_id, "frame_index": 0})
    assert first_show.get("ok"), first_show
    first_frame_rel, frame_count = _extract_series_frame_path(first_show)
    assert frame_count >= 2, f"Expected >= 2 output frames, got {frame_count}: {first_show}"
    first_frame = _load_preview_frame(ws, first_frame_rel, phase_fields=phase_fields)

    last_show = tools.invoke(ws, "show_solver_result", {"job_id": job_id, "frame_index": frame_count - 1})
    assert last_show.get("ok"), last_show
    last_frame_rel, _ = _extract_series_frame_path(last_show)
    last_frame = _load_preview_frame(ws, last_frame_rel, phase_fields=phase_fields)

    # Also confirm JSON single-field-per-phase viewport read succeeds on the final frame
    json_fields = {}
    for pname, pdata in last_frame["phases"].items():
        f_list = pdata.get("fields") or []
        if f_list:
            json_fields[pname] = f_list[0]["key"]
    json_last = result_preview.load_result_frame(ws, last_frame_rel, phase_fields=json_fields)
    assert json_last.get("phases")
    return first_frame, last_frame, frame_count


def _phase_xyz(frame: dict, phase_name: str) -> np.ndarray:
    aliases = {"fluid": "water", "water": "water", "solid": "solid", "rigid": "rigid"}
    key = aliases.get(phase_name, phase_name)
    if key not in frame["phases"] and phase_name in frame["phases"]:
        key = phase_name
    assert key in frame["phases"], f"Phase {phase_name!r} missing from {list(frame['phases'])}"
    return np.asarray(frame["phases"][key]["positions"], dtype=np.float64).reshape(-1, 3)


def _verify_prepared_parts_on_disk(ws: Path, composed: dict) -> list[dict]:
    parts = composed.get("prepared_parts")
    assert isinstance(parts, list) and len(parts) > 0, f"Missing prepared_parts: {composed}"
    for part in parts:
        role = part.get("role")
        asset_rel = part.get("asset_path")
        if role == "rigid":
            assert isinstance(asset_rel, str) and asset_rel, f"Rigid part missing asset_path: {part}"
            asset_file = ws / asset_rel
            assert asset_file.is_file(), f"Rigid asset file missing on disk: {asset_file}"
            with np.load(asset_file, allow_pickle=False) as data:
                verts = _check_finite_array(data["vertices"], f"{part.get('part_id')}.vertices")
                tris = np.asarray(data["triangles"])
                assert verts.ndim == 2 and verts.shape[1] == 3 and len(verts) >= 4
                assert tris.ndim == 2 and tris.shape[1] == 3 and len(tris) >= 4
        else:
            if isinstance(asset_rel, str) and asset_rel:
                asset_file = ws / asset_rel
                assert asset_file.is_file(), f"Particle asset file missing on disk: {asset_file}"
                with np.load(asset_file, allow_pickle=False) as data:
                    pts = _check_finite_array(data["positions"], f"{part.get('part_id')}.positions")
                    assert pts.ndim == 2 and pts.shape[1] == 3 and len(pts) > 0
                    assert int(part.get("particle_count") or 0) == len(pts)
            else:
                assert part.get("representation"), f"Non-file part missing representation: {part}"
    return parts


def _assert_rigid_local_centered(ws: Path, composed: dict, part_id: str | None = None, atol: float = 0.02) -> None:
    prep = next(
        p
        for p in composed["prepared_parts"]
        if p.get("role") == "rigid" and (part_id is None or p.get("part_id") == part_id)
    )
    asset_file = ws / prep["asset_path"]
    with np.load(asset_file, allow_pickle=False) as data:
        verts = _check_finite_array(data["vertices"], f"{prep.get('part_id')}.vertices")
        local_mean = verts.mean(axis=0)
        assert float(np.linalg.norm(local_mean)) < atol, f"Rigid local vertices not centered: mean={local_mean}"
    meta_file = asset_file.with_name("rigid_surface.meta.json")
    if meta_file.is_file():
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        mp_unit = meta.get("mass_properties_unit")
        if isinstance(mp_unit, dict) and "local_centroid_m" in mp_unit:
            np.testing.assert_allclose(mp_unit["local_centroid_m"], [0.0, 0.0, 0.0], atol=1e-6)


def _run_e2e_case(
    ws: Path,
    compose_args: dict,
    title: str,
    timeout_s: float = 120.0,
    phase_fields: dict[str, str] | None = None,
) -> dict:
    t0 = time.monotonic()
    composed = tools.invoke(ws, "compose_solver_case", {**compose_args, "title": title, "validate": True})
    assert composed.get("ok") is True, f"compose_solver_case failed for {title}: {composed}"
    val_id = composed.get("validation_id")
    assert isinstance(val_id, str) and val_id, f"Missing validation_id: {composed}"
    _verify_prepared_parts_on_disk(ws, composed)

    if not RUN_HEAVY_GPU:
        return {
            "composed": composed,
            "heavy_gpu_ran": False,
            "total_elapsed_s": time.monotonic() - t0,
        }

    sub = tools.invoke(
        ws,
        "submit_solver_job",
        {"validation_id": val_id, "idempotency_key": f"hub061-{uuid4().hex[:10]}", "title": title},
    )
    assert sub.get("ok") is True, f"submit_solver_job failed: {sub}"
    job_id = sub["job_id"]

    t_solve0 = time.monotonic()
    done = _wait_for_job(ws, job_id, timeout_s=timeout_s)
    solve_elapsed = time.monotonic() - t_solve0
    job = done["job"]
    assert job.get("status") == "succeeded", f"GPU solve failed for {title}: {job}"
    steps_done = int(((job.get("progress") or {}).get("diagnostics") or {}).get("step") or 0)

    first_frame, last_frame, frame_count = _load_first_and_last_preview_frames(
        ws, job_id, phase_fields=phase_fields
    )
    total_elapsed = time.monotonic() - t0
    return {
        "composed": composed,
        "heavy_gpu_ran": True,
        "job_id": job_id,
        "job": job,
        "steps": steps_done,
        "first_frame": first_frame,
        "last_frame": last_frame,
        "frame_count": frame_count,
        "solve_elapsed_s": solve_elapsed,
        "total_elapsed_s": total_elapsed,
    }


# ---------------------------------------------------------------------------
# Fast unit tests for HUB-061 compose_solver_case usability enhancements
# ---------------------------------------------------------------------------


def test_compose_auto_recenter_rotation_and_explicit_pivot(
    tmp_path: Path, solver_service: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _configure_workspace(tmp_path, "unit_pivot", solver_service, monkeypatch)
    scene = Scene("离原点旋转刚体", workspace=ws)
    # Build cylinder far from world origin: center = (0.35, 0.25, 0.20) m
    cyl = cylinder(radius=50.0, height=120.0, origin=(350.0, 250.0, 140.0))
    cid = scene.add(cyl, label="偏心圆柱", phase="rigid", material="steel")
    bed = box(600.0, 500.0, 100.0, origin=(0.0, 0.0, 0.0))
    sid = scene.add(bed, label="底土", phase="solid", material="soil")
    scene.publish(export_step=False)

    res = tools.invoke(
        ws,
        "compose_solver_case",
        {
            "title": "auto_pivot_test",
            "parts": [
                {
                    "name": "soil",
                    "role": "deformable",
                    "feature_ids": [sid],
                    "material": {"model": "linear_elastic", "density_kg_m3": 1800.0, "E_pa": 1.0e7, "nu": 0.3},
                },
                {
                    "name": "rotor",
                    "role": "rigid",
                    "feature_ids": [cid],
                    "motion": {
                        "kind": "constant_velocity",
                        "velocity_m_s": [0.0, 0.0, -0.1],
                        "angular_velocity_rad_s": [0.0, 0.0, 5.0],
                    },
                },
            ],
            "grid_override": {"origin_m": [0.0, 0.0, 0.0], "lengths_m": [0.6, 0.5, 0.4], "cells": [6, 5, 4], "max_level": 1},
            "time": {"end_s": 0.1},
            "validate": True,
        },
    )
    assert res.get("ok") is True, res
    rigid = res["parameters"]["rigids"][0]
    trans = np.asarray(rigid["initial_pose"]["translation_m"], dtype=np.float64)
    np.testing.assert_allclose(trans, [0.35, 0.25, 0.20], atol=2e-3)
    # Exported NPZ vertices must be recentered around (0, 0, 0) while world_bounds_m stays intact
    prep = next(p for p in res["prepared_parts"] if p["role"] == "rigid")
    with np.load(ws / prep["asset_path"], allow_pickle=False) as data:
        local_center = data["vertices"].mean(axis=0)
        assert np.linalg.norm(local_center) < 5e-3

    # Explicit rotation_center_m override is stripped from solver motion and applied as exact pivot
    res2 = tools.invoke(
        ws,
        "compose_solver_case",
        {
            "title": "explicit_pivot_test",
            "parts": [
                {
                    "name": "soil",
                    "role": "deformable",
                    "feature_ids": [sid],
                    "material": {"model": "linear_elastic", "density_kg_m3": 1800.0, "E_pa": 1.0e7, "nu": 0.3},
                },
                {
                    "name": "rotor",
                    "role": "rigid",
                    "feature_ids": [cid],
                    "motion": {
                        "kind": "constant_velocity",
                        "velocity_m_s": [0.0, 0.0, -0.1],
                        "angular_velocity_rad_s": [0.0, 0.0, 5.0],
                        "rotation_center_m": [0.35, 0.25, 0.14],
                    },
                },
            ],
            "grid_override": {"origin_m": [0.0, 0.0, 0.0], "lengths_m": [0.6, 0.5, 0.4], "cells": [6, 5, 4], "max_level": 1},
            "time": {"end_s": 0.1},
            "validate": True,
        },
    )
    assert res2.get("ok") is True, res2
    rigid2 = res2["parameters"]["rigids"][0]
    assert "rotation_center_m" not in rigid2["motion"]
    np.testing.assert_allclose(rigid2["initial_pose"]["translation_m"], [0.35, 0.25, 0.14], atol=1e-9)


def test_compose_dynamic_6dof_auto_mass_inertia_and_velocity_alias(
    tmp_path: Path, solver_service: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _configure_workspace(tmp_path, "unit_dynamic_inertia", solver_service, monkeypatch)
    scene = Scene("动态6DOF刚体", workspace=ws)
    # 200 x 100 x 100 mm box -> V = 0.002 m^3, rho = 500 -> m = 1.0 kg
    # Ixx = m*(0.1^2 + 0.1^2)/12 = 0.0016667, Iyy = Izz = m*(0.2^2 + 0.1^2)/12 = 0.0041667
    blk = box(200.0, 100.0, 100.0, origin=(100.0, 100.0, 220.0))
    bid = scene.add(blk, label="刚块", phase="rigid", material="wood")
    pool = box(400.0, 300.0, 180.0, origin=(0.0, 0.0, 0.0))
    wid = scene.add(pool, label="水池", phase="fluid", material="water")
    scene.publish(export_step=False)

    res = tools.invoke(
        ws,
        "compose_solver_case",
        {
            "title": "dynamic_inertia_test",
            "parts": [
                {"name": "pool", "role": "fluid", "feature_ids": [wid]},
                {
                    "name": "block",
                    "role": "rigid",
                    "feature_ids": [bid],
                    "motion": {
                        "kind": "free_6dof",
                        "density_kg_m3": 500.0,
                        "linear_velocity_m_s": [0.0, 0.0, -2.5],
                    },
                },
            ],
            "grid_override": {"origin_m": [0.0, 0.0, 0.0], "lengths_m": [0.4, 0.3, 0.4], "cells": [8, 6, 8], "max_level": 1},
            "time": {"end_s": 0.05},
            "validate": True,
        },
    )
    assert res.get("ok") is True, res
    mot = res["parameters"]["rigids"][0]["motion"]
    assert mot["kind"] == "dynamic"
    assert mot["velocity_m_s"] == [0.0, 0.0, -2.5]
    assert "linear_velocity_m_s" not in mot
    assert mot["mass_kg"] == pytest.approx(1.0, rel=1e-3)
    inertia = mot["inertia_kg_m2"]
    assert len(inertia) in (3, 9)
    mat = np.diag(inertia) if len(inertia) == 3 else np.asarray(inertia, dtype=np.float64).reshape(3, 3)
    np.testing.assert_allclose(np.diag(mat), [0.02 / 12.0, 0.05 / 12.0, 0.05 / 12.0], rtol=1e-3)


def test_compose_pure_inlet_without_initial_fluid_part_synthesizes_empty_fluid(
    tmp_path: Path, solver_service: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _configure_workspace(tmp_path, "unit_pure_inlet", solver_service, monkeypatch)
    scene = Scene("无初始水体纯射流消力池", workspace=ws)
    chute = box(1000.0, 300.0, 60.0, origin=(0.0, 0.0, 0.0))
    cid = scene.add(chute, label="底板", phase="rigid", material="concrete")
    scene.publish(export_step=False)

    res = tools.invoke(
        ws,
        "compose_solver_case",
        {
            "title": "pure_inlet_empty_fluid",
            "parts": [{"name": "chute", "role": "rigid", "feature_ids": [cid], "motion": {"kind": "fixed"}}],
            "boundary": {
                "walls": ["y_sides", "z_min"],
                "inlets": [
                    {
                        "name": "jet",
                        "plane": "x_min",
                        "bounds_m": [0.0, 0.0, 0.12, 0.0, 0.30, 0.24],
                        "velocity_m_s": [2.5, 0.0, 0.0],
                    }
                ],
                "outlets": [{"name": "out", "plane": "x_max", "outlet_mode": "pressure_zero"}],
            },
            "grid_override": {"origin_m": [0.0, 0.0, 0.0], "lengths_m": [1.0, 0.3, 0.4], "cells": [10, 3, 4], "max_level": 1},
            "time": {"end_s": 0.05},
            "validate": True,
        },
    )
    assert res.get("ok") is True, res
    fluid = res["parameters"]["fluid"]
    assert fluid["initial"] == {"kind": "empty", "npp_cell": [2, 2, 2]}
    assert fluid["material"]["density_kg_m3"] == 1000.0


# ---------------------------------------------------------------------------
# 7 Welcome Showcase Real-GPU E2E Verification Tests
# ---------------------------------------------------------------------------


def test_showcase_1_offshore_helical_pile_saturated_sand(
    tmp_path: Path, solver_service: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Case 1: 模拟海上风电螺旋桩旋入覆水饱和砂质海床"""
    ws = _configure_workspace(tmp_path, "case1_helical_pile", solver_service, monkeypatch)
    scene = Scene("海上风电螺旋桩", workspace=ws)

    # Pile axis at world (200, 200) mm (intentionally off-origin; aligned seabed/water heights)
    shaft = cylinder(radius=24.0, height=180.0, origin=(200.0, 200.0, 255.0))
    tip = cone(radius1=8.0, radius2=24.0, height=30.0, origin=(200.0, 200.0, 230.0))
    blade = helical_blade(
        inner_radius=18.0, outer_radius=58.0, pitch=70.0, turns=1.0, thickness=20.0, z_start=260.0
    ).moved(dx=200.0, dy=200.0, dz=0.0)
    pile = fuse(shaft, tip, blade)

    seabed = box(400.0, 400.0, 240.0, origin=(0.0, 0.0, 0.0))
    seawater = box(400.0, 400.0, 336.0, origin=(0.0, 0.0, 0.0))  # z_w=0.336m > z_s=0.240m

    pid = scene.add(pile, label="螺旋桩", phase="rigid", material="steel")
    sid = scene.add(seabed, label="饱和砂质海床", phase="solid", material="sand")
    wid = scene.add(seawater, label="覆水与孔隙海水", phase="fluid", material="water")
    scene.publish(export_step=False)

    run = _run_e2e_case(
        ws,
        {
            "parts": [
                {
                    "name": "seabed",
                    "role": "deformable",
                    "feature_ids": [sid],
                    "material": {
                        "model": "mohr_coulomb",
                        "density_kg_m3": 1950.0,
                        "E_pa": 8.0e6,
                        "nu": 0.30,
                        "mohr_coulomb": {"phi_deg": 32.0, "psi_deg": 0.0, "cohesion_pa": 2000.0},
                    },
                    "particles_per_axis": [2, 2, 2],
                },
                {
                    "name": "seawater",
                    "role": "fluid",
                    "feature_ids": [wid],
                    "material": {
                        "model": "newtonian",
                        "density_kg_m3": 1000.0,
                        "dynamic_viscosity_pa_s": 1.0e-3,
                        "bulk_modulus_pa": 2.0e7,
                    },
                    "particles_per_axis": [2, 2, 2],
                },
                {
                    "name": "helical_pile",
                    "role": "rigid",
                    "feature_ids": [pid],
                    "friction_coefficient": 0.3,
                    "motion": {
                        "kind": "constant_velocity",
                        "velocity_m_s": [0.0, 0.0, -0.25],
                        "angular_velocity_rad_s": [0.0, 0.0, 4.0],
                    },
                },
            ],
            "grid_mode": "octree",
            "grid_override": {
                "origin_m": [0.0, 0.0, 0.0],
                "lengths_m": [0.40, 0.40, 0.48],
                "cells": [8, 8, 10],
                "max_level": 1,
            },
            "coupling": {"porosity": 0.38, "permeability_m2": 1.0e-8, "biot_alpha": 1.0},
            "boundary": {"walls": ["x_sides", "y_sides", "z_min"]},
            "loads": {
                "gravity_m_s2": [0.0, 0.0, -9.81],
                "geostatic": {
                    "enable": True,
                    "k0": 0.5,
                    "rebalance_time": 0.15,
                    "rebalance_mean_velocity_tolerance": 5.0e-3,
                },
            },
            "time": {"end_s": 0.06, "initial_dt_s": 0.003, "max_dt_s": 0.006},
            "output": {"frame_count": 5, "csv_history": True, "write_vtu": False},
        },
        title="海上风电螺旋桩旋入覆水饱和砂质海床",
    )

    # Verify auto-recentered initial_pose aligns with pile axis (0.20, 0.20) and local .npz is centered
    params = run["composed"]["parameters"]
    pose_t = np.asarray(params["rigids"][0]["initial_pose"]["translation_m"], dtype=np.float64)
    assert abs(pose_t[0] - 0.20) < 0.008 and abs(pose_t[1] - 0.20) < 0.008, pose_t
    _assert_rigid_local_centered(ws, run["composed"], part_id="helical_pile", atol=0.02)
    assert params["loads"]["geostatic"]["enable"] is True
    assert params["coupling"]["porosity"] == pytest.approx(0.38)

    if run.get("heavy_gpu_ran"):
        # Verify pile descended & spun around its own axis without orbiting (0,0,0)
        r0 = _phase_xyz(run["first_frame"], "rigid")
        r1 = _phase_xyz(run["last_frame"], "rigid")
        c0, c1 = r0.mean(axis=0), r1.mean(axis=0)
        dz = float(c1[2] - c0[2])
        dxy = float(math.hypot(c1[0] - c0[0], c1[1] - c0[1]))
        assert dz < -0.012, f"Pile should descend by ~0.015m, got dz={dz:.4f}"
        assert dxy < 0.006, f"Pile orbited instead of spinning in place: dxy={dxy:.4f}"
        assert r1[:, 0].min() > 0.05 and r1[:, 0].max() < 0.35
        assert "solid" in run["last_frame"]["phases"] and "water" in run["last_frame"]["phases"]
        print(
            f"[CASE1] solve={run['solve_elapsed_s']:.1f}s steps={run['steps']} frames={run['frame_count']} "
            f"pile_dz={dz:.4f}m pile_dxy={dxy:.5f}m"
        )


def test_showcase_2_spillway_jet_stilling_basin(
    tmp_path: Path, solver_service: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Case 2: 模拟溢洪道高速射流冲击梯形消力池与消力墩"""
    ws = _configure_workspace(tmp_path, "case2_spillway", solver_service, monkeypatch)
    scene = Scene("溢洪道消力池", workspace=ws)

    # Sloped spillway chute + trapezoidal stilling basin + end sill
    chute = extrude_polygon(
        [(0.0, 0.0), (1200.0, 0.0), (1200.0, 80.0), (1080.0, 80.0), (1020.0, 40.0), (360.0, 40.0), (200.0, 160.0), (0.0, 210.0)],
        300.0,
        plane="xz",
        origin=(0.0, 0.0, 0.0),
        direction=(0.0, 1.0, 0.0),
    )
    # Two rows of baffle piers embedded 10mm into floor
    p1a = box(70.0, 75.0, 100.0, origin=(520.0, 35.0, 30.0))
    p1b = box(70.0, 75.0, 100.0, origin=(520.0, 190.0, 30.0))
    p2 = box(70.0, 90.0, 100.0, origin=(740.0, 105.0, 30.0))
    basin_structure = fuse(chute, p1a, p1b, p2)

    tailwater = box(650.0, 300.0, 70.0, origin=(360.0, 0.0, 40.0))

    bid = scene.add(basin_structure, label="溢洪道与消力墩", phase="rigid", material="concrete")
    wid = scene.add(tailwater, label="尾水垫", phase="fluid", material="water")
    scene.publish(export_step=False)

    run = _run_e2e_case(
        ws,
        {
            "parts": [
                {"name": "stilling_basin", "role": "rigid", "feature_ids": [bid], "motion": {"kind": "fixed"}},
                {
                    "name": "tailwater",
                    "role": "fluid",
                    "feature_ids": [wid],
                    "material": {
                        "model": "newtonian",
                        "density_kg_m3": 1000.0,
                        "dynamic_viscosity_pa_s": 1.0e-3,
                        "bulk_modulus_pa": 2.0e7,
                    },
                    "particles_per_axis": [2, 2, 2],
                },
            ],
            "grid_mode": "octree",
            "grid_override": {
                "origin_m": [0.0, 0.0, 0.0],
                "lengths_m": [1.20, 0.30, 0.50],
                "cells": [16, 4, 8],
                "max_level": 1,
            },
            "boundary": {
                "walls": ["y_sides", "z_min"],
                "inlets": [
                    {
                        "name": "spillway_jet",
                        "plane": "x_min",
                        "bounds_m": [0.0, 0.0, 0.22, 0.0, 0.30, 0.34],
                        "velocity_m_s": [3.0, 0.0, 0.0],
                    }
                ],
                "outlets": [{"name": "downstream_out", "plane": "x_max", "outlet_mode": "pressure_zero"}],
            },
            "loads": {"gravity_m_s2": [0.0, 0.0, -9.81]},
            "time": {"end_s": 0.20, "initial_dt_s": 0.004, "max_dt_s": 0.008},
            "output": {"frame_count": 6, "csv_history": True, "write_vtu": False},
        },
        title="溢洪道高速射流冲击梯形消力池与消力墩",
    )

    params = run["composed"]["parameters"]
    boundary = params["boundary"]
    inlets = boundary.get("inlets") or []
    outlets = boundary.get("outlets") or []
    assert len(inlets) == 1 and inlets[0]["plane"] == "x_min"
    assert inlets[0]["velocity_m_s"] == [3.0, 0.0, 0.0]
    _check_finite_array(inlets[0]["bounds_m"], "case2.inlet.bounds_m")
    assert len(outlets) == 1 and outlets[0]["plane"] == "x_max" and outlets[0]["outlet_mode"] == "pressure_zero"
    assert params["rigids"][0]["motion"]["kind"] == "fixed"

    if run.get("heavy_gpu_ran"):
        f0 = _phase_xyz(run["first_frame"], "water")
        f1 = _phase_xyz(run["last_frame"], "water")
        v_last = np.asarray(run["last_frame"]["phases"]["water"]["scalars"]["velocity_magnitude"], dtype=np.float64)
        assert len(f1) > len(f0), f"Inlet should inject new fluid particles: {len(f0)} -> {len(f1)}"
        assert float(v_last.max()) > 1.5, f"Expected high-speed spillway jet (>1.5 m/s), got {v_last.max():.3f}"
        assert "rigid" in run["last_frame"]["phases"]
        print(
            f"[CASE2] solve={run['solve_elapsed_s']:.1f}s steps={run['steps']} frames={run['frame_count']} "
            f"fluid_n={len(f0)}->{len(f1)} vmax={v_last.max():.2f}m/s"
        )


def test_showcase_3_wave_impact_clamped_flexible_baffle(
    tmp_path: Path, solver_service: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Case 3: 模拟涌浪拍击底部固支柔性防浪板的弯曲变形"""
    ws = _configure_workspace(tmp_path, "case3_flex_baffle", solver_service, monkeypatch)
    scene = Scene("涌浪拍击柔性防浪板", workspace=ws)

    wave = box(320.0, 200.0, 360.0, origin=(0.0, 0.0, 0.0))
    baffle = box(60.0, 200.0, 320.0, origin=(540.0, 0.0, 0.0))
    wid = scene.add(wave, label="蓄水涌浪柱", phase="fluid", material="water")
    bid = scene.add(baffle, label="柔性防浪板", phase="solid", material="rubber")
    scene.publish(export_step=False)

    run = _run_e2e_case(
        ws,
        {
            "parts": [
                {
                    "name": "flex_baffle",
                    "role": "deformable",
                    "feature_ids": [bid],
                    "material": {
                        "model": "neo_hookean",
                        "density_kg_m3": 1200.0,
                        "E_pa": 1.5e6,
                        "nu": 0.35,
                    },
                    "particles_per_axis": [2, 2, 2],
                },
                {
                    "name": "wave_column",
                    "role": "fluid",
                    "feature_ids": [wid],
                    "material": {
                        "model": "newtonian",
                        "density_kg_m3": 1000.0,
                        "dynamic_viscosity_pa_s": 1.0e-3,
                        "bulk_modulus_pa": 2.0e7,
                    },
                    "particles_per_axis": [2, 2, 2],
                },
            ],
            "grid_mode": "octree",
            "grid_override": {
                "origin_m": [0.0, 0.0, 0.0],
                "lengths_m": [1.00, 0.20, 0.50],
                "cells": [16, 4, 8],
                "max_level": 1,
            },
            "coupling": {"impermeable": True},
            # z_min clamps all 3 axes (x,y,z) for the solid baffle root while keeping fluid free-slip
            "boundary": {"walls": ["x_sides", "y_sides", {"plane": "z_min", "axes": ["x", "y", "z"]}]},
            "loads": {"gravity_m_s2": [0.0, 0.0, -9.81]},
            "time": {"end_s": 0.32, "initial_dt_s": 0.004, "max_dt_s": 0.008},
            "output": {"frame_count": 7, "csv_history": True, "write_vtu": False},
        },
        title="涌浪拍击底部固支柔性防浪板",
    )

    params = run["composed"]["parameters"]
    assert params["coupling"]["impermeable"] is True
    walls = params["boundary"].get("walls") or []
    z_min_walls = [w for w in walls if isinstance(w, dict) and w.get("plane") == "z_min"]
    assert z_min_walls and set(z_min_walls[0].get("axes") or []) == {"x", "y", "z"}, walls

    if run.get("heavy_gpu_ran"):
        s1 = _phase_xyz(run["last_frame"], "solid")
        dx_all = np.asarray(run["last_frame"]["phases"]["solid"]["scalars"]["displacement_x"], dtype=np.float64)
        dz_all = np.asarray(run["last_frame"]["phases"]["solid"]["scalars"]["displacement_z"], dtype=np.float64)
        # Reconstruct each particle's initial z0 on the final frame (robust even when octree AMR splits particles)
        z0_est = s1[:, 2] - dz_all
        root_mask = z0_est < 0.045
        tip_mask = z0_est > 0.26
        assert np.any(root_mask) and np.any(tip_mask)
        root_abs_dx = float(np.mean(np.abs(dx_all[root_mask])))
        tip_dx = float(np.mean(dx_all[tip_mask]))
        assert root_abs_dx < 0.005, f"Baffle root slipped instead of staying clamped: root_abs_dx={root_abs_dx:.4f}m"
        assert tip_dx > 0.005, f"Baffle tip should bend significantly downstream: tip_dx={tip_dx:.4f}m"
        assert tip_dx > 3.0 * max(root_abs_dx, 1e-6), f"Expected cantilever bending profile: tip={tip_dx:.4f}, root={root_abs_dx:.4f}"
        print(
            f"[CASE3] solve={run['solve_elapsed_s']:.1f}s steps={run['steps']} frames={run['frame_count']} "
            f"root_|dx|={root_abs_dx:.5f}m tip_dx={tip_dx:.4f}m"
        )


def test_showcase_4_grouser_rover_wheel_sand_slope(
    tmp_path: Path, solver_service: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Case 4: 模拟带齿探测车轮驶过松散砂坡的沉陷与牵引"""
    ws = _configure_workspace(tmp_path, "case4_rover_wheel", solver_service, monkeypatch)
    scene = Scene("带齿探测车轮松散砂坡", workspace=ws)

    # 15-degree sand slope: z = 80mm at x=0 to z = 320mm at x=900mm (tan(14.93 deg) = 240/900)
    slope = extrude_polygon(
        [(0.0, 0.0), (900.0, 0.0), (900.0, 320.0), (0.0, 80.0)],
        300.0,
        plane="xz",
        origin=(0.0, 0.0, 0.0),
        direction=(0.0, 1.0, 0.0),
    )

    # Grousered wheel centered at (260, 150, 232) mm (off-origin!) with 12 radial lugs
    hub = cylinder(radius=72.0, height=100.0, origin=(0.0, -50.0, 0.0), axis=(0.0, 1.0, 0.0))
    lugs = []
    for k in range(12):
        ang = k * 30.0
        lug = box(14.0, 100.0, 24.0, center=(0.0, 0.0, 78.0)).rotated(
            angle_deg=ang, axis=(0.0, 1.0, 0.0), origin=(0.0, 0.0, 0.0)
        )
        lugs.append(lug)
    wheel = fuse(hub, *lugs).moved(dx=260.0, dy=150.0, dz=232.0)

    sid = scene.add(slope, label="15度松散砂坡", phase="solid", material="sand")
    wid = scene.add(wheel, label="带齿探测车轮", phase="rigid", material="aluminum")
    scene.publish(export_step=False)

    slope_rad = math.atan2(240.0, 900.0)
    v_mag = 0.36
    vx = v_mag * math.cos(slope_rad)
    vz = v_mag * math.sin(slope_rad)
    omega_y = v_mag / 0.084  # rolling without gross slip uphill

    run = _run_e2e_case(
        ws,
        {
            "parts": [
                {
                    "name": "sand_slope",
                    "role": "deformable",
                    "feature_ids": [sid],
                    "material": {
                        "model": "mohr_coulomb",
                        "density_kg_m3": 1650.0,
                        "E_pa": 8.0e6,
                        "nu": 0.30,
                        "mohr_coulomb": {"phi_deg": 28.0, "psi_deg": 0.0, "cohesion_pa": 500.0},
                    },
                    "particles_per_axis": [2, 2, 2],
                },
                {
                    "name": "rover_wheel",
                    "role": "rigid",
                    "feature_ids": [wid],
                    "friction_coefficient": 0.5,
                    "motion": {
                        "kind": "constant_velocity",
                        "velocity_m_s": [vx, 0.0, vz],
                        "angular_velocity_rad_s": [0.0, omega_y, 0.0],
                    },
                },
            ],
            "grid_mode": "octree",
            "grid_override": {
                "origin_m": [0.0, 0.0, 0.0],
                "lengths_m": [0.90, 0.30, 0.50],
                "cells": [12, 4, 7],
                "max_level": 1,
            },
            "boundary": {"walls": ["x_sides", "y_sides", {"plane": "z_min", "axes": ["x", "y", "z"]}]},
            "loads": {"gravity_m_s2": [0.0, 0.0, -9.81], "geostatic": {"enable": True, "k0": 0.5}},
            "time": {"end_s": 0.08, "initial_dt_s": 0.004, "max_dt_s": 0.008},
            "output": {"frame_count": 5, "csv_history": True, "write_vtu": False},
        },
        title="带齿探测车轮驶过松散砂坡",
    )

    params = run["composed"]["parameters"]
    pose_t = np.asarray(params["rigids"][0]["initial_pose"]["translation_m"], dtype=np.float64)
    np.testing.assert_allclose(pose_t, [0.26, 0.15, 0.232], atol=5e-3)
    _assert_rigid_local_centered(ws, run["composed"], part_id="rover_wheel", atol=5e-3)

    if run.get("heavy_gpu_ran"):
        r0 = _phase_xyz(run["first_frame"], "rigid")
        r1 = _phase_xyz(run["last_frame"], "rigid")
        c0, c1 = r0.mean(axis=0), r1.mean(axis=0)
        disp = c1 - c0
        expected_disp = np.array([vx * 0.08, 0.0, vz * 0.08])
        # Wheel center must track linear translation uphill without flinging around world origin
        np.testing.assert_allclose(disp, expected_disp, atol=0.008)
        assert r1[:, 0].min() > 0.10 and r1[:, 0].max() < 0.70 and r1[:, 2].min() > 0.05
        print(
            f"[CASE4] solve={run['solve_elapsed_s']:.1f}s steps={run['steps']} frames={run['frame_count']} "
            f"wheel_disp=({disp[0]:.4f},{disp[1]:.4f},{disp[2]:.4f})m"
        )


def test_showcase_5_impounded_earth_dam_seepage_slope(
    tmp_path: Path, solver_service: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Case 5: 模拟蓄水土石坝在渗流作用下的坡体滑移"""
    ws = _configure_workspace(tmp_path, "case5_earth_dam", solver_service, monkeypatch)
    scene = Scene("蓄水土石坝渗流", workspace=ws)

    # Foundation + trapezoidal earth-rockfill dam
    dam = extrude_polygon(
        [(0.0, 0.0), (1600.0, 0.0), (1600.0, 120.0), (1260.0, 120.0), (940.0, 560.0), (620.0, 560.0), (300.0, 120.0), (0.0, 120.0)],
        300.0,
        plane="xz",
        origin=(0.0, 0.0, 0.0),
        direction=(0.0, 1.0, 0.0),
    )
    # Non-coplanar horizontal upstream reservoir (z=440mm) + initial phreatic zone inside dam
    water = extrude_polygon(
        [(0.0, 0.0), (1600.0, 0.0), (1600.0, 120.0), (1140.0, 120.0), (780.0, 440.0), (0.0, 440.0)],
        300.0,
        plane="xz",
        origin=(0.0, 0.0, 0.0),
        direction=(0.0, 1.0, 0.0),
    )
    did = scene.add(dam, label="土石坝体", phase="solid", material="soil")
    wid = scene.add(water, label="上游库水与孔隙水", phase="fluid", material="water")
    scene.publish(export_step=False)

    run = _run_e2e_case(
        ws,
        {
            "parts": [
                {
                    "name": "earth_dam",
                    "role": "deformable",
                    "feature_ids": [did],
                    "material": {
                        "model": "mohr_coulomb",
                        "density_kg_m3": 1950.0,
                        "E_pa": 2.0e6,
                        "nu": 0.32,
                        "mohr_coulomb": {"phi_deg": 22.0, "psi_deg": 0.0, "cohesion_pa": 400.0},
                    },
                    "particles_per_axis": [2, 2, 2],
                },
                {
                    "name": "reservoir_water",
                    "role": "fluid",
                    "feature_ids": [wid],
                    "material": {
                        "model": "newtonian",
                        "density_kg_m3": 1000.0,
                        "dynamic_viscosity_pa_s": 1.0e-3,
                        "bulk_modulus_pa": 2.0e7,
                    },
                    "particles_per_axis": [2, 2, 2],
                },
            ],
            "grid_mode": "octree",
            "grid_override": {
                "origin_m": [0.0, 0.0, 0.0],
                "lengths_m": [1.60, 0.30, 0.80],
                "cells": [14, 3, 7],
                "max_level": 1,
            },
            # Realistic silty-sand embankment permeability so geostatic equilibrates cleanly before seepage evolution
            "coupling": {"porosity": 0.38, "permeability_m2": 5.0e-10, "biot_alpha": 1.0},
            "boundary": {"walls": ["x_sides", "y_sides", {"plane": "z_min", "axes": ["x", "y", "z"]}]},
            "loads": {
                "gravity_m_s2": [0.0, 0.0, -9.81],
                "geostatic": {
                    "enable": True,
                    "k0": 0.5,
                    "rebalance_time": 0.15,
                    "rebalance_mean_velocity_tolerance": 2.0e-2,
                },
            },
            "time": {"end_s": 0.15, "initial_dt_s": 0.005, "max_dt_s": 0.010},
            "output": {"frame_count": 6, "csv_history": True, "write_vtu": False},
        },
        title="蓄水土石坝在渗流作用下的坡体滑移",
    )

    params = run["composed"]["parameters"]
    assert params["loads"]["geostatic"]["enable"] is True
    assert params["loads"]["geostatic"]["k0"] == pytest.approx(0.5)
    assert params["coupling"]["porosity"] == pytest.approx(0.38)
    assert params["coupling"]["permeability_m2"] == pytest.approx(5.0e-10)
    assert params["coupling"]["biot_alpha"] == pytest.approx(1.0)
    assert "mpm" in params and "fluid" in params

    if run.get("heavy_gpu_ran"):
        disp_mag = np.asarray(run["last_frame"]["phases"]["solid"]["scalars"]["displacement_magnitude"], dtype=np.float64)
        p_fluid = np.asarray(run["last_frame"]["phases"]["water"]["scalars"]["pressure"], dtype=np.float64)
        assert float(disp_mag.max()) > 1e-4, f"Expected seepage-driven dam deformation, got max disp={disp_mag.max()}"
        assert float(p_fluid.max()) > 500.0, f"Expected hydrostatic/seepage pore pressure (>500 Pa), got {p_fluid.max()}"
        print(
            f"[CASE5] solve={run['solve_elapsed_s']:.1f}s steps={run['steps']} frames={run['frame_count']} "
            f"max_disp={disp_mag.max():.5f}m max_p={p_fluid.max():.1f}Pa"
        )


def test_showcase_6_conical_capsule_water_entry_rebound(
    tmp_path: Path, solver_service: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Case 6: 模拟锥底返回舱自由落水砰击与浮力回弹"""
    ws = _configure_workspace(tmp_path, "case6_capsule", solver_service, monkeypatch)
    scene = Scene("锥底返回舱落水砰击", workspace=ws)

    pool = box(800.0, 800.0, 480.0, origin=(0.0, 0.0, 0.0))
    # Conical heat shield + frustum crew module (watertight fuse with 5mm overlap)
    heat_shield = cone(radius1=8.0, radius2=135.0, height=75.0, origin=(400.0, 400.0, 490.0))
    upper_body = cone(radius1=135.0, radius2=75.0, height=135.0, origin=(400.0, 400.0, 560.0))
    capsule = fuse(heat_shield, upper_body)

    wid = scene.add(pool, label="试验水池", phase="fluid", material="water")
    cid = scene.add(capsule, label="锥底返回舱", phase="rigid", material="composite")
    scene.publish(export_step=False)

    run = _run_e2e_case(
        ws,
        {
            "parts": [
                {
                    "name": "water_pool",
                    "role": "fluid",
                    "feature_ids": [wid],
                    "material": {
                        "model": "newtonian",
                        "density_kg_m3": 1000.0,
                        "dynamic_viscosity_pa_s": 1.0e-3,
                        "bulk_modulus_pa": 2.0e7,
                    },
                    "particles_per_axis": [2, 2, 2],
                },
                {
                    "name": "capsule",
                    "role": "rigid",
                    "feature_ids": [cid],
                    "motion": {
                        "kind": "dynamic",
                        "density_kg_m3": 420.0,
                        # Intentionally pass alias + omit mass_kg & inertia_kg_m2 to verify auto-integration
                        "linear_velocity_m_s": [0.0, 0.0, -3.0],
                    },
                },
            ],
            "grid_mode": "octree",
            "grid_override": {
                "origin_m": [0.0, 0.0, 0.0],
                "lengths_m": [0.80, 0.80, 0.90],
                "cells": [10, 10, 11],
                "max_level": 1,
            },
            "boundary": {"walls": ["x_sides", "y_sides", "z_min"]},
            "loads": {"gravity_m_s2": [0.0, 0.0, -9.81]},
            "time": {"end_s": 0.35, "initial_dt_s": 0.004, "max_dt_s": 0.008},
            "output": {"frame_count": 8, "csv_history": True, "write_vtu": False},
        },
        title="锥底返回舱自由落水砰击与浮力回弹",
    )

    mot = run["composed"]["parameters"]["rigids"][0]["motion"]
    assert mot["kind"] == "dynamic"
    assert mot["velocity_m_s"] == [0.0, 0.0, -3.0]
    assert "linear_velocity_m_s" not in mot
    assert mot["mass_kg"] > 0.0 and len(mot["inertia_kg_m2"]) in (3, 9)
    inertia_arr = mot["inertia_kg_m2"]
    inertia_mat = (
        np.diag(inertia_arr)
        if len(inertia_arr) == 3
        else np.asarray(inertia_arr, dtype=np.float64).reshape(3, 3)
    )
    assert float(np.linalg.eigvalsh(0.5 * (inertia_mat + inertia_mat.T))[0]) > 0.0

    if run.get("heavy_gpu_ran"):
        # Track capsule vertical trajectory across output frames to confirm entry deceleration & buoyant rebound
        z_hist = []
        for idx in range(run["frame_count"]):
            sh = tools.invoke(ws, "show_solver_result", {"job_id": run["job_id"], "frame_index": idx})
            assert sh.get("ok"), sh
            rel, _ = _extract_series_frame_path(sh)
            fr = _load_preview_frame(ws, rel, phase_fields={"water": "velocity_magnitude", "rigid": "contact_normal_traction"})
            z_hist.append(float(_phase_xyz(fr, "rigid")[:, 2].mean()))
        z_min = min(z_hist)
        assert z_min < z_hist[0] - 0.12, f"Capsule should plunge into water: z_hist={z_hist}"
        # Deceleration / rebound: final drop rate must be strongly reduced or reversing upward
        dz_early = z_hist[2] - z_hist[0]
        dz_late = z_hist[-1] - z_hist[-3]
        assert dz_late > dz_early + 0.05, f"Expected hydrodynamic deceleration & buoyancy rebound: z_hist={z_hist}"
        print(
            f"[CASE6] solve={run['solve_elapsed_s']:.1f}s steps={run['steps']} frames={run['frame_count']} "
            f"mass={mot['mass_kg']:.3f}kg z0={z_hist[0]:.3f}->zmin={z_min:.3f}->zend={z_hist[-1]:.3f}m"
        )


def test_showcase_7_dual_gripper_saturated_sponge_drainage(
    tmp_path: Path, solver_service: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Case 7: 模拟双指夹爪挤压饱水海绵的大变形排水"""
    ws = _configure_workspace(tmp_path, "case7_gripper_sponge", solver_service, monkeypatch)
    scene = Scene("双指夹爪挤压饱水海绵", workspace=ws)

    # Saturated porous sponge block centered at x=[170,330], y=[50,190], z=[60,200] mm
    sponge = box(160.0, 140.0, 140.0, origin=(170.0, 50.0, 60.0))
    pore_water = box(160.0, 140.0, 140.0, origin=(170.0, 50.0, 60.0))

    # Symmetric grooved left & right rigid jaws with 2mm initial clearance
    jaw_l = fuse(
        box(38.0, 160.0, 160.0, origin=(122.0, 40.0, 50.0)),
        box(10.0, 160.0, 24.0, origin=(158.0, 40.0, 76.0)),
        box(10.0, 160.0, 24.0, origin=(158.0, 40.0, 152.0)),
    )
    jaw_r = fuse(
        box(38.0, 160.0, 160.0, origin=(340.0, 40.0, 50.0)),
        box(10.0, 160.0, 24.0, origin=(332.0, 40.0, 76.0)),
        box(10.0, 160.0, 24.0, origin=(332.0, 40.0, 152.0)),
    )

    sid = scene.add(sponge, label="海绵多孔骨架", phase="solid", material="sponge")
    wid = scene.add(pore_water, label="海绵孔隙水", phase="fluid", material="water")
    lid = scene.add(jaw_l, label="左夹爪", phase="rigid", material="steel")
    rid = scene.add(jaw_r, label="右夹爪", phase="rigid", material="steel")
    scene.publish(export_step=False)

    run = _run_e2e_case(
        ws,
        {
            "parts": [
                {
                    "name": "sponge_skeleton",
                    "role": "deformable",
                    "feature_ids": [sid],
                    "material": {
                        "model": "neo_hookean",
                        "density_kg_m3": 900.0,
                        "E_pa": 2.0e5,
                        "nu": 0.25,
                    },
                    "particles_per_axis": [2, 2, 2],
                },
                {
                    "name": "pore_water",
                    "role": "fluid",
                    "feature_ids": [wid],
                    "material": {
                        "model": "newtonian",
                        "density_kg_m3": 1000.0,
                        "dynamic_viscosity_pa_s": 1.0e-3,
                        "bulk_modulus_pa": 1.0e7,
                    },
                    "particles_per_axis": [2, 2, 2],
                },
                {
                    "name": "jaw_left",
                    "role": "rigid",
                    "feature_ids": [lid],
                    "friction_coefficient": 0.4,
                    "motion": {"kind": "constant_velocity", "velocity_m_s": [0.16, 0.0, 0.0]},
                },
                {
                    "name": "jaw_right",
                    "role": "rigid",
                    "feature_ids": [rid],
                    "friction_coefficient": 0.4,
                    "motion": {"kind": "constant_velocity", "velocity_m_s": [-0.16, 0.0, 0.0]},
                },
            ],
            "grid_mode": "octree",
            "grid_override": {
                "origin_m": [0.0, 0.0, 0.0],
                "lengths_m": [0.50, 0.24, 0.30],
                "cells": [12, 6, 8],
                "max_level": 1,
            },
            "coupling": {"porosity": 0.70, "permeability_m2": 1.0e-7, "biot_alpha": 1.0},
            "boundary": {"walls": ["x_sides", "y_sides", "z_min"]},
            "loads": {"gravity_m_s2": [0.0, 0.0, -9.81]},
            "time": {"end_s": 0.16, "initial_dt_s": 0.004, "max_dt_s": 0.008},
            "output": {"frame_count": 6, "csv_history": True, "write_vtu": False},
        },
        title="双指夹爪挤压饱水海绵的大变形排水",
    )

    params = run["composed"]["parameters"]
    rigids = params["rigids"]
    assert len(rigids) == 2
    vels = {r["id"]: r["motion"]["velocity_m_s"] for r in rigids}
    assert vels["jaw_left"] == [0.16, 0.0, 0.0]
    assert vels["jaw_right"] == [-0.16, 0.0, 0.0]
    assert params["coupling"]["porosity"] == pytest.approx(0.70)
    assert params["coupling"]["permeability_m2"] == pytest.approx(1.0e-7)
    assert params["coupling"]["biot_alpha"] == pytest.approx(1.0)

    if run.get("heavy_gpu_ran"):
        s0 = _phase_xyz(run["first_frame"], "solid")
        s1 = _phase_xyz(run["last_frame"], "solid")
        f0 = _phase_xyz(run["first_frame"], "water")
        f1 = _phase_xyz(run["last_frame"], "water")
        span_x0 = float(s0[:, 0].max() - s0[:, 0].min())
        span_x1 = float(s1[:, 0].max() - s1[:, 0].min())
        compression_ratio = (span_x0 - span_x1) / span_x0
        assert compression_ratio > 0.22, f"Expected >=22% sponge compression, got {compression_ratio:.3f}"

        # Fluid drains outward below/beside the initial sponge envelope
        drained_below = float(f0[:, 2].min() - f1[:, 2].min())
        assert drained_below > 0.01, f"Expected pore water drainage downward/outward, got drained_below={drained_below:.4f}m"

        contact_rows = _read_contact_csv(ws, run["job_id"])
        assert len(contact_rows) >= 2, "Expected rigid_contact_summary.csv records for dual jaws"
        print(
            f"[CASE7] solve={run['solve_elapsed_s']:.1f}s steps={run['steps']} frames={run['frame_count']} "
            f"compression={compression_ratio*100:.1f}% drained_dz={drained_below:.4f}m contact_rows={len(contact_rows)}"
        )
