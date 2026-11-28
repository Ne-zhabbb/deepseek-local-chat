"""Клиент DeepSeek: сборка запроса, стрим SSE, баланс, список моделей."""
from __future__ import annotations

import json
from typing import Any, AsyncIterator

import httpx

from . import config

CHAT_URL = f"{config.BASE_URL}/chat/completions"
BALANCE_URL = f"{config.BASE_URL}/user/balance"
MODELS_URL = f"{config.BASE_URL}/models"

WEB_SEARCH_TOOL = {"type": "deepseek_web_search"}
READ_URL_TOOL = {"type": "deepseek_read_url"}
MAX_OUTPUT_TOKENS = 393_216

ERROR_HINTS = {
    400: "DeepSeek отклонил запрос (400).",
    401: "Ключ API отклонён (401). Проверь DEEPSEEK_API_KEY в .env.",
    402: "Недостаточно средств на балансе DeepSeek (402).",
    422: "Некорректный запрос (422).",
    429: "Слишком много запросов (429) — подождите и повторите.",
    500: "Внутренняя ошибка DeepSeek (500).",
    503: "DeepSeek перегружен (503), попробуйте позже.",
}


def _timeout() -> httpx.Timeout:
    read = float(config.CONFIG.get("request_timeout_sec", 600) or 600)
    return httpx.Timeout(connect=20.0, read=read, write=60.0, pool=20.0)


class DeepSeekError(Exception):
    def __init__(self, message: str, status: int | None = None, detail: str = ""):
        super().__init__(message)
        self.message = message
        self.status = status
        self.detail = detail


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {config.API_KEY}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }


def model_caps(model: str | None) -> dict:
    return config.model_capabilities(model or config.CONFIG.get("model_default"))


def resolve_tools(chat: dict) -> dict:
    """Какие инструменты реально можно отправить этой модели."""
    caps = model_caps(chat.get("model"))
    if not caps.get("tools"):
        return {"web_search": False, "read_url": False}
    return {
        "web_search": bool(chat.get("web_search")),
        "read_url": bool(chat.get("read_url")),
    }


def build_tools(web_search: bool, read_url: bool) -> list[dict]:
    tools: list[dict] = []
    if web_search:
        tools.append(dict(WEB_SEARCH_TOOL))
    if read_url:
        tools.append(dict(READ_URL_TOOL))
    return tools


def _limit(value: Any) -> int | None:
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return max(1, min(number, MAX_OUTPUT_TOKENS))


def build_payload(chat: dict, messages: list[dict], want_title: bool) -> dict:
    model = chat.get("model") or config.CONFIG.get("model_default")
    caps = model_caps(model)
    defaults = config.CONFIG.get("defaults") or {}
    thinking_enabled = bool(chat.get("thinking"))

    max_tokens = (
        _limit(chat.get("max_tokens"))
        or _limit(defaults.get("max_tokens"))
        or _limit(config.CONFIG.get("max_output_tokens"))
        or 16_384
    )
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": max_tokens,
        "thinking": {"type": "enabled" if thinking_enabled else "disabled"},
    }
    if thinking_enabled:
        payload["reasoning_effort"] = chat.get("reasoning_effort") or defaults.get(
            "reasoning_effort", "high"
        )

    temperature = chat.get("temperature")
    if temperature is None:
        temperature = defaults.get("temperature")
    if temperature is not None:
        payload["temperature"] = max(0.0, min(float(temperature), 2.0))

    top_p = chat.get("top_p")
    if top_p is None:
        top_p = defaults.get("top_p")
    if top_p is not None:
        payload["top_p"] = max(0.0, min(float(top_p), 1.0))

    flags = resolve_tools(chat)
    tools = build_tools(flags["web_search"], flags["read_url"])
    if tools:
        payload["tools"] = tools

    if want_title and caps.get("title"):
        payload["title"] = {"enabled": True}
    return payload


def usage_parts(usage: dict | None) -> dict:
    usage = usage or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    details = usage.get("prompt_tokens_details") or {}
    cache_hit = usage.get("prompt_cache_hit_tokens")
    if cache_hit is None:
        cache_hit = details.get("cached_tokens")
    cache_hit = int(cache_hit or 0)
    return {
        "prompt_tokens": prompt_tokens,
        "cache_hit_tokens": cache_hit,
        "cache_miss_tokens": max(0, prompt_tokens - cache_hit),
        "completion_tokens": completion_tokens,
        "total_tokens": int(usage.get("total_tokens") or prompt_tokens + completion_tokens),
    }


