import asyncio
import csv
import io
import json
import os
import re
import sqlite3
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from config import (
    CODEBUDDY_CMD,
    RUNTIME_NODE_DIR,
    WORKBUDDY_DB_PATH,
    WORKBUDDY_EXE,
    load_config,
    save_config,
)

CODEBUDDY_PROJECTS_DIR = Path.home() / ".codebuddy" / "projects"


def _find_latest_scoped_dir() -> Path | None:
    storage_root = WORKBUDDY_DB_PATH.parent / "storage"
    if not storage_root.is_dir():
        return None
    candidates = sorted(
        storage_root.glob("user-*/scoped/*/conversation-list.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return candidates[0].parent if candidates else None


def _read_wb_projects(conn: sqlite3.Connection, scoped_dir: Path | None) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Read WorkBuddy cloud/local projects (`projectlist:v1`) and sidebar order (`space-order:v1`)."""
    projects: dict[str, dict[str, Any]] = {}
    space_order: list[str] = []
    if not scoped_dir:
        return projects, space_order

    cl_path = scoped_dir / "conversation-list.json"
    if not cl_path.exists():
        return projects, space_order
    try:
        cl_data = json.loads(cl_path.read_text(encoding="utf-8"))
    except Exception:
        return projects, space_order

    deleted_ids: set[str] = set()
    clist_path = scoped_dir / "conversationList.json"
    if clist_path.exists():
        try:
            clist_data = json.loads(clist_path.read_text(encoding="utf-8"))
            deleted_ids.update(
                str(pid) for pid in clist_data.get("deletedProjectIds", {}).get("projectIds", [])
            )
        except Exception:
            pass

    raw_order = cl_data.get("space-order:v1")
    if isinstance(raw_order, list):
        space_order = [str(x) for x in raw_order]

    for proj in cl_data.get("projectlist:v1") or []:
        if not isinstance(proj, dict):
            continue
        pid = str(proj.get("projectId") or "").strip()
        name = str(proj.get("name") or "").strip()
        if not pid or not name or pid in deleted_ids:
            continue

        resolved_path: str | None = None
        proj_conv_key = f"project:v1:all:active:{pid}"
        items = (cl_data.get(proj_conv_key) or {}).get("items") or []
        for item in items:
            if not isinstance(item, dict):
                continue
            sp = item.get("space") or {}
            cand = sp.get("cwd") or sp.get("storedCwd")
            if cand and Path(os.path.normpath(str(cand))).is_dir():
                resolved_path = os.path.normpath(str(cand))
                break

        if not resolved_path:
            row = conn.execute(
                """
                SELECT cwd FROM sessions
                WHERE project_id = ? AND cwd IS NOT NULL AND cwd != '' AND deleted_at IS NULL
                ORDER BY updated_at DESC LIMIT 1
                """,
                (pid,),
            ).fetchone()
            if row and row[0] and Path(os.path.normpath(str(row[0]))).is_dir():
                resolved_path = os.path.normpath(str(row[0]))

        if not resolved_path:
            continue

        projects[pid] = {
            "id": f"project:{pid}",
            "name": f"项目 · {name}",
            "path": resolved_path,
            "engine": "workbuddy",
        }
    return projects, space_order


def _read_named_workspaces() -> dict[str, dict[str, Any]]:
    """Read named workspaces from workspace-display-names.json."""
    named: dict[str, dict[str, Any]] = {}
    dn_path = WORKBUDDY_DB_PATH.parent / "workspace-display-names.json"
    if not dn_path.exists():
        return named
    try:
        data = json.loads(dn_path.read_text(encoding="utf-8"))
    except Exception:
        return named
    for entry in (data.get("workspaces") or {}).values():
        if not isinstance(entry, dict):
            continue
        raw_path = entry.get("path")
        display_name = str(entry.get("displayName") or "").strip()
        if not raw_path or not display_name:
            continue
        norm = os.path.normpath(str(raw_path))
        if not Path(norm).is_dir():
            continue
        named[norm.lower()] = {
            "id": f"workdir:{norm.lower()}",
            "name": display_name,
            "path": norm,
            "engine": "workbuddy",
        }
    return named


def list_workbuddy_spaces() -> list[dict[str, Any]]:
    """Read active WorkBuddy spaces, projects, and named workspaces."""
    if not WORKBUDDY_DB_PATH.exists():
        return []
    uri = f"file:///{WORKBUDDY_DB_PATH.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        rows = conn.execute(
            """
            SELECT id, name, COALESCE(primary_folder_path, create_folder_path) AS folder_path
            FROM spaces
            WHERE status = 'active' AND (deleted_at IS NULL OR deleted_at <= 0)
            ORDER BY COALESCE(sort_order, 999) ASC, last_activity_at DESC
            """
        ).fetchall()
        scoped_dir = _find_latest_scoped_dir()
        projects_by_id, space_order = _read_wb_projects(conn, scoped_dir)
    except Exception:
        return []
    finally:
        conn.close()

    spaces_by_id: dict[str, dict[str, Any]] = {}
    space_paths: set[str] = set()
    for space_id, name, folder_path in rows:
        if not folder_path:
            continue
        norm = os.path.normpath(str(folder_path))
        if not Path(norm).is_dir():
            continue
        sid = str(space_id)
        spaces_by_id[sid] = {
            "id": f"space:{sid}",
            "name": str(name or Path(norm).name),
            "path": norm,
            "engine": "workbuddy",
        }
        space_paths.add(norm.lower())

    named_by_path = _read_named_workspaces()

    ordered: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _add(item: dict[str, Any]) -> None:
        iid = item["id"]
        if iid not in seen_ids:
            seen_ids.add(iid)
            ordered.append(item)

    for token in space_order:
        if token.startswith("space:"):
            sid = token.split(":", 1)[1]
            if sid in spaces_by_id:
                _add(spaces_by_id[sid])
        elif token.startswith("project:"):
            pid = token.split(":", 1)[1]
            if pid in projects_by_id:
                _add(projects_by_id[pid])
        elif token.startswith("workdir:"):
            wpath = os.path.normpath(token.split(":", 1)[1]).lower()
            if wpath in named_by_path and wpath not in space_paths:
                _add(named_by_path[wpath])

    for item in projects_by_id.values():
        _add(item)
    for item in spaces_by_id.values():
        _add(item)
    for path_key, item in named_by_path.items():
        if path_key not in space_paths:
            _add(item)

    return ordered


def list_workbuddy_running_tasks() -> list[dict[str, Any]]:
    """Read currently active WorkBuddy desktop/automation tasks within a 30m recency window."""
    if not WORKBUDDY_DB_PATH.exists() or not is_workbuddy_desktop_running():
        return []

    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - 30 * 60 * 1000
    auto_cutoff_ms = now_ms - 60 * 60 * 1000
    uri = f"file:///{WORKBUDDY_DB_PATH.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    tasks: list[dict[str, Any]] = []
    try:
        rows = conn.execute(
            """
            SELECT s.id,
                   COALESCE(NULLIF(s.custom_title, ''), NULLIF(s.title, ''), '未命名任务') AS title,
                   s.status,
                   s.cwd,
                   COALESCE(s.last_activity_at, s.updated_at) AS ts,
                   sp.name AS space_name
            FROM sessions s
            LEFT JOIN spaces sp ON s.space_id = sp.id
            WHERE s.deleted_at IS NULL
              AND (
                LOWER(s.status) IN ('running', 'in_progress')
                OR (LOWER(s.status) = 'active' AND COALESCE(s.last_activity_at, s.updated_at) >= ?)
              )
            ORDER BY ts DESC
            LIMIT 10
            """,
            (cutoff_ms,),
        ).fetchall()
        for sid, title, _, cwd, ts, space_name in rows:
            ws_label = str(space_name or (Path(cwd).name if cwd else "") or "WorkBuddy")
            tasks.append(
                {
                    "id": f"wb:{sid}",
                    "external_session_id": str(sid),
                    "title": str(title),
                    "engine": "workbuddy",
                    "source": "desktop",
                    "status": "running",
                    "workspace": ws_label,
                    "updated_at": int(ts / 1000) if ts else int(time.time()),
                }
            )

        auto_rows = conn.execute(
            """
            SELECT thread_id, COALESCE(NULLIF(thread_title, ''), '定时自动化任务'), source_cwd, updated_at
            FROM automation_runs
            WHERE LOWER(status) IN ('running', 'in_progress')
              AND updated_at >= ?
            ORDER BY updated_at DESC
            LIMIT 10
            """,
            (auto_cutoff_ms,),
        ).fetchall()
        for tid, title, cwd, ts in auto_rows:
            ws_label = Path(cwd).name if cwd else "自动化"
            tasks.append(
                {
                    "id": f"wb-auto:{tid}",
                    "external_session_id": str(tid),
                    "title": str(title),
                    "engine": "workbuddy",
                    "source": "automation",
                    "status": "running",
                    "workspace": ws_label,
                    "updated_at": int(ts / 1000) if ts else int(time.time()),
                }
            )
    except Exception:
        return []
    finally:
        conn.close()
    return tasks


_wb_jsonl_cache: dict[str, Path] = {}
_SYSTEM_REMINDER_RE = re.compile(r"<system-reminder\b[^>]*>[\s\S]*?</system-reminder>", re.IGNORECASE)


def _tail_read_jsonl(path: Path, max_bytes: int = 262144) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    size = path.stat().st_size
    with path.open("rb") as f:
        if size > max_bytes:
            f.seek(size - max_bytes)
            f.readline()  # discard partial first line
        raw = f.read().decode("utf-8", errors="replace")
    rows: list[dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                rows.append(obj)
        except json.JSONDecodeError:
            continue
    return rows


def _find_wb_session_jsonl(session_id: str) -> Path | None:
    cached = _wb_jsonl_cache.get(session_id)
    if cached and cached.is_file():
        return cached
    roots = [
        WORKBUDDY_DB_PATH.parent / "projects",
        Path.home() / ".codebuddy" / "projects",
    ]
    target = f"{session_id}.jsonl"
    for root in roots:
        if not root.is_dir():
            continue
        for match in root.glob(f"*/{target}"):
            if match.is_file():
                _wb_jsonl_cache[session_id] = match
                return match
    return None


def _extract_wb_text(content: Any, is_user: bool = False) -> str:
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in ("input_text", "output_text", "text"):
                parts.append(str(item.get("text") or ""))
        text = "\n".join(p for p in parts if p)
    else:
        text = ""
    if is_user and text:
        text = _SYSTEM_REMINDER_RE.sub("", text).strip()
    return text.strip()


def _infer_wb_max_ctx(model: str | None, db_size: int | None) -> int:
    if db_size and db_size > 0:
        return int(db_size)
    m = (model or "").lower()
    if "claude" in m:
        return 200000
    if "gemini" in m or "hy4" in m:
        return 1000000
    return 300000


def list_workbuddy_group_sessions(group_id: str, path: str, limit: int = 20) -> list[dict[str, Any]]:
    """List historical sessions inside a WorkBuddy space/project/workdir."""
    if not WORKBUDDY_DB_PATH.exists():
        return []
    uri = f"file:///{WORKBUDDY_DB_PATH.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        norm_forward = os.path.normpath(path).replace("\\", "/").lower() if path else ""
        conds = []
        params: list[Any] = []
        if group_id.startswith("space:"):
            sid = group_id.split(":", 1)[1]
            conds.append("s.space_id = ?")
            params.append(sid)
        elif group_id.startswith("project:"):
            pid = group_id.split(":", 1)[1]
            conds.append("s.project_id = ?")
            params.append(pid)
        elif norm_forward:
            conds.append("LOWER(REPLACE(s.cwd, '\\', '/')) = ?")
            params.append(norm_forward)
        where_group = "(" + " OR ".join(conds) + ")" if conds else "1=1"
        params.append(limit)
        rows = conn.execute(
            f"""
            SELECT s.id,
                   COALESCE(NULLIF(s.custom_title, ''), NULLIF(s.title, ''), '未命名任务') AS title,
                   s.status,
                   s.model,
                   s.cwd,
                   COALESCE(s.last_activity_at, s.updated_at) AS ts,
                   u.used,
                   u.size
            FROM sessions s
            LEFT JOIN session_usage u ON s.id = u.session_id
            WHERE s.deleted_at IS NULL AND {where_group}
            ORDER BY ts DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
    except Exception:
        return []
    finally:
        conn.close()

    now_ms = int(time.time() * 1000)
    wb_running = is_workbuddy_desktop_running()
    out: list[dict[str, Any]] = []
    for sid, title, status, model, cwd, ts, used, size in rows:
        st_lower = str(status or "").lower()
        is_running = wb_running and (
            st_lower in ("running", "in_progress")
            or (st_lower == "active" and ts and (now_ms - int(ts)) < 30 * 60 * 1000)
        )
        max_ctx = _infer_wb_max_ctx(model, size)
        used_ctx = int(used or 0)
        pct = round(min(100.0, (used_ctx / max_ctx) * 100), 1) if max_ctx > 0 and used_ctx > 0 else 0.0
        out.append(
            {
                "id": str(sid),
                "engine": "workbuddy",
                "title": str(title),
                "status": "running" if is_running else "completed",
                "model": str(model or ""),
                "workspace": os.path.normpath(str(cwd)) if cwd else path,
                "updated_at": int(ts / 1000) if ts else 0,
                "context": {"used": used_ctx, "max": max_ctx, "pct": pct},
            }
        )
    return out


def get_workbuddy_sidebar_tree() -> dict[str, Any]:
    """Return WorkBuddy sidebar 'recent' & 'groups' matching the desktop UI."""
    if not WORKBUDDY_DB_PATH.exists():
        return {"recent": [], "groups": []}

    uri = f"file:///{WORKBUDDY_DB_PATH.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        space_rows = conn.execute(
            """
            SELECT id, name, COALESCE(primary_folder_path, create_folder_path) AS folder_path
            FROM spaces
            WHERE status = 'active' AND (deleted_at IS NULL OR deleted_at <= 0)
            ORDER BY COALESCE(sort_order, 999) ASC, last_activity_at DESC
            """
        ).fetchall()
        scoped_dir = _find_latest_scoped_dir()
        projects_by_id, space_order = _read_wb_projects(conn, scoped_dir)

        session_rows = conn.execute(
            """
            SELECT id,
                   COALESCE(NULLIF(custom_title, ''), NULLIF(title, ''), '未命名任务') AS title,
                   status,
                   space_id,
                   project_id,
                   is_background_automation,
                   cwd,
                   COALESCE(last_activity_at, updated_at) AS ts
            FROM sessions
            WHERE deleted_at IS NULL AND status != 'archived'
            ORDER BY ts DESC
            """
        ).fetchall()
    except Exception:
        return {"recent": [], "groups": []}
    finally:
        conn.close()

    named_by_path = _read_named_workspaces()

    groups_by_key: dict[str, dict[str, Any]] = {}
    for space_id, name, folder_path in space_rows:
        if not folder_path:
            continue
        norm = os.path.normpath(str(folder_path))
        sid = str(space_id)
        groups_by_key[f"space:{sid}"] = {
            "id": f"space:{sid}",
            "name": str(name or Path(norm).name),
            "kind": "folder",
            "path": norm,
            "sessions": [],
        }

    for pid, pinfo in projects_by_id.items():
        clean_name = pinfo["name"].removeprefix("项目 · ").strip()
        groups_by_key[f"project:{pid}"] = {
            "id": f"project:{pid}",
            "name": clean_name,
            "kind": "project",
            "path": pinfo["path"],
            "sessions": [],
        }

    # Named workdir groups explicitly pinned in space-order:v1 (e.g. "定时任务")
    auto_workdir_groups: dict[str, str] = {}
    for token in space_order:
        if token.startswith("workdir:"):
            wpath = os.path.normpath(token.split(":", 1)[1])
            wkey = wpath.lower()
            if wkey in named_by_path and Path(wpath).is_dir():
                gkey = f"workdir:{wkey}"
                auto_workdir_groups[wkey] = gkey
                groups_by_key[gkey] = {
                    "id": gkey,
                    "name": named_by_path[wkey]["name"],
                    "kind": "automation",
                    "path": wpath,
                    "sessions": [],
                }

    now_ms = int(time.time() * 1000)
    wb_running = is_workbuddy_desktop_running()
    recent: list[dict[str, Any]] = []
    seen_auto_titles: dict[str, set[str]] = {}

    for sid, title, status, space_id, project_id, is_auto, cwd, ts in session_rows:
        st_lower = str(status or "").lower()
        is_running = wb_running and (
            st_lower in ("running", "in_progress")
            or (st_lower == "active" and ts and (now_ms - int(ts)) < 30 * 60 * 1000)
        )
        norm_cwd = os.path.normpath(str(cwd)) if cwd else ""
        sp_key = f"space:{space_id}" if space_id else None
        pr_key = f"project:{project_id}" if project_id else None

        if sp_key and sp_key in groups_by_key:
            bucket_key = sp_key
        elif pr_key and pr_key in groups_by_key:
            bucket_key = pr_key
        elif norm_cwd and norm_cwd.lower() in auto_workdir_groups and bool(is_auto):
            bucket_key = auto_workdir_groups[norm_cwd.lower()]
        else:
            bucket_key = "__recent__"

        title_str = str(title)
        if is_auto:
            seen_set = seen_auto_titles.setdefault(bucket_key, set())
            if title_str in seen_set:
                continue
            seen_set.add(title_str)

        sess_obj = {
            "id": str(sid),
            "engine": "workbuddy",
            "title": title_str,
            "status": "running" if is_running else "completed",
            "workspace": norm_cwd,
            "updated_at": int(ts / 1000) if ts else 0,
            "tag": "本地" if bucket_key.startswith("project:") else "",
            "is_automation": bool(is_auto),
        }

        if bucket_key == "__recent__":
            recent.append(sess_obj)
        else:
            grp = groups_by_key[bucket_key]
            grp["sessions"].append(sess_obj)
            if is_auto and grp["kind"] == "folder" and len(grp["sessions"]) == 1:
                # e.g. Workbuddy group hosting weekly automation displays clock icon in desktop UI
                grp["kind"] = "automation"

    # Build ordered groups list: space-order (non-automation first), remaining spaces, then automation groups
    ordered_groups: list[dict[str, Any]] = []
    added: set[str] = set()
    deferred_auto: list[str] = []

    for token in space_order:
        if token.startswith("workdir:"):
            wkey = os.path.normpath(token.split(":", 1)[1]).lower()
            gkey = f"workdir:{wkey}"
            if gkey in groups_by_key:
                deferred_auto.append(gkey)
        elif token in groups_by_key and token not in added:
            if groups_by_key[token]["sessions"]:
                ordered_groups.append(groups_by_key[token])
                added.add(token)

    for gkey, grp in groups_by_key.items():
        if gkey in added or gkey in deferred_auto:
            continue
        if grp["sessions"]:
            ordered_groups.append(grp)
            added.add(gkey)

    for gkey in deferred_auto:
        if gkey not in added and groups_by_key[gkey]["sessions"]:
            ordered_groups.append(groups_by_key[gkey])
            added.add(gkey)

    return {"recent": recent, "groups": ordered_groups}


def get_workbuddy_session_detail(session_id: str) -> dict[str, Any] | None:
    """Get live state, model feedback messages, and context usage for a WorkBuddy session."""
    if not WORKBUDDY_DB_PATH.exists():
        return None
    uri = f"file:///{WORKBUDDY_DB_PATH.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        row = conn.execute(
            """
            SELECT s.id,
                   COALESCE(NULLIF(s.custom_title, ''), NULLIF(s.title, ''), '未命名任务') AS title,
                   s.status,
                   s.model,
                   s.cwd,
                   COALESCE(s.last_activity_at, s.updated_at) AS ts,
                   u.used,
                   u.size
            FROM sessions s
            LEFT JOIN session_usage u ON s.id = u.session_id
            WHERE s.id = ?
            """,
            (session_id,),
        ).fetchone()
    except Exception:
        return None
    finally:
        conn.close()

    if not row:
        return None

    sid, title, status, model, cwd, ts, used, size = row
    now_ms = int(time.time() * 1000)
    st_lower = str(status or "").lower()
    is_running = is_workbuddy_desktop_running() and (
        st_lower in ("running", "in_progress")
        or (st_lower == "active" and ts and (now_ms - int(ts)) < 30 * 60 * 1000)
    )

    jsonl_path = _find_wb_session_jsonl(session_id)
    entries = _tail_read_jsonl(jsonl_path) if jsonl_path else []
    messages: list[dict[str, Any]] = []
    last_tool: str | None = None
    last_stop: str | None = None
    tail_ctx: int = 0
    latest_model = str(model or "")

    for idx, entry in enumerate(entries):
        etype = entry.get("type")
        if etype == "context-usage" and entry.get("contextTokens"):
            tail_ctx = int(entry["contextTokens"])
        elif etype == "function_call" and entry.get("name"):
            last_tool = str(entry["name"])
        elif etype == "acp-terminal-state" and entry.get("stopReason"):
            last_stop = str(entry["stopReason"])
        elif etype == "message":
            role = entry.get("role")
            if role not in ("user", "assistant"):
                continue
            pd = entry.get("providerData") or {}
            if pd.get("model"):
                latest_model = str(pd["model"])
            text = _extract_wb_text(entry.get("content"), is_user=(role == "user"))
            if not text:
                continue
            ts_raw = entry.get("timestamp")
            msg_ts = int(ts_raw / 1000) if isinstance(ts_raw, (int, float)) and ts_raw > 1e11 else int(ts / 1000 if ts else 0)
            messages.append(
                {
                    "id": str(entry.get("id") or f"wb-{idx}"),
                    "role": role,
                    "content": text,
                    "created_at": msg_ts,
                }
            )

    messages = messages[-24:]
    used_ctx = max(int(used or 0), tail_ctx)
    max_ctx = _infer_wb_max_ctx(latest_model, size)
    pct = round(min(100.0, (used_ctx / max_ctx) * 100), 1) if max_ctx > 0 and used_ctx > 0 else 0.0

    if is_running:
        activity = f"正在执行：{last_tool}" if last_tool else "模型运行中..."
    elif last_stop:
        activity = f"已结束（{last_stop}）"
    else:
        activity = "已完成"

    return {
        "engine": "workbuddy",
        "session_id": str(sid),
        "title": str(title),
        "status": "running" if is_running else "completed",
        "model": latest_model or "默认模型",
        "workspace": os.path.normpath(str(cwd)) if cwd else "",
        "current_activity": activity,
        "step_count": len(entries),
        "context": {
            "used": used_ctx,
            "max": max_ctx,
            "pct": pct,
        },
        "messages": messages,
        "updated_at": int(ts / 1000) if ts else 0,
    }


