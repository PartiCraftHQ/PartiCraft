"""Gemini streamGenerateContent conversion with tool response IDs and signatures."""

from collections.abc import AsyncIterator
import json
from uuid import uuid4

from .telemetry import note_usage
from .media import classify_http_error_reason, extract_http_error_info, format_http_error_detail
from .model_protocol import (
    EmitText,
    ModelError,
    ModelTurn,
    Replay,
    function_call,
    normalize_usage,
    object_args,
    object_result,
    push_content,
    sanitize_tool_schema_for_provider,
)


LOCAL_CALL_PREFIX = "particraft-gemini-"


def _inline_image_parts(message: dict) -> list[dict]:
    parts: list[dict] = []
    for image in message.get("_images") or ():
        if isinstance(image, dict) and isinstance(image.get("data"), str) and isinstance(image.get("mimeType"), str):
            parts.append({"inlineData": {"mimeType": image["mimeType"], "data": image["data"]}})
    return parts


def request(messages: list[dict], tools: list[dict], replay: Replay, *, include_images: bool = True, scope=None) -> dict:
    if not tools:
        from .context_compiler import flatten_tool_history_for_no_tools
        messages = flatten_tool_history_for_no_tools(messages)
    responses = {}
    attachments = []
    # Commit a tool exchange only once the entire response batch is available.
    pending_parts = []
    contents: list[dict] = []
    instructions = []
    pending_calls: dict[str, tuple[str, str | None]] = {}
    for message in messages:
        role = message["role"]
        content = message.get("content")
        images = _inline_image_parts(message) if include_images else []
        if role in {"system", "developer"}:
            if content:
                instructions.append({"text": content})
        elif role == "tool":
            tool_call_id = message.get("tool_call_id")
            pending = pending_calls.get(tool_call_id)
            if pending is None:
                continue
            name, identifier = pending
            block = {"name": name, "response": object_result(content)}
            if identifier is not None:
                block["id"] = identifier
            responses[tool_call_id] = {"functionResponse": block}
            attachments.extend(images)
            if len(responses) == len(pending_calls):
                push_content(contents, "model", "parts", pending_parts)
                contents.append({"role": "user", "parts": [responses[k] for k in pending_calls]})
                if attachments:
                    contents.append({"role": "user", "parts": attachments})
                responses, attachments = {}, []
                pending_calls.clear()
        elif role == "user":
            user_parts = ([{"text": content}] if content else []) + images
            if pending_calls:
                attachments.extend(user_parts)
            elif user_parts:
                push_content(contents, "user", "parts", user_parts)
        elif role == "assistant":
            if pending_calls:
                # A truncated previous batch has no complete replayable exchange.
                pending_calls.clear()
                responses, attachments = {}, []
            parts = [{"text": content}] if content else []
            for call in message.get("tool_calls", []):
                function = call["function"]
                identifier = None if call["id"].startswith(LOCAL_CALL_PREFIX) else call["id"]
                pending_calls[call["id"]] = (function["name"], identifier)
                raw_args = function["arguments"]
                try:
                    parsed_args = object_args(raw_args)
                except (ModelError, ValueError, TypeError):
                    parsed_args = {"_raw_arguments": raw_args}
                block = {"name": function["name"], "args": parsed_args}
                if identifier is not None:
                    block["id"] = identifier
                parts.append({"functionCall": block})
            if tools:
                saved = message.get("_gemini_parts") if scope is None or message.get("_gemini_scope") == list(scope) else None
                parts = saved or replay.get(id(message), parts)
            if pending_calls:
                pending_parts = list(parts)
            elif parts:
                push_content(contents, "model", "parts", list(parts))
        else:
            raise ModelError("The Gemini conversation contains an unsupported role")
    if pending_calls and attachments:
        push_content(contents, "user", "parts", attachments)
    payload = {"contents": contents}
    if instructions:
        payload["systemInstruction"] = {"parts": instructions}
    if tools:
        payload["tools"] = [{"functionDeclarations": [
            {
                "name": tool["name"],
                "description": tool["description"],
                "parametersJsonSchema": sanitize_tool_schema_for_provider(tool["parameters"], "gemini"),
            }
            for tool in (item["function"] for item in tools)
        ]}]
    return payload


