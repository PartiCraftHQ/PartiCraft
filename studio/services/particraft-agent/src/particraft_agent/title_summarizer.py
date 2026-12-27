"""Intelligent concise conversation title summarization (instant heuristic + async LLM)."""

from __future__ import annotations

import re

MAX_CJK_UNITS = 32  # ~16 Chinese chars (2 units each) or ~32 ASCII chars
LLM_TRIGGER_UNITS = 20  # Only invoke LLM summarizer when raw prompt exceeds ~10 CJK chars

_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```|`[^`\n]+`")
_URL_RE = re.compile(r"https?://\S+")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s，,。；;！？!?\n\"')）\]]+")
_POSIX_PATH_RE = re.compile(r"(?<![A-Za-z0-9])/(?:[\w.\-]+/)+[\w.\-]+")
_WHITESPACE_RE = re.compile(r"\s+")

_PURE_GREETING_RE = re.compile(
    r"^(?:你好|您好|嗨|哈喽|早上好|下午好|晚上好|请问一下|请问|在吗|hello|hi|hey)[！!。，,\s]*$",
    re.IGNORECASE,
)

_LEADING_FILLER_RE = re.compile(
    r"^(?:"
    r"你好[！!，,\s]*|您好[！!，,\s]*|嗨[！!，,\s]*|请问(?:一下)?[，,\s]*|"
    r"麻烦(?:你|您)?(?:帮我)?[，,\s]*|"
    r"(?:请|能|能否|能不能|可以|可不可以)?(?:先)?帮我(?:先)?|"
    r"我(?:想|想要|需要|打算|准备|希望)(?:先|让你|请您|请你)?|"
    r"(?:请|麻烦)?(?:先)?(?:建立|构建|创建|生成|搭建|设计|制作|编写|做|跑|运行|计算|求解|模拟|仿真|分析)(?:一个|一套|一下|出|个)?|"
    r"(?:目前|现在|当前)(?:我们|这个|软件)?(?:的)?|"
    r"(?:please\s+|can\s+you\s+(?:please\s+)?|could\s+you\s+(?:please\s+)?|would\s+you\s+(?:please\s+)?|"
    r"help\s+me\s+(?:to\s+)?|i\s+(?:want|need|would\s+like)\s+to\s+|let'?s\s+)"
    r"(?:(?:build|create|set\s+up|make|generate|simulate|run|model|analyze)\s+(?:a\s+|an\s+|the\s+)?)?"
    r")+",
    re.IGNORECASE,
)

_TRAILING_FILLER_RE = re.compile(
    r"(?:"
    r"(?:能|可以|麻烦)?上网帮我查[\s\S]*$|"
    r"(?:好吗|可以吗|行吗|对吧|是吧|了吧|吗|呢|吧|呀|啊)+[？?！!。.\s]*$|"
    r"(?:谢谢|感谢|辛苦了)[！!。.\s]*$"
    r")",
    re.IGNORECASE,
)

_DANGLING_TAIL_RE = re.compile(r"(?:的|地|得|和|与|及|或|在|对|把|将|被|让|给|中|下|上|里|内|并|且|以及|关于|进行)$")
_QUOTE_WRAP_RE = re.compile(r"^[\"'“”‘’《》【】\[\]()（）\s#*:\-—]+|[\"'“”‘’《》【】\[\]()（）\s。，,！!？?；;:\-—]+$")

TITLE_SYSTEM_PROMPT = (
    "你是工程仿真对话标题提炼助手。请根据用户的输入，提炼一个简短、准确、自然的对话标题：\n"
    "1. 中文输入输出 6～14 个汉字的精炼标题（直击核心工程对象、物理过程或问题主题，如“三维货船波浪冲击流固耦合”、“砂土边坡降雨失稳分析”、“刚体接触力曲线提取”）；\n"
    "2. 英文输入输出 3～6 个词的精炼英文标题；\n"
    "3. 去除“请帮我”“我想做一个”“能不能”等口语寒暄；\n"
    "4. 只输出标题本身，绝不带引号、书名号、句号、换行或任何多余解释。"
)


def display_units(text: str) -> int:
    """Approximate visual width where CJK/wide chars count as 2 and ASCII counts as 1."""
    total = 0
    for ch in text:
        total += 2 if ord(ch) > 0x2E7F else 1
    return total


def _replace_path_with_stem(match: re.Match[str]) -> str:
    raw = match.group(0).rstrip("\\/")
    base = raw.replace("\\", "/").rsplit("/", 1)[-1]
    return base if len(base) <= 24 else ""


