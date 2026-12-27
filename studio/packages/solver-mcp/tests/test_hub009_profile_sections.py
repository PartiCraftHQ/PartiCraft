"""HUB-009: get_solver_profile forwards S2 mode slices (coupled/solid/udf) to /solver/v1/profile."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest


def _client_factory(calls):
    schema_obj = {"type": "object", "required": ["schema_version", "grid"],
                  "properties": {"schema_version": {"enum": [1]}, "grid": {"type": "object"},
                                 "mpm": {"type": "object"}, "fluid": {"type": "object"}}}
    raw = json.dumps(schema_obj).encode("utf-8")
    sha = hashlib.sha256(raw).hexdigest()

    class Client:
        workspace_id = "f" * 32

        def protocol(self):
            return {"protocol_version": "1.0.0"}

        def solvers(self):
            ref = {"artifact_id": "s", "sha256": sha}
            return {"solvers": [{"solver": {"id": "mpm.unified.implicit", "version": "1.0.0", "build": "dev"},
                                 "revision": "r1",
                                 "input_profiles": [{"id": "mpm.unified.case", "version": "1.0.0", "schema": ref}],
                                 "discovery": {"native_parameter_schema": ref}}]}

        def artifact_content(self, aid):
            return raw

        def profile(self, *, section=None, sections=None, view=None):
            calls.append(section)
            if section == "boom":
                raise RuntimeError("offline")
            return {"level": "L1", "section": section, "minimal_examples": {}}

    return Client()


def test_profile_section_passthrough_and_local_fallback(tmp_path: Path, monkeypatch) -> None:
    from tianix_solver_mcp import integration_tools

    calls: list = []
    client = _client_factory(calls)
    monkeypatch.setenv("SOLVER_API_URL", "http://127.0.0.1:18788")
    monkeypatch.setenv("PARTICRAFT_UNIFIED_SOLVER", "1")
    monkeypatch.setattr(integration_tools, "_client", lambda root: (client, {"workspace_id": "f" * 32}))

    coupled = integration_tools.invoke(tmp_path, "get_solver_profile", {"section": "coupled"})
    assert coupled["value"]["section"] == "coupled" and calls == ["coupled"]

    # Upstream failure falls back to a local slice instead of failing the tool.
    monkeypatch.setattr(type(client), "profile", lambda self, **kw: (_ for _ in ()).throw(RuntimeError("x")))
    solid = integration_tools.invoke(tmp_path, "get_solver_profile", {"section": "solid"})
    assert solid["value"]["canonical_section"] == "mpm"
    coupled_local = integration_tools.invoke(tmp_path, "get_solver_profile", {"section": "coupled"})
    assert "grid" in coupled_local["value"]["coupled_sections"]


@pytest.mark.parametrize("section", ["solid", "grid", "coupled", "fluid", "boundary", "rigids"])
def test_section_directory_pointers_round_trip_without_rest_url(tmp_path, monkeypatch, section):
    from tianix_solver_mcp import integration_tools as tools

    client = _client_factory([])
    section_value = {"section": section, "schema": {"properties": {"a/b~c": {"type": "string"}}},
                     "level": "L1", "list": [1, 2], "a/b~c": "literal"}
    monkeypatch.setenv("PARTICRAFT_UNIFIED_SOLVER", "1")
    monkeypatch.setattr(tools, "_client", lambda root: (client, {"workspace_id": client.workspace_id}))
    monkeypatch.setattr(client, "profile", lambda **kw: section_value if kw["section"] == section else None)

    def read(**args):
        return tools.invoke(tmp_path, "get_solver_profile", args)

    result = read(section=section)
    base, = result["selection"]["pointers"]
    assert "?" not in base and result["selection"]["uri"].endswith(f"?section={section}")
    for kwargs in ({}, {"section": section}):
        for key, expected in result["value"].items():
            pointer = base + "/" + key.replace("~", "~0").replace("/", "~1")
            reply = read(pointer=pointer, **kwargs)
            assert reply["value"] == expected and reply["selection"]["pointers"] == [pointer]
        assert read(pointer=base + "/schema/properties/a~1b~0c/type", **kwargs)["value"] == "string"
        assert read(pointer=base + "/list/1", **kwargs)["value"] == 2
    assert read(section=section, pointer="/schema")["value"] == section_value["schema"]
    assert read(section=section, pointer="/properties/grid")["value"] == {"type": "object"}
    if section == "coupled":
        assert "干骨架" in result["engineering_guardrails"]["coupled_dry_density"]
        assert "density_kg_m3" in result["value"]["density_basis"]["enum"][0]
    with pytest.raises(ValueError):
        read(section="other", pointer=base + "/level")