def response_usage(payload):
    if isinstance(meta := payload.get("usageMetadata"), dict):
        candidates = meta.get("candidatesTokenCount")
        thoughts = meta.get("thoughtsTokenCount")
        output_tokens = None
        if any(type(v) is int and v >= 0 for v in (candidates, thoughts)):
            output_tokens = sum(v for v in (candidates, thoughts) if type(v) is int and v >= 0)
        return normalize_usage(
            meta.get("promptTokenCount"),
            output_tokens,
            meta.get("totalTokenCount"),
            cache_read=meta.get("cachedContentTokenCount"),
        )
    return None


async def read_stream(
    stream: AsyncIterator[str],
    emit: EmitText,
    *,
    on_thought: EmitText | None = None,
    secrets_to_scrub: tuple[str, ...] = (),
    provider_id: str = "google",
) -> ModelTurn:
    parts: list[dict] = []
    content: list[str] = []
    calls = []
    finish = None
    finish_message = ""
    malformed = False
    blocked = False
    usage: dict[str, int] | None = None
    resolved_model: str | None = None
    async for event in stream:
        if event == "[DONE]":
            break
        payload = json.loads(event)
        if parsed := response_usage(payload):
            usage = parsed
            note_usage(usage)
        if payload.get("error"):
            raw_err = payload.get("error")
            raw_status = raw_err.get("code") if isinstance(raw_err, dict) else None
            status_code = raw_status if type(raw_status) is int else None
            info = extract_http_error_info(json.dumps(payload), secrets_to_scrub=secrets_to_scrub)
            detail = format_http_error_detail(info)
            reason = classify_http_error_reason(status_code, info)
            msg = f"The Gemini model stream returned an error: {detail}" if detail else "The Gemini model stream returned an error"
            err_data: dict[str, object] = {
                "reason": reason,
                "errorCode": info.code or info.status or "stream_error",
                "providerId": provider_id,
                "transport": "api_key",
                "detail": detail,
            }
            if status_code is not None:
                err_data["statusCode"] = status_code
            raise ModelError(msg, data=err_data)
        raw_model_version = payload.get("modelVersion")
        if isinstance(raw_model_version, str) and raw_model_version.strip():
            resolved_model = raw_model_version.strip()
        if payload.get("promptFeedback", {}).get("blockReason") not in {None, "BLOCK_REASON_UNSPECIFIED"}:
            blocked = True
        for candidate in payload.get("candidates", []):
            if candidate.get("index", 0) != 0:
                continue
            finish = candidate.get("finishReason") or finish
            finish_message = candidate.get("finishMessage") or finish_message
            for part in (candidate.get("content") or {}).get("parts") or []:
                parts.append(part)
                if "functionCall" in part:
                    call = part["functionCall"]
                    if not isinstance(call, dict) or not call.get("name") or not isinstance(call.get("args", {}), dict):
                        malformed = True
                        continue
                    arguments = call.get("args", {})
                    identifier = call.get("id") or f"{LOCAL_CALL_PREFIX}{uuid4()}"
                    calls.append(function_call(identifier, call["name"], arguments))
                elif part.get("thought") and (thought := part.get("text")):
                    if isinstance(thought, str) and on_thought is not None:
                        await on_thought(thought)
                elif not part.get("thought") and (text := part.get("text")):
                    if not isinstance(text, str):
                        raise ModelError("The Gemini stream sent a malformed text part")
                    content.append(text)
                    await emit(text)
    if blocked or finish in {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY"}:
        return ModelTurn("".join(content), [], "content_filter", usage=usage, resolved_model=resolved_model)
    if finish == "MAX_TOKENS":
        return ModelTurn("".join(content), [], "length", usage=usage, resolved_model=resolved_model,
                         truncation_feedback="输出达到上限，请继续未完成的答复或重新发出完整工具调用。")
    if malformed or finish in {"MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL"}:
        detail = str(finish_message)
        for secret in secrets_to_scrub:
            if secret:
                detail = detail.replace(secret, "***")
        return ModelTurn("".join(content), [], "tool_format", usage=usage, resolved_model=resolved_model,
                         truncation_feedback=f"{finish}: {detail} 请修正工具名和 JSON 参数，或直接答复。")
    if finish != "STOP":
        raise ModelError("The Gemini stream ended without a complete supported response")
    if len({call["id"] for call in calls}) != len(calls):
        raise ModelError("The Gemini stream supplied duplicate tool call IDs")
    return ModelTurn("".join(content), calls, "tool_calls" if calls else "stop",
                     replay=parts if calls or any("thoughtSignature" in part for part in parts) else None,
                     usage=usage,
                     resolved_model=resolved_model)
