"""SQLite-хранилище: чаты, сообщения, папки и журнал расходов.

Журнал usage_ledger пишется отдельно от сообщений: удаление/перегенерация
ответа не стирает историю фактических расходов.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS folders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    position    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chats (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    title            TEXT NOT NULL DEFAULT 'Новый чат',
    title_locked     INTEGER NOT NULL DEFAULT 0,
    folder_id        INTEGER REFERENCES folders(id) ON DELETE SET NULL,
    model            TEXT NOT NULL,
    thinking         INTEGER NOT NULL DEFAULT 1,
    reasoning_effort TEXT NOT NULL DEFAULT 'high',
    web_search       INTEGER NOT NULL DEFAULT 0,
    read_url         INTEGER NOT NULL DEFAULT 0,
    temperature      REAL,
    top_p            REAL,
    max_tokens       INTEGER,
    system_prompt    TEXT,
    pinned           INTEGER NOT NULL DEFAULT 0,
    archived         INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id                INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role                   TEXT NOT NULL,
    content                TEXT NOT NULL DEFAULT '',
    reasoning              TEXT,
    server_tool_calls_json TEXT,
    annotations_json       TEXT,
    events_json            TEXT,
    attachments_json       TEXT,
    error_text             TEXT,
    model                  TEXT,
    finish_reason          TEXT,
    prompt_tokens          INTEGER NOT NULL DEFAULT 0,
    cache_hit_tokens       INTEGER NOT NULL DEFAULT 0,
    completion_tokens      INTEGER NOT NULL DEFAULT 0,
    cost_usd               REAL NOT NULL DEFAULT 0,
    status                 TEXT NOT NULL DEFAULT 'done',
    created_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_ledger (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id           INTEGER,
    message_id        INTEGER,
    model             TEXT,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    cache_hit_tokens  INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd          REAL NOT NULL DEFAULT 0,
    peak              INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, id);
CREATE INDEX IF NOT EXISTS idx_chats_updated ON chats(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_ledger_created ON usage_ledger(created_at DESC);
"""

CHAT_FIELDS = {
    "title",
    "title_locked",
    "folder_id",
    "model",
    "thinking",
    "reasoning_effort",
    "web_search",
    "read_url",
    "temperature",
    "top_p",
    "max_tokens",
    "system_prompt",
    "pinned",
    "archived",
}

MESSAGE_FIELDS = {
    "content",
    "reasoning",
    "server_tool_calls_json",
    "annotations_json",
    "events_json",
    "attachments_json",
    "error_text",
    "model",
    "finish_reason",
    "prompt_tokens",
    "cache_hit_tokens",
    "completion_tokens",
    "cost_usd",
    "status",
}

BOOL_CHAT_FIELDS = ("thinking", "web_search", "read_url", "pinned", "archived", "title_locked")

_lock = threading.RLock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ensure_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    """Добавляет колонки в старую базу (SQLite не умеет ADD COLUMN IF NOT EXISTS)."""
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    for name, ddl in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _backfill_ledger(conn: sqlite3.Connection) -> None:
    """Один раз переносит расходы старых сообщений в журнал."""
    count = conn.execute("SELECT COUNT(*) AS n FROM usage_ledger").fetchone()["n"]
    if count:
        return
    conn.execute(
        """
        INSERT INTO usage_ledger (chat_id, message_id, model, prompt_tokens,
                                  cache_hit_tokens, completion_tokens, cost_usd, peak, created_at)
        SELECT chat_id, id, model, prompt_tokens, cache_hit_tokens, completion_tokens,
               cost_usd, 0, created_at
        FROM messages
        WHERE role = 'assistant'
          AND (prompt_tokens > 0 OR completion_tokens > 0 OR cost_usd > 0)
        """
    )


def init_db() -> None:
    config.ensure_dirs()
    with _lock:
        conn = _connect()
        try:
            conn.executescript(SCHEMA)
            _ensure_columns(
                conn,
                "chats",
                {
                    "temperature": "REAL",
                    "top_p": "REAL",
                    "max_tokens": "INTEGER",
                },
            )
            _ensure_columns(
                conn,
                "messages",
                {"error_text": "TEXT", "attachments_json": "TEXT"},
            )
            _backfill_ledger(conn)
            conn.commit()
        finally:
            conn.close()


