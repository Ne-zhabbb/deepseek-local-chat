"""Конфигурация приложения: пути, config.json, .env.

Настройки из config.json можно менять из интерфейса (PUT /api/config).
Пути можно переопределить переменными окружения — это удобно для тестов:
DEEPSEEK_CONFIG_PATH, DEEPSEEK_DATA_DIR, DEEPSEEK_DB_PATH, DEEPSEEK_PROMPTS_DIR.
"""
from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.getenv("DEEPSEEK_CONFIG_PATH") or (ROOT / "config.json"))
ENV_PATH = ROOT / ".env"
DATA_DIR = Path(os.getenv("DEEPSEEK_DATA_DIR") or (ROOT / "data"))
WEB_DIR = ROOT / "web"
PROMPTS_DIR = Path(os.getenv("DEEPSEEK_PROMPTS_DIR") or (ROOT / "prompts"))
DB_PATH = Path(os.getenv("DEEPSEEK_DB_PATH") or (DATA_DIR / "app.db"))
UPLOADS_DIR = Path(os.getenv("DEEPSEEK_UPLOADS_DIR") or (DATA_DIR / "uploads"))

load_dotenv(ENV_PATH)

MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,63}$")
EFFORTS = ("low", "high", "max")
THEMES = ("dark", "light")
CAPABILITY_KEYS = ("tools", "title", "vision")
VISION_DETAILS = ("low", "auto", "high", "original")

# Цены — доллары за 1M токенов в off-peak (в peak-часы умножаются на peak_multiplier).
DEFAULT_PRICES: dict[str, dict[str, float]] = {
    "deepseek-flash": {"hit": 0.003, "miss": 0.15, "out": 0.60},
    "deepseek-v4-pro": {"hit": 0.022, "miss": 0.66, "out": 1.98},
}

DEFAULT_CONFIG: dict = {
    "host": "127.0.0.1",
    "port": 8000,
    "auto_open_browser": True,
    "theme": "dark",
    "lang": "ru",
    "send_on_enter": True,
    "model_default": "deepseek-flash",
    "models": ["deepseek-flash", "deepseek-v4-pro"],
    # tools — веб-поиск и чтение ссылок, title — авто-заголовок, vision — приём картинок
    "model_capabilities": {
        "deepseek-flash": {"tools": True, "title": True, "vision": True},
        "deepseek-v4-pro": {"tools": False, "title": False, "vision": False},
    },
    "max_context_chars": 400_000,
    "max_output_tokens": 16_384,
    "request_timeout_sec": 600,
    # Детализация картинок: low — быстрее и дешевле, auto/high/original — полное разрешение.
    "vision_detail": "auto",
    "defaults": {
        "thinking": True,
        "reasoning_effort": "high",
        "web_search": False,
        "read_url": True,
        "temperature": None,
        "top_p": None,
        "max_tokens": None,
    },
    "pricing": {
        "peak_multiplier": 2.0,
        "peak_windows": [[1, 4], [6, 10]],
        "weekdays_only": True,
        "prices": copy.deepcopy(DEFAULT_PRICES),
    },
}

MODEL_CAPABILITY_FALLBACK = {"tools": False, "title": False, "vision": False}


def _deep_merge(base: dict, extra: dict) -> dict:
    result = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def defaults() -> dict:
    """Копия заводских настроек (для кнопки «Сбросить»)."""
    return copy.deepcopy(DEFAULT_CONFIG)


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        return defaults()
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return defaults()
    if not isinstance(raw, dict):
        return defaults()
    return _deep_merge(defaults(), raw)


CONFIG = load_config()

