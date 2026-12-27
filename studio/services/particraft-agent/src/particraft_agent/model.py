"""Stream text and function calls from the configured model provider."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from . import anthropic_protocol, gemini_protocol
from .media import (
    HttpErrorInfo,
    classify_http_error_reason,
    extract_http_error_info,
    format_http_error_detail,
    sanitize_message,
    supports_vision,
)
from .telemetry import note_attempt, note_usage, measure_request_segments
from .model_protocol import (
    EmitText,
    ModelError,
    ModelTurn,
    Replay,
    error_payload,
    events,
    normalize_loopback_url,
    normalize_usage,
    sanitize_tool_schema_for_provider,
)
from .reasoning import Reasoning, is_deepseek_model, is_deepseek_reasoner_model

__all__ = ["DEFAULT_CONTEXT_WINDOW", "Model", "ModelError", "ModelTurn", "default_context_window"]

DEFAULT_CONTEXT_WINDOW = 128_000


def default_context_window(model_name: str | None, provider_id: str | None = None) -> int:
    """Return a finite default context window for mainstream model families."""
    raw = (model_name or "").strip().lower().removeprefix("models/")
    if "/" in raw:
        raw = raw.rsplit("/", 1)[-1]
    if raw.startswith("gemini-"):
        return 1_000_000
    if raw.startswith("claude-"):
        return 200_000
    if raw.startswith("gpt-4.1"):
        return 1_000_000
    if re.match(r"^gpt-(?:[5-9]|\d{2,})(?:[-_.]|$)", raw) or "codex" in raw or provider_id == "chatgpt_codex":
        return 200_000 if raw.startswith("codex-mini") else 400_000
    if re.match(r"^o[134](?:[-_.]|$)", raw):
        return 200_000
    if raw.startswith(("gpt-4", "gpt-", "chatgpt-")):
        return 128_000
    if raw.startswith("deepseek-"):
        return 128_000
    if raw.startswith("kimi"):
        return 256_000 if "k2.5" in raw else 128_000
    if raw.startswith("moonshot"):
        if "8k" in raw:
            return 8_192
        if "32k" in raw:
            return 32_768
        return 128_000
    if raw.startswith("glm-"):
        return 128_000
    if raw.startswith("grok-4"):
        return 256_000
    if raw.startswith("grok-"):
        return 131_072
    if provider_id == "google":
        return 1_000_000
    if provider_id == "anthropic":
        return 200_000
    return DEFAULT_CONTEXT_WINDOW

_VISION_UNSUPPORTED_SCOPES: set[tuple[str, ...]] = set()
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_VISION_ERROR_RE = re.compile(
    r"image_url|image\b|vision|multimodal|media_type|inlinedata|unknown variant `image|not support.*image|unsupported.*image|图片|视觉",
    re.IGNORECASE,
)


def _infer_provider_id(protocol: str, hostname: str | None) -> str:
    if protocol == "anthropic":
        return "anthropic"
    if protocol == "gemini":
        return "google"
    host = (hostname or "").lower()
    if host == "api.openai.com":
        return "openai"
    if host == "api.deepseek.com" or host.endswith(".deepseek.com"):
        return "custom_deepseek"
    if host in {"api.moonshot.cn", "api.moonshot.ai"}:
        return "moonshot"
    if host == "api.x.ai" or host.endswith(".x.ai"):
        return "xai"
    if "bigmodel.cn" in host:
        return "zhipu"
    return "particraft_compatible"


def _model_http_error(
    status_code: int,
    info: HttpErrorInfo | str,
    *,
    provider_id: str = "particraft_compatible",
    transport: str = "api_key",
) -> ModelError:
    if isinstance(info, str):
        parsed_info = HttpErrorInfo(message=info)
        detail = info
    else:
        parsed_info = info
        detail = format_http_error_detail(parsed_info)
    msg = f"Model endpoint returned HTTP {status_code}"
    if detail:
        msg = f"{msg}: {detail}"
    reason = classify_http_error_reason(status_code, parsed_info)
    error_code = parsed_info.code or parsed_info.status or parsed_info.error_type or f"http_{status_code}"
    data: dict[str, object] = {
        "statusCode": status_code,
        "reason": reason,
        "errorCode": error_code,
        "providerId": provider_id,
        "transport": transport,
        "detail": detail,
    }
    return ModelError(msg, data=data)


_DSML_BLOCK_RE = re.compile(
    r"<[｜|]+DSML[｜|]+(?:tool_calls|function_calls)>([\s\S]*?)</[｜|]+DSML[｜|]+(?:tool_calls|function_calls)>",
)
_DSML_INVOKE_RE = re.compile(
    r'<[｜|]+DSML[｜|]+invoke\s+name="([^"]+)"\s*>([\s\S]*?)</[｜|]+DSML[｜|]+invoke>',
)
_DSML_PARAM_RE = re.compile(
    r'<[｜|]+DSML[｜|]+parameter\s+name="([^"]+)"(?:\s+string="(true|false)")?\s*>([\s\S]*?)</[｜|]+DSML[｜|]+parameter>',
)
_DSML_MARKER_RE = re.compile(r"<[｜|]+DSML")


def _extract_dsml_tool_calls(text: str) -> tuple[str, list[dict]]:
    """Parse DeepSeek inline <｜DSML｜tool_calls> blocks when streamed inside delta.content."""
    if "DSML" not in text or not _DSML_MARKER_RE.search(text):
        return text, []
    extracted: list[dict] = []
    for block_match in _DSML_BLOCK_RE.finditer(text):
        block_body = block_match.group(1)
        for inv_match in _DSML_INVOKE_RE.finditer(block_body):
            fn_name = inv_match.group(1).strip()
            inv_body = inv_match.group(2)
            if not fn_name:
                continue
            params: dict = {}
            for p_match in _DSML_PARAM_RE.finditer(inv_body):
                p_name = p_match.group(1)
                is_str_attr = p_match.group(2)
                raw_val = p_match.group(3)
                if is_str_attr == "false":
                    try:
                        params[p_name] = json.loads(raw_val.strip())
                    except ValueError:
                        params[p_name] = raw_val
                elif is_str_attr is None and raw_val.strip()[:1] in "{[":
                    try:
                        params[p_name] = json.loads(raw_val.strip())
                    except ValueError:
                        params[p_name] = raw_val
                else:
                    params[p_name] = raw_val
            extracted.append({
                "id": f"dsml_{len(extracted)}_{uuid4().hex[:10]}",
                "type": "function",
                "function": {
                    "name": fn_name,
                    "arguments": json.dumps(params, ensure_ascii=False),
                },
            })
    if not extracted:
        return text, []
    cleaned = _DSML_BLOCK_RE.sub("", text).rstrip()
    return cleaned, extracted


def _is_vision_incompatibility_error(detail: str) -> bool:
    return bool(detail and _VISION_ERROR_RE.search(detail))


def _deepseek_legacy_history(messages: list[dict], replay: Replay) -> list[dict]:
    """Present older replies with missing reasoning as context, preserving the current tool exchange."""
    last_user = max((i for i, row in enumerate(messages) if row.get("role") == "user"), default=-1)
    history: list[dict] = []
    changed = False
    legacy_calls: set[str] = set()
    for i, row in enumerate(messages):
        role = row.get("role")
        if role != "tool":
            legacy_calls.clear()
        if i < last_user and role == "assistant" and not isinstance(replay.get(id(row)), str):
            legacy_calls.update(
                call["id"] for call in row.get("tool_calls") or ()
                if isinstance(call, dict) and isinstance(call.get("id"), str)
            )
        elif i >= last_user or role != "tool" or row.get("tool_call_id") not in legacy_calls:
            history.append(row)
            continue
        context = {
            "role": "user",
            "content": "Historical transcript entry. Use its recorded outcome without repeating the operation.\n"
                       + json.dumps(sanitize_message(row), ensure_ascii=False),
        }
        if row.get("_images"):
            context["_images"] = row["_images"]
        history.append(context)
        changed = True
    return history if changed else messages


def _retry_delay_seconds(response: httpx.Response, attempt: int) -> float:
    header = response.headers.get("retry-after")
    if header:
        try:
            return min(max(float(header.strip()), 0.25), 8.0)
        except ValueError:
            pass
    return min(0.75 * (2 ** attempt), 6.0)


def _response_usage(protocol, payload):
    if protocol == "gemini":
        return gemini_protocol.response_usage(payload)
    if protocol == "anthropic":
        return anthropic_protocol.response_usage(payload, {})
    raw = payload.get("usage")
    if not isinstance(raw, dict):
        return None
    details = raw.get("prompt_tokens_details")
    cached = raw.get("prompt_cache_hit_tokens")
    if cached is None and isinstance(details, dict):
        cached = details.get("cached_tokens")
    return normalize_usage(raw.get("prompt_tokens"), raw.get("completion_tokens"),
                           raw.get("total_tokens"), cache_read=cached)


class Model:
    def __init__(self, client: httpx.AsyncClient, base_url: str, name: str, token: str | None, *,
                 protocol: str = "chat", thinking: str | None = None, max_output_tokens: int | None = None,
                 reasoning: Reasoning | None = None, effort: str | None = None,
                 provider_id: str | None = None, service_tier: str | None = None):
        base_url = normalize_loopback_url(base_url.strip()).rstrip("/")
        url = urlsplit(base_url)
        self.loopback = url.hostname in {"127.0.0.1", "::1", "localhost"}
        valid_scheme = url.scheme == "https" or (url.scheme == "http" and self.loopback)
        if not valid_scheme or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("Provide an HTTPS model base URL or a local loopback HTTP base URL")
        name = name.strip()
        if not name:
            raise ValueError("Provide a model name")
        if protocol not in {"chat", "anthropic", "gemini"}:
            raise ValueError("Unsupported model protocol")
        if thinking not in {None, "enabled", "disabled"} or (thinking is not None and protocol != "chat"):
            raise ValueError("Thinking mode is only configurable for supported Chat Completions models")
        if max_output_tokens is not None and (type(max_output_tokens) is not int or max_output_tokens < 1):
            raise ValueError("The output token limit must be a positive integer")

        self.client = client
        self.name = name
        self.protocol = protocol
        self.thinking = thinking
        self.provider_id = provider_id or _infer_provider_id(protocol, url.hostname)
        self.service_tier = service_tier if service_tier in ("default", "priority") else None
        self.context_window = default_context_window(name, self.provider_id)
        self._secrets_to_scrub: tuple[str, ...] = (token.strip(),) if isinstance(token, str) and token.strip() else ()
        self.moonshot = protocol == "chat" and url.hostname in {"api.moonshot.cn", "api.moonshot.ai"}
        self.openai_chat = protocol == "chat" and url.hostname == "api.openai.com"
        self.deepseek_api = protocol == "chat" and bool(
            url.hostname and (url.hostname == "api.deepseek.com" or url.hostname.endswith(".deepseek.com"))
        )
        self.supports_vision = supports_vision(protocol, url.hostname, name)
        self.deepseek = protocol == "chat" and (self.deepseek_api or is_deepseek_model(self.provider_id, name))
        self.deepseek_reasoner = self.deepseek and is_deepseek_reasoner_model(name)
        if protocol == "gemini" and reasoning is None:
            from .reasoning import capabilities
            reasoning = capabilities("google", name)
        self.effort = (effort or "").strip()
        self.reasoning_fields = {}
        if reasoning:
            level = reasoning.choose(effort)
            self.effort = level
            if reasoning.style == "deepseek":
                self.thinking = "disabled" if level == "off" else "enabled"
        if self.deepseek and self.thinking is None:
            self.thinking = "enabled" if self.deepseek_reasoner else "disabled"
        reasoner = self.deepseek_reasoner or self.thinking == "enabled" or (
            (self.openai_chat or protocol == "gemini") and reasoning is not None and self.effort != "off"
        )
        self.max_output_tokens = max_output_tokens or (32768 if reasoner else 8192)
        if reasoning:
            self.reasoning_fields = reasoning.request_fields(self.effort, self.max_output_tokens)
        if protocol == "gemini":
            self.reasoning_fields.setdefault("generationConfig", {})["maxOutputTokens"] = self.max_output_tokens
        if self.deepseek:
            self.reasoning_fields.pop("reasoning_effort", None)
        self.headers = {"Accept": "text/event-stream"}
        self.query: dict[str, str] = {}
        if protocol == "anthropic":
            suffix = "/messages" if base_url.endswith("/v1") else "/v1/messages"
            self.url = base_url if base_url.endswith("/messages") else base_url + suffix
            self.headers["anthropic-version"] = "2023-06-01"
            if token:
                self.headers["x-api-key"] = token
        elif protocol == "gemini":
            model_id = name.removeprefix("models/")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", model_id):
                raise ValueError("Provide a Gemini model ID, optionally starting with models/")
            base = base_url if re.search(r"/v1(?:beta|alpha)?$", base_url) else base_url + "/v1beta"
            self.url = f"{base}/models/{model_id}:streamGenerateContent"
            self.query["alt"] = "sse"
            if token:
                self.headers["x-goog-api-key"] = token
        else:
            self.url = base_url if base_url.endswith("/chat/completions") else base_url + "/chat/completions"
            if token:
                self.headers["Authorization"] = f"Bearer {token}"
        key_fingerprint = sha256((token or "").encode()).hexdigest()
        self._scope = (self.provider_id, self.protocol, self.url, self.name, key_fingerprint)

    @property
    def replay_scope(self) -> tuple[str, ...]:
        return self._scope

    async def complete(self, messages: list[dict], tools: list[dict], emit: EmitText, *,
                       replay: Replay | None = None, on_thought: EmitText | None = None) -> ModelTurn:
        replay = replay if replay is not None else {}
        has_images = any(isinstance(msg, dict) and bool(msg.get("_images")) for msg in messages)
        include_images = self.supports_vision and self.replay_scope not in _VISION_UNSUPPORTED_SCOPES
        vision_retried = False
        chat_messages = messages
        transient_retries = 0
        max_transient_retries = 2
        attempts: list[dict[str, object]] = []
        next_retry_reason: str | None = None
        while True:
            attempt_id = str(uuid4())
            attempt_entry: dict[str, object] = {
                "attempt_id": attempt_id,
                "attempt_index": len(attempts),
                "retry_reason": next_retry_reason,
                "include_images": include_images,
                "status_code": None,
            }
            attempts.append(attempt_entry)
            next_retry_reason = None
            try:
                secrets_to_scrub = self._secrets_to_scrub
                if self.protocol == "anthropic":
                    payload = anthropic_protocol.request(
                        self.name, messages, tools, replay, self.max_output_tokens, include_images=include_images,
                    )
                    decode = lambda s, e, on_thought=None: anthropic_protocol.read_stream(
                        s, e, on_thought=on_thought, secrets_to_scrub=self._secrets_to_scrub, provider_id=self.provider_id,
                    )
                elif self.protocol == "gemini":
                    payload = gemini_protocol.request(messages, tools, replay, include_images=include_images, scope=self.replay_scope[:4])
                    decode = lambda s, e, on_thought=None: gemini_protocol.read_stream(
                        s, e, on_thought=on_thought, secrets_to_scrub=self._secrets_to_scrub, provider_id=self.provider_id,
                    )
                else:
                    payload = self._chat_payload(
                        chat_messages, tools, replay, include_images=include_images, reasoning_fields=self.reasoning_fields,
                    )
                    if self.deepseek:
                        secrets_to_scrub += tuple(
                            row["reasoning_content"] for row in payload["messages"] if "reasoning_content" in row
                        )
                    decode = lambda s, e, on_thought=None: self._chat_stream(
                        s, e, on_thought=on_thought, secrets_to_scrub=secrets_to_scrub,
                    )
                if self.protocol != "chat":
                    payload.update(self.reasoning_fields)
                async with AsyncExitStack() as stack:
                    client = self.client
                    if self.loopback:
                        client = await stack.enter_async_context(httpx.AsyncClient(
                            timeout=self.client.timeout, trust_env=False, follow_redirects=False,
                        ))
                    note_attempt(attempt_entry)
                    response = await stack.enter_async_context(client.stream(
                        "POST", self.url, params=self.query, headers=self.headers, json=payload, follow_redirects=False,
                    ))
                    if response.is_error:
                        attempt_entry["status_code"] = response.status_code
                        body = await response.aread()
                        note_usage(_response_usage(self.protocol, error_payload(body)))
                        info = extract_http_error_info(
                            body,
                            content_type=response.headers.get("content-type", ""),
                            secrets_to_scrub=secrets_to_scrub,
                        )
                        detail = format_http_error_detail(info)
                        if response.status_code == 400 and "service_tier" in payload and b"service_tier" in body.lower():
                            self.service_tier = None
                            next_retry_reason = "transport_retry"
                            continue
                        if classify_http_error_reason(response.status_code, info) == "credits_exhausted":
                            raise _model_http_error(response.status_code, info, provider_id=self.provider_id)
                        if (
                            response.status_code == 400
                            and self.deepseek
                            and "tools" in payload
                            and payload.get("thinking", {}).get("type") == "enabled"
                            and chat_messages is messages
                        ):
                            error_text = detail.lower()
                            if "reasoning_content" in error_text and ("missing" in error_text or "passed back" in error_text):
                                # A rejected request has produced no new model output or tool calls.
                                chat_messages = _deepseek_legacy_history(messages, replay)
                                if chat_messages is not messages:
                                    next_retry_reason = "transport_retry"
                                    continue
                        if (
                            response.status_code == 400
                            and has_images
                            and include_images
                            and not vision_retried
                            and _is_vision_incompatibility_error(detail)
                        ):
                            _VISION_UNSUPPORTED_SCOPES.add(self.replay_scope)
                            include_images = False
                            vision_retried = True
                            next_retry_reason = "image_fallback_retry"
                            continue
                        if (
                            response.status_code in _RETRYABLE_STATUS_CODES
                            and transient_retries < max_transient_retries
                        ):
                            delay = _retry_delay_seconds(response, transient_retries)
                            transient_retries += 1
                            next_retry_reason = "transport_retry"
                            await asyncio.sleep(delay)
                            continue
                        raise _model_http_error(
                            response.status_code,
                            info,
                            provider_id=self.provider_id,
                            transport="api_key",
                        )
                    attempt_entry["status_code"] = response.status_code
                    turn = await decode(events(response.aiter_lines()), emit, on_thought=on_thought)
                    turn.attempts = attempts
                    return turn
            except ModelError:
                raise
            except httpx.TimeoutException:
                raise ModelError("Model request timed out while waiting for a response",
                                 data={"reason": "stream_timeout"}) from None
            except httpx.ConnectError:
                raise ModelError("Could not connect to the model endpoint (check network or proxy settings)") from None
            except httpx.HTTPStatusError as error:
                info = extract_http_error_info(
                    error.response.content,
                    content_type=error.response.headers.get("content-type", ""),
                    secrets_to_scrub=secrets_to_scrub,
                )
                raise _model_http_error(
                    error.response.status_code,
                    info,
                    provider_id=self.provider_id,
                    transport="api_key",
                ) from None
            except (httpx.ReadError, httpx.RemoteProtocolError):
                raise ModelError("The model stream disconnected", data={"reason": "stream_disconnected"}) from None
            except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError, IndexError):
                raise ModelError("The model stream failed or contained malformed data") from None

    @staticmethod
    def _openai_image_blocks(message: dict) -> list[dict]:
        blocks: list[dict] = []
        for image in message.get("_images") or ():
            if isinstance(image, dict) and isinstance(image.get("data"), str) and isinstance(image.get("mimeType"), str):
                blocks.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:{image['mimeType']};base64,{image['data']}"},
                })
        return blocks

    def _chat_payload(self, messages: list[dict], tools: list[dict], replay: Replay, *,
                      include_images: bool = True, reasoning_fields: dict | None = None) -> dict:
        payload = {"model": self.name, "messages": [], "stream": True}
        if self.protocol == "chat" and self.provider_id == "openai" and self.service_tier == "priority":
            payload["service_tier"] = "priority"
        if self.openai_chat:
            payload["stream_options"] = {"include_usage": True}
            payload["max_completion_tokens"] = self.max_output_tokens
        else:
            payload["max_tokens"] = self.max_output_tokens
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        **item["function"],
                        "parameters": sanitize_tool_schema_for_provider(item["function"].get("parameters"), "chat"),
                    },
                }
                if isinstance(item, dict) and isinstance(item.get("function"), dict)
                else item
                for item in tools
            ]
        if self.thinking is not None:
            payload["thinking"] = {"type": self.thinking}
        if reasoning_fields:
            payload.update(reasoning_fields)
        payload["messages"] = self._prepare_chat_messages(
            messages, replay, include_images=include_images, has_tools="tools" in payload,
        )
        return payload

    def _prepare_chat_messages(self, messages: list[dict], replay: Replay, *,
                               include_images: bool, has_tools: bool) -> list[dict]:
        last_user = -1
        if self.deepseek and has_tools and self.thinking == "disabled":
            last_user = max((i for i, message in enumerate(messages) if message.get("role") == "user"), default=-1)
        context: list[dict] = []
        tool_names: dict[str, str] = {}
        pending_tool_images: list[dict] = []

        def flush_tool_images() -> None:
            if pending_tool_images:
                context.append({
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Attached image(s) from the preceding tool result:"},
                        *pending_tool_images,
                    ],
                })
                pending_tool_images.clear()

        for index, message in enumerate(messages):
            role = message.get("role")
            if role != "tool":
                flush_tool_images()
            raw_images = self._openai_image_blocks(message)
            clean = sanitize_message(message)
            if role == "assistant":
                if clean.get("tool_calls") and clean.get("content") is None:
                    clean = {**clean, "content": ""}
                reasoning = replay.get(id(message))
                if self.deepseek and has_tools and isinstance(reasoning, str):
                    # Some compatible endpoints still return reasoning with thinking disabled.
                    if self.thinking != "disabled" or (index > last_user and clean.get("tool_calls")):
                        clean = {**clean, "reasoning_content": reasoning}
                elif self.deepseek and not has_tools and clean.get("tool_calls"):
                    clean = {**clean, "reasoning_content": reasoning if isinstance(reasoning, str) else ""}
                elif self.moonshot and isinstance(reasoning, str) and self.thinking != "disabled":
                    clean = {**clean, "reasoning_content": reasoning}
                if self.moonshot:
                    tool_names.update({call["id"]: call["function"]["name"] for call in message.get("tool_calls", [])})
            elif role == "tool":
                if self.moonshot and (name := tool_names.get(message.get("tool_call_id"))):
                    clean = {**clean, "name": name}
                if raw_images:
                    if include_images:
                        pending_tool_images.extend(raw_images)
                    else:
                        note = "\n[Note: Current model endpoint is text-only and cannot view raw image pixels; rely on the returned file metadata/text or inform the user if visual inspection requires a vision-capable model.]"
                        clean = {**clean, "content": f"{clean.get('content') or ''}{note}"}
            elif role == "user" and raw_images:
                text = clean.get("content")
                if include_images:
                    parts: list[dict] = [{"type": "text", "text": text}] if isinstance(text, str) and text else []
                    parts.extend(raw_images)
                    clean = {**clean, "content": parts}
                elif isinstance(text, str):
                    clean = {**clean, "content": f"{text}\n[Note: Attached image omitted because the current model endpoint is text-only.]"}
            context.append(clean)
        flush_tool_images()
        return context

    async def _chat_stream(self, stream: AsyncIterator[str], emit: EmitText, *,
                           on_thought: EmitText | None = None,
                           secrets_to_scrub: tuple[str, ...] | None = None) -> ModelTurn:
        if secrets_to_scrub is None:
            secrets_to_scrub = self._secrets_to_scrub
        calls: dict[int, dict] = {}
        content: list[str] = []
        pending_emit = ""
        reasoning: list[str] = []
        saw_reasoning = False
        finish = None
        usage: dict[str, int] | None = None
        resolved_model: str | None = None
        last_call_index = 0
        async for event in stream:
            if event == "[DONE]":
                break
            chunk = json.loads(event)
            if isinstance(chunk, dict):
                chunk_model = chunk.get("model")
                if isinstance(chunk_model, str) and chunk_model.strip():
                    resolved_model = chunk_model.strip()
            if parsed := _response_usage("chat", chunk):
                usage = parsed
                note_usage(usage)
            if isinstance(chunk, dict) and chunk.get("error"):
                info = extract_http_error_info(json.dumps(chunk), secrets_to_scrub=secrets_to_scrub)
                detail = format_http_error_detail(info)
                reason = classify_http_error_reason(None, info)
                msg = f"The model stream returned an error: {detail}" if detail else "The model stream returned an error"
                raise ModelError(
                    msg,
                    data={
                        "reason": reason,
                        "errorCode": info.code or info.error_type or "stream_error",
                        "providerId": self.provider_id,
                        "transport": "api_key",
                        "detail": detail,
                    },
                )
            choices = chunk.get("choices")
            for choice in choices or []:
                if choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta")
                if not isinstance(delta, dict):
                    delta = choice.get("message") if isinstance(choice.get("message"), dict) else {}
                text = delta.get("content")
                if text:
                    if not isinstance(text, str):
                        raise ModelError("The model sent an unsupported content block")
                    content.append(text)
                    pending_emit += text
                    dsml_match = _DSML_MARKER_RE.search(pending_emit)
                    if dsml_match:
                        if dsml_match.start() > 0:
                            await emit(pending_emit[:dsml_match.start()])
                            pending_emit = pending_emit[dsml_match.start():]
                    else:
                        lt_pos = pending_emit.rfind("<")
                        if lt_pos >= 0 and len(pending_emit) - lt_pos <= 10 and re.fullmatch(r"<[｜|]*(?:D(?:S(?:M(?:L)?)?)?)?", pending_emit[lt_pos:]):
                            if lt_pos > 0:
                                await emit(pending_emit[:lt_pos])
                                pending_emit = pending_emit[lt_pos:]
                        else:
                            await emit(pending_emit)
                            pending_emit = ""
                thought = delta.get("reasoning_content")
                if thought is None:
                    thought = delta.get("reasoning")
                if isinstance(thought, str):
                    if "reasoning_content" in delta or self.deepseek or self.thinking == "enabled" or self.moonshot:
                        saw_reasoning = True
                        reasoning.append(thought)
                    if thought and not text and on_thought is not None:
                        await on_thought(thought)
                for item in delta.get("tool_calls") or []:
                    if not isinstance(item, dict):
                        raise ModelError("The model sent an unsupported tool call")
                    item_type = item.get("type")
                    if item_type not in (None, "", "function"):
                        raise ModelError("The model sent an unsupported tool call")
                    raw_index = item.get("index")
                    incoming_id = item.get("id") if isinstance(item.get("id"), str) else ""
                    if raw_index is None:
                        matched_idx = None
                        if incoming_id:
                            for existing_idx, existing_call in calls.items():
                                if existing_call["id"] == incoming_id:
                                    matched_idx = existing_idx
                                    break
                        if matched_idx is not None:
                            index = matched_idx
                        elif incoming_id and calls and calls.get(last_call_index, {}).get("id"):
                            index = max(calls) + 1
                        else:
                            index = last_call_index if calls else 0
                    else:
                        if type(raw_index) is not int or raw_index < 0:
                            raise ModelError("The model sent an unsupported tool call")
                        index = raw_index
                    last_call_index = index
                    call = calls.setdefault(index, {
                        "id": "", "type": "function", "function": {"name": "", "arguments": ""},
                    })
                    if incoming_id:
                        if not call["id"]:
                            call["id"] = incoming_id
                        elif incoming_id == call["id"]:
                            pass
                        elif incoming_id.startswith(call["id"]):
                            call["id"] = incoming_id
                        elif not call["id"].endswith(incoming_id):
                            call["id"] += incoming_id
                    function = item.get("function") or {}
                    incoming_name = function.get("name") if isinstance(function.get("name"), str) else ""
                    if incoming_name:
                        if not call["function"]["name"]:
                            call["function"]["name"] = incoming_name
                        elif incoming_name == call["function"]["name"]:
                            pass
                        elif incoming_name.startswith(call["function"]["name"]):
                            call["function"]["name"] = incoming_name
                        else:
                            call["function"]["name"] += incoming_name
                    raw_args = function.get("arguments")
                    if isinstance(raw_args, dict):
                        call["function"]["arguments"] = json.dumps(raw_args, ensure_ascii=False)
                    elif isinstance(raw_args, str) and raw_args:
                        call["function"]["arguments"] += raw_args
                finish = choice.get("finish_reason") or finish
        if finish == "function_call":
            finish = "tool_calls"
        if finish not in {"stop", "length", "tool_calls", "content_filter"}:
            raise ModelError("The model stream ended without a complete response")
        ordered_calls = [calls[index] for index in sorted(calls)]
        full_text = "".join(content)
        if not ordered_calls and finish in {"stop", "tool_calls"}:
            cleaned_text, dsml_calls = _extract_dsml_tool_calls(full_text)
            if dsml_calls:
                ordered_calls = dsml_calls
                finish = "tool_calls"
                full_text = cleaned_text
                pending_emit = ""
                if not saw_reasoning and self.thinking == "enabled":
                    saw_reasoning = True
        truncated_tool_call = finish == "length" and bool(ordered_calls or _DSML_MARKER_RE.search(full_text))
        if truncated_tool_call and (marker := _DSML_MARKER_RE.search(full_text)):
            full_text = full_text[:marker.start()].rstrip()
            pending_emit = ""
        if pending_emit:
            await emit(pending_emit)
        if ordered_calls and finish == "stop":
            finish = "tool_calls"
        if finish == "tool_calls":
            if not ordered_calls:
                raise ModelError("The model supplied missing or duplicate tool call IDs")
            seen_ids: set[str] = set()
            for idx, call in enumerate(ordered_calls):
                if not call["function"]["name"]:
                    raise ModelError("The model sent an incomplete tool call")
                cid = call["id"].strip()
                if not cid:
                    cid = f"call_{idx}_{uuid4().hex[:10]}"
                elif cid in seen_ids:
                    cid = f"{cid}_{idx}_{uuid4().hex[:6]}"
                seen_ids.add(cid)
                call["id"] = cid
                if not call["function"]["arguments"].strip():
                    call["function"]["arguments"] = "{}"
        elif ordered_calls:
            if finish != "length":
                raise ModelError("The model ended a tool call with an inconsistent finish reason")
            ordered_calls = []
        private = "".join(reasoning) if saw_reasoning else None
        feedback = None
        if truncated_tool_call:
            feedback = (
                "上一条工具调用达到输出长度上限，参数不完整且未执行。请缩短参数并只调用一个工具。"
                "现成算例使用 import_solver_case，从 CAD 组装使用 compose_solver_case。"
            )
        return ModelTurn(
            full_text,
            ordered_calls,
            finish,
            replay=private,
            usage=usage,
            truncation_feedback=feedback,
            resolved_model=resolved_model,
        )

    async def summarize_title(self, user_text: str) -> str | None:
        is_mock = isinstance(getattr(self.client, "_transport", None), httpx.MockTransport)
        if is_mock and not getattr(self, "allow_mock_title_summary", False):
            return None
        if (
            self.loopback
            and not is_mock
            and urlsplit(self.url).port != 11434
            and not getattr(self, "allow_loopback_title_summary", False)
        ):
            return None
        from .title_summarizer import TITLE_SYSTEM_PROMPT, sanitize_llm_title

        snippet = (user_text or "").strip()
        if not snippet:
            return None
        from .context_compiler import compile_context
        messages = compile_context(profile="title", title=[
            {"role": "system", "content": TITLE_SYSTEM_PROMPT},
            {"role": "user", "content": snippet},
        ])
        if self.protocol == "anthropic":
            payload = anthropic_protocol.request(
                self.name, messages, [], {}, min(self.max_output_tokens or 96, 96), include_images=False
            )
            decode = anthropic_protocol.read_stream
        elif self.protocol == "gemini":
            payload = gemini_protocol.request(messages, [], {}, include_images=False)
            decode = gemini_protocol.read_stream
        else:
            payload = self._chat_payload(messages, [], {}, include_images=False)
            payload.pop("service_tier", None)
            if self.deepseek_api:
                payload["thinking"] = {"type": "disabled"}
                payload["max_tokens"] = 64
            decode = self._chat_stream

        async def _noop(_chunk: str) -> None:
            return None

        try:
            async with asyncio.timeout(12.0):
                async with AsyncExitStack() as stack:
                    client = self.client
                    if self.loopback and not is_mock:
                        client = await stack.enter_async_context(httpx.AsyncClient(
                            timeout=httpx.Timeout(12.0), trust_env=False, follow_redirects=False,
                        ))
                    note_attempt({"attempt_id": str(uuid4())})
                    response = await stack.enter_async_context(client.stream(
                        "POST", self.url, params=self.query, headers=self.headers, json=payload, follow_redirects=False,
                    ))
                    if response.is_error:
                        await response.aread()
                        return None
                    turn = await decode(events(response.aiter_lines()), _noop, on_thought=None)
            self._last_title_usage = getattr(turn, "usage", None)
            self._last_title_segments = measure_request_segments(messages[:1], [], messages[1:])
            return sanitize_llm_title(turn.content)
        except Exception:
            return None