def _loads(value: Any, fallback: Any = None) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


def _chat_dict(row: sqlite3.Row) -> dict:
    data = dict(row)
    for key in BOOL_CHAT_FIELDS:
        if key in data:
            data[key] = bool(data[key])
    return data


def _message_dict(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["server_tool_calls"] = _loads(data.pop("server_tool_calls_json", None))
    data["annotations"] = _loads(data.pop("annotations_json", None))
    data["events"] = _loads(data.pop("events_json", None))
    data["attachments"] = _loads(data.pop("attachments_json", None), []) or []
    return data


def _message_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Переводит attachments в JSON-колонку, остальные поля — как есть."""
    data = {k: v for k, v in fields.items() if k in MESSAGE_FIELDS}
    if "attachments" in fields:
        attachments = fields.get("attachments") or []
        data["attachments_json"] = (
            json.dumps(attachments, ensure_ascii=False) if attachments else None
        )
    return data

# ---------------------------------------------------------------- папки

def list_folders() -> list[dict]:
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                """
                SELECT f.*, (SELECT COUNT(*) FROM chats c WHERE c.folder_id = f.id) AS chats
                FROM folders f
                ORDER BY f.position, f.name COLLATE NOCASE
                """
            ).fetchall()
        finally:
            conn.close()
    return [dict(row) for row in rows]


def get_folder(folder_id: int) -> dict | None:
    with _lock:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM folders WHERE id = ?", (folder_id,)).fetchone()
        finally:
            conn.close()
    return dict(row) if row else None


def create_folder(name: str) -> dict:
    name = (name or "").strip()
    if not name or len(name) > 60:
        raise ValueError("Название папки: от 1 до 60 символов")
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute("SELECT id, name FROM folders").fetchall()
            if any(row["name"].casefold() == name.casefold() for row in rows):
                raise ValueError("Папка с таким названием уже есть")
            cur = conn.execute(
                "INSERT INTO folders (name, position, created_at) VALUES (?, ?, ?)",
                (name, 0, now()),
            )
            conn.commit()
            folder_id = cur.lastrowid
        finally:
            conn.close()
    return get_folder(folder_id) or {}


def rename_folder(folder_id: int, name: str) -> dict | None:
    name = (name or "").strip()
    if not name or len(name) > 60:
        raise ValueError("Название папки: от 1 до 60 символов")
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute("SELECT id, name FROM folders").fetchall()
            if any(row["id"] != folder_id and row["name"].casefold() == name.casefold()
                   for row in rows):
                raise ValueError("Папка с таким названием уже есть")
            conn.execute("UPDATE folders SET name = ? WHERE id = ?", (name, folder_id))
            conn.commit()
        finally:
            conn.close()
    return get_folder(folder_id)


def delete_folder(folder_id: int) -> bool:
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute("DELETE FROM folders WHERE id = ?", (folder_id,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


# ---------------------------------------------------------------- чаты

def create_chat(model: str | None = None, title: str = "Новый чат", folder_id: int | None = None) -> dict:
    defaults = config.CONFIG.get("defaults", {})
    ts = now()
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute(
                "INSERT INTO chats (title, folder_id, model, thinking, reasoning_effort,"
                " web_search, read_url, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    title,
                    folder_id,
                    model or config.CONFIG.get("model_default", "deepseek-flash"),
                    int(bool(defaults.get("thinking", True))),
                    defaults.get("reasoning_effort", "high"),
                    int(bool(defaults.get("web_search", False))),
                    int(bool(defaults.get("read_url", True))),
                    ts,
                    ts,
                ),
            )
            conn.commit()
            chat_id = cur.lastrowid
        finally:
            conn.close()
    return get_chat(chat_id)


def list_chats(
    search: str = "",
    archived: bool = False,
    folder_id: int | None = None,
    unfiled: bool = False,
    limit: int = 300,
) -> list[dict]:
    pattern = f"%{search.strip()}%"
    conditions = ["c.archived = ?"]
    params: list[Any] = [int(archived)]
    if folder_id is not None:
        conditions.append("c.folder_id = ?")
        params.append(folder_id)
    elif unfiled:
        conditions.append("c.folder_id IS NULL")
    if search.strip():
        conditions.append(
            "(c.title LIKE ? OR EXISTS (SELECT 1 FROM messages m2"
            " WHERE m2.chat_id = c.id AND m2.content LIKE ?))"
        )
        params.extend([pattern, pattern])
    params.append(limit)

    sql = f"""
        SELECT c.*, f.name AS folder_name,
               (SELECT COUNT(*) FROM messages m WHERE m.chat_id = c.id) AS message_count,
               (SELECT CASE WHEN COALESCE(m.content, '') = '' THEN COALESCE(m.reasoning, '')
                            ELSE m.content END
                  FROM messages m WHERE m.chat_id = c.id ORDER BY m.id DESC LIMIT 1) AS last_message
        FROM chats c
        LEFT JOIN folders f ON f.id = c.folder_id
        WHERE {' AND '.join(conditions)}
        ORDER BY c.pinned DESC, c.updated_at DESC
        LIMIT ?
    """
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
    return [_chat_dict(row) for row in rows]


def all_chats() -> list[dict]:
    """Все чаты без лимита списка — для полного ZIP-экспорта."""
    sql = """
        SELECT c.*, f.name AS folder_name
        FROM chats c
        LEFT JOIN folders f ON f.id = c.folder_id
        ORDER BY c.id
    """
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(sql).fetchall()
        finally:
            conn.close()
    return [_chat_dict(row) for row in rows]


def get_chat(chat_id: int) -> dict | None:
    with _lock:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        finally:
            conn.close()
    return _chat_dict(row) if row else None

def update_chat(chat_id: int, **fields: Any) -> dict | None:
    data = {k: v for k, v in fields.items() if k in CHAT_FIELDS}
    if data:
        for key in BOOL_CHAT_FIELDS:
            if key in data:
                data[key] = int(bool(data[key]))
        data["updated_at"] = now()
        assignments = ", ".join(f"{key} = ?" for key in data)
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    f"UPDATE chats SET {assignments} WHERE id = ?",
                    (*data.values(), chat_id),
                )
                conn.commit()
            finally:
                conn.close()
    return get_chat(chat_id)


def delete_chat(chat_id: int) -> None:
    with _lock:
        conn = _connect()
        try:
            conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
            conn.commit()
        finally:
            conn.close()


def touch_chat(chat_id: int) -> None:
    with _lock:
        conn = _connect()
        try:
            conn.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (now(), chat_id))
            conn.commit()
        finally:
            conn.close()


# ------------------------------------------------------------ сообщения

def list_messages(chat_id: int) -> list[dict]:
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,)
            ).fetchall()
        finally:
            conn.close()
    return [_message_dict(row) for row in rows]


def all_messages() -> list[dict]:
    """Все сообщения без лимита — для полного ZIP-экспорта."""
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM messages ORDER BY chat_id, id"
            ).fetchall()
        finally:
            conn.close()
    return [_message_dict(row) for row in rows]


def attachment_ids() -> set[str]:
    """id вложений, на которые ссылаются сообщения (для очистки uploads)."""
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT attachments_json FROM messages"
                " WHERE attachments_json IS NOT NULL AND attachments_json != ''"
            ).fetchall()
        finally:
            conn.close()
    result: set[str] = set()
    for row in rows:
        for item in _loads(row["attachments_json"], []) or []:
            if isinstance(item, dict) and item.get("id"):
                result.add(str(item["id"]))
    return result


def get_message(message_id: int) -> dict | None:
    with _lock:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        finally:
            conn.close()
    return _message_dict(row) if row else None


def add_message(chat_id: int, role: str, content: str = "", **fields: Any) -> dict:
    data = _message_fields(fields)
    columns = ["chat_id", "role", "content", "created_at", *data.keys()]
    values: list[Any] = [chat_id, role, content, now(), *data.values()]
    placeholders = ", ".join("?" for _ in columns)
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute(
                f"INSERT INTO messages ({', '.join(columns)}) VALUES ({placeholders})", values
            )
            conn.commit()
            message_id = cur.lastrowid
        finally:
            conn.close()
    return get_message(message_id)


def update_message(message_id: int, **fields: Any) -> dict | None:
    data = _message_fields(fields)
    if data:
        assignments = ", ".join(f"{key} = ?" for key in data)
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    f"UPDATE messages SET {assignments} WHERE id = ?",
                    (*data.values(), message_id),
                )
                conn.commit()
            finally:
                conn.close()
    return get_message(message_id)


def delete_message(message_id: int) -> None:
    with _lock:
        conn = _connect()
        try:
            conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
            conn.commit()
        finally:
            conn.close()


def delete_messages_after(chat_id: int, message_id: int) -> None:
    """Удаляет все сообщения чата с id больше указанного (отредактировали ветку)."""
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                "DELETE FROM messages WHERE chat_id = ? AND id > ?", (chat_id, message_id)
            )
            conn.commit()
        finally:
            conn.close()

# ------------------------------------------------------------- расходы

def add_usage_entry(
    chat_id: int | None,
    message_id: int | None,
    model: str | None,
    usage: dict,
    cost_usd: float,
    peak: bool = False,
) -> int | None:
    """Записывает фактический расход в независимый журнал."""
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    cache_hit = int(usage.get("cache_hit_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    if not (prompt_tokens or completion or cost_usd):
        return None
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute(
                """
                INSERT INTO usage_ledger (chat_id, message_id, model, prompt_tokens,
                                          cache_hit_tokens, completion_tokens, cost_usd,
                                          peak, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    message_id,
                    model,
                    prompt_tokens,
                    cache_hit,
                    completion,
                    float(cost_usd or 0),
                    int(bool(peak)),
                    now(),
                ),
            )
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()