def _read_codebuddy_cli_credits() -> tuple[dict[str, float], int]:
    """Read per-session credit usage from local codebuddy CLI jsonl transcripts."""
    if not CODEBUDDY_PROJECTS_DIR.is_dir():
        return {}, 0

    cli_snapshot: dict[str, float] = {}
    latest_ts = 0
    for jsonl_path in CODEBUDDY_PROJECTS_DIR.rglob("*.jsonl"):
        try:
            mtime_ms = int(jsonl_path.stat().st_mtime * 1000)
            if mtime_ms > latest_ts:
                latest_ts = mtime_ms
            with jsonl_path.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(entry, dict):
                        continue
                    pd = entry.get("providerData") or {}
                    if not isinstance(pd, dict):
                        continue
                    raw_usage = pd.get("rawUsage") or {}
                    if not isinstance(raw_usage, dict):
                        continue
                    val = raw_usage.get("credit")
                    if val is None:
                        val = raw_usage.get("original_credit")
                    if isinstance(val, (int, float)) and val > 0:
                        sid = str(entry.get("sessionId") or jsonl_path.stem)
                        key = f"cli:{sid}"
                        cli_snapshot[key] = round(cli_snapshot.get(key, 0.0) + float(val), 4)
        except OSError:
            continue
    return cli_snapshot, latest_ts


