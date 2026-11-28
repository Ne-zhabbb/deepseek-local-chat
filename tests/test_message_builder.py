import base64

from app import attachments, config
from app.message_builder import build_messages, estimate_chars

PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(
    b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
).decode("ascii")


def test_system_prompt_goes_first():
    chat = {"system_prompt": "Ты — помощник"}
    rows = [{"role": "user", "content": "привет"}]
    messages = build_messages(chat, rows, include_reasoning=False)
    assert messages[0] == {"role": "system", "content": "Ты — помощник"}
    assert messages[1] == {"role": "user", "content": "привет"}


def test_history_starts_with_user():
    rows = [
        {"role": "assistant", "content": "старый ответ"},
        {"role": "user", "content": "вопрос"},
    ]
    messages = build_messages({}, rows, include_reasoning=False)
    assert messages == [{"role": "user", "content": "вопрос"}]


def test_empty_assistant_messages_skipped():
    rows = [
        {"role": "user", "content": "вопрос"},
        {"role": "assistant", "content": "", "reasoning": None, "server_tool_calls": None},
        {"role": "user", "content": "ещё"},
    ]
    messages = build_messages({}, rows, include_reasoning=False)
    assert [m["role"] for m in messages] == ["user", "user"]


def test_reasoning_only_with_tools():
    row = {
        "role": "assistant",
        "content": "ответ",
        "reasoning": "думал",
        "server_tool_calls": [{"id": "1"}],
        "annotations": [{"url": "https://example.com"}],
    }
    with_tools = build_messages({}, [{"role": "user", "content": "q"}, row], include_reasoning=True)
    assert with_tools[-1]["reasoning_content"] == "думал"
    assert with_tools[-1]["server_tool_calls"] == [{"id": "1"}]
    assert with_tools[-1]["annotations"] == [{"url": "https://example.com"}]

    without = build_messages({}, [{"role": "user", "content": "q"}, row], include_reasoning=False)
    assert "reasoning_content" not in without[-1]
    assert "server_tool_calls" not in without[-1]


def test_trims_oldest_pairs_by_budget():
    rows = [
        {"role": "user", "content": "x" * 300},
        {"role": "assistant", "content": "y" * 50},
        {"role": "user", "content": "z"},
    ]
    messages = build_messages({}, rows, include_reasoning=False, max_chars=100)
    assert messages == [{"role": "user", "content": "z"}]


def test_estimate_chars_counts_reasoning():
    messages = [{"role": "assistant", "content": "abc", "reasoning_content": "de"}]
    assert estimate_chars(messages) == 5


def test_user_images_become_content_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "UPLOADS_DIR", tmp_path / "uploads")
    meta = attachments.save_data_url(PNG_DATA_URL, "pixel.png")
    rows = [
        {
            "role": "user",
            "content": "что здесь?",
            "attachments": [meta],
        }
    ]
    messages = build_messages({}, rows, include_reasoning=False, vision_detail="low")
    content = messages[0]["content"]
    assert content[0] == {"type": "text", "text": "что здесь?"}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert content[1]["image_url"]["detail"] == "low"
    assert estimate_chars(messages) == len("что здесь?")

    without_images = build_messages(
        {}, rows, include_reasoning=False, include_images=False
    )
    assert without_images == [{"role": "user", "content": "что здесь?"}]


def test_image_only_message_and_missing_file():
    rows = [{"role": "user", "content": "", "attachments": [{"id": "0" * 32}]}]
    messages = build_messages({}, rows, include_reasoning=False)
    assert messages == [{"role": "user", "content": ""}]