def _since_iso(days: int) -> str:
    moment = datetime.now(timezone.utc) - timedelta(days=days)
    return moment.isoformat(timespec="seconds")


def all_usage_entries() -> list[dict]:
    """Полный журнал расходов для ZIP-экспорта."""
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute("SELECT * FROM usage_ledger ORDER BY id").fetchall()
        finally:
            conn.close()
    return [dict(row) for row in rows]


def usage_stats(days: int = 1) -> dict:
    """Расходы из журнала (не зависят от удаления сообщений)."""
    with _lock:
        conn = _connect()
        try:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(cost_usd), 0)          AS cost_usd,
                       COALESCE(SUM(prompt_tokens), 0)     AS prompt_tokens,
                       COALESCE(SUM(cache_hit_tokens), 0)  AS cache_hit_tokens,
                       COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                       COUNT(*)                            AS messages
                FROM usage_ledger
                WHERE created_at >= ?
                """,
                (_since_iso(days),),
            ).fetchone()
        finally:
            conn.close()
    return dict(row)


def usage_by_model(days: int = 30) -> list[dict]:
    with _lock:
        conn = _connect()
        try:
            rows = conn.execute(
                """
                SELECT COALESCE(model, '—')                 AS model,
                       COALESCE(SUM(cost_usd), 0)           AS cost_usd,
                       COALESCE(SUM(prompt_tokens), 0)      AS prompt_tokens,
                       COALESCE(SUM(completion_tokens), 0)  AS completion_tokens,
                       COUNT(*)                             AS messages
                FROM usage_ledger
                WHERE created_at >= ?
                GROUP BY COALESCE(model, '—')
                ORDER BY cost_usd DESC
                """,
                (_since_iso(days),),
            ).fetchall()
        finally:
            conn.close()
    return [dict(row) for row in rows]


def chat_stats(chat_id: int) -> dict:
    with _lock:
        conn = _connect()
        try:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(cost_usd), 0)          AS cost_usd,
                       COALESCE(SUM(prompt_tokens), 0)     AS prompt_tokens,
                       COALESCE(SUM(cache_hit_tokens), 0)  AS cache_hit_tokens,
                       COALESCE(SUM(completion_tokens), 0) AS completion_tokens
                FROM messages WHERE chat_id = ? AND role = 'assistant'
                """,
                (chat_id,),
            ).fetchone()
        finally:
            conn.close()
    return dict(row)
