"""Open-host post-processing example using unified_mpm_sdk (zero solver imports).

Reads solid particle snapshots including custom ``udf_history`` /
``udf_history_names`` and lossless octree leaf topology via
``unified_mpm_sdk.read_compact_frame`` and ``read_octree_leaves``.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import struct
import sys
import tempfile

import numpy as np


def _ensure_public_sdk_on_path() -> None:
    try:
        import unified_mpm_sdk  # noqa: F401
        return
    except ModuleNotFoundError:
        pass
    contracts_dir = Path(__file__).resolve().parents[2] / "contracts" / "solver_public"
    if contracts_dir.is_dir() and str(contracts_dir) not in sys.path:
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(contracts_dir))


def inspect_run_output(run_dir: Path, step: int | str | None = None) -> dict:
    _ensure_public_sdk_on_path()
    from unified_mpm_sdk import read_compact_frame, read_octree_leaves

    frame = read_compact_frame(
        run_dir,
        step_or_index=step,
        phase="solid",
        fields=("velocity", "udf_history", "udf_history_names"),
    )
    pcbf_bytes = read_compact_frame(
        run_dir,
        step_or_index=step,
        phase="solid",
        fields=("udf_history",),
        as_pcbf=True,
    )
    magic, version, _flags, header_len = struct.unpack_from("<4sHHI", pcbf_bytes, 0)
    assert magic == b"PCBF" and version == 1
    pcbf_header = json.loads(pcbf_bytes[12 : 12 + header_len].decode("utf-8"))

    leaves = read_octree_leaves(run_dir, step_or_index=step)
    hist = frame["fields"]["udf_history"]
    names = frame.get("udf_history_names") or []
    summary = {
        "step": frame["step"],
        "time_s": frame["time_s"],
        "particle_count": frame["count"],
        "udf_history_names": names,
        "udf_history_shape": list(hist.shape),
        "udf_history_column_means": {
            names[i] if i < len(names) else f"col_{i}": float(np.mean(hist[:, i]))
            for i in range(hist.shape[1])
        },
        "pcbf_bytes": len(pcbf_bytes),
        "pcbf_buffers": [b["name"] for b in pcbf_header["buffers"]],
        "octree_leaf_count": leaves["leaf_count"],
        "octree_max_level": leaves["max_level"],
    }
    return summary


def _create_synthetic_demo_run(base_dir: Path) -> Path:
    out_dir = base_dir / "output"
    snap_dir = out_dir / "snapshots" / "step-000010"
    snap_dir.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        snap_dir / "solid_state.npz",
        coordinates=np.array([[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]], dtype=np.float32),
        velocity=np.array([[0.0, 0.0, -0.1], [0.0, 0.0, -0.2]], dtype=np.float32),
        udf_history=np.array([[0.15, 0.03], [0.35, 0.06]], dtype=np.float32),
        udf_history_names=np.array(["damage", "eq_strain"], dtype="<U64"),
        octree_leaf_lower_m=np.array([[0.0, 0.0, 0.0], [0.5, 0.0, 0.0]], dtype=np.float32),
        octree_leaf_size_m=np.array([[0.5, 0.5, 0.5], [0.5, 0.5, 0.5]], dtype=np.float32),
        octree_leaf_level=np.array([0, 1], dtype=np.uint8),
        time_s=np.asarray(0.05, dtype=np.float64),
    )
    return base_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="Read UDF history and octree leaves via unified_mpm_sdk.")
    parser.add_argument("run_dir", nargs="?", help="Path to a solver run or output directory.")
    parser.add_argument("--demo", action="store_true", help="Run against a temporary synthetic snapshot.")
    args = parser.parse_args()

    if args.demo or not args.run_dir:
        with tempfile.TemporaryDirectory() as tmp:
            summary = inspect_run_output(_create_synthetic_demo_run(Path(tmp)))
    else:
        summary = inspect_run_output(Path(args.run_dir))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
