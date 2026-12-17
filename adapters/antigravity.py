import asyncio
import json
import os
import re
import sqlite3
import subprocess
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from config import AGY_EXE, ANTIGRAVITY_EXE
from services.tts import clean_text_for_speech, fast_spoken_summary

ANTIGRAVITY_SUMMARIES_DB = Path.home() / ".gemini" / "antigravity" / "conversation_summaries.db"
ANTIGRAVITY_CLI_SUMMARIES_DB = Path.home() / ".gemini" / "antigravity-cli" / "conversation_summaries.db"
LIGHT_MODEL = "gemini-4-hydrogen-low"
CN_TZ = timezone(timedelta(hours=8))
QUOTA_CACHE_TTL_SECONDS = 60.0

_quota_cache_data: dict[str, Any] | None = None
_quota_cache_ts: float = 0.0
_quota_lock = asyncio.Lock()


def _format_reset_time(iso_str: str | None) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone(CN_TZ)
        now = datetime.now(CN_TZ)
        if dt.date() == now.date():
            return f"今日 {dt.strftime('%H:%M')} 重置"
        return f"{dt.strftime('%m-%d %H:%M')} 重置"
    except Exception:
        return iso_str


def is_antigravity_desktop_running() -> bool:
    try:
        res = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Antigravity.exe", "/NH"],
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="replace",
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return "Antigravity.exe" in res.stdout
    except Exception:
        return False


