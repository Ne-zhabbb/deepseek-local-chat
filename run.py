"""Запуск локальной веб-версии DeepSeek.

    python run.py             — сервер + браузер
    python run.py --window    — сервер + отдельное окно (нужен pywebview)
    python run.py --no-browser
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from app import config, db  # noqa: E402


def _open_browser(url: str) -> None:
    time.sleep(1.5)
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001 - браузер не критичен
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Локальный DeepSeek Chat")
    parser.add_argument("--window", action="store_true", help="Открыть в отдельном окне (pywebview)")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--no-browser", action="store_true", help="Не открывать браузер")
    args = parser.parse_args()

    host = args.host or config.CONFIG.get("host", "127.0.0.1")
    port = args.port or int(config.CONFIG.get("port", 8000))
    url = f"http://{host}:{port}/"

    db.init_db()

    if config.has_api_key():
        print("[ok] Ключ DeepSeek загружен из .env")
    else:
        print("[!] DEEPSEEK_API_KEY не задан в .env — интерфейс откроется, но запросы не пройдут.")
        print("    Открой .env, вставь ключ sk-... и перезапусти.")

    print(f"[i] Адрес: {url}")
    print("[i] Остановка: Ctrl+C")

    if args.window:
        try:
            from app.desktop import run_window
        except ImportError:
            print("[!] Для режима окна установи pywebview: .venv\\Scripts\\python.exe -m pip install pywebview")
            return
        run_window(url, host, port)
        return

    if not args.no_browser and config.CONFIG.get("auto_open_browser", True):
        threading.Thread(target=_open_browser, args=(url,), daemon=True).start()

    uvicorn.run("app.server:app", host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
