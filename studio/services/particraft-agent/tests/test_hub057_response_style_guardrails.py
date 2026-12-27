"""Regression tests for HUB-057: ban decorative emojis and low-quality menu tables in agent prompts."""
from __future__ import annotations

from particraft_agent.agent import (
    ENGINEERING_MODELING_GUARDRAILS,
    RESPONSE_STYLE_GUARDRAILS,
    Session,
    build_system_instructions,
)


def test_response_style_guardrails_ban_emojis_and_menu_tables_in_all_modes() -> None:
    assert "Emoji" in RESPONSE_STYLE_GUARDRAILS
    assert "严禁输出任何装饰性 Emoji" in RESPONSE_STYLE_GUARDRAILS
    assert "克制使用 Markdown 表格" in RESPONSE_STYLE_GUARDRAILS
    assert "功能菜单大表" in RESPONSE_STYLE_GUARDRAILS
    assert RESPONSE_STYLE_GUARDRAILS in ENGINEERING_MODELING_GUARDRAILS

    studio_session = Session(id="s-hub057", system_prompts={"studio": "你是 PartiCraft 仿真助手。"})

    auto_msgs = build_system_instructions(studio_session, mode="auto")
    assert len(auto_msgs) == 1
    assert RESPONSE_STYLE_GUARDRAILS in auto_msgs[0]["content"]

    chat_msgs = build_system_instructions(studio_session, mode="chat")
    assert len(chat_msgs) == 2
    assert ENGINEERING_MODELING_GUARDRAILS not in chat_msgs[0]["content"]
    assert RESPONSE_STYLE_GUARDRAILS in chat_msgs[1]["content"]

    # Empty session still emits [] in auto mode unless enableEngineeringGuardrails is explicitly enabled
    assert build_system_instructions(Session(id="s-empty"), mode="auto") == []
