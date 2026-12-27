"""Anthropic Messages request conversion and complete streamed tool calls."""

from collections.abc import AsyncIterator
import json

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


def _image_blocks(message: dict) -> list[dict]:
    blocks: list[dict] = []
    for image in message.get("_images") or ():
        if isinstance(image, dict) and isinstance(image.get("data"), str) and isinstance(image.get("mimeType"), str):
            blocks.append({
                "type": "image",
                "source": {"type": "base64", "media_type": image["mimeType"], "data": image["data"]},
            })
    return blocks


def request(
    name: str,
    messages: list[dict],
    tools: list[dict],
    replay: Replay,
    max_tokens: int,
    *,
    include_images: bool = True,
) -> dict:
    turns: list[dict] = []
    instructions = []
    has_tools = bool(tools)
    folded_anchor: tuple[int, int] | None = None
    for message in messages:
        role = message["role"]
        content = message.get("content")
        images = _image_blocks(message) if include_images else []
        if role in {"system", "developer"}:
            if content:
                instructions.append(content)
            continue
        if role == "tool":
            if not has_tools:
                # Anthropic rejects tool_result blocks when tools=[] is sent.
                text_parts = []
                if content:
                    text_parts.append({"type": "text", "text": f"[Tool result]: {content}"})
                if images:
                    text_parts.extend(images)
                if text_parts:
                    push_content(turns, "user", "content", text_parts)
                continue
            result = object_result(content)
            if images:
                tool_content: str | list[dict] = ([{"type": "text", "text": content}] if content else []) + images
            else:
                tool_content = content
            block = {"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": tool_content}
            if result.get("isError") is True or result.get("outcome") in {"unknown", "not_dispatched"}:
                block["is_error"] = True
            push_content(turns, "user", "content", [block])
            continue
        if role not in {"user", "assistant"}:
            raise ModelError("The Anthropic conversation contains an unsupported role")
        prior = replay.get(id(message)) if (role == "assistant" and has_tools) else None
        if prior is not None:
            blocks = prior
        else:
            blocks = [{"type": "text", "text": content}] if content else []
            if role == "user" and images:
                blocks.extend(images)
            tool_calls = message.get("tool_calls") or []
            if tool_calls:
                if has_tools:
                    for call in tool_calls:
                        function = call["function"]
                        raw_args = function["arguments"]
                        try:
                            parsed_input = object_args(raw_args)
                        except (ModelError, ValueError, TypeError):
                            parsed_input = {"_raw_arguments": raw_args}
                        blocks.append({"type": "tool_use", "id": call["id"], "name": function["name"],
                                       "input": parsed_input})
                else:
                    summary = ", ".join(
                        f"{call['function']['name']}({call['function'].get('arguments', '')[:160]})"
                        for call in tool_calls
                        if isinstance(call, dict) and isinstance(call.get("function"), dict)
                    )
                    if summary:
                        blocks.append({"type": "text", "text": f"[Executed tools: {summary}]"})
        push_content(turns, role, "content", blocks.copy())
        if role == "user" and message.get("_segment") == "folded" and turns and turns[-1]["content"]:
            folded_anchor = (len(turns) - 1, len(turns[-1]["content"]) - 1)
    # Place ephemeral prompt cache breakpoints (max 4 total across system, tools, and messages),
    # prioritizing stable prefix anchors: system, tools, and the segment-3 folded history tail.
    cache_breakpoints = 0
    payload = {"model": name, "messages": turns, "max_tokens": max_tokens, "stream": True}
    if instructions:
        system_text = "\n\n".join(instructions)
        if len(system_text) >= 1500:
            payload["system"] = [{
                "type": "text",
                "text": system_text,
                "cache_control": {"type": "ephemeral"},
            }]
            cache_breakpoints += 1
        else:
            payload["system"] = system_text
    if tools:
        anthropic_tools = [
            {
                "name": tool["name"],
                "description": tool["description"],
                "input_schema": sanitize_tool_schema_for_provider(tool["parameters"], "anthropic"),
            }
            for tool in (item["function"] for item in tools)
        ]
        if len(anthropic_tools) >= 3 and cache_breakpoints < 4:
            anthropic_tools[-1]["cache_control"] = {"type": "ephemeral"}
            cache_breakpoints += 1
        payload["tools"] = anthropic_tools
    if folded_anchor is not None and cache_breakpoints < 4:
        t_idx, b_idx = folded_anchor
        anchor_block = turns[t_idx]["content"][b_idx]
        if isinstance(anchor_block, dict) and anchor_block.get("type") == "text":
            turns[t_idx]["content"][b_idx] = {**anchor_block, "cache_control": {"type": "ephemeral"}}
            cache_breakpoints += 1
    if len(turns) >= 4 and cache_breakpoints < 4:
        for turn_idx in range(len(turns) - 2, -1, -1):
            turn = turns[turn_idx]
            if turn.get("role") == "user" and turn.get("content"):
                last_idx = len(turn["content"]) - 1
                last_block = turn["content"][last_idx]
                if (isinstance(last_block, dict)
                        and last_block.get("type") in {"text", "tool_result"}
                        and "cache_control" not in last_block):
                    turn["content"][last_idx] = {**last_block, "cache_control": {"type": "ephemeral"}}
                    cache_breakpoints += 1
                break
    return payload


