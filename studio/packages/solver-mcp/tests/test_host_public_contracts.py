"""Offline conformance and drift tests for contracts/host_public v1."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import jsonschema
import pytest

from tianix_solver_mcp.host_public_contracts import (
    CONTRACT_VERSION,
    SCHEMA_SHA256,
    compute_schema_sha256,
    make_workspace_scope,
    validate_operation,
    validate_resource_handle,
    validate_telemetry_record,
    validate_tool_receipt,
)

STUDIO_ROOT = Path(__file__).resolve().parents[3]
HOST_PUBLIC_DIR = STUDIO_ROOT / "contracts" / "host_public"
SOLVER_PUBLIC_DIR = STUDIO_ROOT / "contracts" / "solver_public"
NODE_EXE = STUDIO_ROOT / ".local" / "tools" / "node" / "node.exe"


def test_host_public_version_matches_solver_public():
    host_ver = (HOST_PUBLIC_DIR / "VERSION").read_text(encoding="utf-8").strip()
    solver_ver = (SOLVER_PUBLIC_DIR / "VERSION").read_text(encoding="utf-8").strip()
    assert host_ver == solver_ver
    assert CONTRACT_VERSION == host_ver


def test_host_public_schema_digests_have_zero_drift():
    actual = {
        path.name: compute_schema_sha256(path)
        for path in sorted(HOST_PUBLIC_DIR.glob("*.schema.json"))
    }
    assert actual == SCHEMA_SHA256


def test_host_public_fixtures_validate_against_jsonschema_and_python_validators():
    bundle = json.loads((HOST_PUBLIC_DIR / "fixtures" / "conformance_bundle.json").read_text(encoding="utf-8"))
    schemas = {
        path.name: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(HOST_PUBLIC_DIR.glob("*.schema.json"))
    }
    store = {schema["$id"]: schema for schema in schemas.values()}

    # Validate each schema with Draft202012Validator
    for name, schema in schemas.items():
        jsonschema.Draft202012Validator.check_schema(schema)

    def _check_with_registry(schema_name: str, instance: dict):
        from referencing import Registry, Resource

        registry = Registry().with_resources(
            [(sid, Resource.from_contents(sc)) for sid, sc in store.items()]
        )
        validator = jsonschema.Draft202012Validator(schemas[schema_name], registry=registry)
        validator.validate(instance)

    for op in bundle["operations"]:
        _check_with_registry("operation.schema.json", op)
        assert validate_operation(op) == []

    for handle in bundle["resource_handles"]:
        _check_with_registry("resource_handle.schema.json", handle)
        assert validate_resource_handle(handle) == []

    for receipt in bundle["tool_receipts"]:
        _check_with_registry("tool_receipt.schema.json", receipt)
        assert validate_tool_receipt(receipt) == []

    for rec in bundle["telemetry_records"]:
        _check_with_registry("telemetry_record.schema.json", rec)
        assert validate_telemetry_record(rec) == []


def test_python_validators_reject_invalid_and_privacy_leaking_payloads():
    assert validate_operation({"op_id": "bad id", "kind": "project_python", "status": "running", "seq": 0})
    assert validate_resource_handle({
        "handle": "C:/" + "Users/alice/secret.bin",
        "workspace_scope": "ws-1",
        "kind": "cad_mesh",
        "revision": 1,
        "format": "mpb1",
        "unit": "mm",
        "byte_length": 10,
    })
    assert validate_tool_receipt({"schema_version": 2, "model_view": {}, "refs": []})
    assert validate_telemetry_record({
        "record_type": "ai_request",
        "session_id": "s1",
        "trigger_reason": "new_turn",
        "provider": "openai",
        "model": "m",
        "created_timestamp": 1,
        "prompt": "raw text must be rejected",
    })
    scope = make_workspace_scope(Path("F:/中文路径/测试工程"))
    assert scope.startswith("ws-") and len(scope) == 19
    assert "中文" not in scope


def test_node_check_host_contract_script_passes():
    if not NODE_EXE.is_file():
        pytest.skip("Embedded node.exe not present in worktree")
    proc = subprocess.run(
        [str(NODE_EXE), str(HOST_PUBLIC_DIR / "check-host-contract.cjs")],
        cwd=STUDIO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    report = json.loads(proc.stdout)
    assert report["ok"] is True
    assert report["schemas"] == 4
    assert report["pythonMirrorChecked"] is True
