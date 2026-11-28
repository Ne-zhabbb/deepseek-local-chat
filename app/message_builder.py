"""Превращает историю из БД в запрос к API.

Тонкость DeepSeek: если в запросе есть `tools` (наш веб-поиск),
нужно возвращать назад `reasoning_content` и `server_tool_calls`
предыдущих ответов ассистента — иначе модель «забудет», что искала.
Если `tools` нет, reasoning можно не передавать (API его игнорирует).
"""
from __future__ import annotations

from typing import Any

from . import attachments

DEFAULT_MAX_CHARS = 400_000


def _content_text(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return str(content or "")


def _user_payload(
    row: dict,
    include_images: bool,
    vision_detail: str,
) -> dict | None:
    """Строка для текста, массив content parts — если есть картинки."""
    text = (row.get("content") or "").strip()
    image_parts: list[dict] = []
    if include_images:
        for item in row.get("attachments") or []:
            if not isinstance(item, dict):
                continue
            try:
                image_parts.append(attachments.image_part(item, vision_detail))
            except (OSError, ValueError):
                continue
    if not image_parts:
        return {"role": "user", "content": text} if text else None
    parts: list[dict] = []
    if text:
        parts.append({"type": "text", "text": text})
    parts.extend(image_parts)
    return {"role": "user", "content": parts}


def _assistant_payload(row: dict, include_reasoning: bool) -> dict | None:
    content = row.get("content") or ""
    server_tool_calls = row.get("server_tool_calls")
    if not content and not (include_reasoning and server_tool_calls):
        return None
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if include_reasoning:
        reasoning = row.get("reasoning")
        if reasoning:
            message["reasoning_content"] = reasoning
        if server_tool_calls:
            message["server_tool_calls"] = server_tool_calls
        annotations = row.get("annotations")
        if annotations:
            message["annotations"] = annotations
    return message


def build_messages(
    chat: dict,
    rows: list[dict],
    include_reasoning: bool,
    max_chars: int = DEFAULT_MAX_CHARS,
    include_images: bool = True,
    vision_detail: str = "auto",
) -> list[dict]:
    """rows — сообщения чата по возрастанию id, без текущего (пустого) ответа."""
    items: list[dict] = []
    for row in rows:
        role = row.get("role")
        if role == "user":
            payload = _user_payload(row, include_images, vision_detail)
            if payload is not None or not items:
                items.append(payload or {"role": "user", "content": ""})
        elif role == "assistant":
            payload = _assistant_payload(row, include_reasoning)
            if payload is not None:
                items.append(payload)

    # Не начинаем историю с ответа ассистента — только с реплики пользователя
    while items and items[0].get("role") == "assistant":
        items.pop(0)

    # Обрезка по бюджету символов: выкидываем самые старые реплики
    def size_of(message: dict) -> int:
        return (
            len(_content_text(message.get("content")))
            + len(message.get("reasoning_content") or "")
        )

    total = sum(size_of(message) for message in items)
    while total > max_chars and len(items) > 1:
        removed = items.pop(0)
        total -= size_of(removed)
        while items and items[0].get("role") == "assistant":
            removed = items.pop(0)
            total -= size_of(removed)

    system_prompt = (chat.get("system_prompt") or "").strip()
    if system_prompt:
        items.insert(0, {"role": "system", "content": system_prompt})
    return items


def estimate_chars(messages: list[dict]) -> int:
    return sum(
        len(_content_text(message.get("content")))
        + len(message.get("reasoning_content") or "")
        for message in messages
    )