def response_usage(source, counts):
    if isinstance(source, dict) and isinstance(raw := source.get("usage"), dict):
        # Anthropic message_delta contains cumulative output, not an increment.
        for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            if type(value := raw.get(key)) is int and value >= 0:
                counts[key] = value
        inputs = [v for k, v in counts.items() if k != "output_tokens"]
        return normalize_usage(
            sum(inputs) if inputs else None, counts.get("output_tokens"),
            cache_read=counts.get("cache_read_input_tokens"),
            cache_write=counts.get("cache_creation_input_tokens"),
        )
    return None


async def read_stream(
    stream: AsyncIterator[str],
    emit: EmitText,
    *,
    on_thought: EmitText | None = None,
    secrets_to_scrub: tuple[str, ...] = (),
    provider_id: str = "anthropic",
) -> ModelTurn:
    blocks: dict[int, dict] = {}
    active: dict[int, list[str]] = {}
    content: list[str] = []
    finish = None
    finished = False
    started = False
    counts = {}
    usage = None
    resolved_model: str | None = None
    async for event in stream:
        payload = json.loads(event)
        kind = payload["type"]
        source = payload.get("message") if kind == "message_start" else payload
        if parsed := response_usage(source, counts):
            usage = parsed
            note_usage(usage)
        if kind == "error":
            info = extract_http_error_info(json.dumps(payload), secrets_to_scrub=secrets_to_scrub)
            detail = format_http_error_detail(info)
            reason = classify_http_error_reason(None, info)
            msg = f"The Anthropic model stream returned an error: {detail}" if detail else "The Anthropic model stream returned an error"
            raise ModelError(
                msg,
                data={
                    "reason": reason,
                    "errorCode": info.code or info.error_type or "stream_error",
                    "providerId": provider_id,
                    "transport": "api_key",
                    "detail": detail,
                },
            )
        if kind == "message_start":
            if started:
                raise ModelError("The Anthropic stream started a second message")
            started = True
            message = payload.get("message")
            if isinstance(message, dict):
                raw_model = message.get("model")
                if isinstance(raw_model, str) and raw_model.strip():
                    resolved_model = raw_model.strip()
        if kind == "message_delta":
            finish = payload["delta"].get("stop_reason") or finish
        elif kind == "message_stop":
            finished = True
            break
        elif kind == "content_block_start":
            index = payload["index"]
            if not started or type(index) is not int or index < 0 or index in blocks:
                raise ModelError("The Anthropic stream sent an invalid content block index")
            block = payload["content_block"].copy()
            blocks[index] = block
            active[index] = []
            if block.get("type") == "text" and (text := block.get("text")):
                content.append(text)
                await emit(text)
            elif block.get("type") == "thinking" and (thought := block.get("thinking")) and on_thought is not None:
                await on_thought(thought)
        elif kind == "content_block_delta":
            index, delta = payload["index"], payload["delta"]
            block = blocks[index]
            if index not in active:
                raise ModelError("The Anthropic stream updated a closed content block")
            delta_type = delta["type"]
            if delta_type == "text_delta" and block.get("type") == "text":
                text = delta["text"]
                block["text"] = block.get("text", "") + text
                if text:
                    content.append(text)
                    await emit(text)
            elif delta_type == "input_json_delta" and block.get("type") == "tool_use":
                active[index].append(delta["partial_json"])
            elif delta_type == "thinking_delta" and block.get("type") == "thinking":
                thought = delta["thinking"]
                block["thinking"] = block.get("thinking", "") + thought
                if thought and on_thought is not None:
                    await on_thought(thought)
            elif delta_type == "signature_delta" and block.get("type") == "thinking":
                block["signature"] = block.get("signature", "") + delta["signature"]
        elif kind == "content_block_stop":
            index = payload["index"]
            fragments = "".join(active.pop(index))
            if fragments and fragments.strip():
                blocks[index]["input"] = fragments
    stop_reasons = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length",
                    "model_context_window_exceeded": "length", "refusal": "content_filter", "tool_use": "tool_calls"}
    if not started or not finished or active or finish not in stop_reasons:
        raise ModelError("The Anthropic stream ended without a complete response")
    native_blocks = [blocks[index] for index in sorted(blocks)]
    calls = []
    if finish == "tool_use":
        for block in native_blocks:
            if block.get("type") != "tool_use":
                continue
            arguments = block["input"]
            if isinstance(arguments, str):
                arguments = object_args(arguments)
            if not isinstance(arguments, dict):
                raise ModelError("The Anthropic stream sent malformed tool arguments")
            block["input"] = arguments
            calls.append(function_call(block["id"], block["name"], arguments))
        if not calls or len({call["id"] for call in calls}) != len(calls):
            raise ModelError("The Anthropic stream supplied missing or duplicate tool calls")
    return ModelTurn(
        "".join(content),
        calls,
        stop_reasons[finish],
        replay=native_blocks if calls else None,
        usage=usage,
        resolved_model=resolved_model,
    )
