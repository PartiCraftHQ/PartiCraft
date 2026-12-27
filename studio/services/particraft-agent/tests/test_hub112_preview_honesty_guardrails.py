"""HUB-112 Task 4: Agent prompt anti-hallucination guardrails for discretization preview status."""
from __future__ import annotations

from particraft_agent.agent import (
    ENGINEERING_MODELING_GUARDRAILS,
    Session,
    _compact_builtin_modeling_policy,
    build_system_instructions,
)
from particraft_agent.telemetry import measure_request_segments


def test_hub112_preview_honesty_guardrails_and_system_byte_budget() -> None:
    assert "input_preview.ok" in ENGINEERING_MODELING_GUARDRAILS
    assert "discretization_preview.generated" in ENGINEERING_MODELING_GUARDRAILS
    assert "严禁谎称只是默认隐藏" in ENGINEERING_MODELING_GUARDRAILS

    simulated_studio_policy = (
        "你是 PartiCraft 工程建模助手（当前日期：2026-12-22）。\n"
        "【联网检索与资料准备】" + ("参数检索说明" * 750)
        + "\n【离散化与流固耦合仿真提交】" + ("建模求解说明" * 750)
    )
    compacted = _compact_builtin_modeling_policy(simulated_studio_policy)
    assert "input_preview.ok=true" in compacted
    assert "discretization_preview.generated=false" in compacted
    assert "禁谎称默认隐藏" in compacted
    assert "默认隐藏网格与粒子，未要求查看禁调show_discretization/show_solver_input_preview" in compacted
    assert len(compacted) <= 720

    sess = Session("hub112-budget", system_prompts={"particraft-modeling-policy": simulated_studio_policy})
    instructions = build_system_instructions(sess, mode="auto")
    segs = measure_request_segments(instructions, [], [{"role": "user", "content": "检查视图"}])
    assert 5_000 <= segs["seg1_system_bytes"] <= 9_000, (
        f"seg1_system_bytes={segs['seg1_system_bytes']} exceeded 5..9 KB budget"
    )
