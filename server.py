import asyncio
import hashlib
import hmac
import os
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import db
from adapters.antigravity import (
    get_antigravity_quota,
    get_antigravity_session_detail,
    get_antigravity_sidebar_tree,
    is_antigravity_desktop_running,
    list_antigravity_models,
    list_antigravity_project_sessions,
    list_antigravity_projects,
    list_antigravity_running_tasks,
    recommend_with_flash_lite,
    run_antigravity_turn,
    summarize_for_speech,
    warm_antigravity_quota_cache,
)
from adapters.workbuddy import (
    calibrate_workbuddy_quota,
    get_workbuddy_quota,
    get_workbuddy_session_detail,
    get_workbuddy_sidebar_tree,
    is_workbuddy_desktop_running,
    list_workbuddy_group_sessions,
    list_workbuddy_models,
    list_workbuddy_running_tasks,
    list_workbuddy_spaces,
    run_workbuddy_turn,
    sync_turn_to_workbuddy_desktop,
    sync_workbuddy_balance_from_ui,
)
from adapters.registry import list_registered_harnesses
from config import BASE_DIR, CODEBUDDY_CMD, load_config, save_config
from services.bark import send_bark_notification
from services.pc_sync import build_clipboard_handoff, open_pc_terminal_resume, sync_task_to_pc_files
from services.tts import ensure_tts_audio, get_tts_cache_path, stream_tts_audio

STATIC_DIR = BASE_DIR / "static"
COOKIE_NAME = "hub_auth"
UI_VERSION = "20261217-7"

app = FastAPI(title="AI Mobile Hub")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def _no_cache_ui_middleware(request: Request, call_next: Any) -> Response:
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
    elif request.url.path == "/api/health":
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Cache-Control"] = "no-store"
    return response


async def _workbuddy_quota_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(get_workbuddy_quota)
            await asyncio.to_thread(sync_workbuddy_balance_from_ui, False)
        except Exception:
            pass
        await asyncio.sleep(300)


@app.on_event("startup")
async def _on_startup() -> None:
    load_config()
    db.init_db()
    asyncio.create_task(warm_antigravity_quota_cache())
    asyncio.create_task(_workbuddy_quota_loop())


def _sign_token(pin: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), pin.encode("utf-8"), hashlib.sha256).hexdigest()


def require_auth(request: Request) -> None:
    cfg = load_config()
    token = request.cookies.get(COOKIE_NAME)
    expected = _sign_token(str(cfg["pin"]), str(cfg["secret"]))
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="UNAUTHORIZED")


class LoginBody(BaseModel):
    pin: str


class CalibrateBody(BaseModel):
    balance: float
    reset_day: int | None = 1


class RecommendBody(BaseModel):
    prompt: str
    workspace: str | None = None


class CreateTaskBody(BaseModel):
    engine: str
    prompt: str
    workspace: str
    project_id: str | None = None
    model: str | None = None
    recommendation: dict[str, Any] | None = None


class ReplyBody(BaseModel):
    prompt: str
    model: str | None = None


class ContinueExternalBody(BaseModel):
    prompt: str
    workspace: str = ""
    title: str | None = None
    project_id: str | None = None
    model: str | None = None


class UpdateTaskModelBody(BaseModel):
    model: str = ""


class UpdateSettingsBody(BaseModel):
    bark_url: str | None = None
    base_url: str | None = None
    lan_url: str | None = None
    public_url: str | None = None
    auto_switch_lan: bool | None = None
    tts_voice: str | None = None
    pin: str | None = None
    workbuddy_auto_ui_sync: bool | None = None


class TestBarkBody(BaseModel):
    bark_url: str


class OpenTerminalBody(BaseModel):
    engine: str
    session_id: str
    workspace: str = ""


