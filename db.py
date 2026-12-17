import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from config import DB_PATH


def now_ts() -> int:
    return int(time.time())


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                engine TEXT NOT NULL,
                workspace TEXT NOT NULL,
                external_session_id TEXT,
                status TEXT NOT NULL,
                recommendation_json TEXT,
                error_message TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                spoken_summary TEXT,
                created_at INTEGER NOT NULL,
                FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_task_created ON messages(task_id, created_at)"
        )
        cols = {
            r[1] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()
        }
        if "origin_session_id" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN origin_session_id TEXT")
        if "model" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN model TEXT")


def create_task(
    title: str,
    engine: str,
    workspace: str,
    status: str = "running",
    recommendation: dict[str, Any] | None = None,
    external_session_id: str | None = None,
    origin_session_id: str | None = None,
    model: str | None = None,
) -> str:
    task_id = uuid.uuid4().hex[:12]
    ts = now_ts()
    rec_json = json.dumps(recommendation, ensure_ascii=False) if recommendation else None
    clean_model = (model or "").strip()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO tasks (id, title, engine, workspace, external_session_id, origin_session_id, model, status, recommendation_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task_id,
                title,
                engine,
                workspace,
                external_session_id,
                origin_session_id,
                clean_model,
                status,
                rec_json,
                ts,
                ts,
            ),
        )
    return task_id


def update_task(
    task_id: str,
    *,
    status: str | None = None,
    external_session_id: str | None = None,
    error_message: str | None = None,
    title: str | None = None,
    model: str | None = None,
) -> None:
    fields: list[str] = ["updated_at = ?"]
    values: list[Any] = [now_ts()]
    if status is not None:
        fields.append("status = ?")
        values.append(status)
    if external_session_id is not None:
        fields.append("external_session_id = ?")
        values.append(external_session_id)
    if error_message is not None:
        fields.append("error_message = ?")
        values.append(error_message)
    if title is not None:
        fields.append("title = ?")
        values.append(title)
    if model is not None:
        fields.append("model = ?")
        values.append(model.strip())
    values.append(task_id)
    with get_conn() as conn:
        conn.execute(f"UPDATE tasks SET {', '.join(fields)} WHERE id = ?", values)


def add_message(
    task_id: str,
    role: str,
    content: str,
    spoken_summary: str | None = None,
) -> str:
    msg_id = uuid.uuid4().hex[:12]
    ts = now_ts()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO messages (id, task_id, role, content, spoken_summary, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (msg_id, task_id, role, content, spoken_summary, ts),
        )
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (ts, task_id))
    return msg_id


def update_message_summary(msg_id: str, spoken_summary: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE messages SET spoken_summary = ? WHERE id = ?",
            (spoken_summary, msg_id),
        )


def list_tasks(limit: int = 50) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT t.*,
                   (SELECT content FROM messages m WHERE m.task_id = t.id ORDER BY m.created_at DESC LIMIT 1) AS last_message,
                   (SELECT role FROM messages m WHERE m.task_id = t.id ORDER BY m.created_at DESC LIMIT 1) AS last_role
            FROM tasks t
            ORDER BY t.updated_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        if item.get("recommendation_json"):
            try:
                item["recommendation"] = json.loads(item["recommendation_json"])
            except json.JSONDecodeError:
                item["recommendation"] = None
        else:
            item["recommendation"] = None
        result.append(item)
    return result


def find_task_by_external_session_id(external_session_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id FROM tasks
            WHERE external_session_id = ? OR origin_session_id = ?
            ORDER BY updated_at DESC LIMIT 1
            """,
            (external_session_id, external_session_id),
        ).fetchone()
    return get_task(row["id"]) if row else None


def find_tasks_by_session_id(session_id: str) -> list[dict[str, Any]]:
    """Return all mobile hub tasks associated with a given external/origin session ID."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id FROM tasks
            WHERE external_session_id = ? OR origin_session_id = ?
            ORDER BY updated_at ASC
            """,
            (session_id, session_id),
        ).fetchall()
    tasks: list[dict[str, Any]] = []
    for row in rows:
        t = get_task(row["id"])
        if t:
            tasks.append(t)
    return tasks


def get_task(task_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return None
        msgs = conn.execute(
            "SELECT * FROM messages WHERE task_id = ? ORDER BY created_at ASC",
            (task_id,),
        ).fetchall()
    task = dict(row)
    if task.get("recommendation_json"):
        try:
            task["recommendation"] = json.loads(task["recommendation_json"])
        except json.JSONDecodeError:
            task["recommendation"] = None
    else:
        task["recommendation"] = None
    task["messages"] = [dict(m) for m in msgs]
    return task


def get_message(msg_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
    return dict(row) if row else None


def delete_task(task_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        conn.execute("DELETE FROM messages WHERE task_id = ?", (task_id,))
    return cur.rowcount > 0
