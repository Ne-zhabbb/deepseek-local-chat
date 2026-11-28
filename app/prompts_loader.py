"""Библиотека промтов: папка prompts/, файлы .md с YAML-шапкой.

Формат файла:

    ---
    title: Ревью кода
    description: Строгое ревью с приоритетами
    tags: [код, review]
    mode: system        # system | insert
    variables: [язык]
    ---
    Ты — senior-разработчик. Проверь код на {{язык}} ...

Добавить промт = положить .md файл в папку (или создать через интерфейс).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from . import config

VAR_RE = re.compile(r"\{\{\s*([\w \-\.]+?)\s*\}\}")
SAFE_SLUG = re.compile(r"[^a-z0-9\-_]+")


def _split_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    return meta, parts[2].lstrip("\n")


def _prompt_from_file(path: Path) -> dict | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    meta, body = _split_frontmatter(text)
    relative = path.relative_to(config.PROMPTS_DIR).as_posix()
    folder = path.parent.relative_to(config.PROMPTS_DIR).as_posix()
    tags = meta.get("tags") or []
    if isinstance(tags, str):
        tags = [tag.strip() for tag in tags.split(",") if tag.strip()]
    variables = meta.get("variables") or VAR_RE.findall(body)
    if isinstance(variables, str):
        variables = [variables]
    return {
        "id": relative,
        "file": relative,
        "folder": "" if folder == "." else folder,
        "title": meta.get("title") or path.stem,
        "description": meta.get("description") or "",
        "tags": [str(tag) for tag in tags],
        "mode": meta.get("mode") if meta.get("mode") in {"system", "insert"} else "insert",
        "thinking": meta.get("thinking"),
        "web_search": meta.get("web_search"),
        "model": meta.get("model"),
        "body": body.strip(),
        "variables": [str(name) for name in variables],
        "mtime": path.stat().st_mtime,
        "builtin": bool(meta.get("builtin")),
    }


def list_prompts() -> list[dict]:
    config.ensure_dirs()
    prompts: list[dict] = []
    for path in sorted(config.PROMPTS_DIR.rglob("*.md")):
        prompt = _prompt_from_file(path)
        if prompt:
            prompts.append(prompt)
    prompts.sort(key=lambda item: (item["folder"], item["title"].lower()))
    return prompts


def get_prompt(prompt_id: str) -> dict | None:
    path = (config.PROMPTS_DIR / prompt_id).resolve()
    try:
        path.relative_to(config.PROMPTS_DIR.resolve())
    except ValueError:
        return None
    if not path.is_file():
        return None
    return _prompt_from_file(path)


def _slugify(title: str, fallback: str = "prompt") -> str:
    ascii_title = title.lower().replace(" ", "-")
    slug = SAFE_SLUG.sub("-", ascii_title).strip("-")
    return slug or fallback


def save_prompt(data: dict) -> dict:
    """Создаёт или перезаписывает .md файл промта."""
    title = (data.get("title") or "").strip() or "Без названия"
    folder = (data.get("folder") or "").strip().strip("/")
    if folder and ".." in folder:
        raise ValueError("Недопустимое имя папки")

    file_name = (data.get("file") or "").strip()
    if file_name:
        if ".." in file_name or file_name.startswith("/"):
            raise ValueError("Недопустимое имя файла")
        if not file_name.endswith(".md"):
            file_name += ".md"
    else:
        file_name = f"{_slugify(title)}.md"

    target = (config.PROMPTS_DIR / folder / file_name).resolve()
    try:
        target.relative_to(config.PROMPTS_DIR.resolve())
    except ValueError as exc:
        raise ValueError("Путь вне папки prompts") from exc
    target.parent.mkdir(parents=True, exist_ok=True)

    meta: dict[str, Any] = {"title": title}
    if data.get("description"):
        meta["description"] = data["description"]
    tags = data.get("tags") or []
    if isinstance(tags, str):
        tags = [tag.strip() for tag in tags.split(",") if tag.strip()]
    if tags:
        meta["tags"] = tags
    if data.get("mode") in {"system", "insert"}:
        meta["mode"] = data["mode"]
    if data.get("model"):
        meta["model"] = data["model"]
    if isinstance(data.get("thinking"), bool):
        meta["thinking"] = data["thinking"]
    if isinstance(data.get("web_search"), bool):
        meta["web_search"] = data["web_search"]

    body = (data.get("body") or "").strip()
    variables = sorted(set(VAR_RE.findall(body)))
    if variables:
        meta["variables"] = variables

    header = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    target.write_text(f"---\n{header}\n---\n\n{body}\n", encoding="utf-8")
    return _prompt_from_file(target)


def delete_prompt(prompt_id: str) -> bool:
    path = (config.PROMPTS_DIR / prompt_id).resolve()
    try:
        path.relative_to(config.PROMPTS_DIR.resolve())
    except ValueError:
        return False
    if path.is_file():
        path.unlink()
        return True
    return False
