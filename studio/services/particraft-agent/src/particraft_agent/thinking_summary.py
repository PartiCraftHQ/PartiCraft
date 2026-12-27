"""Ephemeral live thinking progress distiller for streaming reasoning models.

Distills streaming model thought deltas into concise, human-readable progress
milestones so the desktop UI stays alive and informative during long thinking
turns without exposing or persisting raw chain-of-thought.
"""

from collections.abc import Callable
from dataclasses import dataclass
import re
import time

from .media import redact_credentials


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9]")
_HEADING_RE = re.compile(r"^\s*(?:#{1,6}\s+|\*\*(.+?)\*\*\s*[:：]?$)")
_LIST_PREFIX_RE = re.compile(r"^\s*(?:[-*•·]+|\d+[.)、]|\(\d+\)|（\d+）|[一二三四五六七八九十]+[、.．])\s*")
_MARKDOWN_INLINE_RE = re.compile(r"[*_`~]+")
_WHITESPACE_RE = re.compile(r"\s+")
_URL_OR_PATH_RE = re.compile(r"(?:https?://\S+|[A-Za-z]:\\[^\s]+)")

_ZH_FILLER_PREFIXES = (
    "好的，", "好的,", "好，", "好,", "嗯，", "嗯,", "那么，", "那么,",
    "首先，", "首先,", "首先", "接下来，", "接下来,", "接下来",
    "然后，", "然后,", "然后", "现在，", "现在,", "现在",
    "另外，", "另外,", "此外，", "此外,", "最后，", "最后,", "最后",
    "让我先", "让我们先", "让我来", "让我", "我先", "我们先",
    "我需要", "我们需要", "我应该", "我可以先", "我可以", "我来", "我要",
    "这里需要", "这里可以先", "这里", "先来看一下", "先看一下", "看一下", "思考一下", "考虑一下",
    "用户希望", "用户想要", "用户要求", "用户让我", "用户的需求是", "用户想",
)

_EN_FILLER_PREFIXES = (
    "okay,", "okay ", "alright,", "alright ", "well,", "so,",
    "first,", "first ", "next,", "next ", "now,", "now ", "then,", "then ",
    "finally,", "finally ", "also,", "additionally,",
    "let's first ", "let's ", "let me first ", "let me ",
    "i need to ", "i should ", "i will ", "i'll ", "i want to ", "i can ",
    "we need to ", "we should ", "we can ",
    "the user explicitly asks for ", "the user explicitly wants ", "the user explicitly asked for ",
    "the user is asking for ", "the user is asking to ", "the user asks for ", "the user asks to ",
    "the user wants to ", "the user wants ", "the user asked to ", "the user asked for ",
)

_SKIP_EXACT = {
    "hmm", "wait", "wait a second", "hold on", "let me think", "let's see", "okay", "alright",
    "等一下", "等等", "不对", "嗯", "好的", "让我想想", "我想想", "看看", "思考中",
}

_CODE_LINE_HINT_RE = re.compile(
    r"^\s*(?:def |class |import |from |return |if |elif |else:|for |while |try:|except |with |async |"
    r"const |let |var |function |[{}\[\]();]|//|/\*|\*/|>>>)"
)


@dataclass(frozen=True)
class ThinkingUpdate:
    current: str
    steps: tuple[str, ...]


