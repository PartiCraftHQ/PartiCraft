"""Regression tests for V12 cross-device compute/GPU & tool pruning fixes in solver-mcp."""
from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tianix_solver_mcp import cuda_setup, environment_tools, studio_mcp


class CudaAndEnvironmentAuditTests(unittest.TestCase):
    def test_outdated_nvidia_driver_reports_driver_outdated(self):
        class _FakeDriver:
            def cuInit(self, _flags):
                return 0

            def cuDeviceGetCount(self, out):
                out._obj.value = 1
                return 0

            def cuDriverGetVersion(self, out):
                out._obj.value = 11080  # CUDA 11.8 (< 12.0)
                return 0

        with patch.object(cuda_setup.os, "name", "nt"), patch.object(
            cuda_setup, "load_driver", return_value=_FakeDriver()
        ):
            self.assertEqual(cuda_setup.device_status(), "driver-outdated")

    def test_offline_wheelhouse_and_pypi_mirror(self):
        with tempfile.TemporaryDirectory() as tmp:
            offline = Path(tmp) / "wheelhouse"
            cache = Path(tmp) / "cache"
            offline.mkdir()
            cache.mkdir()
            payload = b"wheel-binary-content"
            digest = hashlib.sha256(payload).hexdigest()
            wheel_name = "demo_pkg-1.0.0-cp313-cp313-win_amd64.whl"
            (offline / wheel_name).write_bytes(payload)
            item = (f"ab/cd/{wheel_name}", digest, len(payload))

            with patch.dict(os.environ, {"PARTICRAFT_CUDA_WHEEL_DIR": str(offline)}):
                with patch.object(cuda_setup, "urlopen", side_effect=AssertionError("must not hit network")):
                    result = cuda_setup.download_wheel(item, cache, lambda _offset: None)
                    self.assertEqual(result.read_bytes(), payload)

            with patch.dict(os.environ, {"PARTICRAFT_PYPI_MIRROR": "https://mirror.example.cn/packages/"}):
                url = cuda_setup._wheel_download_url("ab/cd/test.whl")
                self.assertEqual(url, "https://mirror.example.cn/packages/ab/cd/test.whl")

    def test_is_remote_url_excludes_loopback(self):
        self.assertFalse(environment_tools._is_remote_url("http://127.0.0.1:18788"))
        self.assertFalse(environment_tools._is_remote_url("http://localhost:8787"))
        self.assertFalse(environment_tools._is_remote_url("http://[::1]:8787"))
        self.assertFalse(environment_tools._is_remote_url(""))
        self.assertTrue(environment_tools._is_remote_url("https://solver.particraft.ai"))

    def test_independent_mode_prunes_legacy_tools_and_keeps_core_tools(self):
        import json
        import subprocess
        import sys

        package_src = Path(__file__).resolve().parents[1] / "src"

        def frame(obj):
            raw = json.dumps(obj).encode("utf-8")
            return f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "particraft-distribution.json").write_text(
                json.dumps({"included": ["precision_cad"]}), encoding="utf-8"
            )
            (Path(tmp) / "mpm-runtime.lock.json").write_text(
                json.dumps({"solver": {"id": "mpm.unified.implicit", "version": "1.0.0", "build": "test"}}),
                encoding="utf-8",
            )
            sibling_srcs = [
                str(package_src),
                str(package_src.parents[1] / "solver-sdk" / "src"),
                str(package_src.parents[1] / "solver-adapter-sdk" / "src"),
                str(package_src.parents[1] / "preprocessing" / "src"),
                str(package_src.parents[1] / "cad-runtime" / "src"),
            ]
            env = {
                **os.environ,
                "PYTHONPATH": os.pathsep.join(sibling_srcs),
                "PARTICRAFT_RUNTIME_ROOT": tmp,
                "TIANIX_DATA_DIR": tmp,
                "TIANIX_PROJECTS_DIR": tmp,
            }
            requests = (
                frame({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                frame({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                frame({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    f"import sys; sys.path.insert(0, {str(package_src)!r}); "
                    "from tianix_solver_mcp import studio_mcp; studio_mcp.main()",
                ],
                input=b"".join(requests),
                capture_output=True,
                env=env,
                timeout=20,
                check=True,
            )
            stdout = proc.stdout.decode("utf-8", errors="replace")
            names: set[str] = set()
            if "Content-Length:" in stdout:
                for chunk in stdout.split("Content-Length:")[1:]:
                    _, _, body = chunk.partition("\r\n\r\n")
                    if not body.strip():
                        continue
                    msg = json.loads(body)
                    if msg.get("id") == 2:
                        names = {tool["name"] for tool in msg["result"]["tools"]}
                        break
            else:
                for line in stdout.splitlines():
                    line = line.strip()
                    if not line.startswith("{"):
                        continue
                    msg = json.loads(line)
                    if msg.get("id") == 2:
                        names = {tool["name"] for tool in msg["result"]["tools"]}
                        break
            self.assertTrue(names, f"No tools parsed from stdout: {stdout[:400]!r}")
            for legacy_name in (
                "create_model",
                "submit_job",
                "run_simulation",
                "import_native_geometry",
                "read_model_receipt",
            ):
                self.assertNotIn(legacy_name, names)
            for required_name in (
                "get_engineering_state",
                "get_workflow",
                "get_material_schema",
                "run_project_python",
                "get_environment_capabilities",
                "configure_gpu_rendering",
                "web_search",
            ):
                self.assertIn(required_name, names)


if __name__ == "__main__":
    unittest.main()
