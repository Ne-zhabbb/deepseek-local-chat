import pytest

from app import config, db


@pytest.fixture()
def database(tmp_path, monkeypatch, clean_config):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "app.db")
    config.ensure_dirs()
    db.init_db()
    return db


def test_chat_defaults_and_filters(database):
    folder = database.create_folder("Работа")
    chat = database.create_chat(folder_id=folder["id"])
    assert chat["folder_id"] == folder["id"]
    assert chat["model"] == config.CONFIG["model_default"]
    assert chat["thinking"] is True
    assert chat["title_locked"] is False

    listed = database.list_chats(folder_id=folder["id"])
    assert [item["id"] for item in listed] == [chat["id"]]
    assert listed[0]["folder_name"] == "Работа"

    database.update_chat(chat["id"], archived=True)
    assert database.list_chats(folder_id=folder["id"]) == []
    assert database.list_chats(archived=True)[0]["id"] == chat["id"]

    database.update_chat(chat["id"], archived=False, pinned=True)
    assert database.list_chats()[0]["pinned"] is True

    database.delete_folder(folder["id"])
    assert database.get_chat(chat["id"])["folder_id"] is None


def test_folder_validation(database):
    folder = database.create_folder("Идеи")
    with pytest.raises(ValueError):
        database.create_folder("идеи")
    with pytest.raises(ValueError):
        database.create_folder("")
    renamed = database.rename_folder(folder["id"], "Проекты")
    assert renamed["name"] == "Проекты"
    assert database.delete_folder(folder["id"]) is True
    assert database.delete_folder(folder["id"]) is False


def test_messages_crud(database):
    chat = database.create_chat()
    first = database.add_message(chat["id"], "user", "привет")
    second = database.add_message(chat["id"], "assistant", "ответ", reasoning="думал",
                                  error_text=None, cost_usd=0.01)
    assert [m["id"] for m in database.list_messages(chat["id"])] == [first["id"], second["id"]]
    assert database.get_message(second["id"])["reasoning"] == "думал"

    database.add_message(chat["id"], "user", "ещё")
    database.delete_messages_after(chat["id"], first["id"])
    assert [m["id"] for m in database.list_messages(chat["id"])] == [first["id"]]

    database.delete_message(first["id"])
    assert database.list_messages(chat["id"]) == []


def test_ledger_survives_chat_delete(database):
    chat = database.create_chat()
    message = database.add_message(chat["id"], "assistant", "ok", prompt_tokens=1000,
                                   completion_tokens=500, cost_usd=0.5)
    database.add_usage_entry(
        chat["id"], message["id"], chat["model"],
        {"prompt_tokens": 1000, "cache_hit_tokens": 100, "completion_tokens": 500},
        0.5, peak=True,
    )
    stats = database.usage_stats(30)
    assert stats["cost_usd"] == pytest.approx(0.5)
    assert stats["messages"] == 1

    database.delete_chat(chat["id"])
    assert database.list_messages(chat["id"]) == []
    assert database.usage_stats(30)["cost_usd"] == pytest.approx(0.5)
    by_model = database.usage_by_model(30)
    assert by_model[0]["model"] == chat["model"]


def test_usage_entry_ignores_empty(database):
    chat = database.create_chat()
    assert database.add_usage_entry(
        chat["id"], None, chat["model"],
        {"prompt_tokens": 0, "cache_hit_tokens": 0, "completion_tokens": 0},
        0.0,
    ) is None
    assert database.usage_stats(30)["messages"] == 0
