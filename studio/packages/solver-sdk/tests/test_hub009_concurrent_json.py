"""HUB-009: concurrent atomic_json / read_json_resilient must never raise PermissionError on Windows."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import threading

from tianix_solver_sdk.workspace import atomic_json, read_json_resilient


def _proc_worker(path: Path, worker: int) -> None:
    for i in range(40):
        atomic_json(path, {"worker": worker, "i": i, "payload": "x" * 512})
        value = read_json_resilient(path, strict=True)
        assert isinstance(value, dict) and value["payload"] == "x" * 512


def test_threads_write_and_read_same_file_without_permission_errors(tmp_path: Path) -> None:
    target = tmp_path / "state.json"
    atomic_json(target, {"worker": -1})
    errors: list[str] = []

    def run(worker: int) -> None:
        for i in range(60):
            try:
                if i % 2:
                    atomic_json(target, {"worker": worker, "i": i})
                else:
                    assert isinstance(read_json_resilient(target, None, strict=True), dict)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=run, args=(w,)) for w in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert json.loads(target.read_text("utf-8"))["worker"] >= 0
    assert not list(tmp_path.glob("*.tmp"))


def test_processes_write_and_read_same_file_without_permission_errors(tmp_path: Path) -> None:
    target = tmp_path / "shared.json"
    atomic_json(target, {"worker": -1})
    script = Path(__file__).resolve()
    env = dict(os.environ, PYTHONPATH=str(script.parents[1] / "src"))

    def run(worker: int):
        return subprocess.run([sys.executable, str(script), str(target), str(worker)],
                              env=env, capture_output=True, timeout=30)

    with ThreadPoolExecutor(max_workers=4) as executor:
        for process in executor.map(run, range(4)):
            assert process.returncode == 0, process.stderr.decode(errors="replace")
    assert not list(tmp_path.glob("*.tmp"))


def test_missing_and_corrupt_reads_return_default(tmp_path: Path) -> None:
    assert read_json_resilient(tmp_path / "absent.json", {"a": 1}) == {"a": 1}
    bad = tmp_path / "bad.json"
    bad.write_text("{incomplete", encoding="utf-8")
    assert read_json_resilient(bad, {}) == {}
    if os.name == "nt":
        assert read_json_resilient(str(bad), None) is None


if __name__ == "__main__":
    _proc_worker(Path(sys.argv[1]), int(sys.argv[2]))