async def _execute_task_turn(
    task_id: str,
    engine: str,
    prompt: str,
    workspace: str,
    external_session_id: str | None,
    title: str,
    project_id: str | None = None,
    origin_session_id: str | None = None,
    model: str | None = None,
) -> None:
    try:
        if engine == "workbuddy":
            res = await run_workbuddy_turn(
                prompt, workspace, session_id=external_session_id, model=model
            )
        else:
            res = await run_antigravity_turn(
                prompt,
                workspace,
                conversation_id=external_session_id,
                project_id=project_id,
                model=model,
            )

        new_sid = res.get("session_id") or external_session_id
        content = str(res.get("content") or "").strip() or "任务执行结束，无文本输出。"
        spoken_summary = await summarize_for_speech(content)
        assistant_msg_id = db.add_message(task_id, "assistant", content, spoken_summary=spoken_summary)

        if res.get("waiting_input"):
            new_status = "waiting_input"
            push_title = f"[{engine}] 需要你确认：{title}"
        elif res.get("ok"):
            new_status = "completed"
            push_title = f"[{engine}] 已完成：{title}"
        else:
            new_status = "failed"
            push_title = f"[{engine}] 执行异常：{title}"

        db.update_task(
            task_id,
            status=new_status,
            external_session_id=new_sid,
            error_message=None if res.get("ok") else content[:300],
        )

        if engine == "workbuddy" and res.get("ok"):
            await asyncio.to_thread(
                sync_turn_to_workbuddy_desktop,
                new_sid or task_id,
                workspace,
                title,
                prompt,
                content,
                origin_session_id=origin_session_id,
                model=(model or "codebuddy-cli"),
            )

        await asyncio.to_thread(sync_task_to_pc_files, db.get_task(task_id))

        cfg = load_config()
        asyncio.create_task(
            _prewarm_tts_safe(
                assistant_msg_id,
                spoken_summary,
                voice=cfg.get("tts_voice", "zh-CN-XiaoxiaoNeural"),
                rate=cfg.get("tts_rate", "+0%"),
            )
        )
        bark_url = cfg.get("bark_url", "")
        if bark_url:
            base_url = cfg.get("base_url", "").rstrip("/")
            jump_url = f"{base_url}/#task/{task_id}" if base_url else None
            await send_bark_notification(
                bark_url,
                push_title,
                spoken_summary[:180],
                jump_url=jump_url,
                sound=cfg.get("bark_sound", "bell"),
            )
    except Exception as exc:
        err_text = f"后台执行异常：{exc}"
        db.add_message(task_id, "assistant", err_text, spoken_summary=err_text)
        db.update_task(task_id, status="failed", error_message=str(exc)[:300])


@app.get("/")
async def index_page() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/favicon.ico")
async def favicon() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "icon.svg"), media_type="image/svg+xml")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    cfg = load_config()
    return {
        "ok": True,
        "port": cfg.get("port", 8787),
        "ui_version": UI_VERSION,
        "lan_url": cfg.get("lan_url", ""),
        "public_url": cfg.get("public_url", ""),
        "auto_switch_lan": bool(cfg.get("auto_switch_lan", True)),
    }


@app.post("/api/auth/login")
async def login(body: LoginBody, response: Response) -> dict[str, Any]:
    cfg = load_config()
    if body.pin.strip() != str(cfg["pin"]):
        raise HTTPException(status_code=401, detail="口令错误")
    token = _sign_token(str(cfg["pin"]), str(cfg["secret"]))
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=90 * 24 * 3600,
        httponly=True,
        samesite="lax",
    )
    return {"ok": True}


@app.get("/api/quota", dependencies=[Depends(require_auth)])
async def quota(refresh: bool = False) -> dict[str, Any]:
    wb_task = asyncio.to_thread(get_workbuddy_quota)
    agy_task = get_antigravity_quota(force=refresh)
    wb, agy = await asyncio.gather(wb_task, agy_task)
    return {"workbuddy": wb, "antigravity": agy}


@app.post("/api/quota/workbuddy/calibrate", dependencies=[Depends(require_auth)])
async def calibrate_wb(body: CalibrateBody) -> dict[str, Any]:
    if body.balance < 0:
        raise HTTPException(status_code=400, detail="余额不能为负数")
    return await asyncio.to_thread(calibrate_workbuddy_quota, body.balance, body.reset_day)