def _error_from_response(status: int, raw: str) -> DeepSeekError:
    api_message = ""
    try:
        data = json.loads(raw)
        api_message = ((data.get("error") or {}).get("message") or "").strip()
    except ValueError:
        api_message = raw.strip()[:200]
    hint = ERROR_HINTS.get(status) or f"DeepSeek вернул ошибку {status}."
    message = hint
    if api_message and api_message not in message:
        message = f"{hint} {api_message}"
    return DeepSeekError(message, status, raw[:2000])

async def stream_chat(payload: dict) -> AsyncIterator[dict]:
    """Отдаёт нормализованные события: reasoning/content/title/step/usage/finish."""
    if not config.has_api_key():
        raise DeepSeekError(
            "Ключ API не задан. Открой файл .env в папке проекта, вставь ключ "
            "в строку DEEPSEEK_API_KEY=sk-... и перезапусти программу."
        )

    server_tool_calls: list = []
    annotations: list = []
    usage: dict | None = None
    finish_reason: str | None = None

    async with httpx.AsyncClient(timeout=_timeout()) as client:
        async with client.stream("POST", CHAT_URL, json=payload, headers=_headers()) as response:
            if response.status_code >= 400:
                raw = (await response.aread()).decode("utf-8", "replace")
                raise _error_from_response(response.status_code, raw)

            async for line in response.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except ValueError:
                    continue

                if chunk.get("usage"):
                    usage = chunk["usage"]

                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}

                    if delta.get("reasoning_content"):
                        yield {"type": "reasoning", "text": delta["reasoning_content"]}
                    if delta.get("content"):
                        yield {"type": "content", "text": delta["content"]}
                    if delta.get("title"):
                        yield {"type": "title", "title": delta["title"]}
                    if delta.get("server_tool_calls"):
                        server_tool_calls = delta["server_tool_calls"]
                        yield {"type": "server_tool_calls", "items": server_tool_calls}
                    if delta.get("annotations"):
                        annotations = delta["annotations"]
                        yield {"type": "annotations", "items": annotations}

                    event = choice.get("server_tool_event")
                    if event:
                        yield {"type": "step", "event": event}

                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]

    yield {
        "type": "finish",
        "reason": finish_reason or "stop",
        "server_tool_calls": server_tool_calls or None,
        "annotations": annotations or None,
        "usage": usage_parts(usage),
    }


async def get_balance() -> dict:
    """Проверка ключа и остатка баланса через /user/balance."""
    if not config.has_api_key():
        return {"ok": False, "error": "Ключ API не задан в .env"}
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(BALANCE_URL, headers=_headers())
    except httpx.HTTPError as exc:
        return {"ok": False, "error": f"Нет связи с api.deepseek.com: {exc}"}

    if response.status_code == 401:
        return {"ok": False, "error": "Ключ отклонён (401). Проверь значение в .env"}
    if response.status_code >= 400:
        return {"ok": False, "error": f"HTTP {response.status_code} при проверке баланса"}

    try:
        data = response.json()
    except ValueError:
        return {"ok": False, "error": "Не удалось разобрать ответ о балансе"}

    infos = data.get("balance_infos") or []
    return {
        "ok": True,
        "available": bool(data.get("is_available")),
        "balances": [
            {
                "currency": item.get("currency"),
                "total": item.get("total_balance"),
                "granted": item.get("granted_balance"),
                "topped_up": item.get("topped_up_balance"),
            }
            for item in infos
        ],
    }


async def list_models() -> dict:
    """Живой список моделей и их лимитов (проверка ключа и тарифной сетки)."""
    if not config.has_api_key():
        return {"ok": False, "error": "Ключ API не задан в .env"}
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(MODELS_URL, headers=_headers())
    except httpx.HTTPError as exc:
        return {"ok": False, "error": f"Нет связи с api.deepseek.com: {exc}"}
    if response.status_code >= 400:
        error = _error_from_response(response.status_code, response.text)
        return {"ok": False, "error": error.message}

    try:
        data = response.json()
    except ValueError:
        return {"ok": False, "error": "Не удалось разобрать список моделей"}

    models = []
    for item in data.get("data") or []:
        if not isinstance(item, dict):
            continue
        effort = item.get("effort") or {}
        models.append(
            {
                "id": item.get("id"),
                "name": item.get("name") or item.get("id"),
                "context_window": item.get("context_window"),
                "max_output_tokens": item.get("max_output_tokens"),
                "input_modalities": item.get("input_modalities") or [],
                "effort_levels": effort.get("supported_levels") or [],
                "effort_default": effort.get("default_level"),
            }
        )
    return {"ok": True, "models": models}