def _read_session_credits() -> tuple[dict[str, float], int]:
    """Read per-session credit sums from WorkBuddy's local SQLite DB and CLI transcripts."""
    snapshot: dict[str, float] = {}
    latest_ts = 0
    if WORKBUDDY_DB_PATH.exists():
        uri = f"file:///{WORKBUDDY_DB_PATH.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        try:
            rows = conn.execute(
                "SELECT session_id, credit_json, updated_at FROM session_usage"
            ).fetchall()
        finally:
            conn.close()

        for session_id, credit_json, updated_at in rows:
            if updated_at and updated_at > latest_ts:
                latest_ts = int(updated_at)
            total = 0.0
            if credit_json:
                try:
                    parsed = json.loads(credit_json)
                    if isinstance(parsed, dict):
                        for v in parsed.values():
                            if isinstance(v, (int, float)):
                                total += float(v)
                except json.JSONDecodeError:
                    pass
            snapshot[str(session_id)] = round(total, 4)

    cli_snapshot, cli_latest_ts = _read_codebuddy_cli_credits()
    snapshot.update(cli_snapshot)
    latest_ts = max(latest_ts, cli_latest_ts)
    return snapshot, latest_ts


def get_workbuddy_quota() -> dict[str, Any]:
    """Compute exact remaining WorkBuddy credits from baseline + workbuddy.db deltas."""
    cfg = load_config()
    wb_cfg = cfg.get("workbuddy_quota", {})
    baseline = wb_cfg.get("baseline_balance")
    snapshot_base: dict[str, float] = wb_cfg.get("session_snapshot") or {}

    try:
        current_snapshot, latest_ts = _read_session_credits()
        db_ok = True
        db_error = None
    except Exception as exc:
        current_snapshot, latest_ts = {}, 0
        db_ok = False
        db_error = str(exc)

    consumed_since = 0.0
    if db_ok and baseline is not None:
        for sid, cur_val in current_snapshot.items():
            prev_val = float(snapshot_base.get(sid, 0.0))
            if cur_val > prev_val:
                consumed_since += cur_val - prev_val
        consumed_since = round(consumed_since, 2)
        remaining = max(0.0, round(float(baseline) - consumed_since, 2))
        status = "ok"
    elif db_ok:
        remaining = None
        status = "needs_calibration"
    else:
        remaining = None
        status = "db_unavailable"

    total_recorded_credits = round(sum(current_snapshot.values()), 2)
    return {
        "engine": "workbuddy",
        "status": status,
        "remaining": remaining,
        "unit": "Credits",
        "baseline_balance": baseline,
        "consumed_since_calibration": round(consumed_since, 2),
        "calibrated_at": wb_cfg.get("calibrated_at"),
        "reset_day": wb_cfg.get("reset_day", 1),
        "db_ok": db_ok,
        "db_error": db_error,
        "total_recorded_credits": total_recorded_credits,
        "latest_usage_ms": latest_ts,
        "cli_installed": CODEBUDDY_CMD.exists(),
        "auto_ui_sync": bool(wb_cfg.get("auto_ui_sync", True)),
        "ui_idle_seconds": int(wb_cfg.get("ui_idle_seconds", 300)),
        "last_ui_sync_at": wb_cfg.get("last_ui_sync_at"),
        "last_ui_sync_msg": wb_cfg.get("last_ui_sync_msg", ""),
    }