def _condense_chinese_clause(clause: str) -> str:
    text = _LEADING_FILLER_RE.sub("", clause.strip()).strip()
    text = _TRAILING_FILLER_RE.sub("", text).strip()
    # Condense verbose prepositional patterns like "在...条件下的" / "在...作用下的" / "在...下的"
    text = re.sub(r"在([^，,。]{2,12}?)(?:条件|作用|环境|工况|情况)?下的", r"\1", text)
    # Trim redundant tail nouns if the title is already long
    if display_units(text) > 24:
        text = re.sub(r"(?:数值)?(?:仿真|模拟)?(?:计算|求解)?(?:分析)?(?:模型|算例|方案|问题)$", "", text).strip() or text
    return text


def _truncate_cleanly(text: str, max_units: int = MAX_CJK_UNITS) -> str:
    if display_units(text) <= max_units:
        return text
    # If mostly ASCII words, cut cleanly at word boundary
    cjk_chars = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    if cjk_chars == 0:
        words = text.split(" ")
        kept: list[str] = []
        used = 0
        for w in words:
            w_len = len(w) + (1 if kept else 0)
            if used + w_len > max_units and kept:
                break
            kept.append(w)
            used += w_len
        out = " ".join(kept).rstrip(" ,;:-—")
        return out or text[:max_units].rstrip()

    buf: list[str] = []
    used = 0
    for ch in text:
        w = 2 if ord(ch) > 0x2E7F else 1
        if used + w > max_units:
            break
        buf.append(ch)
        used += w
    out = "".join(buf).strip()
    out = _DANGLING_TAIL_RE.sub("", out).strip()
    return out or text[: max(4, max_units // 2)]


def sanitize_llm_title(raw: str | None) -> str | None:
    """Validate and clean an LLM-generated title, returning None if unusable."""
    if not isinstance(raw, str):
        return None
    first_line = next((ln.strip() for ln in raw.splitlines() if ln.strip()), "")
    if not first_line:
        return None
    first_line = re.sub(r"^(?:标题|Title)\s*[：:]\s*", "", first_line, flags=re.IGNORECASE)
    cleaned = _QUOTE_WRAP_RE.sub("", first_line)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if not cleaned or len(cleaned) < 2:
        return None
    # Reject refusals or multi-sentence chatter
    if any(tok in cleaned.lower() for tok in ("sorry", "cannot", "as an ai", "抱歉", "无法")):
        return None
    cleaned = _truncate_cleanly(cleaned, max_units=MAX_CJK_UNITS + 4)
    cleaned = _QUOTE_WRAP_RE.sub("", cleaned)
    return cleaned if len(cleaned) >= 2 else None


def heuristic_session_title(content: str, *, has_images: bool = False) -> str:
    """Fast, deterministic concise title extractor for immediate display (<16 CJK chars)."""
    raw = (content or "").strip()
    if not raw:
        return "图片对话" if has_images else "新对话"

    cleaned = _CODE_FENCE_RE.sub(" ", raw)
    cleaned = _URL_RE.sub(" ", cleaned)
    cleaned = _WIN_PATH_RE.sub(_replace_path_with_stem, cleaned)
    cleaned = _POSIX_PATH_RE.sub(_replace_path_with_stem, cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if not cleaned:
        return "代码与文件分析" if not has_images else "图片分析"

    # Split into major sentences/clauses and pick the first substantive one
    clauses = [
        c.strip()
        for c in re.split(r"[。！？!?；;\r\n]+|[，,](?=\s*(?:请|帮我|我想|我需要|另外|还有|能|可以|麻烦))|，|,", cleaned)
        if c.strip()
    ]
    chosen = ""
    for clause in clauses:
        if _PURE_GREETING_RE.match(clause):
            continue
        candidate = _condense_chinese_clause(clause)
        if len(candidate) >= 3:
            chosen = candidate
            break

    if not chosen:
        chosen = _condense_chinese_clause(cleaned) or cleaned

    chosen = _QUOTE_WRAP_RE.sub("", chosen)
    chosen = _truncate_cleanly(chosen, max_units=MAX_CJK_UNITS)
    chosen = _QUOTE_WRAP_RE.sub("", chosen)
    return chosen or (raw[:16].strip() or "新对话")


def needs_llm_title_summary(content: str) -> bool:
    """Return True when the user prompt is long/conversational enough to benefit from LLM summarization."""
    stripped = (content or "").strip()
    if not stripped:
        return False
    return display_units(stripped) > LLM_TRIGGER_UNITS
