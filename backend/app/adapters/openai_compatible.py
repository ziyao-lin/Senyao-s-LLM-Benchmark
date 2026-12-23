from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from backend.app.security.egress import require_allowed_provider


class ApiResponseError(RuntimeError):
    pass


class StreamRequestError(RuntimeError):
    """A bounded, structured error for a failed streaming request."""

    def __init__(self, message: str, *, status_code: int | None = None,
                 error_type: str = "", error_code: str = "", request_id: str = ""):
        super().__init__(message)
        self.status_code = status_code
        self.error_type = error_type
        self.error_code = error_code
        self.request_id = request_id


def _clean_error_text(value: Any, limit: int = 400, secret: str = "") -> str:
    if value is None:
        return ""
    raw = str(value)
    if secret:
        raw = raw.replace(secret, "[REDACTED]")
    return " ".join(raw.split())[:limit]


async def _stream_request_error(response: httpx.Response, api_key: str = "") -> StreamRequestError:
    """Read only enough of an upstream error to produce safe UI diagnostics."""
    status = response.status_code
    request_id = _clean_error_text(
        response.headers.get("x-request-id") or response.headers.get("request-id") or "",
        160, api_key,
    )
    payload: dict[str, Any] = {}
    try:
        body = await response.aread()
        if body:
            decoded = body[:8192].decode("utf-8", errors="replace")
            parsed = json.loads(decoded)
            if isinstance(parsed, dict):
                payload = parsed
    except (UnicodeDecodeError, json.JSONDecodeError, httpx.HTTPError):
        payload = {}
    error = payload.get("error") if isinstance(payload.get("error"), dict) else payload
    error_type = _clean_error_text(error.get("type") if isinstance(error, dict) else "", 120, api_key)
    error_code = _clean_error_text(
        (error.get("code") if isinstance(error, dict) else "")
        or (error.get("error_code") if isinstance(error, dict) else ""),
        120, api_key,
    )
    message = _clean_error_text(error.get("message") if isinstance(error, dict) else "", 400, api_key)
    if not message:
        message = _clean_error_text(response.reason_phrase or "上游服务返回错误", 400, api_key)
    detail = f"上游请求失败（HTTP {status}）：{message}"
    return StreamRequestError(
        detail,
        status_code=status,
        error_type=error_type,
        error_code=error_code,
        request_id=request_id,
    )


def parse_json_response(url: str, status_code: int, content_type: str, text: str, secret: str = "") -> dict:
    safe_preview = text.replace(secret, "[REDACTED]") if secret else text
    if secret:
        content_type = (content_type or "").replace(secret, "[REDACTED]")
    if not text.strip():
        raise ApiResponseError(f"{url} 返回空响应（HTTP {status_code}），无法解析为 JSON")
    if "json" not in (content_type or "").lower():
        preview = safe_preview.strip().replace("\n", " ")[:160]
        raise ApiResponseError(f"{url} 返回非 JSON 响应（HTTP {status_code}, Content-Type: {content_type or 'unknown'}）：{preview}")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        preview = safe_preview.strip().replace("\n", " ")[:160]
        raise ApiResponseError(f"{url} JSON 解析失败（HTTP {status_code}）：{exc.msg}；响应片段：{preview}") from exc
    if not isinstance(data, dict):
        raise ApiResponseError(f"{url} 返回 JSON 不是对象：{type(data).__name__}")
    return data


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] | None = None


@dataclass
class ModelCallResult:
    text: str
    latency: float
    input_tokens: int | None = None
    output_tokens: int | None = None
    raw: dict | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)


@dataclass
class StreamCallResult:
    """Measured OpenAI-compatible SSE response."""

    text: str
    ttft: float | None
    total_time: float
    generation_time: float | None
    completion_tokens: int | None = None
    prompt_tokens: int | None = None
    finish_reason: str | None = None
    event_count: int = 0
    content_event_count: int = 0

    @property
    def chars_per_second(self) -> float | None:
        if self.generation_time and self.generation_time > 0:
            return len(self.text) / self.generation_time
        return None

    @property
    def tokens_per_second(self) -> float | None:
        if self.completion_tokens is not None and self.generation_time and self.generation_time > 0:
            return self.completion_tokens / self.generation_time
        return None


def _extract_tool_calls(message: dict[str, Any]) -> list[ToolCall]:
    calls = []
    for idx, raw_call in enumerate(message.get("tool_calls") or []):
        function = raw_call.get("function") or {}
        name = function.get("name") or raw_call.get("name") or ""
        arguments_raw = function.get("arguments", raw_call.get("arguments", {}))
        if isinstance(arguments_raw, str):
            try:
                arguments = json.loads(arguments_raw or "{}")
            except json.JSONDecodeError:
                arguments = {"_raw": arguments_raw}
        elif isinstance(arguments_raw, dict):
            arguments = arguments_raw
        else:
            arguments = {}
        calls.append(
            ToolCall(
                id=raw_call.get("id") or f"tool_call_{idx + 1}",
                name=name,
                arguments=arguments,
                raw=raw_call,
            )
        )
    return calls