BASE_URL = (os.getenv("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").rstrip("/")
API_KEY = (os.getenv("DEEPSEEK_API_KEY") or "").strip()


def has_api_key() -> bool:
    """Ключ выглядит рабочим (а не заглушкой из .env.example)."""
    if not API_KEY.startswith("sk-") or len(API_KEY) < 20:
        return False
    lowered = API_KEY.lower()
    return "вставь" not in lowered and "xxxx" not in lowered


def key_hint() -> str:
    """Маска ключа для интерфейса: sk-abc…wxyz."""
    if not API_KEY:
        return ""
    if len(API_KEY) <= 10:
        return API_KEY[:3] + "…"
    return f"{API_KEY[:6]}…{API_KEY[-4:]}"


def model_capabilities(model: str | None) -> dict:
    caps = (CONFIG.get("model_capabilities") or {}).get(model or "")
    result = dict(MODEL_CAPABILITY_FALLBACK)
    if isinstance(caps, dict):
        for key in CAPABILITY_KEYS:
            if key in caps:
                result[key] = bool(caps[key])
    return result


def ensure_dirs() -> None:
    for path in (DATA_DIR, WEB_DIR, PROMPTS_DIR, UPLOADS_DIR):
        path.mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------- валидация


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name}: ожидается true/false")
    return value


def _require_int(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name}: ожидается целое число")
    if not low <= value <= high:
        raise ValueError(f"{name}: допустимо от {low} до {high}")
    return value


def _require_number(value: Any, name: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name}: ожидается число")
    if not low <= float(value) <= high:
        raise ValueError(f"{name}: допустимо от {low} до {high}")
    return float(value)


def _optional_number(value: Any, name: str, low: float, high: float) -> float | None:
    if value is None:
        return None
    return _require_number(value, name, low, high)


def _validate_models(raw: Any) -> list[str]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("models: нужен непустой список моделей")
    if len(raw) > 30:
        raise ValueError("models: слишком много моделей (максимум 30)")
    models: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError("models: каждая модель — строка")
        name = item.strip()
        if not MODEL_NAME_RE.fullmatch(name):
            raise ValueError(f"models: недопустимое имя «{item}» (буквы, цифры, . _ : -)")
        if name not in models:
            models.append(name)
    return models


def _validate_capabilities(raw: Any, models: list[str]) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("model_capabilities: ожидается объект")
    result: dict[str, dict] = {}
    for model in models:
        item = raw.get(model) or {}
        if not isinstance(item, dict):
            raise ValueError(f"model_capabilities.{model}: ожидается объект")
        fallback = DEFAULT_CONFIG["model_capabilities"].get(model) or MODEL_CAPABILITY_FALLBACK
        result[model] = {
            key: bool(item.get(key, fallback.get(key, False))) for key in CAPABILITY_KEYS
        }
    return result


