"""HTTP-сервер: раздаёт интерфейс и API для чата."""
from __future__ import annotations

import asyncio
import io
import json
import zipfile
from datetime import datetime, timezone
from typing import Any, AsyncIterator

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import (
    __version__,
    attachments,
    config,
    db,
    deepseek,
    message_builder,
    pricing,
    prompts_loader,
)

app = FastAPI(title="DeepSeek Local", version=__version__, docs_url="/api/docs", redoc_url=None)
db.init_db()
try:
    attachments.cleanup_unused(db.attachment_ids())
except OSError:
    pass
app.mount("/static", StaticFiles(directory=str(config.WEB_DIR)), name="static")


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(config.WEB_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict:
    balance = await deepseek.get_balance()
    return {
        "ok": True,
        "version": __version__,
        "has_key": config.has_api_key(),
        "key_hint": config.key_hint(),
        "base_url": config.BASE_URL,
        "balance": balance,
        "peak_now": pricing.is_peak(),
    }


def _config_payload() -> dict:
    """Полный снимок настроек для интерфейса."""
    cfg = config.CONFIG
    models = cfg.get("models") or ["deepseek-flash"]
    return {
        "version": __version__,
        "models": models,
        "model_default": cfg.get("model_default", models[0]),
        "model_capabilities": {model: config.model_capabilities(model) for model in models},
        "theme": cfg.get("theme", "dark"),
        "lang": cfg.get("lang", "ru"),
        "send_on_enter": bool(cfg.get("send_on_enter", True)),
        "defaults": cfg.get("defaults", {}),
        "max_context_chars": cfg.get("max_context_chars", 400_000),
        "max_output_tokens": cfg.get("max_output_tokens", 16_384),
        "request_timeout_sec": cfg.get("request_timeout_sec", 600),
        "vision_detail": cfg.get("vision_detail", "auto"),
        "host": cfg.get("host", "127.0.0.1"),
        "port": cfg.get("port", 8000),
        "auto_open_browser": bool(cfg.get("auto_open_browser", True)),
        "pricing": pricing.pricing_table(),
        "peak_now": pricing.is_peak(),
        "has_key": config.has_api_key(),
        "key_hint": config.key_hint(),
        "base_url": config.BASE_URL,
        "paths": {
            "db": str(config.DB_PATH),
            "prompts": str(config.PROMPTS_DIR),
            "config": str(config.CONFIG_PATH),
            "env": str(config.ENV_PATH),
            "uploads": str(config.UPLOADS_DIR),
        },
        "factory_defaults": config.defaults(),
        "limits": {
            "max_output_tokens": deepseek.MAX_OUTPUT_TOKENS,
            "max_context_chars": 2_000_000,
            "request_timeout_sec": [10, 3600],
            "upload_max_bytes": attachments.MAX_FILE_BYTES,
            "upload_max_per_message": attachments.MAX_PER_MESSAGE,
        },
    }


@app.get("/api/config")
async def read_config() -> dict:
    return _config_payload()


@app.put("/api/config")
async def write_config(payload: dict | None = Body(default=None)) -> dict:
    try:
        config.save_config(payload or {})
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return _config_payload()


@app.post("/api/config/reset")
async def reset_config() -> dict:
    config.reset_config()
    return _config_payload()


@app.get("/api/models")
async def live_models() -> dict:
    return await deepseek.list_models()


# --------------------------------------------------------------- вложения

@app.post("/api/uploads")
async def upload_image(
    request: Request,
    payload: dict | None = Body(default=None),
) -> dict:
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > attachments.MAX_FILE_BYTES * 2:
        raise HTTPException(413, "Слишком большой запрос для загрузки картинки")
    data = (payload or {}).get("data")
    try:
        return attachments.save_data_url(data, (payload or {}).get("name"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/uploads/{attachment_id}")
async def get_upload(attachment_id: str) -> FileResponse:
    path = attachments.resolve(attachment_id)
    meta = attachments.metadata(attachment_id) if path else None
    if not path or not meta:
        raise HTTPException(404, "Вложение не найдено")
    return FileResponse(
        path,
        media_type=meta["mime"],
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


# ------------------------------------------------------------------ папки

@app.get("/api/folders")
async def list_folders() -> dict:
    return {"folders": db.list_folders()}


@app.post("/api/folders")
async def create_folder(payload: dict | None = Body(default=None)) -> dict:
    name = (payload or {}).get("name") or ""
    try:
        return db.create_folder(name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.patch("/api/folders/{folder_id}")
async def rename_folder(folder_id: int, payload: dict | None = Body(default=None)) -> dict:
    if not db.get_folder(folder_id):
        raise HTTPException(404, "Папка не найдена")
    try:
        updated = db.rename_folder(folder_id, (payload or {}).get("name") or "")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return updated or {}


@app.delete("/api/folders/{folder_id}")
async def delete_folder(folder_id: int) -> dict:
    if not db.delete_folder(folder_id):
        raise HTTPException(404, "Папка не найдена")
    return {"ok": True}


# ------------------------------------------------------------------- чаты

@app.get("/api/chats")
async def list_chats(
    search: str = "",
    archived: bool = False,
    folder_id: int | None = None,
    unfiled: bool = False,
) -> dict:
    return {
        "chats": db.list_chats(
            search=search, archived=archived, folder_id=folder_id, unfiled=unfiled
        )
    }


@app.post("/api/chats")
async def create_chat(payload: dict | None = Body(default=None)) -> dict:
    payload = payload or {}
    models = config.CONFIG.get("models") or []
    model = payload.get("model")
    if model and model not in models:
        raise HTTPException(400, "Неизвестная модель")
    folder_id = payload.get("folder_id")
    if folder_id is not None:
        if not isinstance(folder_id, int) or not db.get_folder(folder_id):
            raise HTTPException(400, "Папка не найдена")
    return db.create_chat(model=model, folder_id=folder_id)


@app.get("/api/chats/{chat_id}")
async def read_chat(chat_id: int) -> dict:
    chat = db.get_chat(chat_id)
    if not chat:
        raise HTTPException(404, "Чат не найден")
    return {
        "chat": chat,
        "messages": db.list_messages(chat_id),
        "stats": db.chat_stats(chat_id),
    }


def _validate_chat_patch(payload: dict) -> dict:
    """Проверяет поля PATCH /api/chats/{id}; возвращает очищенный словарь."""
    patch = {key: value for key, value in payload.items() if key in db.CHAT_FIELDS}
    models = config.CONFIG.get("models") or []
    if "model" in patch and patch["model"] not in models:
        raise HTTPException(400, "Неизвестная модель")

    if "reasoning_effort" in patch and patch["reasoning_effort"] not in config.EFFORTS:
        raise HTTPException(400, "reasoning_effort: low | high | max")

    for key in ("thinking", "web_search", "read_url", "pinned", "archived", "title_locked"):
        if key in patch and not isinstance(patch[key], bool):
            raise HTTPException(400, f"{key}: ожидается true/false")

    if "title" in patch:
        title = str(patch["title"] or "").strip()
        if not title:
            raise HTTPException(400, "Заголовок не может быть пустым")
        if len(title) > 200:
            raise HTTPException(400, "Заголовок длиннее 200 символов")
        patch["title"] = title
        patch.setdefault("title_locked", True)

    if "system_prompt" in patch:
        if patch["system_prompt"] is None:
            pass
        elif not isinstance(patch["system_prompt"], str):
            raise HTTPException(400, "system_prompt: ожидается строка")
        elif len(patch["system_prompt"]) > 50_000:
            raise HTTPException(400, "system_prompt длиннее 50 000 символов")

    if "max_tokens" in patch and patch["max_tokens"] is not None:
        value = patch["max_tokens"]
        if isinstance(value, bool) or not isinstance(value, int):
            raise HTTPException(400, "max_tokens: ожидается целое число")
        if not 1 <= value <= deepseek.MAX_OUTPUT_TOKENS:
            raise HTTPException(400, f"max_tokens: от 1 до {deepseek.MAX_OUTPUT_TOKENS}")

    if "temperature" in patch and patch["temperature"] is not None:
        value = patch["temperature"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise HTTPException(400, "temperature: ожидается число")
        if not 0 <= float(value) <= 2:
            raise HTTPException(400, "temperature: от 0 до 2")
        patch["temperature"] = float(value)

    if "top_p" in patch and patch["top_p"] is not None:
        value = patch["top_p"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise HTTPException(400, "top_p: ожидается число")
        if not 0 <= float(value) <= 1:
            raise HTTPException(400, "top_p: от 0 до 1")
        patch["top_p"] = float(value)

    if "folder_id" in patch and patch["folder_id"] is not None:
        folder_id = patch["folder_id"]
        if not isinstance(folder_id, int) or not db.get_folder(folder_id):
            raise HTTPException(400, "Папка не найдена")
    return patch


@app.patch("/api/chats/{chat_id}")
async def patch_chat(chat_id: int, payload: dict | None = Body(default=None)) -> dict:
    if not db.get_chat(chat_id):
        raise HTTPException(404, "Чат не найден")
    patch = _validate_chat_patch(payload or {})
    updated = db.update_chat(chat_id, **patch)
    return updated or {}


@app.delete("/api/chats/{chat_id}")
async def remove_chat(chat_id: int) -> dict:
    rows = db.list_messages(chat_id)
    db.delete_chat(chat_id)
    for row in rows:
        attachments.delete_many(row.get("attachments"))
    return {"ok": True}


@app.get("/api/chats/{chat_id}/export")
async def export_chat(chat_id: int, format: str = Query("md")) -> dict:
    chat = db.get_chat(chat_id)
    if not chat:
        raise HTTPException(404, "Чат не найден")
    messages = db.list_messages(chat_id)
    if format == "json":
        return {"chat": chat, "messages": messages}

    lines = [f"# {chat['title']}", ""]
    for message in messages:
        if message["role"] == "user":
            lines += ["## Пользователь", "", message["content"], ""]
            for item in message.get("attachments") or []:
                if isinstance(item, dict) and item.get("id"):
                    name = (item.get("name") or "картинка").replace("]", "\\]")
                    lines += [f"![{name}](/api/uploads/{item['id']})", ""]
        elif message["role"] == "assistant":
            lines += [f"## DeepSeek ({message.get('model') or chat['model']})", ""]
            if message.get("reasoning"):
                lines += ["> Размышление:", "", message["reasoning"], ""]
            lines += [message.get("content") or "", ""]
            if message.get("error_text"):
                lines += [f"> Ошибка: {message['error_text']}", ""]
            if message.get("annotations"):
                lines += ["Источники:", ""]
                for item in message["annotations"]:
                    url = item.get("url") or (item.get("url_citation") or {}).get("url")
                    if url:
                        lines.append(f"- {url}")
                lines.append("")
    return {
        "filename": f"chat-{chat_id}.md",
        "content": "\n".join(lines),
    }


_PRIVATE_CONFIG_KEYS = {
    "api_key",
    "deepseek_api_key",
    "key",
    "secret",
    "password",
    "token",
}


def _public_config(value: Any) -> Any:
    """Копия настроек без потенциальных секретов (ключей/паролей)."""
    if isinstance(value, dict):
        return {
            key: _public_config(item)
            for key, item in value.items()
            if str(key).lower() not in _PRIVATE_CONFIG_KEYS
        }
    if isinstance(value, list):
        return [_public_config(item) for item in value]
    return value


@app.get("/api/export/all")
async def export_all() -> Response:
    """Полный архив данных: чаты, сообщения, вложения, промты, настройки.

    API-ключ не попадает в архив: .env не читается, а config.json ключа не содержит.
    """
    chats = db.all_chats()
    messages = db.all_messages()
    folders = db.list_folders()
    usage_ledger = db.all_usage_entries()
    prompts = prompts_loader.list_prompts()
    exported_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    snapshot = {
        "format": "deepseek-local-export",
        "format_version": 1,
        "app_version": __version__,
        "exported_at": exported_at,
        "chats": chats,
        "folders": folders,
        "messages": messages,
        "usage_ledger": usage_ledger,
        "config": _public_config(config.CONFIG),
        "prompts": prompts,
    }

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "data.json",
            json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n",
        )
        seen_files: set[str] = set()
        for message in messages:
            for item in message.get("attachments") or []:
                if not isinstance(item, dict):
                    continue
                attachment_id = str(item.get("id") or "")
                if not attachment_id or attachment_id in seen_files:
                    continue
                path = attachments.resolve(attachment_id)
                if not path:
                    continue
                seen_files.add(attachment_id)
                archive.write(path, arcname=f"uploads/{path.name}")
        for path in sorted(config.PROMPTS_DIR.rglob("*.md")):
            if not path.is_file():
                continue
            relative = path.relative_to(config.PROMPTS_DIR).as_posix()
            archive.write(path, arcname=f"prompts/{relative}")
        archive.writestr(
            "README.txt",
            "DeepSeek Local — полный экспорт данных\n"
            "=======================================\n\n"
            f"Дата экспорта: {exported_at}\n"
            f"Версия приложения: {__version__}\n\n"
            "data.json       — чаты, папки, сообщения, вложения (метаданные),\n"
            "                  журнал расходов, настройки и библиотека промтов.\n"
            "uploads/       — файлы картинок; id в имени совпадает с data.json.\n"
            "prompts/       — Markdown-файлы библиотеки промтов.\n\n"
            "API-ключ DeepSeek в архив НЕ входит. Он хранится только в .env.\n",
        )

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    filename = f"deepseek-local-export-{stamp}.zip"
    return Response(
        content=buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ------------------------------------------------------------------ промты

@app.get("/api/prompts")
async def list_prompts() -> dict:
    return {"prompts": prompts_loader.list_prompts()}


@app.post("/api/prompts")
async def save_prompt(payload: dict | None = Body(default=None)) -> dict:
    try:
        return prompts_loader.save_prompt(payload or {})
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/prompts")
async def remove_prompt(path: str = Query(...)) -> dict:
    if not prompts_loader.delete_prompt(path):
        raise HTTPException(404, "Промт не найден")
    return {"ok": True}


@app.get("/api/usage")
async def usage_stats() -> dict:
    return {
        "day": db.usage_stats(1),
        "week": db.usage_stats(7),
        "month": db.usage_stats(30),
        "by_model": db.usage_by_model(30),
        "peak_now": pricing.is_peak(),
    }


# ---------------------------------------------------------------- диалог

def _attachment_items(
    chat: dict,
    payload: dict,
    missing: list[dict] | None = None,
) -> list[dict] | None:
    """Проверяет вложения из запроса; missing — поведение без ключа attachments."""
    if "attachments" not in payload:
        return missing
    try:
        items = attachments.normalize_refs(payload.get("attachments"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if items and not deepseek.model_caps(chat.get("model")).get("vision"):
        raise HTTPException(
            400,
            f"Модель {chat.get('model')} не поддерживает картинки. "
            "Выберите модель с включённым vision.",
        )
    return items


def _delete_row_files(rows: list[dict]) -> None:
    for row in rows:
        attachments.delete_many(row.get("attachments"))


def _prepare_turn(
    chat_id: int,
    text: str | None,
    regenerate: bool = False,
    edit_message_id: int | None = None,
    attachment_items: list[dict] | None = None,
) -> tuple[dict, list[dict]]:
    """Готовит чат к новому запросу и возвращает (чат, история)."""
    chat = db.get_chat(chat_id)
    if not chat:
        raise HTTPException(404, "Чат не найден")

    if edit_message_id is not None:
        message = db.get_message(edit_message_id)
        if not message or message["chat_id"] != chat_id:
            raise HTTPException(404, "Сообщение не найдено")
        if message["role"] != "user":
            raise HTTPException(400, "Редактировать можно только свои сообщения")
        removed_rows = [
            row for row in db.list_messages(chat_id) if row["id"] > edit_message_id
        ]
        fields: dict = {"content": text or ""}
        if attachment_items is not None:
            fields["attachments"] = attachment_items
        db.update_message(edit_message_id, **fields)
        db.delete_messages_after(chat_id, edit_message_id)
        _delete_row_files(removed_rows)
        if attachment_items is not None:
            keep = {item["id"] for item in attachment_items}
            removed_files = [
                item
                for item in message.get("attachments") or []
                if isinstance(item, dict) and item.get("id") not in keep
            ]
            attachments.delete_many(removed_files)
    elif regenerate:
        rows = db.list_messages(chat_id)
        for row in reversed(rows):
            if row["role"] == "assistant":
                db.delete_message(row["id"])
                _delete_row_files([row])
                break
        if not db.list_messages(chat_id):
            raise HTTPException(400, "В чате нет сообщений")
    else:
        if not (text or "").strip() and not attachment_items:
            raise HTTPException(400, "Пустое сообщение")
        db.add_message(
            chat_id,
            "user",
            (text or "").strip(),
            attachments=attachment_items or [],
        )

    db.touch_chat(chat_id)
    return db.get_chat(chat_id) or chat, db.list_messages(chat_id)


def _streaming_response(chat: dict, rows: list[dict], request: Request) -> StreamingResponse:
    return StreamingResponse(
        _stream_answer(chat, rows, request),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/chats/{chat_id}/messages")
async def send_message(
    chat_id: int, request: Request, payload: dict | None = Body(default=None)
) -> StreamingResponse:
    payload = payload or {}
    chat = db.get_chat(chat_id)
    if not chat:
        raise HTTPException(404, "Чат не найден")
    refs = _attachment_items(chat, payload)
    chat, rows = _prepare_turn(
        chat_id,
        payload.get("content") or "",
        attachment_items=refs,
    )
    return _streaming_response(chat, rows, request)


@app.post("/api/chats/{chat_id}/regenerate")
async def regenerate(chat_id: int, request: Request) -> StreamingResponse:
    chat, rows = _prepare_turn(chat_id, None, regenerate=True)
    return _streaming_response(chat, rows, request)


@app.post("/api/messages/{message_id}/edit")
async def edit_message(
    message_id: int, request: Request, payload: dict | None = Body(default=None)
) -> StreamingResponse:
    message = db.get_message(message_id)
    if not message:
        raise HTTPException(404, "Сообщение не найдено")
    payload = payload or {}
    chat = db.get_chat(message["chat_id"])
    if not chat:
        raise HTTPException(404, "Чат не найден")
    refs = _attachment_items(chat, payload, missing=None)
    chat, rows = _prepare_turn(
        message["chat_id"],
        payload.get("content") or "",
        edit_message_id=message_id,
        attachment_items=refs,
    )
    return _streaming_response(chat, rows, request)


@app.delete("/api/messages/{message_id}")
async def remove_message(message_id: int) -> dict:
    message = db.get_message(message_id)
    if not message:
        raise HTTPException(404, "Сообщение не найдено")
    removed_rows = [
        row for row in db.list_messages(message["chat_id"]) if row["id"] >= message_id
    ]
    db.delete_messages_after(message["chat_id"], message_id)
    db.delete_message(message_id)
    _delete_row_files(removed_rows)
    return {"ok": True}


# ------------------------------------------------------- поток ответа модели

async def _stream_answer(chat: dict, rows: list[dict], request: Request) -> AsyncIterator[str]:
    tool_flags = deepseek.resolve_tools(chat)
    include_reasoning = bool(tool_flags["web_search"] or tool_flags["read_url"])
    messages = message_builder.build_messages(
        chat,
        rows,
        include_reasoning,
        max_chars=int(config.CONFIG.get("max_context_chars", 400_000)),
        include_images=bool(deepseek.model_caps(chat.get("model")).get("vision")),
        vision_detail=str(config.CONFIG.get("vision_detail", "auto")),
    )
    want_title = (not chat.get("title_locked")) and chat.get("title") in (None, "", "Новый чат")
    payload = deepseek.build_payload(chat, messages, want_title)

    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    steps: list[Any] = []
    server_tool_calls: Any = None
    annotations: Any = None
    usage: dict = {
        "prompt_tokens": 0,
        "cache_hit_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
    }
    finish_reason = "stop"
    saved: dict | None = None

    def persist(status: str, error_text: str | None = None) -> dict | None:
        """Сохраняет ответ в БД даже при обрыве связи; расход — в журнал."""
        nonlocal saved
        if status == "error" and not (content_parts or reasoning_parts or steps or error_text):
            return None
        cost = pricing.compute_cost(
            chat.get("model"),
            int(usage["prompt_tokens"]),
            int(usage["cache_hit_tokens"]),
            int(usage["completion_tokens"]),
        )
        saved = db.add_message(
            chat["id"],
            "assistant",
            "".join(content_parts),
            reasoning="".join(reasoning_parts) or None,
            server_tool_calls_json=(
                json.dumps(server_tool_calls, ensure_ascii=False) if server_tool_calls else None
            ),
            annotations_json=(
                json.dumps(annotations, ensure_ascii=False) if annotations else None
            ),
            events_json=json.dumps(steps, ensure_ascii=False) if steps else None,
            error_text=error_text,
            model=chat.get("model"),
            finish_reason=finish_reason,
            prompt_tokens=int(usage["prompt_tokens"]),
            cache_hit_tokens=int(usage["cache_hit_tokens"]),
            completion_tokens=int(usage["completion_tokens"]),
            cost_usd=cost,
            status=status,
        )
        db.add_usage_entry(
            chat["id"],
            saved["id"] if saved else None,
            chat.get("model"),
            usage,
            cost,
            pricing.is_peak(),
        )
        db.touch_chat(chat["id"])
        return saved

    yield _sse({"type": "start", "chat_id": chat["id"], "model": chat.get("model")})

    try:
        async for event in deepseek.stream_chat(payload):
            etype = event.get("type")
            if etype == "reasoning":
                reasoning_parts.append(event["text"])
                yield _sse({"type": "reasoning", "text": event["text"]})
            elif etype == "content":
                content_parts.append(event["text"])
                yield _sse({"type": "content", "text": event["text"]})
            elif etype == "title":
                title = (event.get("title") or "").strip()
                if title:
                    db.update_chat(chat["id"], title=title, title_locked=1)
                    chat["title"] = title
                    yield _sse({"type": "title", "title": title})
            elif etype == "step":
                steps.append(event.get("event"))
                yield _sse({"type": "step", "event": event.get("event")})
            elif etype == "server_tool_calls":
                server_tool_calls = event.get("items")
            elif etype == "annotations":
                annotations = event.get("items")
                yield _sse({"type": "annotations", "items": annotations})
            elif etype == "finish":
                finish_reason = event.get("reason") or "stop"
                usage = event.get("usage") or usage
                server_tool_calls = event.get("server_tool_calls") or server_tool_calls
                annotations = event.get("annotations") or annotations
    except asyncio.CancelledError:
        persist("aborted")
        raise
    except deepseek.DeepSeekError as exc:
        finish_reason = "error"
        persist("error", exc.message)
        yield _sse({"type": "error", "message": exc.message, "detail": exc.detail})
        yield _sse(
            {"type": "done", "message_id": saved["id"] if saved else None, "status": "error",
             "finish_reason": finish_reason, "usage": usage,
             "cost_usd": saved["cost_usd"] if saved else 0}
        )
        return
    except Exception as exc:  # noqa: BLE001
        finish_reason = "error"
        persist("error", f"Внутренняя ошибка: {exc}")
        yield _sse({"type": "error", "message": f"Внутренняя ошибка: {exc}"})
        yield _sse(
            {"type": "done", "message_id": saved["id"] if saved else None, "status": "error",
             "finish_reason": finish_reason, "usage": usage,
             "cost_usd": saved["cost_usd"] if saved else 0}
        )
        return

    if await request.is_disconnected():
        persist("aborted")
        return

    persist("done")
    yield _sse(
        {
            "type": "done",
            "message_id": saved["id"] if saved else None,
            "status": "done",
            "finish_reason": finish_reason,
            "title": chat.get("title"),
            "usage": usage,
            "cost_usd": saved["cost_usd"] if saved else 0,
        }
    )


