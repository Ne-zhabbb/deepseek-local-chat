import base64
import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import attachments, config, db, deepseek, pricing, server

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode("ascii")


async def _fake_balance():
    return {"ok": False, "error": "не проверяется в тесте"}


@pytest.fixture()
def api_client(monkeypatch, clean_config):
    for suffix in ("", "-wal", "-shm"):
        Path(str(config.DB_PATH) + suffix).unlink(missing_ok=True)
    config.ensure_dirs()
    for path in config.UPLOADS_DIR.glob("*"):
        if path.is_file():
            path.unlink()
    db.init_db()
    monkeypatch.setattr(pricing, "is_peak", lambda moment=None: False)
    monkeypatch.setattr(deepseek, "get_balance", _fake_balance)
    with TestClient(server.app, raise_server_exceptions=True) as test_client:
        yield test_client


def upload_png(client, name="pixel.png"):
    response = client.post(
        "/api/uploads",
        json={"data": PNG_DATA_URL, "name": name},
    )
    assert response.status_code == 200, response.text
    return response.json()


def make_chat(client, model="deepseek-flash"):
    response = client.post("/api/chats", json={"model": model})
    assert response.status_code == 200, response.text
    return response.json()


def test_upload_roundtrip_and_validation(api_client):
    meta = upload_png(api_client, "Мой скриншот.png")
    assert set(meta) == {"id", "name", "mime", "size"}
    assert len(meta["id"]) == 32
    assert meta["mime"] == "image/png"
    assert meta["size"] == len(PNG_BYTES)
    assert meta["name"] == "Мой скриншот.png"

    file_response = api_client.get(f"/api/uploads/{meta['id']}")
    assert file_response.status_code == 200
    assert file_response.content == PNG_BYTES
    assert file_response.headers["content-type"].startswith("image/png")
    assert api_client.get("/api/uploads/not-an-id").status_code == 404

    bad_type = api_client.post(
        "/api/uploads",
        json={"data": "data:image/svg+xml;base64,PHN2Zy8+", "name": "x.svg"},
    )
    assert bad_type.status_code == 400

    mismatch = api_client.post(
        "/api/uploads",
        json={
            "data": "data:image/jpeg;base64," + base64.b64encode(PNG_BYTES).decode("ascii"),
            "name": "x.jpg",
        },
    )
    assert mismatch.status_code == 400

    fake_base64 = api_client.post(
        "/api/uploads",
        json={"data": "data:image/png;base64,!!!", "name": "x.png"},
    )
    assert fake_base64.status_code == 400

    not_image = api_client.post(
        "/api/uploads",
        json={
            "data": "data:image/png;base64," + base64.b64encode(b"hello").decode("ascii"),
            "name": "x.png",
        },
    )
    assert not_image.status_code == 400


def test_attachment_metadata_and_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "UPLOADS_DIR", tmp_path / "uploads")
    meta = attachments.save_data_url(PNG_DATA_URL, "pixel.png")
    assert attachments.resolve(meta["id"]).is_file()
    assert attachments.metadata(meta["id"], "другое.png")["name"] == "другое.png"
    assert attachments.load_ref({"id": meta["id"], "name": "pixel.png"})["mime"] == "image/png"
    with pytest.raises(ValueError):
        attachments.load_ref({"id": "../secret", "name": "x.png"})

    assert attachments.cleanup_unused({meta["id"]}, max_age_hours=-1) == 0
    assert attachments.cleanup_unused(set(), max_age_hours=-1) == 1
    assert attachments.resolve(meta["id"]) is None


def test_send_multimodal_payload_and_vision_guard(api_client, monkeypatch, clean_config):
    captured = []

    async def fake_stream(payload):
        captured.append(payload)
        yield {
            "type": "finish",
            "reason": "stop",
            "server_tool_calls": None,
            "annotations": None,
            "usage": {
                "prompt_tokens": 10,
                "cache_hit_tokens": 0,
                "completion_tokens": 5,
                "total_tokens": 15,
            },
        }

    monkeypatch.setattr(deepseek, "stream_chat", fake_stream)
    clean_config["vision_detail"] = "high"
    meta = upload_png(api_client, "pixel.png")
    chat = make_chat(api_client)

    response = api_client.post(
        f"/api/chats/{chat['id']}/messages",
        json={"content": "Что на картинке?", "attachments": [meta]},
    )
    assert response.status_code == 200, response.text
    sent = captured[0]["messages"][-1]
    assert sent["role"] == "user"
    assert sent["content"][0] == {"type": "text", "text": "Что на картинке?"}
    image = sent["content"][1]
    assert image["type"] == "image_url"
    assert image["image_url"]["url"].startswith("data:image/png;base64,")
    assert image["image_url"]["detail"] == "high"

    detail = api_client.get(f"/api/chats/{chat['id']}").json()
    user_message = detail["messages"][0]
    assert user_message["attachments"][0]["id"] == meta["id"]

    markdown = api_client.get(f"/api/chats/{chat['id']}/export").json()["content"]
    assert f"![pixel.png](/api/uploads/{meta['id']})" in markdown

    pro = make_chat(api_client, "deepseek-v4-pro")
    rejected = api_client.post(
        f"/api/chats/{pro['id']}/messages",
        json={"content": "смотри", "attachments": [meta]},
    )
    assert rejected.status_code == 400
    assert "не поддерживает картинки" in rejected.json()["detail"]

    # Удаление сообщения убирает и файл вложения.
    api_client.delete(f"/api/messages/{user_message['id']}")
    assert not attachments.resolve(meta["id"])


def test_export_all_zip_contains_data_files_and_no_key(
    api_client, monkeypatch, clean_config
):
    captured = []

    async def fake_stream(payload):
        captured.append(payload)
        yield {
            "type": "finish",
            "reason": "stop",
            "server_tool_calls": None,
            "annotations": None,
            "usage": {
                "prompt_tokens": 3,
                "cache_hit_tokens": 0,
                "completion_tokens": 2,
                "total_tokens": 5,
            },
        }

    monkeypatch.setattr(deepseek, "stream_chat", fake_stream)
    monkeypatch.setattr(config, "API_KEY", "sk-test-secret-should-never-leak")
    clean_config["api_key"] = "sk-test-secret-should-never-leak"
    config.PROMPTS_DIR.mkdir(parents=True, exist_ok=True)
    (config.PROMPTS_DIR / "test.md").write_text("# Тест\n", encoding="utf-8")

    meta = upload_png(api_client, "pixel.png")
    chat = make_chat(api_client)
    api_client.post(
        f"/api/chats/{chat['id']}/messages",
        json={"content": "картинка", "attachments": [meta]},
    )

    response = api_client.get("/api/export/all")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    assert "deepseek-local-export-" in response.headers["content-disposition"]

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = set(archive.namelist())
        assert {"data.json", "README.txt"} <= names
        assert f"uploads/{meta['id']}.png" in names
        assert "prompts/test.md" in names
        combined = b"".join(
            archive.read(name) for name in names if not name.endswith(".png")
        )
        assert b"sk-test-secret-should-never-leak" not in combined
        assert not any(name == ".env" or name.endswith("/.env") for name in names)
        data = json.loads(archive.read("data.json"))
        assert data["format"] == "deepseek-local-export"
        assert data["chats"][0]["id"] == chat["id"]
        assert data["messages"][0]["attachments"][0]["id"] == meta["id"]
        assert data["usage_ledger"][0]["model"] == "deepseek-flash"
        assert "api_key" not in data["config"]