@app.post("/api/quota/workbuddy/sync-ui", dependencies=[Depends(require_auth)])
async def sync_wb_ui() -> dict[str, Any]:
    return await asyncio.to_thread(sync_workbuddy_balance_from_ui, True)


@app.post("/api/recommend", dependencies=[Depends(require_auth)])
async def recommend(body: RecommendBody) -> dict[str, Any]:
    prompt = body.prompt.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="任务内容不能为空")
    wb, agy = await asyncio.gather(
        asyncio.to_thread(get_workbuddy_quota),
        get_antigravity_quota(),
    )
    return await recommend_with_flash_lite(prompt, wb, agy)


@app.get("/api/tasks", dependencies=[Depends(require_auth)])
async def list_tasks() -> dict[str, Any]:
    return {"tasks": db.list_tasks()}


@app.get("/api/live-tasks", dependencies=[Depends(require_auth)])
async def live_tasks() -> dict[str, Any]:
    hub_tasks, agy_live, wb_live, agy_up, wb_up = await asyncio.gather(
        asyncio.to_thread(db.list_tasks, 30),
        asyncio.to_thread(list_antigravity_running_tasks),
        asyncio.to_thread(list_workbuddy_running_tasks),
        asyncio.to_thread(is_antigravity_desktop_running),
        asyncio.to_thread(is_workbuddy_desktop_running),
    )

    merged: list[dict[str, Any]] = []
    seen_ext_ids: set[str] = set()
    for t in hub_tasks:
        if t.get("status") in ("running", "waiting_input"):
            ext_id = t.get("external_session_id")
            if ext_id:
                seen_ext_ids.add(str(ext_id))
            merged.append(
                {
                    "id": t["id"],
                    "hub_task_id": t["id"],
                    "title": t["title"],
                    "engine": t["engine"],
                    "source": "mobile",
                    "status": t["status"],
                    "workspace": Path(t["workspace"]).name or t["workspace"],
                    "updated_at": t["updated_at"],
                }
            )

    for item in agy_live + wb_live:
        ext_id = item.get("external_session_id")
        if ext_id and str(ext_id) in seen_ext_ids:
            continue
        item.setdefault("session_id", ext_id)
        merged.append(item)

    merged.sort(key=lambda x: x.get("updated_at", 0), reverse=True)
    return {
        "tasks": merged,
        "desktop_running": {
            "antigravity": agy_up,
            "workbuddy": wb_up,
        },
    }


@app.get("/api/models", dependencies=[Depends(require_auth)])
async def get_models() -> dict[str, Any]:
    agy_models, wb_models = await asyncio.gather(
        asyncio.to_thread(list_antigravity_models),
        asyncio.to_thread(list_workbuddy_models),
    )
    return {"antigravity": agy_models, "workbuddy": wb_models}


@app.post("/api/tasks", dependencies=[Depends(require_auth)])
async def create_task(body: CreateTaskBody) -> dict[str, Any]:
    engine = body.engine.strip().lower()
    if engine not in ("workbuddy", "antigravity"):
        raise HTTPException(status_code=400, detail="不支持的引擎")
    prompt = body.prompt.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="任务内容不能为空")
    workspace = body.workspace.strip() or str(BASE_DIR.parent.parent)
    title = prompt.splitlines()[0][:32]
    eff_model = (body.model or "").strip()
    task_id = db.create_task(
        title=title,
        engine=engine,
        workspace=workspace,
        status="running",
        recommendation=body.recommendation,
        model=eff_model,
    )
    db.add_message(task_id, "user", prompt)
    await asyncio.to_thread(sync_task_to_pc_files, db.get_task(task_id))
    asyncio.create_task(
        _execute_task_turn(
            task_id,
            engine,
            prompt,
            workspace,
            None,
            title,
            project_id=body.project_id,
            model=eff_model,
        )
    )
    return {"task": db.get_task(task_id)}