def ensure_antigravity_desktop_started() -> bool:
    if is_antigravity_desktop_running():
        return True
    if not ANTIGRAVITY_EXE.exists():
        return False
    try:
        subprocess.Popen(
            [str(ANTIGRAVITY_EXE)],
            cwd=str(ANTIGRAVITY_EXE.parent),
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        return True
    except Exception:
        return False


async def _run_agy(args: list[str], cwd: str | None = None, timeout: int = 300) -> tuple[int, str, str]:
    if not AGY_EXE.exists():
        return -1, "", f"未找到 agy.exe: {AGY_EXE}"
    work_dir = cwd if cwd and Path(cwd).is_dir() else str(Path(__file__).resolve().parent.parent)
    proc = await asyncio.create_subprocess_exec(
        str(AGY_EXE),
        *args,
        cwd=work_dir,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return -2, "", f"agy 执行超时（>{timeout}s）"
    return (
        proc.returncode or 0,
        out_b.decode("utf-8", errors="replace"),
        err_b.decode("utf-8", errors="replace"),
    )


def _extract_json_obj(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    if not text:
        return None
    for line in [text] + list(reversed(text.splitlines())):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    match = re.search(r"\{[\s\S]*\}", text)
    if match:
        try:
            obj = json.loads(match.group(0))
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    return None


async def get_antigravity_quota(force: bool = False) -> dict[str, Any]:
    """Fetch exact real-time Antigravity quota via `agy usage --json` with a 60s cache."""
    global _quota_cache_data, _quota_cache_ts
    now_mono = time.monotonic()
    if (
        not force
        and _quota_cache_data is not None
        and (now_mono - _quota_cache_ts) < QUOTA_CACHE_TTL_SECONDS
    ):
        return {**_quota_cache_data, "cached": True}

    async with _quota_lock:
        now_mono = time.monotonic()
        if (
            not force
            and _quota_cache_data is not None
            and (now_mono - _quota_cache_ts) < QUOTA_CACHE_TTL_SECONDS
        ):
            return {**_quota_cache_data, "cached": True}

        if not AGY_EXE.exists():
            return {
                "engine": "antigravity",
                "status": "cli_missing",
                "headline": "未安装 agy",
                "summary": "未找到 agy.exe，请先安装 Antigravity CLI",
                "groups": [],
                "gemini_5h_pct": None,
                "gemini_weekly_pct": None,
                "cached": False,
            }

        rc, stdout, stderr = await _run_agy(["usage", "--json"], timeout=20)
        combined = f"{stdout}\n{stderr}".lower()
        if any(k in combined for k in ("not logged in", "agy login", "sign in", "unauthorized", "unauthenticated")):
            return {
                "engine": "antigravity",
                "status": "needs_login",
                "headline": "待登录",
                "summary": "请在电脑终端运行 `agy login` 完成 Google 账号登录",
                "groups": [],
                "gemini_5h_pct": None,
                "gemini_weekly_pct": None,
                "cached": False,
            }

        data = _extract_json_obj(stdout)
        if rc != 0 or not data or data.get("status") != "SUCCESS":
            err = (stderr or stdout or f"退出码 {rc}").strip()
            if _quota_cache_data is not None:
                return {**_quota_cache_data, "cached": True}
            return {
                "engine": "antigravity",
                "status": "error",
                "headline": "查询失败",
                "summary": err[:160],
                "groups": [],
                "gemini_5h_pct": None,
                "gemini_weekly_pct": None,
                "cached": False,
            }

        raw_groups = data.get("command", {}).get("data", {}).get("groups", [])
        groups: list[dict[str, Any]] = []
        gem_5h = None
        gem_wk = None
        gem_5h_reset = ""
        gem_wk_reset = ""
        third_party_pct = None

        for grp in raw_groups:
            buckets_out = []
            for b in grp.get("buckets", []):
                frac = b.get("remaining_fraction")
                pct = round(float(frac) * 100, 1) if isinstance(frac, (int, float)) else None
                reset_text = _format_reset_time(b.get("reset_time"))
                buckets_out.append(
                    {
                        "id": b.get("id"),
                        "name": b.get("name"),
                        "window": b.get("window"),
                        "remaining_pct": pct,
                        "reset_time": b.get("reset_time"),
                        "reset_text": reset_text,
                    }
                )
                bid = b.get("id", "")
                if bid == "gemini-5h":
                    gem_5h = pct
                    gem_5h_reset = reset_text
                elif bid == "gemini-weekly":
                    gem_wk = pct
                    gem_wk_reset = reset_text
                elif bid == "3p-5h":
                    third_party_pct = pct
            groups.append({"name": grp.get("name"), "buckets": buckets_out})

        headline_parts = []
        if gem_5h is not None:
            headline_parts.append(f"5h {gem_5h:.0f}%")
        if gem_wk is not None:
            headline_parts.append(f"周 {gem_wk:.0f}%")
        headline = " / ".join(headline_parts) if headline_parts else "已同步"

        summary_parts = []
        if gem_5h_reset:
            summary_parts.append(f"5h池({gem_5h_reset})")
        if gem_wk_reset:
            summary_parts.append(f"周池({gem_wk_reset})")
        if third_party_pct is not None:
            summary_parts.append(f"Claude/GPT {third_party_pct:.0f}%")

        result = {
            "engine": "antigravity",
            "status": "ok",
            "headline": headline,
            "summary": " · ".join(summary_parts) if summary_parts else "实时配额正常",
            "groups": groups,
            "gemini_5h_pct": gem_5h,
            "gemini_weekly_pct": gem_wk,
            "cached": False,
        }
        _quota_cache_data = result
        _quota_cache_ts = time.monotonic()
        return result


async def warm_antigravity_quota_cache() -> None:
    """Best-effort background warmup for Antigravity quota cache."""
    try:
        await get_antigravity_quota(force=True)
    except Exception:
        pass


def _uri_to_windows_path(uri: str) -> str | None:
    if not uri or not uri.startswith("file://"):
        return None
    parsed = urlparse(uri)
    raw_path = unquote(parsed.path or "")
    if raw_path.startswith("/") and len(raw_path) >= 3 and raw_path[2] == ":":
        raw_path = raw_path[1:]
    if not raw_path:
        return None
    return os.path.normpath(raw_path)


def list_antigravity_projects() -> list[dict[str, Any]]:
    """Read Antigravity projects and workspace directories from conversation_summaries.db."""
    if not ANTIGRAVITY_SUMMARIES_DB.exists():
        return []
    uri = f"file:///{ANTIGRAVITY_SUMMARIES_DB.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        rows = conn.execute(
            """
            SELECT workspace_uris, project_id, MAX(last_modified_time) AS lm
            FROM conversation_summaries
            WHERE workspace_uris IS NOT NULL AND workspace_uris != ''
            GROUP BY workspace_uris, project_id
            ORDER BY lm DESC
            """
        ).fetchall()
    except Exception:
        return []
    finally:
        conn.close()

    items: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for workspace_uris_raw, project_id, _ in rows:
        try:
            uris = json.loads(workspace_uris_raw)
        except Exception:
            continue
        if not isinstance(uris, list) or not uris:
            continue
        win_path = _uri_to_windows_path(str(uris[0]))
        if not win_path or not Path(win_path).is_dir():
            continue
        key = win_path.lower()
        if key in seen_paths:
            continue
        seen_paths.add(key)
        items.append(
            {
                "id": str(project_id or win_path),
                "project_id": str(project_id) if project_id else None,
                "name": Path(win_path).name or win_path,
                "path": win_path,
                "engine": "antigravity",
            }
        )
    return items


def resolve_antigravity_project_id(workspace: str) -> str | None:
    norm = os.path.normpath(workspace).lower()
    for item in list_antigravity_projects():
        if item["path"].lower() == norm:
            return item.get("project_id")
    return None


def list_antigravity_running_tasks() -> list[dict[str, Any]]:
    """Read currently running Antigravity desktop conversations from conversation_summaries.db."""
    if not ANTIGRAVITY_SUMMARIES_DB.exists() or not is_antigravity_desktop_running():
        return []

    uri = f"file:///{ANTIGRAVITY_SUMMARIES_DB.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    tasks: list[dict[str, Any]] = []
    try:
        rows = conn.execute(
            """
            SELECT conversation_id, title, last_modified_time, workspace_uris
            FROM conversation_summaries
            WHERE (status = 'CASCADE_RUN_STATUS_RUNNING' OR not_fully_idle = 1)
              AND COALESCE(killed, 0) = 0
            ORDER BY last_modified_time DESC
            LIMIT 10
            """
        ).fetchall()
        for cid, title, lm_str, ws_raw in rows:
            ws_label = "Antigravity"
            if ws_raw:
                try:
                    uris = json.loads(ws_raw)
                    if isinstance(uris, list) and uris:
                        win_path = _uri_to_windows_path(str(uris[0]))
                        if win_path:
                            ws_label = Path(win_path).name or win_path
                except Exception:
                    pass
            ts_int = int(time.time())
            if lm_str:
                try:
                    ts_int = int(datetime.fromisoformat(str(lm_str)).timestamp())
                except Exception:
                    pass
            tasks.append(
                {
                    "id": f"agy:{cid}",
                    "external_session_id": str(cid),
                    "title": str(title or "Antigravity 会话"),
                    "engine": "antigravity",
                    "source": "desktop",
                    "status": "running",
                    "workspace": ws_label,
                    "updated_at": ts_int,
                }
            )
    except Exception:
        return []
    finally:
        conn.close()
    return tasks


_AGY_BRAIN_ROOT = Path.home() / ".gemini" / "antigravity" / "brain"
_AGY_CLI_BRAIN_ROOT = Path.home() / ".gemini" / "antigravity-cli" / "brain"


def _tail_read_agy_jsonl(path: Path, max_bytes: int = 262144) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    size = path.stat().st_size
    with path.open("rb") as f:
        if size > max_bytes:
            f.seek(size - max_bytes)
            f.readline()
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


def _infer_agy_max_ctx(model: str | None) -> int:
    m = (model or "").lower()
    if "claude" in m:
        return 200000
    return 1000000


def _parse_iso_ts(iso_str: str | None) -> int:
    if not iso_str:
        return 0
    try:
        return int(datetime.fromisoformat(str(iso_str).replace("Z", "+00:00")).timestamp())
    except Exception:
        return 0


_AGY_ANNOTATIONS_DIR = Path.home() / ".gemini" / "antigravity" / "annotations"


def _read_agy_annotations() -> tuple[set[str], dict[str, str]]:
    """Read archived flags and user-edited titles from annotations/*.pbtxt."""
    archived_ids: set[str] = set()
    titles: dict[str, str] = {}
    if not _AGY_ANNOTATIONS_DIR.is_dir():
        return archived_ids, titles
    for fp in _AGY_ANNOTATIONS_DIR.glob("*.pbtxt"):
        cid = fp.stem
        try:
            txt = fp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        if re.search(r"\barchived:\s*true\b", txt):
            archived_ids.add(cid)
        m = re.search(r'title:\s*"((?:[^"\\]|\\.)*)"', txt)
        if m:
            try:
                titles[cid] = json.loads(f'"{m.group(1)}"')
            except Exception:
                titles[cid] = m.group(1)
    return archived_ids, titles


def get_antigravity_sidebar_tree() -> dict[str, Any]:
    """Return Antigravity sidebar projects & non-archived sessions matching the desktop UI."""
    projects_meta = list_antigravity_projects()
    proj_map: dict[str, dict[str, Any]] = {}
    for p in projects_meta:
        pid = str(p.get("project_id") or p["id"])
        proj_map[pid] = {
            "id": pid,
            "project_id": pid,
            "name": p["name"],
            "path": p["path"],
            "sessions": [],
        }

    standalone: list[dict[str, Any]] = []
    if not ANTIGRAVITY_SUMMARIES_DB.exists():
        return {"projects": list(proj_map.values()), "standalone": standalone}

    archived_ids, ann_titles = _read_agy_annotations()
    agy_up = is_antigravity_desktop_running()
    uri = f"file:///{ANTIGRAVITY_SUMMARIES_DB.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        rows = conn.execute(
            """
            SELECT cs.conversation_id, cs.title, cs.status, cs.not_fully_idle,
                   cs.workspace_uris, cs.project_id, cs.last_modified_time,
                   (SELECT MAX(archived) FROM conversations_fts f WHERE f.conversation_id = cs.conversation_id) AS fts_arch
            FROM conversation_summaries cs
            WHERE cs.title IS NOT NULL AND cs.title != ''
            ORDER BY cs.last_modified_time DESC
            """
        ).fetchall()
    except Exception:
        return {"projects": list(proj_map.values()), "standalone": standalone}
    finally:
        conn.close()

    for cid, title, status, not_idle, ws_raw, pid, lm_str, fts_arch in rows:
        cid_str = str(cid)
        if cid_str in archived_ids or fts_arch is None or int(fts_arch) == 1:
            continue

        ws_path = ""
        if ws_raw:
            try:
                uris = json.loads(ws_raw)
                if isinstance(uris, list) and uris:
                    ws_path = _uri_to_windows_path(str(uris[0])) or ""
            except Exception:
                pass

        disp_title = ann_titles.get(cid_str) or str(title)
        is_running = agy_up and (status == "CASCADE_RUN_STATUS_RUNNING" or bool(not_idle))
        sess_obj = {
            "id": cid_str,
            "engine": "antigravity",
            "title": disp_title,
            "status": "running" if is_running else "completed",
            "workspace": ws_path,
            "project_id": str(pid) if pid else None,
            "updated_at": _parse_iso_ts(lm_str),
        }

        pid_str = str(pid or "").strip()
        if pid_str and pid_str in proj_map:
            proj_map[pid_str]["sessions"].append(sess_obj)
        elif ws_path:
            # Match by workspace path if project_id differs
            matched = next(
                (pm for pm in proj_map.values() if pm["path"].lower() == ws_path.lower()),
                None,
            )
            if matched:
                matched["sessions"].append(sess_obj)
            else:
                standalone.append(sess_obj)
        else:
            standalone.append(sess_obj)

    projects_out = [p for p in proj_map.values() if p["sessions"]]
    # Order projects by most recent session activity (like desktop) or existing order
    projects_out.sort(
        key=lambda p: p["sessions"][0]["updated_at"] if p["sessions"] else 0,
        reverse=True,
    )
    return {"projects": projects_out, "standalone": standalone}


def list_antigravity_project_sessions(
    project_id: str | None,
    path: str,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """List historical conversations inside an Antigravity project."""
    if not ANTIGRAVITY_SUMMARIES_DB.exists():
        return []
    uri = f"file:///{ANTIGRAVITY_SUMMARIES_DB.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        if project_id:
            rows = conn.execute(
                """
                SELECT conversation_id, title, preview, status, not_fully_idle, step_count,
                       workspace_uris, project_id, last_modified_time
                FROM conversation_summaries
                WHERE project_id = ?
                ORDER BY last_modified_time DESC
                LIMIT ?
                """,
                (project_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT conversation_id, title, preview, status, not_fully_idle, step_count,
                       workspace_uris, project_id, last_modified_time
                FROM conversation_summaries
                ORDER BY last_modified_time DESC
                LIMIT 100
                """
            ).fetchall()
    except Exception:
        return []
    finally:
        conn.close()

    target_norm = os.path.normpath(path).lower() if path else ""
    agy_up = is_antigravity_desktop_running()
    out: list[dict[str, Any]] = []
    for cid, title, preview, status, not_idle, steps, ws_raw, pid, lm_str in rows:
        ws_path = path
        if ws_raw:
            try:
                uris = json.loads(ws_raw)
                if isinstance(uris, list) and uris:
                    decoded = _uri_to_windows_path(str(uris[0]))
                    if decoded:
                        ws_path = decoded
            except Exception:
                pass
        if not project_id and target_norm and os.path.normpath(ws_path).lower() != target_norm:
            continue
        is_running = agy_up and (status == "CASCADE_RUN_STATUS_RUNNING" or bool(not_idle))
        out.append(
            {
                "id": str(cid),
                "engine": "antigravity",
                "title": str(title or preview or "未命名会话")[:60],
                "preview": str(preview or "")[:120],
                "status": "running" if is_running else "completed",
                "step_count": int(steps or 0),
                "workspace": ws_path,
                "project_id": str(pid) if pid else project_id,
                "updated_at": _parse_iso_ts(lm_str),
            }
        )
        if len(out) >= limit:
            break
    return out


def get_antigravity_session_detail(conversation_id: str) -> dict[str, Any] | None:
    """Get live state, model feedback messages, and context usage for an Antigravity session."""
    row = None
    for db_path in (ANTIGRAVITY_SUMMARIES_DB, ANTIGRAVITY_CLI_SUMMARIES_DB):
        if not db_path.exists():
            continue
        uri = f"file:///{db_path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        try:
            row = conn.execute(
                """
                SELECT conversation_id, title, preview, status, not_fully_idle, step_count,
                       workspace_uris, project_id, last_modified_time
                FROM conversation_summaries
                WHERE conversation_id = ?
                """,
                (conversation_id,),
            ).fetchone()
            if row:
                break
        except Exception:
            continue
        finally:
            conn.close()

    if not row:
        return None

    cid, title, preview, status, not_idle, steps, ws_raw, pid, lm_str = row
    ws_path = ""
    if ws_raw:
        try:
            uris = json.loads(ws_raw)
            if isinstance(uris, list) and uris:
                ws_path = _uri_to_windows_path(str(uris[0])) or ""
        except Exception:
            pass

    is_running = is_antigravity_desktop_running() and (
        status == "CASCADE_RUN_STATUS_RUNNING" or bool(not_idle)
    )
    transcript_path = _AGY_BRAIN_ROOT / conversation_id / ".system_generated" / "logs" / "transcript.jsonl"
    if not transcript_path.is_file():
        cli_transcript = _AGY_CLI_BRAIN_ROOT / conversation_id / ".system_generated" / "logs" / "transcript.jsonl"
        if cli_transcript.is_file():
            transcript_path = cli_transcript
    entries = _tail_read_agy_jsonl(transcript_path)

    messages: list[dict[str, Any]] = []
    latest_model = ""
    latest_in = 0
    latest_cache = 0
    latest_out = 0
    latest_tools: list[str] = []
    latest_step_status = ""

    for idx, entry in enumerate(entries):
        etype = entry.get("type")
        msg_ts = _parse_iso_ts(entry.get("created_at"))
        if etype == "USER_INPUT":
            txt = str(entry.get("content") or "").strip()
            if txt:
                messages.append(
                    {
                        "id": f"agy-{entry.get('step_index', idx)}",
                        "role": "user",
                        "content": txt,
                        "created_at": msg_ts,
                    }
                )
        elif etype == "PLANNER_RESPONSE":
            if entry.get("model"):
                latest_model = str(entry["model"])
            in_tok = int(entry.get("input_tokens") or 0)
            cache_tok = int(entry.get("cache_read_tokens") or 0)
            out_tok = int(entry.get("output_tokens") or 0)
            if in_tok + cache_tok > 0:
                latest_in = in_tok
                latest_cache = cache_tok
                latest_out = out_tok
            tcs = [tc.get("name") for tc in (entry.get("tool_calls") or []) if isinstance(tc, dict) and tc.get("name")]
            if tcs:
                latest_tools = [str(n) for n in tcs]
            latest_step_status = str(entry.get("status") or "")
            txt = str(entry.get("content") or "").strip()
            if txt:
                messages.append(
                    {
                        "id": f"agy-{entry.get('step_index', idx)}",
                        "role": "assistant",
                        "content": txt,
                        "created_at": msg_ts,
                    }
                )

    messages = messages[-24:]
    used_ctx = latest_in + latest_cache
    max_ctx = _infer_agy_max_ctx(latest_model)
    pct = round(min(100.0, (used_ctx / max_ctx) * 100), 1) if max_ctx > 0 and used_ctx > 0 else 0.0

    if is_running:
        if latest_tools:
            activity = f"正在执行：{', '.join(latest_tools[:3])}（第 {steps or len(entries)} 步）"
        else:
            activity = f"模型思考/输出中（第 {steps or len(entries)} 步）"
    else:
        activity = f"已空闲，共 {steps or len(entries)} 步"

    return {
        "engine": "antigravity",
        "session_id": str(cid),
        "project_id": str(pid) if pid else None,
        "title": str(title or preview or "Antigravity 会话"),
        "status": "running" if is_running else "completed",
        "model": latest_model or "Gemini 4",
        "workspace": ws_path,
        "current_activity": activity,
        "step_count": int(steps or len(entries)),
        "context": {
            "used": used_ctx,
            "max": max_ctx,
            "pct": pct,
            "cache_read": latest_cache,
            "output_tokens": latest_out,
        },
        "messages": messages,
        "updated_at": _parse_iso_ts(lm_str),
    }


def _build_agy_carryover_prompt(conversation_id: str, new_prompt: str) -> str:
    detail = get_antigravity_session_detail(conversation_id)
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


_AGY_FALLBACK_MODELS: list[dict[str, str]] = [
    {"id": "", "label": "默认模型（自动）"},
    {"id": "gemini-4-neon-medium", "label": "Gemini 4 Neon (Medium)"},
    {"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)"},
    {"id": "gemini-4-neon-low", "label": "Gemini 4 Neon (Low)"},
    {"id": "gemini-4-carbon-medium", "label": "Gemini 4 Carbon (Medium)"},
    {"id": "gemini-4-carbon-high", "label": "Gemini 4 Carbon (High)"},
    {"id": "gemini-4-hydrogen-medium", "label": "Gemini 4 Hydrogen (Medium)"},
    {"id": "gemini-4-hydrogen-low", "label": "Gemini 4 Hydrogen (Low)"},
    {"id": "gemini-pro-orchestrator-neon", "label": "Orchestrator (Neon)"},
    {"id": "claude-opus-5-5-medium", "label": "Claude Opus 5.5 (Medium)"},
    {"id": "claude-sonnet-5-5-medium", "label": "Claude Sonnet 5.5 (Medium)"},
]
_models_cache: list[dict[str, str]] | None = None
_models_cache_ts: float = 0.0


def list_antigravity_models() -> list[dict[str, str]]:
    """Return available Antigravity models via `agy models` with 600s cache."""
    global _models_cache, _models_cache_ts
    now = time.time()
    if _models_cache is not None and (now - _models_cache_ts) < 600.0:
        return _models_cache
    if not AGY_EXE.exists():
        return _AGY_FALLBACK_MODELS
    try:
        res = subprocess.run(
            [str(AGY_EXE), "models"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if res.returncode == 0 and res.stdout.strip():
            items: list[dict[str, str]] = [{"id": "", "label": "默认模型（自动）"}]
            seen: set[str] = {""}
            for line in res.stdout.splitlines():
                line = line.strip()
                if not line:
                    continue
                parts = line.split("\t", 1) if "\t" in line else line.split(None, 1)
                mid = parts[0].strip()
                label = parts[1].strip() if len(parts) > 1 else mid
                if mid and mid not in seen:
                    seen.add(mid)
                    items.append({"id": mid, "label": label})
            if len(items) > 1:
                _models_cache = items
                _models_cache_ts = now
                return items
    except Exception:
        pass
    return _AGY_FALLBACK_MODELS


async def run_antigravity_turn(
    prompt: str,
    workspace: str,
    conversation_id: str | None = None,
    project_id: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Run a non-interactive turn via `agy -p --output-format json`, with carryover fallback."""
    ensure_antigravity_desktop_started()

    resolved_pid = project_id or resolve_antigravity_project_id(workspace)
    clean_model = (model or "").strip()

    async def _invoke(turn_prompt: str, resume_id: str | None, pid: str | None) -> tuple[int, str, str]:
        args = ["--output-format", "json", "--dangerously-skip-permissions"]
        if clean_model:
            args.extend(["--model", clean_model])
        if pid and not resume_id:
            args.extend(["--project", pid])
        if resume_id:
            args.extend(["--resume", resume_id])
        args.extend(["-p", turn_prompt])
        return await _run_agy(args, cwd=workspace, timeout=600)

    rc, stdout, stderr = await _invoke(prompt, conversation_id, resolved_pid)
    combined = f"{stdout}\n{stderr}".lower()

    if conversation_id and any(k in combined for k in ("trajectory not found", "not_found", "not found")):
        carry_prompt = _build_agy_carryover_prompt(conversation_id, prompt)
        rc, stdout, stderr = await _invoke(carry_prompt, None, resolved_pid)
        combined = f"{stdout}\n{stderr}".lower()
        if resolved_pid and ("not_found" in combined or "not found" in combined) and rc != 0:
            rc, stdout, stderr = await _invoke(carry_prompt, None, None)
            combined = f"{stdout}\n{stderr}".lower()
        conversation_id = None

    if any(k in combined for k in ("not logged in", "agy login", "sign in", "unauthorized")):
        return {
            "ok": False,
            "needs_login": True,
            "waiting_input": True,
            "session_id": conversation_id,
            "content": "Antigravity CLI 尚未登录，请在电脑终端运行 `agy login` 后再试。",
        }

    data = _extract_json_obj(stdout)
    if data:
        conv_id = data.get("conversation_id") or conversation_id
        status_str = str(data.get("status") or "").upper()
        resp_text = str(data.get("response") or data.get("error") or "").strip()
        if status_str in ("SUCCESS", "") and resp_text and rc == 0:
            waiting = any(
                k in resp_text
                for k in ("请确认", "请选择", "需要你提供", "请先登录", "请授权")
            )
            return {
                "ok": True,
                "needs_login": False,
                "waiting_input": waiting,
                "session_id": conv_id,
                "content": resp_text,
            }
        err_msg = resp_text or stderr.strip() or f"Antigravity 执行失败 (status={status_str}, rc={rc})"
        return {
            "ok": False,
            "needs_login": False,
            "waiting_input": False,
            "session_id": conv_id,
            "content": err_msg,
        }

    if rc != 0:
        return {
            "ok": False,
            "needs_login": False,
            "waiting_input": False,
            "session_id": conversation_id,
            "content": (stderr or stdout or f"退出码 {rc}").strip(),
        }

    return {
        "ok": True,
        "needs_login": False,
        "waiting_input": False,
        "session_id": conversation_id,
        "content": stdout.strip() or "任务已执行完成。",
    }


def _build_quota_compare(wb_quota: dict[str, Any], agy_quota: dict[str, Any]) -> str:
    wb_str = (
        f"WorkBuddy 剩余 {wb_quota['remaining']} Credits（已用 {wb_quota['consumed_since_calibration']}）"
        if wb_quota.get("status") == "ok"
        else "WorkBuddy 待校准余额"
    )
    agy_str = (
        f"Antigravity {agy_quota.get('headline')}（{agy_quota.get('summary')}）"
        if agy_quota.get("status") == "ok"
        else f"Antigravity 状态：{agy_quota.get('headline')}"
    )
    return f"{wb_str} ｜ {agy_str}"


def _rule_based_recommend(
    prompt: str,
    wb_quota: dict[str, Any],
    agy_quota: dict[str, Any],
) -> dict[str, Any]:
    p_lower = prompt.lower()
    wb_ok = wb_quota.get("cli_installed", False)
    agy_ok = agy_quota.get("status") == "ok"
    agy_5h = agy_quota.get("gemini_5h_pct")
    agy_wk = agy_quota.get("gemini_weekly_pct")
    wb_rem = wb_quota.get("remaining")

    wb_keywords = ("word", "docx", "excel", "xlsx", "ppt", "文档", "报告", "飞书", "工具箱", "workbuddy", "整理")
    agy_keywords = ("代码", "bug", "重构", "脚本", "api", "架构", "排查", "git", "python", "网页", "调研")

    wb_hit = any(k in p_lower for k in wb_keywords)
    agy_hit = any(k in p_lower for k in agy_keywords)

    if not agy_ok and wb_ok:
        rec = "workbuddy"
        reason = "Antigravity 当前未就绪或额度不可用，建议直接交由 WorkBuddy 执行。"
    elif agy_5h is not None and agy_5h < 15 and (wb_rem is None or wb_rem > 50):
        rec = "workbuddy"
        reason = f"Antigravity 5小时额度仅剩 {agy_5h:.0f}%，建议先用 WorkBuddy 节省配额。"
    elif wb_rem is not None and wb_rem < 30 and agy_ok:
        rec = "antigravity"
        reason = f"WorkBuddy Credits 仅剩 {wb_rem}，Antigravity 额度更充足。"
    elif wb_hit and not agy_hit:
        rec = "workbuddy"
        reason = "任务偏文档/办公或工具箱流程，WorkBuddy 本地技能匹配度更高。"
    else:
        rec = "antigravity" if agy_ok else "workbuddy"
        reason = "Antigravity 当前配额充足且推理与代码修改效率更高，建议优先使用。"

    return {
        "recommended": rec,
        "reason": reason,
        "quota_compare": _build_quota_compare(wb_quota, agy_quota),
        "source": "local_rules",
    }


async def recommend_with_flash_lite(
    prompt: str,
    wb_quota: dict[str, Any],
    agy_quota: dict[str, Any],
) -> dict[str, Any]:
    """Use lightweight Antigravity model (`gemini-4-hydrogen-low`) to recommend engine, with rule fallback."""
    quota_compare = _build_quota_compare(wb_quota, agy_quota)
    if agy_quota.get("status") != "ok":
        return _rule_based_recommend(prompt, wb_quota, agy_quota)

    sys_prompt = (
        "你是本地 AI 任务调度助手。根据用户任务内容和两个软件当前额度，推荐更合适的一个软件。\n"
        f"当前额度：{quota_compare}\n"
        "特点说明：WorkBuddy 擅长中文办公文档、本地工具箱与工作区维护；"
        "Antigravity 擅长代码开发、架构排查、深度研究与复杂自动化。\n"
        f"用户任务：{prompt[:500]}\n"
        '请只输出一行合法 JSON，不要输出其他文字：{"recommended":"workbuddy或antigravity","reason":"不超过50字的中文推荐理由"}'
    )
    rc, stdout, _ = await _run_agy(
        [
            "--output-format",
            "json",
            "--model",
            LIGHT_MODEL,
            "--disable-slash-commands",
            "--print-timeout",
            "25s",
            "-p",
            sys_prompt,
        ],
        timeout=35,
    )
    if rc == 0:
        outer = _extract_json_obj(stdout)
        inner_text = str(outer.get("response") or "") if outer else stdout
        parsed = _extract_json_obj(inner_text)
        if parsed and parsed.get("recommended") in ("workbuddy", "antigravity") and parsed.get("reason"):
            return {
                "recommended": parsed["recommended"],
                "reason": str(parsed["reason"]).strip(),
                "quota_compare": quota_compare,
                "source": "flash_lite",
            }

    return _rule_based_recommend(prompt, wb_quota, agy_quota)


async def summarize_for_speech(text: str) -> str:
    """Build a crisp spoken brief locally in <1ms so completion and TTS never stall."""
    return fast_spoken_summary(text, max_chars=220)