def _validate_defaults(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("defaults: ожидается объект")
    result = copy.deepcopy(DEFAULT_CONFIG["defaults"])
    if "thinking" in raw:
        result["thinking"] = _require_bool(raw["thinking"], "defaults.thinking")
    if "web_search" in raw:
        result["web_search"] = _require_bool(raw["web_search"], "defaults.web_search")
    if "read_url" in raw:
        result["read_url"] = _require_bool(raw["read_url"], "defaults.read_url")
    if "reasoning_effort" in raw:
        if raw["reasoning_effort"] not in EFFORTS:
            raise ValueError("defaults.reasoning_effort: low | high | max")
        result["reasoning_effort"] = raw["reasoning_effort"]
    if "temperature" in raw:
        result["temperature"] = _optional_number(raw["temperature"], "defaults.temperature", 0, 2)
    if "top_p" in raw:
        result["top_p"] = _optional_number(raw["top_p"], "defaults.top_p", 0, 1)
    if "max_tokens" in raw:
        result["max_tokens"] = (
            None
            if raw["max_tokens"] is None
            else _require_int(raw["max_tokens"], "defaults.max_tokens", 1, 393_216)
        )
    return result


def _validate_pricing(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("pricing: ожидается объект")
    result = copy.deepcopy(DEFAULT_CONFIG["pricing"])
    if "peak_multiplier" in raw:
        result["peak_multiplier"] = _require_number(
            raw["peak_multiplier"], "pricing.peak_multiplier", 1, 10
        )
    if "weekdays_only" in raw:
        result["weekdays_only"] = _require_bool(raw["weekdays_only"], "pricing.weekdays_only")
    if "peak_windows" in raw:
        windows = raw["peak_windows"]
        if not isinstance(windows, list):
            raise ValueError("pricing.peak_windows: ожидается список [начало, конец]")
        checked = []
        for window in windows:
            if not isinstance(window, (list, tuple)) or len(window) != 2:
                raise ValueError("pricing.peak_windows: каждая пара — [начало, конец]")
            start = _require_int(window[0], "peak_windows.start", 0, 23)
            end = _require_int(window[1], "peak_windows.end", 1, 24)
            if start >= end:
                raise ValueError("pricing.peak_windows: начало должно быть меньше конца")
            checked.append([start, end])
        result["peak_windows"] = checked
    if "prices" in raw:
        prices = raw["prices"]
        if not isinstance(prices, dict):
            raise ValueError("pricing.prices: ожидается объект")
        merged = copy.deepcopy(result["prices"])
        for model, item in prices.items():
            if not isinstance(item, dict):
                raise ValueError(f"pricing.prices.{model}: ожидается объект")
            base = merged.get(model) or DEFAULT_PRICES.get(model) or {"hit": 0, "miss": 0, "out": 0}
            merged[model] = {
                key: _require_number(item.get(key, base[key]), f"pricing.{model}.{key}", 0, 10_000)
                for key in ("hit", "miss", "out")
            }
        result["prices"] = merged
    return result

def _validate_config(candidate: dict) -> dict:
    host = candidate.get("host", DEFAULT_CONFIG["host"])
    if not isinstance(host, str) or not host.strip() or len(host) > 120:
        raise ValueError("host: недопустимое значение")
    theme = candidate.get("theme", "dark")
    if theme not in THEMES:
        raise ValueError("theme: dark | light")
    lang = candidate.get("lang", "ru")
    if not isinstance(lang, str) or len(lang) > 12:
        raise ValueError("lang: недопустимое значение")
    vision_detail = candidate.get("vision_detail", "auto")
    if vision_detail not in VISION_DETAILS:
        raise ValueError("vision_detail: low | auto | high | original")
    models = _validate_models(candidate.get("models"))
    model_default = candidate.get("model_default")
    if model_default not in models:
        raise ValueError("model_default: модель должна входить в список models")

    return {
        "host": host.strip(),
        "port": _require_int(candidate.get("port", 8000), "port", 1, 65_535),
        "auto_open_browser": _require_bool(
            candidate.get("auto_open_browser", True), "auto_open_browser"
        ),
        "theme": theme,
        "lang": lang,
        "send_on_enter": _require_bool(candidate.get("send_on_enter", True), "send_on_enter"),
        "model_default": model_default,
        "models": models,
        "model_capabilities": _validate_capabilities(candidate.get("model_capabilities"), models),
        "max_context_chars": _require_int(
            candidate.get("max_context_chars", 400_000), "max_context_chars", 1_000, 2_000_000
        ),
        "max_output_tokens": _require_int(
            candidate.get("max_output_tokens", 16_384), "max_output_tokens", 1, 393_216
        ),
        "request_timeout_sec": _require_int(
            candidate.get("request_timeout_sec", 600), "request_timeout_sec", 10, 3_600
        ),
        "vision_detail": vision_detail,
        "defaults": _validate_defaults(candidate.get("defaults")),
        "pricing": _validate_pricing(candidate.get("pricing")),
    }


def _write_config(data: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp = CONFIG_PATH.with_suffix(CONFIG_PATH.suffix + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)


def save_config(patch: dict) -> dict:
    """Проверяет и сохраняет изменения настроек, обновляя CONFIG на лету."""
    if not isinstance(patch, dict):
        raise ValueError("Ожидается объект настроек")
    candidate = _deep_merge(copy.deepcopy(CONFIG), patch)
    clean = _validate_config(candidate)
    _write_config(clean)
    CONFIG.clear()
    CONFIG.update(clean)
    return copy.deepcopy(clean)


def reset_config() -> dict:
    clean = _validate_config(defaults())
    _write_config(clean)
    CONFIG.clear()
    CONFIG.update(clean)
    return copy.deepcopy(clean)
