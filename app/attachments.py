"""Хранение картинок-вложений в локальной папке data/uploads.

В SQLite лежит только метаинформация (id, имя, MIME, размер), а сами файлы —
на диске. Формат определяется по magic bytes, а не по расширению или
заявленному MIME: так под видом картинки нельзя сохранить произвольный файл.
"""
from __future__ import annotations

import base64
import binascii
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

from . import config

MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_PER_MESSAGE = 4
VISION_DETAILS = ("low", "auto", "high", "original")

MIME_EXTENSIONS = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
}
EXTENSION_MIME = {value: key for key, value in MIME_EXTENSIONS.items()}

_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_DATA_URL_RE = re.compile(r"^data:(image/[A-Za-z0-9.+-]+);base64,(.+)$", re.S)


def ensure_dir() -> None:
    config.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)


def _detect_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _clean_name(name: Any, mime: str) -> str:
    text = os.path.basename(str(name or "")).strip()
    text = "".join(ch for ch in text if ch >= " " and ch not in '<>:"/\\|?*')
    if not text:
        text = "image." + MIME_EXTENSIONS[mime]
    if len(text) > 120:
        suffix = Path(text).suffix[:10]
        stem = Path(text).stem[: max(1, 120 - len(suffix))]
        text = stem + suffix
    return text


def _decode_data_url(value: Any) -> tuple[bytes, str]:
    if not isinstance(value, str):
        raise ValueError("Ожидается data-URL картинки")
    match = _DATA_URL_RE.match(value.strip())
    if not match:
        raise ValueError("Некорректный data-URL: нужен base64 image/*")
    declared = match.group(1).lower()
    if declared not in MIME_EXTENSIONS:
        raise ValueError("Поддерживаются только JPEG, PNG, GIF и WebP")
    payload = re.sub(r"\s+", "", match.group(2))
    try:
        data = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Некорректная base64-строка картинки") from exc
    if not data:
        raise ValueError("Пустой файл картинки")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"Файл больше {MAX_FILE_BYTES // (1024 * 1024)} МБ")
    detected = _detect_mime(data)
    if not detected:
        raise ValueError("Содержимое файла не похоже на JPEG, PNG, GIF или WebP")
    if detected != declared:
        raise ValueError("MIME в data-URL не совпадает с реальным форматом картинки")
    return data, detected


def save_data_url(data_url: Any, name: Any = "") -> dict:
    """Сохраняет картинку и возвращает метаданные для БД и интерфейса."""
    data, mime = _decode_data_url(data_url)
    ensure_dir()
    attachment_id = uuid.uuid4().hex
    path = config.UPLOADS_DIR / f"{attachment_id}.{MIME_EXTENSIONS[mime]}"
    with open(path, "xb") as handle:
        handle.write(data)
    return {
        "id": attachment_id,
        "name": _clean_name(name, mime),
        "mime": mime,
        "size": len(data),
    }


def resolve(attachment_id: Any) -> Path | None:
    """Ищет файл по id, не выходя за пределы папки uploads."""
    value = str(attachment_id or "").strip().lower()
    if not _ID_RE.fullmatch(value):
        return None
    for extension in set(EXTENSION_MIME):
        path = config.UPLOADS_DIR / f"{value}.{extension}"
        if path.is_file():
            return path
    return None


def metadata(attachment_id: Any, name: Any = "") -> dict | None:
    path = resolve(attachment_id)
    if not path:
        return None
    mime = EXTENSION_MIME.get(path.suffix.lower().lstrip("."))
    if not mime:
        return None
    return {
        "id": path.stem,
        "name": _clean_name(name, mime),
        "mime": mime,
        "size": path.stat().st_size,
    }


def load_ref(item: Any) -> dict:
    """Проверяет ссылку из клиента и возвращает доверенные метаданные."""
    if not isinstance(item, dict):
        raise ValueError("Каждое вложение должно быть объектом")
    meta = metadata(item.get("id"), item.get("name"))
    if not meta:
        raise ValueError("Вложение не найдено — загрузите картинку заново")
    if meta["size"] > MAX_FILE_BYTES:
        raise ValueError("Файл вложения больше допустимого размера")
    return meta


def normalize_refs(items: Any) -> list[dict]:
    if items is None:
        return []
    if not isinstance(items, list):
        raise ValueError("attachments: ожидается список")
    if len(items) > MAX_PER_MESSAGE:
        raise ValueError(f"Можно прикрепить не больше {MAX_PER_MESSAGE} картинок")
    result: list[dict] = []
    seen: set[str] = set()
    for item in items:
        meta = load_ref(item)
        if meta["id"] in seen:
            continue
        seen.add(meta["id"])
        result.append(meta)
    return result


def delete_many(items: Any) -> None:
    for item in items or []:
        attachment_id = item.get("id") if isinstance(item, dict) else item
        path = resolve(attachment_id)
        if path:
            try:
                path.unlink()
            except OSError:
                pass


def data_url(item: dict) -> str:
    """Читает файл и превращает его в data-URL для API DeepSeek."""
    path = resolve(item.get("id"))
    if not path:
        raise FileNotFoundError("Вложение не найдено на диске")
    mime = EXTENSION_MIME.get(path.suffix.lower().lstrip("."))
    if not mime:
        raise ValueError("Неизвестный формат вложения")
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def image_part(item: dict, detail: str = "auto") -> dict:
    value = detail if detail in VISION_DETAILS else "auto"
    return {
        "type": "image_url",
        "image_url": {"url": data_url(item), "detail": value},
    }


def cleanup_unused(keep_ids: set[str], max_age_hours: int = 24) -> int:
    """Удаляет старые загрузки, на которые не ссылается ни одно сообщение."""
    ensure_dir()
    cutoff = time.time() - max_age_hours * 3600
    removed = 0
    for path in config.UPLOADS_DIR.iterdir():
        if not path.is_file() or path.stem in keep_ids:
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed
