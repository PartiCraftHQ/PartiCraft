"""Deep unit tests for HUB-134 Item 6: gemini-4-* and particraft_compatible reasoning levels."""
from __future__ import annotations

import pytest

from particraft_agent.reasoning import DEPTHS, Reasoning, STANDARD, capabilities


@pytest.mark.parametrize(
    "model_name",
    ["gemini-4-carbon", "gemini-4-neon", "gemini-4.0-pro", "gemini-4", "models/gemini-4-carbon"],
)
def test_google_gemini_4_models_return_high_gemini_level(model_name: str):
    cap = capabilities("google", model_name)
    assert cap == Reasoning("gemini-level", STANDARD, "high")
    assert cap.request_fields("high", 4096) == {
        "generationConfig": {"thinkingConfig": {"thinkingLevel": "HIGH", "includeThoughts": True}}
    }


@pytest.mark.parametrize(
    "model_name",
    ["gemini-4-live", "gemini-4-tts", "gemini-4-image", "gemini-4-audio"],
)
def test_google_gemini_4_excluded_modalities_return_none(model_name: str):
    assert capabilities("google", model_name) is None


@pytest.mark.parametrize(
    ("model_name", "expected"),
    [
        ("gpt-5", Reasoning("chat-effort", STANDARD, "medium")),
        ("gpt-5-mini", Reasoning("chat-effort", STANDARD, "medium")),
        ("gpt-5.1", Reasoning("chat-effort", ("off", *STANDARD), "off")),
        ("gpt-5.2", Reasoning("chat-effort", DEPTHS, "off")),
        ("gpt-5.4-nano", Reasoning("chat-effort", DEPTHS, "off")),
        ("o1", Reasoning("chat-effort", STANDARD, "medium")),
        ("o3", Reasoning("chat-effort", STANDARD, "medium")),
        ("o3-2025-04-16", Reasoning("chat-effort", STANDARD, "medium")),
        ("o4-mini", Reasoning("chat-effort", STANDARD, "medium")),
    ],
)
def test_particraft_compatible_openai_reasoning_models(model_name: str, expected: Reasoning):
    assert capabilities("particraft_compatible", model_name) == expected


@pytest.mark.parametrize(
    "model_name",
    [
        "gpt-5-chat",
        "gpt-5-pro",
        "gpt-5-audio",
        "gpt-5-search",
        "gpt-5-transcribe",
        "gpt-5-codex",
        "o1-preview",
        "o3-pro",
        "custom-qwen-72b",
        "llama-3.3-70b",
        "gpt-4o",
    ],
)
def test_particraft_compatible_non_reasoning_or_unknown_models_return_none(model_name: str):
    assert capabilities("particraft_compatible", model_name) is None