@app.get("/api/tasks/{task_id}", dependencies=[Depends(require_auth)])
async def get_task(task_id: str) -> dict[str, Any]:
    task = db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    ext_id = task.get("external_session_id")
    if ext_id:
        detail = await asyncio.to_thread(
            get_workbuddy_session_detail if task["engine"] == "workbuddy" else get_antigravity_session_detail,
            ext_id,
        )
        if detail:
            task["live_info"] = {
                "model": detail.get("model"),
                "current_activity": detail.get("current_activity"),
                "context": detail.get("context"),
            }
    return {"task": task}


@app.get("/api/sidebar-tree", dependencies=[Depends(require_auth)])
async def sidebar_tree() -> dict[str, Any]:
    agy_tree, wb_tree = await asyncio.gather(
        asyncio.to_thread(get_antigravity_sidebar_tree),
        asyncio.to_thread(get_workbuddy_sidebar_tree),
    )
    return {"antigravity": agy_tree, "workbuddy": wb_tree}


@app.get("/api/groups/history", dependencies=[Depends(require_auth)])
async def group_history(
    engine: str = Query(..., pattern="^(workbuddy|antigravity)$"),
    group_id: str = Query(""),
    path: str = Query(""),
    project_id: str = Query(""),
    limit: int = Query(20, ge=1, le=50),
) -> dict[str, Any]:
    if engine == "workbuddy":
        items = await asyncio.to_thread(list_workbuddy_group_sessions, group_id, path, limit)
    else:
        items = await asyncio.to_thread(
            list_antigravity_project_sessions,
            project_id or None,
            path,
            limit,
        )
    return {"sessions": items}


@app.get("/api/external-sessions/{engine}/{session_id}", dependencies=[Depends(require_auth)])
async def get_external_session(engine: str, session_id: str) -> dict[str, Any]:
    if engine == "workbuddy":
        detail = await asyncio.to_thread(get_workbuddy_session_detail, session_id)
    elif engine == "antigravity":
        detail = await asyncio.to_thread(get_antigravity_session_detail, session_id)
    else:
        raise HTTPException(status_code=400, detail="不支持的引擎")
    if not detail:
        raise HTTPException(status_code=404, detail="未找到对应会话记录")

    linked_tasks = await asyncio.to_thread(db.find_tasks_by_session_id, session_id)
    if linked_tasks:
        base_msgs = list(detail.get("messages") or [])
        base_by_sig: dict[tuple[str, str], dict[str, Any]] = {}
        for bm in base_msgs:
            sig = (str(bm.get("role")), str(bm.get("content") or "").strip())
            if sig[1] and sig not in base_by_sig:
                base_by_sig[sig] = bm
        for t in linked_tasks:
            for m in t.get("messages") or []:
                sig = (str(m.get("role")), str(m.get("content") or "").strip())
                if not sig[1]:
                    continue
                if sig in base_by_sig:
                    base_by_sig[sig]["synced_from_mobile"] = True
                    continue
                item = {
                    "id": m["id"],
                    "role": m["role"],
                    "content": m["content"],
                    "created_at": m["created_at"],
                    "synced_from_mobile": True,
                }
                base_by_sig[sig] = item
                base_msgs.append(item)
        base_msgs.sort(key=lambda x: x.get("created_at") or 0)
        detail["messages"] = base_msgs[-40:]
        latest = linked_tasks[-1]
        detail["hub_task_id"] = latest["id"]
        detail["has_mobile_sync"] = True
        if latest.get("model"):
            detail["model"] = latest["model"]
        detail["resume_session_id"] = latest.get("external_session_id") or session_id
        if latest.get("status") == "running":
            detail["status"] = "running"
            detail["current_activity"] = "手机端追问处理中..."

    return {"session": detail}


