"""Bounded, read-only tool turns for the existing SBP task runtime."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
from typing import Protocol

from .host import ProtocolError

MAX_TURNS = 5
MAX_CALLS = 8
MAX_ARGUMENT_BYTES = 256
MAX_TOOL_RESULT_BYTES = 2048
MAX_RESULT_BYTES = 8192
RUN_SECONDS = 60

TOOL_CATEGORIES = {"read_knowledge": "knowledge", "read_events": "events"}


class ToolProvider(Protocol):
    async def generate_tools(self, messages: list[dict], tools: list[dict]) -> dict: ...


@dataclass(frozen=True)
class ToolRoute:
    provider: ToolProvider
    permissions: frozenset[str]


class TransientToolProviderError(Exception):
    def __init__(self, delay: float = 0.25):
        self.delay = delay


def _definition(name: str) -> dict:
    return {"type": "function", "function": {
        "name": name,
        "description": f"Read recent authorized agent {TOOL_CATEGORIES[name]}.",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer", "minimum": 1, "maximum": 5},
        }, "required": ["limit"], "additionalProperties": False},
    }}


def _bounded_context(context, category: str, limit: int) -> str:
    result = []
    recent = context[category]
    if category == "knowledge":
        recent = sorted(recent, key=lambda item: item["created_at"])
    for item in reversed(recent[-limit:]):
        candidate = json.dumps({"items": [*result, item]}, ensure_ascii=True)
        if len(candidate) > MAX_TOOL_RESULT_BYTES:
            break
        result.append(item)
    return json.dumps({"items": result})


async def run_tool_turns(route: ToolRoute, messages: list[dict], context, checkpoint) -> str:
    tools = [_definition(name) for name in sorted(route.permissions)]
    try:
        return await asyncio.wait_for(
            _run(route, messages, context, checkpoint, tools), timeout=RUN_SECONDS)
    except asyncio.TimeoutError:
        raise ProtocolError("model_failed", "Tool execution deadline exceeded", 502, True) from None


async def _run(route, messages, context, checkpoint, tools):
    attempts = calls = retries = output_bytes = 0
    seen_ids = set()
    while attempts < MAX_TURNS:
        attempts += 1
        checkpoint(attempts, calls, retries)
        try:
            message = await route.provider.generate_tools(messages, tools)
        except TransientToolProviderError as exc:
            if retries or not 0 <= exc.delay <= 2 or attempts == MAX_TURNS:
                raise ProtocolError("model_failed", "Tool provider is temporarily unavailable", 502, True) from None
            retries += 1
            checkpoint(attempts, calls, retries)
            await asyncio.sleep(exc.delay)
            continue

        text = message.get("content")
        if text is not None and (not isinstance(text, str) or len(text.encode("utf-8")) > MAX_RESULT_BYTES):
            raise ValueError("Invalid assistant content")
        requested = message.get("tool_calls", [])
        if not isinstance(requested, list):
            raise ValueError("Invalid tool calls")
        if not requested:
            if not text or not text.strip():
                raise ValueError("Missing final response")
            return text.strip()
        if calls + len(requested) > MAX_CALLS or attempts == MAX_TURNS:
            raise ProtocolError("quota_exceeded", "Tool execution budget exhausted", 429)

        normalized, results = [], []
        for item in requested:
            call_id, function = item["id"], item["function"]
            if (item.get("type") != "function" or not isinstance(call_id, str)
                or not 1 <= len(call_id) <= 128 or call_id in seen_ids):
                raise ValueError("Invalid or duplicate tool call ID")
            name, arguments = function["name"], function["arguments"]
            if not isinstance(name, str) or len(name) > 64:
                raise ValueError("Invalid tool name")
            if not isinstance(arguments, str) or len(arguments.encode("utf-8")) > MAX_ARGUMENT_BYTES:
                raise ValueError("Tool arguments exceed limit")
            seen_ids.add(call_id)
            calls += 1
            checkpoint(attempts, calls, retries)
            normalized.append({"id": call_id, "type": "function",
                               "function": {"name": name, "arguments": arguments}})
            if name not in route.permissions:
                output = '{"error":"tool_not_permitted"}'
            else:
                try:
                    args = json.loads(arguments)
                    limit = args["limit"]
                    if set(args) != {"limit"} or type(limit) is not int or not 1 <= limit <= 5:
                        raise ValueError()
                except (ValueError, KeyError, TypeError):
                    output = '{"error":"invalid_arguments","detail":"limit must be an integer from 1 to 5"}'
                else:
                    output = _bounded_context(context(name), TOOL_CATEGORIES[name], limit)
            output_bytes += len(output)
            if output_bytes > MAX_RESULT_BYTES:
                raise ProtocolError("quota_exceeded", "Tool output budget exhausted", 429)
            results.append({"role": "tool", "tool_call_id": call_id, "content": output})
        messages.extend([{"role": "assistant", "content": None, "tool_calls": normalized}, *results])
    raise ProtocolError("quota_exceeded", "Tool execution budget exhausted", 429)
