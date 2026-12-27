from __future__ import annotations

from particraft_agent.agent import ENGINEERING_MODELING_GUARDRAILS, Session, build_system_instructions


def test_agent_guardrails_announce_full_grid_and_interior_fluid_ports() -> None:
    assert "boundary.inlets[]" in ENGINEERING_MODELING_GUARDRAILS
    assert "boundary.outlets[]" in ENGINEERING_MODELING_GUARDRAILS
    assert "uniform" in ENGINEERING_MODELING_GUARDRAILS
    assert "orthogonal" in ENGINEERING_MODELING_GUARDRAILS
    assert "octree" in ENGINEERING_MODELING_GUARDRAILS
    assert "flow_rate_m3_s" in ENGINEERING_MODELING_GUARDRAILS
    assert "pressure_specified" in ENGINEERING_MODELING_GUARDRAILS
    assert "polygon_prism" in ENGINEERING_MODELING_GUARDRAILS

    session = Session(id="s-hub011", system_prompts={"studio": "你是 PartiCraft 建模助手。"})
    msgs = build_system_instructions(session, mode="auto")
    assert len(msgs) == 1
    assert "boundary.inlets[]" in msgs[0]["content"]