@app.post("/api/external-sessions/{engine}/{session_id}/continue", dependencies=[Depends(require_auth)])
async def continue_external_session(
    engine: str,
    session_id: str,
    body: ContinueExternalBody,
) -> dict[str, Any]:
    if engine not in ("workbuddy", "antigravity"):
        raise HTTPException(status_code=400, detail="不支持的引擎")
    prompt = body.prompt.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="需求内容不能为空")

    existing = db.find_task_by_external_session_id(session_id)
    detail = await asyncio.to_thread(
        get_workbuddy_session_detail if engine == "workbuddy" else get_antigravity_session_detail,
        session_id,
    )
    workspace = (
        body.workspace.strip()
        or (detail.get("workspace") if detail else "")
        or (existing.get("workspace") if existing else "")
        or str(BASE_DIR.parent.parent)
    )
    title = (
        (body.title or "").strip()
        or (detail.get("title") if detail else "")
        or prompt.splitlines()[0][:32]
    )
    project_id = body.project_id or (detail.get("project_id") if detail else None)

    if existing and existing.get("status") == "running":
        raise HTTPException(status_code=409, detail="该会话当前正在运行中")

    if existing:
        task_id = existing["id"]
        eff_model = body.model.strip() if body.model is not None else (existing.get("model") or "")
        db.update_task(task_id, status="running", error_message="", model=eff_model)
        origin_sid = existing.get("origin_session_id") or session_id
        resume_sid = existing.get("external_session_id") or session_id
    else:
        eff_model = (body.model or "").strip()
        task_id = db.create_task(
            title=title[:40],
            engine=engine,
            workspace=workspace,
            status="running",
            external_session_id=session_id,
            origin_session_id=session_id,
            model=eff_model,
        )
        origin_sid = session_id
        resume_sid = session_id

    db.add_message(task_id, "user", prompt)
    await asyncio.to_thread(sync_task_to_pc_files, db.get_task(task_id))
    asyncio.create_task(
        _execute_task_turn(
            task_id,
            engine,
            prompt,
            workspace,
            resume_sid,
            title[:32],
            project_id=project_id,
            origin_session_id=origin_sid,
            model=eff_model,
        )
    )
    return {"task": db.get_task(task_id)}


async def _prewarm_tts_safe(cache_key: str, text: str, *, voice: str, rate: str) -> None:
    try:
        await ensure_tts_audio(cache_key, "summary", text, voice=voice, rate=rate)
    except Exception:
        pass


def _build_tts_response(
    cache_key: str,
    mode: str,
    text: str,
    *,
    voice: str,
    rate: str,
) -> Response:
    cached = get_tts_cache_path(cache_key, mode, voice=voice, rate=rate)
    if cached.exists() and cached.stat().st_size > 0:
        return FileResponse(str(cached), media_type="audio/mpeg", filename=cached.name)
    return StreamingResponse(
        stream_tts_audio(cache_key, mode, text, voice=voice, rate=rate),
        media_type="audio/mpeg",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/api/external-sessions/{engine}/{session_id}/tts", dependencies=[Depends(require_auth)])
async def external_session_tts(
    engine: str,
    session_id: str,
    msg_id: str = Query(...),
    mode: str = Query("summary", pattern="^(summary|full)$"),
) -> Response:
    cfg = load_config()
    voice = cfg.get("tts_voice", "zh-CN-XiaoxiaoNeural")
    rate = cfg.get("tts_rate", "+0%")
    safe_key = f"ext_{engine}_{session_id[:8]}_{hashlib.md5(msg_id.encode()).hexdigest()[:10]}"
    cached = get_tts_cache_path(safe_key, mode, voice=voice, rate=rate)
    if cached.exists() and cached.stat().st_size > 0:
        return FileResponse(str(cached), media_type="audio/mpeg", filename=cached.name)

    if engine == "workbuddy":
        detail = await asyncio.to_thread(get_workbuddy_session_detail, session_id)
    elif engine == "antigravity":
        detail = await asyncio.to_thread(get_antigravity_session_detail, session_id)
    else:
        raise HTTPException(status_code=400, detail="不支持的引擎")
    if not detail:
        raise HTTPException(status_code=404, detail="会话不存在")

    target_msg = next((m for m in detail.get("messages", []) if m.get("id") == msg_id), None)
    if not target_msg:
        raise HTTPException(status_code=404, detail="消息不存在")

    raw_text = target_msg["content"]
    text = await summarize_for_speech(raw_text) if mode == "summary" else raw_text
    return _build_tts_response(safe_key, mode, text, voice=voice, rate=rate)


@app.post("/api/tasks/{task_id}/reply", dependencies=[Depends(require_auth)])
async def reply_task(task_id: str, body: ReplyBody) -> dict[str, Any]:
    task = db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task["status"] == "running":
        raise HTTPException(status_code=409, detail="任务正在运行中，请等待本轮结束")
    prompt = body.prompt.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="追问内容不能为空")

    eff_model = body.model.strip() if body.model is not None else (task.get("model") or "")
    db.add_message(task_id, "user", prompt)
    db.update_task(task_id, status="running", error_message="", model=eff_model)
    await asyncio.to_thread(sync_task_to_pc_files, db.get_task(task_id))
    asyncio.create_task(
        _execute_task_turn(
            task_id,
            task["engine"],
            prompt,
            task["workspace"],
            task.get("external_session_id"),
            task["title"],
            origin_session_id=task.get("origin_session_id"),
            model=eff_model,
        )
    )
    return {"task": db.get_task(task_id)}