def _parse_chat_completion(data: dict[str, Any], latency: float) -> ModelCallResult:
    usage = data.get("usage") or {}
    message = data.get("choices", [{}])[0].get("message", {}) or {}
    content = message.get("content") or ""
    return ModelCallResult(
        text=content,
        latency=latency,
        input_tokens=usage.get("prompt_tokens"),
        output_tokens=usage.get("completion_tokens"),
        raw=data,
        tool_calls=_extract_tool_calls(message),
    )


def _convert_tool_schema(tool: dict[str, Any]) -> dict[str, Any]:
    if tool.get("type") != "function":
        return tool
    function = tool.get("function") or {}
    return {
        "type": "custom",
        "name": function.get("name", ""),
        "description": function.get("description", ""),
        "input_schema": function.get("parameters") or {"type": "object", "properties": {}},
    }


def normalize_tools_for_protocol(tools: list[dict[str, Any]] | None, tool_protocol: str = "openai_function") -> list[dict[str, Any]] | None:
    if not tools:
        return tools
    if tool_protocol == "anthropic_tool":
        return [_convert_tool_schema(tool) for tool in tools]
    return tools


async def chat_completion(
    api_base: str,
    api_key: str,
    model_id: str,
    prompt: str,
    temperature: float = 0.0,
    timeout: float = 120.0,
    max_tokens: int | None = None,
) -> ModelCallResult:
    return await chat_completion_messages(
        api_base=api_base,
        api_key=api_key,
        model_id=model_id,
        messages=[{"role": "user", "content": prompt}],
        temperature=temperature,
        timeout=timeout,
        max_tokens=max_tokens,
    )


async def chat_completion_messages(
    api_base: str,
    api_key: str,
    model_id: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    temperature: float = 0.0,
    timeout: float = 120.0,
    max_tokens: int | None = None,
    tool_protocol: str = "openai_function",
) -> ModelCallResult:
    url = require_allowed_provider(api_base) + "/chat/completions"
    payload: dict[str, Any] = {
        "model": model_id,
        "messages": messages,
        "temperature": temperature,
    }
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    if tools:
        payload["tools"] = normalize_tools_for_protocol(tools, tool_protocol)
    start = time.perf_counter()
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        resp = await client.post(
            url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
        )
        resp.raise_for_status()
        data = parse_json_response(url, resp.status_code, resp.headers.get("content-type", ""), resp.text, api_key)
    latency = round(time.perf_counter() - start, 3)
    return _parse_chat_completion(data, latency)


async def stream_chat_completion(
    api_base: str,
    api_key: str,
    model_id: str,
    prompt: str,
    temperature: float = 0.0,
    timeout: float = 120.0,
    max_tokens: int | None = None,
) -> StreamCallResult:
    """Call an OpenAI-compatible chat endpoint and measure its SSE stream."""
    url = require_allowed_provider(api_base) + "/chat/completions"
    payload: dict[str, Any] = {
        "model": model_id,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens

    request_started = time.perf_counter()
    first_content_at: float | None = None
    chunks: list[str] = []
    usage: dict[str, Any] | None = None
    finish_reason: str | None = None
    event_count = 0
    content_event_count = 0
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        async with client.stream(
            "POST",
            url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
        ) as response:
            if not response.is_success:
                raise await _stream_request_error(response, api_key)
            async for line in response.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line.removeprefix("data:").strip()
                if data == "[DONE]":
                    break
                try:
                    event = json.loads(data)
                except json.JSONDecodeError:
                    continue
                event_count += 1
                if isinstance(event.get("usage"), dict):
                    usage = event["usage"]
                choice = (event.get("choices") or [{}])[0] or {}
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]
                delta = choice.get("delta") or {}
                piece = delta.get("content")
                if piece is None:
                    piece = (choice.get("message") or {}).get("content")
                if not isinstance(piece, str) or not piece:
                    continue
                content_event_count += 1
                now = time.perf_counter()
                if first_content_at is None:
                    first_content_at = now
                chunks.append(piece)

    finished_at = time.perf_counter()
    total_time = max(finished_at - request_started, 0.0)
    ttft = first_content_at - request_started if first_content_at is not None else None
    generation_time = finished_at - first_content_at if first_content_at is not None else None
    completion_details = (usage or {}).get("completion_tokens_details") or {}
    completion_tokens = (usage or {}).get("completion_tokens")
    if completion_tokens is None:
        completion_tokens = completion_details.get("total_tokens")
    return StreamCallResult(
        text="".join(chunks),
        ttft=round(ttft, 6) if ttft is not None else None,
        total_time=round(total_time, 6),
        generation_time=round(generation_time, 6) if generation_time is not None else None,
        completion_tokens=completion_tokens,
        prompt_tokens=(usage or {}).get("prompt_tokens"),
        finish_reason=finish_reason,
        event_count=event_count,
        content_event_count=content_event_count,
    )


async def list_models(api_base: str, api_key: str, timeout: float = 30.0) -> list[str]:
    """Fetch model ids from an OpenAI-compatible /models endpoint."""
    url = require_allowed_provider(api_base) + "/models"
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        resp = await client.get(url, headers={"Authorization": f"Bearer {api_key}"})
        resp.raise_for_status()
        data = parse_json_response(url, resp.status_code, resp.headers.get("content-type", ""), resp.text, api_key)
    rows = data.get("data", []) if isinstance(data, dict) else []
    ids = [row.get("id") for row in rows if isinstance(row, dict) and row.get("id")]
    return sorted(set(ids))
