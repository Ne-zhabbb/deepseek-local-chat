"""Подготовка окружения для тестов: временные пути, без реальных данных."""
from __future__ import annotations

import copy
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEST_DIR = Path(tempfile.mkdtemp(prefix="deepseek-tests-"))
os.environ["DEEPSEEK_CONFIG_PATH"] = str(TEST_DIR / "config.json")
os.environ["DEEPSEEK_DATA_DIR"] = str(TEST_DIR / "data")
os.environ["DEEPSEEK_DB_PATH"] = str(TEST_DIR / "data" / "app.db")
os.environ["DEEPSEEK_PROMPTS_DIR"] = str(TEST_DIR / "prompts")
os.environ["DEEPSEEK_UPLOADS_DIR"] = str(TEST_DIR / "data" / "uploads")

import pytest  # noqa: E402

from app import config  # noqa: E402


@pytest.fixture()
def clean_config(monkeypatch):
    """Изолирует изменяемый CONFIG между тестами."""
    monkeypatch.setattr(config, "CONFIG", copy.deepcopy(config.DEFAULT_CONFIG))
    return config.CONFIG
