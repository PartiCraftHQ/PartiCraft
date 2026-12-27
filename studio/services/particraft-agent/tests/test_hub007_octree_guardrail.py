from __future__ import annotations

from particraft_agent.agent import ENGINEERING_MODELING_GUARDRAILS, Session, build_system_instructions


def test_agent_guardrails_enforce_explicit_octree_clearance_and_dry_density() -> None:
    assert "无需手填 `refinement` 包围盒" not in ENGINEERING_MODELING_GUARDRAILS
    assert "first_principles dynamic AMR is active by default" not in ENGINEERING_MODELING_GUARDRAILS
    assert "OCTREE_AUTO_AMR_DISABLED" in ENGINEERING_MODELING_GUARDRAILS
    assert "OCTREE_REFINEMENT_REQUIRED" in ENGINEERING_MODELING_GUARDRAILS
    assert "contact_zones" in ENGINEERING_MODELING_GUARDRAILS
    assert "liquid_surface" in ENGINEERING_MODELING_GUARDRAILS
    assert "0.10 ~ 0.30 m" not in ENGINEERING_MODELING_GUARDRAILS
    assert "RIGID_EXCESSIVE_AIR_CLEARANCE" not in ENGINEERING_MODELING_GUARDRAILS
    assert "干骨架表观密度" in ENGINEERING_MODELING_GUARDRAILS

    session = Session(id="s-hub007", system_prompts={"studio": "你是 PartiCraft 建模助手。"})
    msgs = build_system_instructions(session, mode="auto")
    assert len(msgs) == 1
    assert "OCTREE_AUTO_AMR_DISABLED" in msgs[0]["content"]
    assert "干骨架表观密度" in msgs[0]["content"]