@app.put("/api/tasks/{task_id}/model", dependencies=[Depends(require_auth)])
async def update_task_model(task_id: str, body: UpdateTaskModelBody) -> dict[str, Any]:
    task = db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    db.update_task(task_id, model=body.model.strip())
    return {"ok": True, "task": db.get_task(task_id)}


@app.get("/api/tasks/{task_id}/handoff", dependencies=[Depends(require_auth)])
async def task_handoff(task_id: str) -> dict[str, Any]:
    task = db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    files = await asyncio.to_thread(sync_task_to_pc_files, task)
    return {
        "handoff_text": build_clipboard_handoff(task),
        "files": files,
    }


@app.post("/api/open-pc-terminal", dependencies=[Depends(require_auth)])
async def open_pc_terminal(body: OpenTerminalBody) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            open_pc_terminal_resume, body.engine, body.session_id, body.workspace
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/tasks/{task_id}", dependencies=[Depends(require_auth)])
async def remove_task(task_id: str) -> dict[str, Any]:
    ok = db.delete_task(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"ok": True}


@app.get("/api/messages/{msg_id}/tts", dependencies=[Depends(require_auth)])
async def message_tts(
    msg_id: str,
    mode: str = Query("summary", pattern="^(summary|full)$"),
) -> Response:
    cfg = load_config()
    voice = cfg.get("tts_voice", "zh-CN-XiaoxiaoNeural")
    rate = cfg.get("tts_rate", "+0%")
    cached = get_tts_cache_path(msg_id, mode, voice=voice, rate=rate)
    if cached.exists() and cached.stat().st_size > 0:
        return FileResponse(str(cached), media_type="audio/mpeg", filename=cached.name)

    msg = db.get_message(msg_id)
    if not msg:
        raise HTTPException(status_code=404, detail="消息不存在")
    if mode == "summary":
        text = msg.get("spoken_summary") or ""
        if not text:
            text = await summarize_for_speech(msg["content"])
            db.update_message_summary(msg_id, text)
    else:
        text = msg["content"]

    return _build_tts_response(msg_id, mode, text, voice=voice, rate=rate)


@app.get("/api/harnesses", dependencies=[Depends(require_auth)])
async def get_harnesses() -> dict[str, Any]:
    return {"harnesses": list_registered_harnesses()}


