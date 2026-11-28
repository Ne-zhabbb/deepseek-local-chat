import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, db, deepseek, pricing, server


async def fake_stream(payload):
    yield {"type": "reasoning", "text": "думаю"}
    yield {"type": "content", "text": "Привет!"}
    yield {"type": "title", "title": "Тестовый чат"}
    yield {
        "type": "finish",
        "reason": "stop",
        "server_tool_calls": None,
        "annotations": None,
        "usage": {
            "prompt_tokens": 1000,
            "cache_hit_tokens": 400,
            "completion_tokens": 500,
            "total_tokens": 1500,
        },
    }


async def fake_balance():
    return {
        "ok": True,
        "available": True,
        "balances": [{"currency": "USD", "total": "8.00", "granted": "0", "topped_up": "8.00"}],
    }


@pytest.fixture()
def client(monkeypatch, clean_config):
    for suffix in ("", "-wal", "-shm"):
        Path(str(config.DB_PATH) + suffix).unlink(missing_ok=True)
    config.ensure_dirs()
    for path in config.UPLOADS_DIR.glob("*"):
        if path.is_file():
            path.unlink()
    db.init_db()
    monkeypatch.setattr(deepseek, "stream_chat", fake_stream)
    monkeypatch.setattr(deepseek, "get_balance", fake_balance)
    monkeypatch.setattr(pricing, "is_peak", lambda moment=None: False)
    with TestClient(server.app) as test_client:
        yield test_client


def sse_events(response):
    return [
        json.loads(line[5:].strip())
        for line in response.text.splitlines()
        if line.startswith("data:")
    ]


def make_chat(client, **body):
    response = client.post("/api/chats", json=body or {"model": "deepseek-flash"})
    assert response.status_code == 200, response.text
    return response.json()


def test_health_and_config(client):
    health = client.get("/api/health").json()
    assert health["ok"] is True
    assert health["balance"]["ok"] is True
    assert health["balance"]["balances"][0]["currency"] == "USD"

    cfg = client.get("/api/config").json()
    assert cfg["model_capabilities"]["deepseek-v4-pro"]["tools"] is False
    assert cfg["factory_defaults"]["model_default"] == "deepseek-flash"
    assert cfg["limits"]["max_output_tokens"] == 393216


def test_stream_message_saves_everything(client):
    chat = make_chat(client)
    response = client.post(f"/api/chats/{chat['id']}/messages", json={"content": "привет"})
    assert response.status_code == 200
    events = sse_events(response)
    types = [event["type"] for event in events]
    assert types.count("reasoning") == 1
    assert types.count("content") == 1
    done = next(event for event in events if event["type"] == "done")
    assert done["status"] == "done"

    detail = client.get(f"/api/chats/{chat['id']}").json()
    assistant = detail["messages"][-1]
    assert assistant["content"] == "Привет!"
    assert assistant["reasoning"] == "думаю"
    assert assistant["prompt_tokens"] == 1000
    assert assistant["cache_hit_tokens"] == 400
    assert assistant["completion_tokens"] == 500
    assert detail["chat"]["title"] == "Тестовый чат"

    expected = pricing.compute_cost("deepseek-flash", 1000, 400, 500)
    assert assistant["cost_usd"] == pytest.approx(expected)

    usage = client.get("/api/usage").json()
    assert usage["month"]["cost_usd"] == pytest.approx(expected)
    assert usage["by_model"][0]["model"] == "deepseek-flash"

    exported = client.get(f"/api/chats/{chat['id']}/export").json()
    assert "Привет!" in exported["content"]
    assert exported["filename"] == f"chat-{chat['id']}.md"


def test_ledger_survives_chat_delete(client):
    chat = make_chat(client)
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "привет"})
    expected = pricing.compute_cost("deepseek-flash", 1000, 400, 500)
    client.delete(f"/api/chats/{chat['id']}")
    usage = client.get("/api/usage").json()
    assert usage["month"]["cost_usd"] == pytest.approx(expected)
    assert client.get(f"/api/chats/{chat['id']}").status_code == 404


def test_error_is_saved_with_text(client, monkeypatch):
    async def failing(payload):
        raise deepseek.DeepSeekError("Ключ отклонён (401).", 401, "{}")
        yield  # pragma: no cover

    monkeypatch.setattr(deepseek, "stream_chat", failing)
    chat = make_chat(client)
    response = client.post(f"/api/chats/{chat['id']}/messages", json={"content": "привет"})
    events = sse_events(response)
    assert any(event["type"] == "error" for event in events)

    detail = client.get(f"/api/chats/{chat['id']}").json()
    assistant = detail["messages"][-1]
    assert assistant["status"] == "error"
    assert "401" in assistant["error_text"]
    assert assistant["cost_usd"] == 0

def test_chat_patch_validation(client):
    chat = make_chat(client)
    assert client.patch(f"/api/chats/{chat['id']}", json={"temperature": 5}).status_code == 400
    assert client.patch(f"/api/chats/{chat['id']}", json={"max_tokens": 0}).status_code == 400
    assert client.patch(f"/api/chats/{chat['id']}", json={"model": "nope"}).status_code == 400
    assert client.patch(f"/api/chats/{chat['id']}", json={"title": "  "}).status_code == 400

    ok = client.patch(f"/api/chats/{chat['id']}", json={
        "title": "Мой чат", "temperature": 0.2, "top_p": 0.8, "max_tokens": 2048,
        "pinned": True,
    })
    assert ok.status_code == 200
    data = ok.json()
    assert data["title"] == "Мой чат" and data["title_locked"] is True
    assert data["temperature"] == pytest.approx(0.2)
    assert data["max_tokens"] == 2048


def test_folders_api(client):
    folder = client.post("/api/folders", json={"name": "Работа"}).json()
    assert folder["name"] == "Работа"
    assert client.post("/api/folders", json={"name": "работа"}).status_code == 400

    chat = make_chat(client, model="deepseek-flash", folder_id=folder["id"])
    assert chat["folder_id"] == folder["id"]
    listed = client.get("/api/chats", params={"folder_id": folder["id"]}).json()["chats"]
    assert [item["id"] for item in listed] == [chat["id"]]

    renamed = client.patch(f"/api/folders/{folder['id']}", json={"name": "Проекты"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Проекты"

    assert client.delete(f"/api/folders/{folder['id']}").status_code == 200
    assert client.get(f"/api/chats/{chat['id']}").json()["chat"]["folder_id"] is None


def test_config_update_and_validation(client):
    assert client.put("/api/config", json={"port": 0}).status_code == 400
    assert client.put("/api/config", json={"models": []}).status_code == 400
    assert client.put("/api/config", json={"vision_detail": "huge"}).status_code == 400

    response = client.put("/api/config", json={"theme": "light"})
    assert response.status_code == 200
    assert response.json()["theme"] == "light"
    assert client.get("/api/config").json()["theme"] == "light"

    reset = client.post("/api/config/reset")
    assert reset.status_code == 200
    assert reset.json()["theme"] == "dark"
