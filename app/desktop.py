"""Окно-приложение на pywebview (необязательный режим `python run.py --window`).

Модуль импортирует webview на верхнем уровне: если пакет не установлен,
run.py печатает подсказку про `pip install pywebview`.
"""
from __future__ import annotations

import threading
import time

import uvicorn
import webview  # noqa: F401 - ImportError перехватывает run.py


def run_window(url: str, host: str, port: int) -> None:
    """Поднимает uvicorn в фоновом потоке и открывает нативное окно."""
    server = uvicorn.Server(
        uvicorn.Config("app.server:app", host=host, port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, name="uvicorn-window", daemon=True)
    thread.start()

    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)

    webview.create_window(
        "DeepSeek — локальный чат",
        url,
        width=1280,
        height=860,
        min_size=(900, 600),
    )
    try:
        webview.start()
    finally:
        server.should_exit = True
        thread.join(timeout=5)