@app.get("/api/settings", dependencies=[Depends(require_auth)])
async def get_settings() -> dict[str, Any]:
    cfg = load_config()
    wb_spaces, agy_projects, agy_models, wb_models = await asyncio.gather(
        asyncio.to_thread(list_workbuddy_spaces),
        asyncio.to_thread(list_antigravity_projects),
        asyncio.to_thread(list_antigravity_models),
        asyncio.to_thread(list_workbuddy_models),
    )
    known_paths = {
        os.path.normpath(item["path"]).lower()
        for item in wb_spaces + agy_projects
        if item.get("path")
    }
    extra_items = []
    for ws in cfg.get("workspaces", []):
        p = ws.get("path") or ""
        if not p:
            continue
        norm = os.path.normpath(p)
        if norm.lower() not in known_paths:
            extra_engine = "antigravity" if "antigravity" in norm.lower() else "workbuddy"
            extra_items.append(
                {
                    "id": norm,
                    "name": ws.get("name") or Path(norm).name,
                    "path": norm,
                    "engine": extra_engine,
                }
            )

    workspace_groups = []
    if wb_spaces:
        workspace_groups.append({"group": "WorkBuddy 分组", "items": wb_spaces})
    if agy_projects:
        workspace_groups.append({"group": "Antigravity 项目", "items": agy_projects})
    if extra_items:
        workspace_groups.append({"group": "其他目录", "items": extra_items})

    return {
        "port": cfg.get("port", 8787),
        "base_url": cfg.get("base_url", ""),
        "lan_url": cfg.get("lan_url", ""),
        "public_url": cfg.get("public_url", ""),
        "auto_switch_lan": bool(cfg.get("auto_switch_lan", True)),
        "bark_url": cfg.get("bark_url", ""),
        "tts_voice": cfg.get("tts_voice", "zh-CN-XiaoxiaoNeural"),
        "tts_rate": cfg.get("tts_rate", "+0%"),
        "workspaces": cfg.get("workspaces", []),
        "workspace_groups": workspace_groups,
        "workbuddy_auto_ui_sync": bool(cfg.get("workbuddy_quota", {}).get("auto_ui_sync", True)),
        "codebuddy_cmd": str(CODEBUDDY_CMD) if CODEBUDDY_CMD.exists() else "codebuddy",
        "models": {"antigravity": agy_models, "workbuddy": wb_models},
    }


@app.put("/api/settings", dependencies=[Depends(require_auth)])
async def update_settings(body: UpdateSettingsBody, response: Response) -> dict[str, Any]:
    cfg = load_config()
    if body.bark_url is not None:
        cfg["bark_url"] = body.bark_url.strip()
    if body.base_url is not None:
        cfg["base_url"] = body.base_url.strip().rstrip("/")
    if body.lan_url is not None:
        cfg["lan_url"] = body.lan_url.strip().rstrip("/")
    if body.public_url is not None:
        cfg["public_url"] = body.public_url.strip().rstrip("/")
    if body.auto_switch_lan is not None:
        cfg["auto_switch_lan"] = bool(body.auto_switch_lan)
    if body.tts_voice is not None and body.tts_voice.strip():
        cfg["tts_voice"] = body.tts_voice.strip()
    if body.workbuddy_auto_ui_sync is not None:
        cfg.setdefault("workbuddy_quota", {})["auto_ui_sync"] = bool(body.workbuddy_auto_ui_sync)
    if body.pin is not None and body.pin.strip():
        new_pin = body.pin.strip()
        if len(new_pin) < 4:
            raise HTTPException(status_code=400, detail="口令至少 4 位")
        cfg["pin"] = new_pin
        token = _sign_token(new_pin, str(cfg["secret"]))
        response.set_cookie(
            key=COOKIE_NAME,
            value=token,
            max_age=90 * 24 * 3600,
            httponly=True,
            samesite="lax",
        )
    save_config(cfg)
    return await get_settings()


@app.post("/api/settings/test-bark", dependencies=[Depends(require_auth)])
async def test_bark(body: TestBarkBody) -> dict[str, Any]:
    cfg = load_config()
    return await send_bark_notification(
        body.bark_url,
        "AI Mobile Hub 测试推送",
        "连接成功！任务完成或需要确认时将推送到此手机。",
        jump_url=cfg.get("base_url") or None,
        sound=cfg.get("bark_sound", "bell"),
    )


@app.exception_handler(Exception)
async def global_exc_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": str(exc)})