def calibrate_workbuddy_quota(balance: float, reset_day: int | None = None) -> dict[str, Any]:
    """Set a new WorkBuddy Credit baseline and snapshot current session_usage."""
    cfg = load_config()
    current_snapshot, _ = _read_session_credits()
    wb_cfg = cfg.setdefault("workbuddy_quota", {})
    wb_cfg["baseline_balance"] = round(float(balance), 2)
    wb_cfg["calibrated_at"] = int(time.time())
    if reset_day is not None:
        wb_cfg["reset_day"] = max(1, min(28, int(reset_day)))
    wb_cfg["session_snapshot"] = current_snapshot
    save_config(cfg)
    return get_workbuddy_quota()


def sync_workbuddy_balance_from_ui(force: bool = False) -> dict[str, Any]:
    """Read WorkBuddy credit balance from desktop UI when idle/unlocked or manually requested."""
    from services.wb_ui_reader import (
        get_idle_seconds,
        is_desktop_locked,
        read_workbuddy_balance_from_ui,
    )

    cfg = load_config()
    wb_cfg = cfg.setdefault("workbuddy_quota", {})

    if not force:
        if not wb_cfg.get("auto_ui_sync", True):
            return {"ok": False, "skipped": True, "reason": "已关闭自动桌面识别"}
        if not is_workbuddy_desktop_running():
            return {"ok": False, "skipped": True, "reason": "WorkBuddy 未运行"}
        if is_desktop_locked():
            return {"ok": False, "skipped": True, "reason": "桌面已锁屏"}
        idle_sec = get_idle_seconds()
        threshold = int(wb_cfg.get("ui_idle_seconds", 300))
        if idle_sec < threshold:
            return {"ok": False, "skipped": True, "reason": f"电脑活跃中（空闲 {int(idle_sec)}s）"}

    res = read_workbuddy_balance_from_ui()
    if res.get("ok"):
        calibrate_workbuddy_quota(float(res["balance"]))
        cfg = load_config()
        wb_cfg = cfg.setdefault("workbuddy_quota", {})
        wb_cfg["last_ui_sync_at"] = int(time.time())
        wb_cfg["last_ui_sync_msg"] = "手动识别成功" if force else "空闲自动识别成功"
        save_config(cfg)
        return {"ok": True, "balance": res["balance"], "quota": get_workbuddy_quota()}

    reason = str(res.get("reason") or "识别失败")
    wb_cfg["last_ui_sync_msg"] = reason
    save_config(cfg)
    return {"ok": False, "reason": reason, "quota": get_workbuddy_quota()}


