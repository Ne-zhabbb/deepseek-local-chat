import pytest

from app import config, prompts_loader


@pytest.fixture()
def prompts_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROMPTS_DIR", tmp_path)
    return tmp_path


def test_save_list_delete(prompts_dir):
    saved = prompts_loader.save_prompt({
        "title": "Ревью кода",
        "folder": "code",
        "file": "review.md",
        "description": "Строгое ревью",
        "tags": "код, review",
        "mode": "system",
        "body": "Проверь код на {{язык}} и верни список замечаний.",
    })
    assert saved["file"] == "code/review.md"
    assert saved["variables"] == ["язык"]
    assert saved["mode"] == "system"

    items = prompts_loader.list_prompts()
    assert len(items) == 1
    assert items[0]["title"] == "Ревью кода"
    assert items[0]["tags"] == ["код", "review"]

    assert prompts_loader.get_prompt("code/review.md")["title"] == "Ревью кода"
    assert prompts_loader.delete_prompt("code/review.md") is True
    assert prompts_loader.list_prompts() == []


def test_traversal_rejected(prompts_dir):
    with pytest.raises(ValueError):
        prompts_loader.save_prompt({"title": "evil", "folder": "../evil", "body": "x"})
    with pytest.raises(ValueError):
        prompts_loader.save_prompt({"title": "evil", "file": "../evil.md", "body": "x"})
    assert prompts_loader.delete_prompt("../config.json") is False


def test_default_filename_from_title(prompts_dir):
    saved = prompts_loader.save_prompt({"title": "My Prompt", "body": "hello"})
    assert saved["file"] == "my-prompt.md"
    assert prompts_loader.get_prompt("missing.md") is None
