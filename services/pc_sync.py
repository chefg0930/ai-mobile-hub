import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from config import AGY_EXE, CODEBUDDY_CMD, DATA_DIR, RUNTIME_NODE_DIR

SYNCED_CHATS_DIR = DATA_DIR / "synced_chats"
_BAD_FILENAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,128}$")


def _safe_filename(text: str, max_len: int = 36) -> str:
    cleaned = _BAD_FILENAME_RE.sub("_", str(text or "未命名任务")).strip(" .")
    return (cleaned[:max_len] or "task").strip(" .") or "task"


def _fmt_dt(ts: int | float | None) -> str:
    if not ts:
        return "--"
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts)


def _resume_command(engine: str, session_id: str | None) -> str:
    if not session_id:
        return ""
    if engine == "workbuddy":
        return f'& "{CODEBUDDY_CMD}" --resume {session_id}'
    return f'& "{AGY_EXE}" --resume {session_id}'


def build_handoff_markdown(task: dict[str, Any]) -> str:
    """Render full task conversation history as a PC-ready Markdown archive."""
    engine = str(task.get("engine") or "antigravity")
    eng_label = "WorkBuddy" if engine == "workbuddy" else "Antigravity"
    ext_sid = task.get("external_session_id") or ""
    orig_sid = task.get("origin_session_id") or ""
    resume_sid = ext_sid or orig_sid
    resume_cmd = _resume_command(engine, resume_sid)

    lines = [
        f"# {task.get('title') or '未命名任务'}",
        "",
        f"- **引擎**: {eng_label}",
        f"- **工作目录**: `{task.get('workspace') or ''}`",
        f"- **任务 ID**: `{task.get('id') or ''}`",
        f"- **状态**: `{task.get('status') or ''}`",
        f"- **更新时间**: {_fmt_dt(task.get('updated_at'))}",
    ]
    if ext_sid:
        lines.append(f"- **当前 CLI 会话 ID**: `{ext_sid}`")
    if orig_sid and orig_sid != ext_sid:
        lines.append(f"- **关联桌面原会话 ID**: `{orig_sid}`")
    if resume_cmd:
        lines.append(f"- **PC 终端一键续聊**: `{resume_cmd}`")

    lines.extend(["", "---", "", "## 对话记录", ""])
    for m in task.get("messages") or []:
        role = m.get("role")
        who = "我（手机端输入）" if role == "user" else f"{eng_label} 回复"
        ts_str = _fmt_dt(m.get("created_at"))
        lines.append(f"### {who} ({ts_str})")
        lines.append("")
        lines.append(str(m.get("content") or "").strip())
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def build_clipboard_handoff(task: dict[str, Any], max_chars: int = 6000) -> str:
    """Build a concise prompt ready to paste into PC Antigravity/WorkBuddy desktop chat."""
    engine = str(task.get("engine") or "antigravity")
    eng_label = "WorkBuddy" if engine == "workbuddy" else "Antigravity"
    msgs = list(task.get("messages") or [])[-8:]

    parts: list[str] = []
    total = 0
    for m in reversed(msgs):
        who = "我" if m.get("role") == "user" else eng_label
        body = str(m.get("content") or "").strip()
        if not body:
            continue
        block = f"【{who}】\n{body}"
        if parts and total + len(block) > max_chars:
            break
        parts.append(block[:max_chars])
        total += len(block)

    header = [
        f"接续我在手机端处理的任务：{task.get('title') or '未命名任务'}",
        f"工作目录：{task.get('workspace') or ''}",
        "",
        "--- 最近对话同步 ---",
    ]
    footer = ["", "---", "请基于以上手机端已同步的对话记录继续处理后续需求。"]
    return "\n".join(header + list(reversed(parts)) + footer)


def sync_task_to_pc_files(task: dict[str, Any] | None) -> dict[str, str]:
    """Write task conversation to central archive and target workspace `.ai-mobile-hub-sync/`."""
    if not task:
        return {}
    task_id = str(task.get("id") or "")
    engine = str(task.get("engine") or "antigravity")
    if not task_id:
        return {}

    md_text = build_handoff_markdown(task)
    out: dict[str, str] = {}

    try:
        SYNCED_CHATS_DIR.mkdir(parents=True, exist_ok=True)
        archive_path = SYNCED_CHATS_DIR / f"{engine}_{task_id}.md"
        archive_path.write_text(md_text, encoding="utf-8")
        out["archive_path"] = str(archive_path)
    except Exception:
        pass

    ws = str(task.get("workspace") or "").strip()
    if ws:
        ws_dir = Path(ws)
        if ws_dir.is_dir():
            try:
                sync_dir = ws_dir / ".ai-mobile-hub-sync"
                sync_dir.mkdir(parents=True, exist_ok=True)
                safe_title = _safe_filename(str(task.get("title") or "task"))
                ws_file = sync_dir / f"{safe_title}_{task_id}.md"
                ws_file.write_text(md_text, encoding="utf-8")
                out["workspace_sync_path"] = str(ws_file)
            except Exception:
                pass

    return out


def open_pc_terminal_resume(engine: str, session_id: str, workspace: str = "") -> dict[str, Any]:
    """Open a new PowerShell window on the PC and run CLI `--resume <session_id>`."""
    eng = str(engine or "").strip().lower()
    if eng not in ("workbuddy", "antigravity"):
        raise ValueError("不支持的引擎类型")

    sid = str(session_id or "").strip()
    if not _SESSION_ID_RE.match(sid):
        raise ValueError("无效的会话 ID，无法安全拉起终端")

    cwd_path = Path(workspace) if workspace and Path(workspace).is_dir() else Path.home()
    cwd_str = str(cwd_path)

    if eng == "antigravity":
        ps_cmd = f'& "{AGY_EXE}" --resume {sid}'
    else:
        ps_cmd = f'$env:PATH="{RUNTIME_NODE_DIR};" + $env:PATH; & "{CODEBUDDY_CMD}" --resume {sid}'

    subprocess.Popen(
        ["powershell.exe", "-NoExit", "-Command", ps_cmd],
        cwd=cwd_str,
        creationflags=subprocess.CREATE_NEW_CONSOLE,
    )
    return {"ok": True, "cwd": cwd_str, "engine": eng, "session_id": sid}