_WORKBUDDY_DESKTOP_IMAGES = frozenset({"workbuddy.exe", "workbuddy-app.exe"})


def is_workbuddy_desktop_running() -> bool:
    try:
        res = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq WorkBuddy*", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="replace",
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        for row in csv.reader(io.StringIO(res.stdout or "")):
            if len(row) >= 2 and row[0].strip().lower() in _WORKBUDDY_DESKTOP_IMAGES:
                return True
        return False
    except Exception:
        return False


def ensure_workbuddy_desktop_started() -> bool:
    if is_workbuddy_desktop_running():
        return True
    if not WORKBUDDY_EXE.exists():
        return False
    try:
        subprocess.Popen(
            [str(WORKBUDDY_EXE)],
            cwd=str(WORKBUDDY_EXE.parent),
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        return True
    except Exception:
        return False


def _parse_codebuddy_output(raw_stdout: str, raw_stderr: str) -> tuple[str, str | None, bool]:
    """Parse JSON or plain-text output from codebuddy -p --output-format json."""
    text = (raw_stdout or "").strip()
    if not text:
        err = (raw_stderr or "").strip() or "CodeBuddy CLI 未返回输出。"
        return err, None, True

    # Try last JSON line or whole payload
    parsed = None
    for candidate in (text, text.splitlines()[-1] if text.splitlines() else ""):
        try:
            parsed = json.loads(candidate)
            break
        except json.JSONDecodeError:
            continue

    if isinstance(parsed, list):
        session_id = None
        for item in reversed(parsed):
            if not isinstance(item, dict):
                continue
            session_id = session_id or item.get("session_id") or item.get("sessionId")
            if item.get("type") == "result":
                is_error = bool(item.get("is_error"))
                content = item.get("result") or item.get("error") or item.get("message")
                if content:
                    return str(content).strip(), session_id, is_error
        for item in reversed(parsed):
            if isinstance(item, dict) and item.get("role") == "assistant":
                parts = item.get("content") or []
                texts = [
                    p.get("text", "")
                    for p in parts
                    if isinstance(p, dict) and p.get("type") == "output_text"
                ]
                joined = "\n".join(t for t in texts if t).strip()
                if joined:
                    return joined, session_id, False

    if isinstance(parsed, dict):
        session_id = parsed.get("session_id") or parsed.get("sessionId")
        is_error = bool(parsed.get("is_error"))
        content = (
            parsed.get("result")
            or parsed.get("message")
            or parsed.get("content")
            or parsed.get("error")
        )
        if not content:
            content = json.dumps(parsed, ensure_ascii=False, indent=2)
        return str(content).strip(), session_id, is_error

    return text, None, False


def _build_wb_carryover_prompt(session_id: str, new_prompt: str) -> str:
    detail = get_workbuddy_session_detail(session_id)
    if not detail:
        return new_prompt
    lines = [f"【接续原会话：{detail.get('title', '未命名')}】"]
    total = 0
    snippets: list[str] = []
    for m in reversed(detail.get("messages", [])[-4:]):
        role = "用户" if m.get("role") == "user" else "助手"
        txt = str(m.get("content") or "").strip()[:600]
        if not txt:
            continue
        piece = f"{role}：{txt}"
        if total + len(piece) > 2500:
            break
        snippets.append(piece)
        total += len(piece)
    if snippets:
        lines.append("最近对话摘要：")
        lines.extend(reversed(snippets))
    lines.append(f"\n用户本次新需求：\n{new_prompt}")
    return "\n".join(lines)


_WB_MODELS: list[dict[str, str]] = [
    {"id": "", "label": "默认模型（自动）"},
    {"id": "deepseek-v4.1-flash", "label": "DeepSeek V4.1 Flash"},
    {"id": "deepseek-v4-pro", "label": "DeepSeek V4 Pro"},
    {"id": "hy4std", "label": "混元 HY4 Standard"},
    {"id": "hy4flash-free", "label": "混元 HY4 Flash (Free)"},
    {"id": "hy4flash", "label": "混元 HY4 Flash"},
    {"id": "minimax-m4", "label": "MiniMax M4"},
    {"id": "minimax-m4-highspeed", "label": "MiniMax M4 Highspeed"},
    {"id": "glm-5.4", "label": "GLM 5.4"},
    {"id": "glm-5.3", "label": "GLM 5.3"},
    {"id": "glm-5.3-flash", "label": "GLM 5.3 Flash"},
    {"id": "kimi-k3.1-pro", "label": "Kimi K3.1 Pro"},
    {"id": "kimi-k3.1-pro-highspeed", "label": "Kimi K3.1 Pro Highspeed"},
    {"id": "step-5", "label": "Step 5"},
    {"id": "mimo-v2.6-pro", "label": "MiMo V2.6 Pro"},
]


def list_workbuddy_models() -> list[dict[str, str]]:
    """Return official CodeBuddy CLI supported models."""
    return list(_WB_MODELS)


async def _exec_codebuddy_once(
    prompt: str,
    workspace: str,
    target_session: str,
    *,
    resume: bool,
    model: str | None = None,
) -> tuple[int, str, str, str, str, bool]:
    args = [
        str(CODEBUDDY_CMD),
        "-p",
        "--output-format",
        "json",
        "--permission-mode",
        "bypassPermissions",
    ]
    clean_model = (model or "").strip()
    if clean_model:
        args.extend(["--model", clean_model])
    if resume:
        args.extend(["--resume", target_session])
    else:
        args.extend(["--session-id", target_session])
    args.append(prompt)

    env = os.environ.copy()
    env["PATH"] = f"{RUNTIME_NODE_DIR};{env.get('PATH', '')}"
    cwd = workspace if Path(workspace).is_dir() else str(Path(__file__).resolve().parent.parent)

    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=600)
    except asyncio.TimeoutError:
        proc.kill()
        return -2, "", "WorkBuddy 任务执行超时（超过 10 分钟）。", "WorkBuddy 任务执行超时（超过 10 分钟）。", target_session, True

    stdout = stdout_b.decode("utf-8", errors="replace")
    stderr = stderr_b.decode("utf-8", errors="replace")
    content, parsed_sid, is_error = _parse_codebuddy_output(stdout, stderr)
    return proc.returncode or 0, stdout, stderr, content, parsed_sid or target_session, is_error


