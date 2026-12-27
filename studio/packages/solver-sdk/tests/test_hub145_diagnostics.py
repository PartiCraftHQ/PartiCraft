"""Credential and local-path boundaries in public host diagnostics."""
import json

import pytest

from tianix_solver_sdk.error_sanitize import (
    sanitize_credentials,
    sanitize_public_error_payload,
    sanitize_public_error_text,
)
from tianix_solver_sdk.solver_discovery import build_cuda_runtime_missing_payload


@pytest.mark.parametrize("fragment", [
    "Bearer " + "TEST_MARKER.123+/=",
    "sk-" + "proj-TEST_MARKER",
    "密钥为AIza" + "TEST_MARKER0123456789",
    "X-API-Key: TEST_MARKER",
    "Authorization: Basic TEST_MARKER",
    'Authorization: Digest username="user", response="TEST_MARKER"',
    'x-api-key: "multi word TEST_MARKER"',
    'headers={"Authorization":"Bearer ' + 'TEST_MARKER"}',
    "https://example.invalid/?api_key=TEST_MARKER&token=TEST_MARKER&key=TEST_MARKER&secret=TEST_MARKER&dt=1.2",
])
def test_scrub_before_truncation_and_keep_engineering_text(fragment):
    facts = "PC-ERR-1234ABCDEF /mpm/material/E_pa /mpm/split/level -1.25e-6 m/s"
    text = fragment + "，" + facts
    for clean in (sanitize_credentials, sanitize_public_error_text):
        safe = clean(text)
        assert "TEST_MARKER" not in safe and facts in safe
        assert clean(safe) == safe
        if "dt=" in fragment:
            assert "&dt=1.2" in safe
    assert sanitize_credentials("input_token=10 token == 4 9.80665 m/s²") == "input_token=10 token == 4 9.80665 m/s²"
    assert "solver.py" not in sanitize_public_error_text("/mpm/solver.py")


def test_error_payload_nested_credentials_and_schema():
    data = {"ok": False, "reason": "Bearer " + "TEST_MARKER", "details": {
        "x-api-key": "TEST_MARKER", "nested": [{"authorization": "TEST_MARKER"}],
        "pointer": "/mpm/material/E_pa", "value": 2.3e8, "code": "WORKER_CRASHED",
    }}
    result = sanitize_public_error_payload(data)
    assert "TEST_MARKER" not in json.dumps(result)
    assert result["details"]["pointer"] == "/mpm/material/E_pa"
    assert result["details"]["code"] == "WORKER_CRASHED"
    assert result["details"]["value"] == 2.3e8
    assert sanitize_public_error_payload(result) == result
    assert data["details"]["x-api-key"] == "TEST_MARKER"


def test_cuda_setup_prose_does_not_embed_the_local_directory():
    path = r"C:\虚拟用户\工作 目录（共享）\CUDA"
    payload = build_cuda_runtime_missing_payload({"shared_cuda_dir": path})
    assert payload["shared_cuda_dir"] == path
    assert payload["message"] == payload["summary"]
    assert path not in payload["message"]
    for part in ("[local path]", "1.57 GB", "明确同意", "setup_cuda", "无需重启"):
        assert part in payload["message"]
