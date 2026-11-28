"""Цены DeepSeek и расчёт стоимости запроса.

Базовые цены — доллары за 1M токенов в off-peak; в peak-часы умножаются
на peak_multiplier. Данные из https://api-docs.deepseek.com/quick_start/pricing
Peak по умолчанию: 01:00–04:00 и 06:00–10:00 UTC, Пн–Пт (праздники КНР не учитываем).

Все значения можно переопределить в config.json → pricing (и в интерфейсе).
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone

from . import config

DEFAULT_WINDOWS: list[list[int]] = [[1, 4], [6, 10]]
FALLBACK_MODEL = "deepseek-flash"


def prices() -> dict[str, dict[str, float]]:
    """Итоговые цены: дефолтные, поверх них — значения из конфига."""
    result = copy.deepcopy(config.DEFAULT_PRICES)
    raw = (config.CONFIG.get("pricing") or {}).get("prices") or {}
    for model, item in raw.items():
        if not isinstance(item, dict):
            continue
        base = result.get(model) or {"hit": 0.0, "miss": 0.0, "out": 0.0}
        result[model] = {
            key: float(item.get(key, base[key]) or 0) for key in ("hit", "miss", "out")
        }
    return result


def peak_multiplier() -> float:
    value = (config.CONFIG.get("pricing") or {}).get("peak_multiplier", 2.0)
    try:
        return max(1.0, float(value))
    except (TypeError, ValueError):
        return 2.0


def peak_windows() -> list[list[int]]:
    raw = (config.CONFIG.get("pricing") or {}).get("peak_windows")
    windows: list[list[int]] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                try:
                    start, end = int(item[0]), int(item[1])
                except (TypeError, ValueError):
                    continue
                if 0 <= start < end <= 24:
                    windows.append([start, end])
    return windows or [list(window) for window in DEFAULT_WINDOWS]


def is_peak(moment: datetime | None = None) -> bool:
    """Сейчас дорогой тариф?"""
    now = moment or datetime.now(timezone.utc)
    weekdays_only = bool((config.CONFIG.get("pricing") or {}).get("weekdays_only", True))
    if weekdays_only and now.weekday() >= 5:  # суббота, воскресенье
        return False
    hour = now.hour
    return any(start <= hour < end for start, end in peak_windows())


def model_prices(model: str | None) -> dict[str, float]:
    table = prices()
    return table.get(model or FALLBACK_MODEL) or table.get(FALLBACK_MODEL) or {
        "hit": 0.0,
        "miss": 0.0,
        "out": 0.0,
    }


def compute_cost(
    model: str | None,
    prompt_tokens: int,
    cache_hit_tokens: int,
    completion_tokens: int,
    moment: datetime | None = None,
) -> float:
    """Стоимость в долларах. prompt_tokens — весь вход (включая кэш)."""
    table = model_prices(model)
    hit = max(0, min(cache_hit_tokens, prompt_tokens))
    miss = max(0, prompt_tokens - hit)
    cost = (
        hit * table["hit"]
        + miss * table["miss"]
        + max(0, completion_tokens) * table["out"]
    ) / 1_000_000
    if is_peak(moment):
        cost *= peak_multiplier()
    return round(cost, 8)


def pricing_table() -> dict:
    """Тарифы и правила для отображения в интерфейсе."""
    return {
        "prices": prices(),
        "peak_multiplier": peak_multiplier(),
        "peak_windows": peak_windows(),
        "weekdays_only": bool((config.CONFIG.get("pricing") or {}).get("weekdays_only", True)),
        "peak_now": is_peak(),
    }