async def run_workbuddy_turn(
    prompt: str,
    workspace: str,
    session_id: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Run one turn on CodeBuddy CLI (`-p --output-format json`) with carryover fallback."""
    if not CODEBUDDY_CMD.exists():
        return {
            "ok": False,
            "needs_login": False,
            "waiting_input": False,
            "session_id": session_id,
            "content": "CodeBuddy CLI 未安装，请检查 runtime\\node\\codebuddy.cmd。",
        }

    ensure_workbuddy_desktop_started()

    target_session = session_id or str(uuid.uuid4())
    rc, stdout, stderr, content, final_sid, is_error = await _exec_codebuddy_once(
        prompt, workspace, target_session, resume=bool(session_id), model=model
    )
    combined_lower = f"{stdout}\n{stderr}\n{content}".lower()

    if session_id and (rc != 0 or is_error) and any(
        kw in combined_lower for kw in ("not found", "no conversation", "does not exist", "session not found")
    ):
        carry_prompt = _build_wb_carryover_prompt(session_id, prompt)
        new_sid = str(uuid.uuid4())
        rc, stdout, stderr, content, final_sid, is_error = await _exec_codebuddy_once(
            carry_prompt, workspace, new_sid, resume=False, model=model
        )
        combined_lower = f"{stdout}\n{stderr}\n{content}".lower()
    needs_login = any(
        kw in combined_lower
        for kw in (
            "authentication required",
            "/login",
            "not logged in",
            "please login",
            "unauthorized",
            "login required",
            "请先登录",
            "扫码登录",
        )
    )
    if needs_login:
        return {
            "ok": False,
            "needs_login": True,
            "waiting_input": True,
            "session_id": final_sid,
            "content": (
                "CodeBuddy CLI 尚未登录。请在电脑终端运行一次：\n"
                f"`{CODEBUDDY_CMD}`\n完成扫码/账号登录后再试。"
            ),
        }

    if rc != 0 or is_error:
        detail = content or stderr.strip() or f"进程退出码 {rc}"
        return {
            "ok": False,
            "needs_login": False,
            "waiting_input": False,
            "session_id": final_sid,
            "content": detail,
        }

    return {
        "ok": True,
        "needs_login": False,
        "waiting_input": False,
        "session_id": final_sid,
        "content": content,
    }


def _encode_wb_project_dir_name(cwd: str) -> str:
    """Encode a Windows folder path into WorkBuddy's `.workbuddy/projects` subfolder name."""
    norm = os.path.normpath(cwd or str(Path.home())).replace("\\", "/")
    if len(norm) >= 2 and norm[1] == ":":
        norm = norm[0].lower() + norm[2:]
    norm = norm.strip("/")
    return norm.replace("/", "-")


def _get_default_wb_user_id(conn: sqlite3.Connection) -> str:
    row = conn.execute(
        "SELECT user_id FROM sessions WHERE user_id IS NOT NULL AND user_id != '' ORDER BY updated_at DESC LIMIT 1"
    ).fetchone()
    return str(row[0]) if row and row[0] else "local-user"


def _match_wb_space_id(conn: sqlite3.Connection, workspace: str) -> str | None:
    if not workspace:
        return None
    norm_ws = os.path.normpath(workspace).lower()
    rows = conn.execute("SELECT id, name, primary_folder_path FROM spaces WHERE deleted_at IS NULL").fetchall()
    for sid, name, folder in rows:
        if folder and os.path.normpath(str(folder)).lower() == norm_ws:
            return str(sid)
    ws_name = Path(workspace).name.lower()
    for sid, name, _ in rows:
        if name and str(name).lower() == ws_name:
            return str(sid)
    return None


def sync_turn_to_workbuddy_desktop(
    session_id: str,
    workspace: str,
    title: str,
    user_prompt: str,
    assistant_reply: str,
    *,
    origin_session_id: str | None = None,
    model: str = "codebuddy-cli",
) -> dict[str, Any]:
    """Write mobile prompt + reply back into WorkBuddy desktop `.jsonl` and `workbuddy.db`."""
    target_sid = (origin_session_id or session_id or "").strip()
    if not target_sid:
        return {"ok": False, "error": "missing session_id"}

    wb_root = WORKBUDDY_DB_PATH.parent
    wb_projects_root = wb_root / "projects"
    jsonl_path: Path | None = None
    if wb_projects_root.is_dir():
        for match in wb_projects_root.glob(f"*/{target_sid}.jsonl"):
            if match.is_file():
                jsonl_path = match
                break

    eff_cwd = workspace or str(Path.home())
    if jsonl_path is None and WORKBUDDY_DB_PATH.exists():
        try:
            rconn = sqlite3.connect(f"file:///{WORKBUDDY_DB_PATH.as_posix()}?mode=ro", uri=True, timeout=5.0)
            row = rconn.execute("SELECT cwd FROM sessions WHERE id = ?", (target_sid,)).fetchone()
            rconn.close()
            if row and row[0]:
                eff_cwd = str(row[0])
        except Exception:
            pass

    if jsonl_path is None:
        proj_dir = wb_projects_root / _encode_wb_project_dir_name(eff_cwd)
        proj_dir.mkdir(parents=True, exist_ok=True)
        jsonl_path = proj_dir / f"{target_sid}.jsonl"

    now_ms = int(time.time() * 1000)
    is_new_file = not jsonl_path.exists() or jsonl_path.stat().st_size == 0
    entries: list[dict[str, Any]] = []
    if is_new_file:
        entries.append(
            {
                "type": "session-meta",
                "id": str(uuid.uuid4()),
                "sessionId": target_sid,
                "timestamp": now_ms,
                "meta": {"source": "ai-mobile-hub"},
            }
        )
    entries.append(
        {
            "id": str(uuid.uuid4()),
            "timestamp": now_ms + 1,
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": user_prompt}],
            "providerData": {"agent": "mobile-hub"},
        }
    )
    entries.append(
        {
            "id": str(uuid.uuid4()),
            "timestamp": now_ms + 2,
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": assistant_reply}],
            "providerData": {"agent": "mobile-hub", "model": model},
        }
    )

    try:
        with jsonl_path.open("a", encoding="utf-8") as f:
            for item in entries:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
    except Exception as exc:
        return {"ok": False, "error": f"jsonl 写入失败: {exc}"}

    _wb_jsonl_cache[target_sid] = jsonl_path

    if WORKBUDDY_DB_PATH.exists():
        try:
            conn = sqlite3.connect(str(WORKBUDDY_DB_PATH), timeout=10.0)
            try:
                existing = conn.execute("SELECT id FROM sessions WHERE id = ?", (target_sid,)).fetchone()
                if existing:
                    conn.execute(
                        """
                        UPDATE sessions
                        SET status = 'completed',
                            updated_at = ?,
                            last_activity_at = ?,
                            unread = 1
                        WHERE id = ?
                        """,
                        (now_ms + 2, now_ms + 2, target_sid),
                    )
                else:
                    user_id = _get_default_wb_user_id(conn)
                    space_id = _match_wb_space_id(conn, eff_cwd)
                    cwd_slash = os.path.normpath(eff_cwd).replace("\\", "/")
                    safe_title = (title or user_prompt.splitlines()[0] or "手机端任务")[:60]
                    conn.execute(
                        """
                        INSERT INTO sessions (
                            id, cwd, user_id, title, status, created_at, updated_at, last_activity_at,
                            mode, model, permission_mode, space_id, transport, source_mode, context_window, unread
                        ) VALUES (?, ?, ?, ?, 'completed', ?, ?, ?, 'craft', ?, 'fullAccess', ?, 'local', 'craft', 1000000, 1)
                        """,
                        (
                            target_sid,
                            cwd_slash,
                            user_id,
                            safe_title,
                            now_ms,
                            now_ms + 2,
                            now_ms + 2,
                            model,
                            space_id,
                            ),
                    )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            return {"ok": False, "session_id": target_sid, "jsonl_path": str(jsonl_path), "error": str(exc)}

    return {"ok": True, "session_id": target_sid, "jsonl_path": str(jsonl_path)}