class ThinkingSummarizer:
    """Incrementally distills raw reasoning deltas into concise ephemeral progress updates."""

    def __init__(
        self,
        *,
        max_steps: int = 4,
        max_chars: int = 44,
        max_ascii_chars: int = 76,
        min_step_interval: float = 1.2,
        heartbeat_interval: float = 4.0,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_steps = max(1, max_steps)
        self.max_chars = max(20, max_chars)
        self.max_ascii_chars = max(self.max_chars, max_ascii_chars)
        self.min_step_interval = max(0.0, min_step_interval)
        self.heartbeat_interval = max(0.5, heartbeat_interval)
        self._time = time_fn

        self._buffer = ""
        self._in_code_block = False
        self._emitted_code_hint = False
        self._saw_cjk = False
        self._started = False
        self._steps: list[str] = []
        self._pending_step: str | None = None
        self._last_emit_at: float = 0.0
        self._last_step_at: float = 0.0

    def feed(self, delta: str, now: float | None = None) -> ThinkingUpdate | None:
        if not delta:
            return None
        ts = self._time() if now is None else now
        if not self._saw_cjk and _CJK_RE.search(delta):
            self._saw_cjk = True

        self._buffer += delta
        segments = self._drain_segments()
        new_step: str | None = None
        for segment, is_heading in segments:
            candidate = self._distill(segment, is_heading=is_heading)
            if candidate and not self._is_duplicate(candidate):
                new_step = candidate

        if new_step is not None:
            self._pending_step = new_step

        # Emit first heartbeat immediately when reasoning begins so silent waiting breaks right away.
        if not self._started:
            self._started = True
            if self._pending_step is not None:
                return self._commit_pending(ts)
            self._last_emit_at = ts
            return ThinkingUpdate(current="", steps=())

        # Emit a newly distilled step immediately if none shown yet, or once throttle interval passes.
        if self._pending_step is not None:
            if not self._steps or (ts - self._last_step_at) >= self.min_step_interval:
                return self._commit_pending(ts)

        # Keep frontend liveness timer fresh while reasoning tokens continue streaming.
        if (ts - self._last_emit_at) >= self.heartbeat_interval:
            self._last_emit_at = ts
            current = self._steps[-1] if self._steps else ""
            return ThinkingUpdate(current=current, steps=tuple(self._steps))

        return None

    def _commit_pending(self, ts: float) -> ThinkingUpdate:
        assert self._pending_step is not None
        step = self._pending_step
        self._pending_step = None
        if not self._is_duplicate(step):
            self._steps.append(step)
            if len(self._steps) > self.max_steps:
                self._steps = self._steps[-self.max_steps :]
        self._last_step_at = ts
        self._last_emit_at = ts
        current = self._steps[-1] if self._steps else ""
        return ThinkingUpdate(current=current, steps=tuple(self._steps))

    def _drain_segments(self) -> list[tuple[str, bool]]:
        segments: list[tuple[str, bool]] = []
        while self._buffer:
            if "\n" in self._buffer:
                line, self._buffer = self._buffer.split("\n", 1)
                self._handle_line(line, segments)
                continue

            if self._in_code_block:
                if len(self._buffer) > 256:
                    self._buffer = self._buffer[-64:]
                break

            boundary = self._find_sentence_boundary(self._buffer)
            if boundary is not None:
                part = self._buffer[:boundary]
                self._buffer = self._buffer[boundary:].lstrip()
                if part.strip():
                    segments.append((part, self._looks_like_heading(part)))
                continue

            if len(self._buffer) >= 110:
                cut = self._find_clause_cut(self._buffer, 96)
                # A soft cut at a space or colon can separate a secret from its label.
                # Keep the original buffer until a complete segment can be scrubbed.
                if cut is not None and redact_credentials(self._buffer[:110]) == self._buffer[:110]:
                    part = self._buffer[:cut]
                    self._buffer = self._buffer[cut:].lstrip()
                    if part.strip():
                        segments.append((part, False))
                    continue
            break
        return segments

    def _handle_line(self, line: str, segments: list[tuple[str, bool]]) -> None:
        stripped = line.strip()
        if stripped.startswith("```"):
            self._in_code_block = not self._in_code_block
            if self._in_code_block and not self._emitted_code_hint:
                self._emitted_code_hint = True
                hint = "推演建模与计算脚本结构" if self._saw_cjk else "Drafting modeling and script logic"
                segments.append((hint, True))
            return
        if self._in_code_block or not stripped:
            return
        segments.append((stripped, self._looks_like_heading(stripped)))

    @staticmethod
    def _looks_like_heading(text: str) -> bool:
        stripped = text.strip()
        return bool(_HEADING_RE.match(stripped))

    @staticmethod
    def _find_sentence_boundary(text: str) -> int | None:
        for index, ch in enumerate(text):
            if ch in "。！？；":
                return index + 1
            if ch in ".!?" and index + 1 < len(text) and text[index + 1].isspace():
                # Avoid splitting on list numbering ("1. foo") or decimals ("3.14 ").
                if ch == ".":
                    prev = text[:index].rstrip()
                    if not prev or prev[-1].isdigit():
                        continue
                    lower_tail = prev.lower()
                    if lower_tail.endswith(("e.g", "i.e", "vs", "etc", "dr", "mr", "no")):
                        continue
                return index + 1
        return None

    @staticmethod
    def _find_clause_cut(text: str, limit: int) -> int | None:
        window = text[:limit]
        for punct in ("，", "、", ",", "：", ":"):
            pos = window.rfind(punct)
            if pos >= 18:
                return pos + 1
        space = window.rfind(" ")
        if space >= 24:
            return space + 1
        return None

    def _distill(self, raw: str, *, is_heading: bool) -> str | None:
        text = redact_credentials(raw.strip())
        if not text or _CODE_LINE_HINT_RE.match(text):
            return None

        # Strip markdown headings, bold markers, list numbers, inline code backticks, URLs.
        text = re.sub(r"^#{1,6}\s+", "", text)
        text = _LIST_PREFIX_RE.sub("", text)
        text = _URL_OR_PATH_RE.sub("", text)
        text = redact_credentials(_MARKDOWN_INLINE_RE.sub("", text))
        text = _WHITESPACE_RE.sub(" ", text).strip()
        text = text.strip("：:·-—–•|")
        text = self._strip_fillers(text)
        text = text.strip(" ，,。.;；!！?？：:·-—–")

        if not text:
            return None
        lowered = text.casefold()
        if lowered in _SKIP_EXACT:
            return None

        cjk_count = len(_CJK_RE.findall(text))
        ascii_count = len(_ASCII_WORD_RE.findall(text))
        if cjk_count > 0:
            min_len = 4 if is_heading else 6
            if cjk_count < min_len:
                return None
            return self._truncate(text, self.max_chars)
        min_len = 8 if is_heading else 14
        if ascii_count < min_len:
            return None
        if text[0].islower():
            text = text[0].upper() + text[1:]
        return self._truncate(text, self.max_ascii_chars)

    @staticmethod
    def _strip_fillers(text: str) -> str:
        changed = True
        while changed and text:
            changed = False
            for prefix in _ZH_FILLER_PREFIXES:
                if text.startswith(prefix):
                    text = text[len(prefix) :].lstrip()
                    changed = True
                    break
            if changed:
                continue
            lower = text.casefold()
            for prefix in _EN_FILLER_PREFIXES:
                if lower.startswith(prefix):
                    text = text[len(prefix) :].lstrip()
                    changed = True
                    break
        return text

    @staticmethod
    def _truncate(text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        window = text[:limit]
        # Avoid cutting in the middle of a parenthetical remark.
        for open_ch, close_ch in (("(", ")"), ("（", "）")):
            open_pos = window.rfind(open_ch)
            if open_pos >= limit // 3 and window.rfind(close_ch) < open_pos:
                trimmed = window[:open_pos].rstrip(" ，,、；;：:-—–")
                if len(trimmed) >= 12:
                    return trimmed + "…"
        for punct in ("，", "、", ",", "；", ";", "："):
            pos = window.rfind(punct)
            if pos >= limit // 2:
                return window[:pos].rstrip(" ，,、；;：:") + "…"
        space = window.rfind(" ")
        if space >= limit // 2:
            return window[:space].rstrip() + "…"
        return window.rstrip() + "…"

    def _is_duplicate(self, candidate: str) -> bool:
        norm_new = self._normalize_key(candidate)
        if not norm_new:
            return True
        for existing in self._steps[-3:]:
            norm_old = self._normalize_key(existing)
            if not norm_old:
                continue
            if norm_new == norm_old or norm_new in norm_old or norm_old in norm_new:
                return True
            if self._bigram_similarity(norm_new, norm_old) >= 0.65:
                return True
        if self._pending_step:
            norm_pending = self._normalize_key(self._pending_step)
            if norm_new == norm_pending or self._bigram_similarity(norm_new, norm_pending) >= 0.65:
                return True
        return False

    @staticmethod
    def _normalize_key(text: str) -> str:
        return re.sub(r"[\s，,。.;；!！?？：:…·\-—–]+", "", text.casefold())

    @staticmethod
    def _bigram_similarity(a: str, b: str) -> float:
        if len(a) < 2 or len(b) < 2:
            return 1.0 if a == b else 0.0
        grams_a = {a[i : i + 2] for i in range(len(a) - 1)}
        grams_b = {b[i : i + 2] for i in range(len(b) - 1)}
        union = grams_a | grams_b
        return (len(grams_a & grams_b) / len(union)) if union else 0.0
