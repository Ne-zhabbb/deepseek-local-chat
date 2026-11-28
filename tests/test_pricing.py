from datetime import datetime, timezone

import pytest

from app import pricing

OFF_PEAK = datetime(2026, 11, 23, 5, 0, tzinfo=timezone.utc)  # понедельник, вне peak
PEAK = datetime(2026, 11, 23, 2, 0, tzinfo=timezone.utc)


def test_peak_boundaries(clean_config):
    assert pricing.is_peak(PEAK)
    assert pricing.is_peak(datetime(2026, 11, 23, 3, 59, tzinfo=timezone.utc))
    assert not pricing.is_peak(datetime(2026, 11, 23, 4, 0, tzinfo=timezone.utc))
    assert pricing.is_peak(datetime(2026, 11, 23, 6, 0, tzinfo=timezone.utc))
    assert not pricing.is_peak(datetime(2026, 11, 23, 10, 0, tzinfo=timezone.utc))
    assert not pricing.is_peak(datetime(2026, 11, 28, 2, 0, tzinfo=timezone.utc))  # суббота


def test_peak_can_ignore_weekend_rule(clean_config):
    clean_config["pricing"]["weekdays_only"] = False
    assert pricing.is_peak(datetime(2026, 11, 28, 2, 0, tzinfo=timezone.utc))


def test_cost_splits_cache_and_output(clean_config):
    cost = pricing.compute_cost("deepseek-flash", 1_000_000, 400_000, 100_000, OFF_PEAK)
    expected = (400_000 * 0.003 + 600_000 * 0.15 + 100_000 * 0.6) / 1_000_000
    assert cost == pytest.approx(expected)


def test_peak_doubles_cost(clean_config):
    off = pricing.compute_cost("deepseek-flash", 1_000_000, 0, 1_000_000, OFF_PEAK)
    peak = pricing.compute_cost("deepseek-flash", 1_000_000, 0, 1_000_000, PEAK)
    assert peak == pytest.approx(off * 2)


def test_custom_prices_and_windows(clean_config):
    clean_config["pricing"]["prices"]["deepseek-flash"] = {"hit": 0, "miss": 1, "out": 2}
    clean_config["pricing"]["peak_windows"] = [[12, 13]]
    clean_config["pricing"]["peak_multiplier"] = 3
    cost = pricing.compute_cost("deepseek-flash", 1_000_000, 0, 1_000_000, OFF_PEAK)
    assert cost == pytest.approx(3.0)
    assert pricing.is_peak(datetime(2026, 11, 23, 12, 30, tzinfo=timezone.utc))
    assert not pricing.is_peak(PEAK)


def test_unknown_model_uses_fallback(clean_config):
    cost = pricing.compute_cost("unknown-model", 1_000_000, 0, 0, OFF_PEAK)
    assert cost == pytest.approx(0.15)


def test_pricing_table_reports_rules(clean_config):
    table = pricing.pricing_table()
    assert table["peak_multiplier"] == 2.0
    assert table["peak_windows"] == [[1, 4], [6, 10]]
    assert "deepseek-v4-pro" in table["prices"]
