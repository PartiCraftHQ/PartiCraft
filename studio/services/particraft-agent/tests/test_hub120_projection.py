"""Case projection must preserve the evidence needed to act on a validation failure."""
import asyncio
from types import SimpleNamespace

import pytest

from particraft_agent.context_compiler import compile_context
from particraft_agent.state_ledger import HistoryReader, decode, dump, folded_tool_projection, project_model_view


@pytest.mark.parametrize("n,width", [(101, 280), (30, 1050)])
def test_diagnostic_offsets_survive_both_budget_passes(n, width):
    issues = [dict(code="INVALID", field=f"f{i}", message="x" * width) for i in range(n)]
    issues[n // 2]["code"] = "MIDDLE"
    issues[-1] = dict(code="TAIL", pointer="/grid", password="private-value")
    payload = dict(ok=False, revision=12, issues=issues)
    args = dump(dict(parameters=dict(grid=dict(kind="uniform"))))
    rows = [dict(role="user", content="keep 2 mm"),
            dict(role="assistant", content="", tool_calls=[dict(id="c", function=dict(
                name="studio__validate_solver_input", arguments=args))]),
            dict(role="tool", tool_call_id="c", content=dump(dict(structuredContent=payload)))]
    original = dump(rows)
    session = SimpleNamespace(id="test", cwd=None, metadata={}, messages=rows)
    active = compile_context(session, SimpleNamespace(context_window=128000))
    assert active[1]["tool_calls"][0]["function"]["arguments"] == args
    result = decode(active[-1]["content"])
    folded, handles = folded_tool_projection(session, 2)
    assert handles == result["evidence_refs"]
    for view in (result, folded):
        sc = view["structuredContent"]
        detail = sc["issues_detail"]
        assert detail["total"] == n and detail["indices"][-1] == n - 1
        assert sc["issues"][-1]["code"] == "TAIL"
        assert sc["issues"][-1]["pointer"] == "/grid"
        assert "private-value" not in dump(view)
        for index, item in zip(detail["indices"], sc["issues"], strict=True):
            assert item["code"] == issues[index]["code"]
        pointer = detail["json_pointer"] + "/" + str(n // 2)
        read = asyncio.run(HistoryReader(session).call(dict(handle=handles[0], json_pointer=pointer)))
        assert "MIDDLE" in dump(read)
    assert dump(rows) == original


def test_guidance_and_frozen_differences():
    grid = dict(kind="uniform", cells=[4, 5, 6])
    guide = dict(units="m", recommended_uniform_grid=grid, prefer_octree=True,
                 recommended_octree_grid=dict(max_level=2), warnings=["check resolution"],
                 phase_particle_counts=dict(fluid=3, deformable=2), rigid_part_count=1,
                 octree_refinement_guide=dict(coupled_dry_density_rule="dry", policy="explicit"))
    raw = dict(ok=True, validation_id="v", assets=["a"], input_preview=dict(ok=False),
               parameters=dict(grid=grid), discretization_guide=guide,
               frozen_input=dict(validation_id="v", assets=["b"]))
    view = project_model_view(raw, tool_name="compose_solver_case")
    assert view["frozen_input"] == dict(assets=["b"])
    assert view["discretization_guide"] == guide
    assert view["input_preview"] == dict(ok=False)
    assert raw["frozen_input"]["validation_id"] == "v"


def test_parameter_echo_requires_exact_match():
    params = dict(grid=dict(kind="uniform", cells=[8, 9, 10]), duration=3)
    raw = dict(ok=True, parameters=params)
    for folded in (False, True):
        def project(duration):
            return project_model_view(raw, tool_name="validate_solver_input", folded=folded,
                                      arguments=dump(dict(parameters={**params, "duration": duration})))
        assert project(3)["parameters"] == {"same_as_call": "parameters"}
        assert project(4)["parameters"] == params


def test_folded_discretization_keeps_provenance_and_statistics():
    raw = dict(ok=True, source=dict(document_id="model", revision=9), manifest="manifest.json",
               particles=dict(positions="positions.npy", count=123, represented_volume=1.2),
               validation=dict(volume_relative_error=0.02))
    view = project_model_view(raw, tool_name="discretize_precision_cad_geometry", folded=True)
    assert view["source"] == raw["source"]
    assert view["validation"] == raw["validation"]
    assert view["particles"] == dict(count=123, represented_volume=1.2)
    assert raw["particles"]["positions"] == "positions.npy"
