"""Provider-supported reasoning controls shared by the desktop and request encoders."""

from dataclasses import dataclass
import re


DEPTHS = ("off", "low", "medium", "high", "max")
LABELS = {
    "off": "Off",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "max": "Max",
    "ultra": "Ultra",
    "persistent": "Persistent",
}
STANDARD = ("low", "medium", "high")


@dataclass(frozen=True)
class Reasoning:
    style: str
    levels: tuple[str, ...]
    default: str

    def choose(self, level: str | None) -> str:
        if self.style == "deepseek" and level == "medium":
            return "high"
        return level if level in self.levels else self.default

    def request_fields(self, level: str, max_tokens: int) -> dict:
        if self.style == "deepseek":
            # Official DeepSeek API controls thinking via `thinking: {"type": ...}` / model ID
            # and rejects unsupported OpenAI `reasoning_effort` fields with HTTP 400.
            return {}
        if self.style == "anthropic-budget":
            if level == "off":
                return {}
            budget = {"low": 1024, "medium": 4096, "high": 8192, "max": 16384}[level]
            return {"thinking": {"type": "enabled", "budget_tokens": budget},
                    "max_tokens": max(max_tokens, budget + 2048)}
        if self.style == "anthropic-adaptive":
            if level == "off":
                return {"thinking": {"type": "disabled"}}
            return {"thinking": {"type": "adaptive"}, "output_config": {"effort": level},
                    "max_tokens": max(max_tokens, 32768) if level == "max" else max_tokens}
        if self.style == "gemini-budget":
            budget = {"off": 0, "low": 1024, "medium": 8192, "high": 24576}[level]
            return {"generationConfig": {"thinkingConfig": {"thinkingBudget": budget, "includeThoughts": level != "off"}}}
        if self.style == "gemini-level":
            return {"generationConfig": {"thinkingConfig": {"thinkingLevel": level.upper(), "includeThoughts": True}}}
        return {"reasoning_effort": {"off": "none", "max": "xhigh"}.get(level, level)}


_DEEPSEEK_REASONER_RE = re.compile(r"deepseek-(?:reasoner|r1)(?:-|$|\b)", re.IGNORECASE)
_DEEPSEEK_MODEL_RE = re.compile(
    r"deepseek-(?:reasoner|r1|chat|v3(?:\.\d+)?|v4(?:\.\d+)?(?:-(?:flash|pro))?|flash)(?:-|$|\b)",
    re.IGNORECASE,
)


def is_deepseek_reasoner_model(name: str) -> bool:
    model = (name or "").casefold().removeprefix("models/")
    return bool(_DEEPSEEK_REASONER_RE.search(model))


def is_deepseek_model(provider: str, name: str) -> bool:
    if provider in {"custom_deepseek", "deepseek"}:
        return True
    model = (name or "").casefold().removeprefix("models/")
    return bool(_DEEPSEEK_MODEL_RE.search(model))


def capabilities(provider: str, name: str) -> Reasoning | None:
    model = name.casefold().removeprefix("models/")
    if is_deepseek_reasoner_model(model):
        return Reasoning("deepseek", ("low", "high", "max"), "high")
    if re.search(r"deepseek-(?:flash|v4(?:\.\d+)?(?:-(?:flash|pro))?)(?:-|$|\b)", model):
        return Reasoning("deepseek", ("off", "low", "high", "max"), "high")
    if re.search(r"deepseek-(?:chat|v3(?:\.\d+)?)(?:-|$|\b)", model):
        return Reasoning("deepseek", ("off", "low", "high", "max"), "off")
    if provider in {"custom_deepseek", "deepseek"} and "coder" not in model:
        return Reasoning("deepseek", ("off", "low", "high", "max"), "off")
    if provider == "anthropic":
        if re.match(r"^claude-opus-4-[678](?:-|$)", model):
            return Reasoning("anthropic-adaptive", DEPTHS, "off")
        if re.match(r"^claude-sonnet-4-6(?:-|$)", model):
            return Reasoning("anthropic-adaptive", ("off", *STANDARD), "off")
        if re.match(r"^claude-(?:3-7-sonnet|(?:opus|sonnet)-4(?:-[0-5])?|haiku-4-5)(?:-|$)", model):
            return Reasoning("anthropic-budget", DEPTHS, "off")
    if provider == "google" and not any(part in model for part in ("live", "tts", "image", "audio")):
        if re.match(r"^gemini-2\.5-(?:flash|pro)(?:-|$)", model):
            levels = STANDARD if model.startswith("gemini-2.5-pro") else ("off", *STANDARD)
            return Reasoning("gemini-budget", levels, "medium" if "off" not in levels else "off")
        if re.match(r"^gemini-3(?:\.\d+)?-(?:pro|flash)(?:-|$)", model):
            levels = ("low", "high") if re.match(r"^gemini-3(?:\.\d+)?-pro(?:-|$)", model) else STANDARD
            return Reasoning("gemini-level", levels, "high" if "pro" in model else "medium")
        if re.match(r"^gemini-4(?:[.-]|$)", model):
            return Reasoning("gemini-level", STANDARD, "high")
    if provider in ("openai", "particraft_compatible"):
        if re.match(r"^gpt-5(?:\.[1-5])?(?:-|$)", model) and not any(
            part in model for part in ("-chat", "-pro", "-audio", "-search", "-transcribe", "-codex")
        ):
            levels = DEPTHS if re.match(r"^gpt-5\.[2-5](?:-|$)", model) else (
                ("off", *STANDARD) if model.startswith("gpt-5.1") else STANDARD
            )
            return Reasoning("chat-effort", levels, "off" if "off" in levels else "medium")
        if re.match(r"^o(?:1|3|4-mini)(?:-|$)", model) and "-pro" not in model and "-preview" not in model:
            return Reasoning("chat-effort", STANDARD, "medium")
    return None
