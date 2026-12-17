import json
import os
import secrets
import socket
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
TTS_DIR = DATA_DIR / "tts"
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "hub.db"

USER_HOME = Path.home()
LOCAL_APPDATA = Path(os.environ.get("LOCAL_APPDATA") or (USER_HOME / "AppData" / "Local"))


def _resolve_workbuddy_exe() -> Path:
    env_p = os.environ.get("WORKBUDDY_EXE", "").strip()
    if env_p:
        return Path(env_p)
    for cand in (
        Path(r"D:\Program Files\WorkBuddy\WorkBuddy.exe"),
        Path(r"C:\Program Files\WorkBuddy\WorkBuddy.exe"),
        LOCAL_APPDATA / "Programs" / "WorkBuddy" / "WorkBuddy.exe",
    ):
        if cand.exists():
            return cand
    return Path(r"C:\Program Files\WorkBuddy\WorkBuddy.exe")


RUNTIME_NODE_DIR = BASE_DIR / "runtime" / "node"
CODEBUDDY_CMD = RUNTIME_NODE_DIR / "codebuddy.cmd"
WORKBUDDY_DB_PATH = Path(
    os.environ.get("WORKBUDDY_DB_PATH") or (USER_HOME / ".workbuddy" / "workbuddy.db")
)
WORKBUDDY_EXE = _resolve_workbuddy_exe()
ANTIGRAVITY_EXE = LOCAL_APPDATA / "Programs" / "antigravity" / "Antigravity.exe"
AGY_EXE = LOCAL_APPDATA / "agy" / "bin" / "agy.exe"
AGENTAPI_BAT = USER_HOME / ".gemini" / "antigravity" / "bin" / "agentapi.bat"


def detect_lan_ip() -> str:
    """Best-effort detection of the primary LAN IPv4 address."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("223.5.5.5", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        sock.close()
    try:
        host_ip = socket.gethostbyname(socket.gethostname())
        if host_ip and not host_ip.startswith("127."):
            return host_ip
    except OSError:
        pass
    return "127.0.0.1"


def default_config() -> dict[str, Any]:
    port = 8787
    lan_ip = detect_lan_ip()
    return {
        "port": port,
        "pin": f"{secrets.randbelow(900000) + 100000}",
        "secret": secrets.token_hex(32),
        "base_url": f"http://{lan_ip}:{port}",
        "lan_url": f"http://{lan_ip}:{port}",
        "public_url": "",
        "auto_switch_lan": True,
        "bark_url": "",
        "bark_sound": "bell",
        "tts_voice": "zh-CN-XiaoxiaoNeural",
        "tts_rate": "+0%",
        "workspaces": [
            {"name": "Default Workspace", "path": str(USER_HOME)},
        ],
        "workbuddy_quota": {
            "baseline_balance": None,
            "calibrated_at": None,
            "reset_day": 1,
            "session_snapshot": {},
            "auto_ui_sync": True,
            "ui_idle_seconds": 300,
            "last_ui_sync_at": None,
            "last_ui_sync_msg": "",
        },
        "antigravity_fallback_quota": {
            "note": "未登录 agy 时使用的备用说明",
            "remaining_pct": None,
            "updated_at": None,
        },
    }


def load_config() -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    TTS_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists():
        cfg = default_config()
        save_config(cfg)
        return cfg
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        cfg = json.load(f)
    defaults = default_config()
    changed = False
    for key, val in defaults.items():
        if key not in cfg:
            cfg[key] = val
            changed = True
    wb_quota = cfg.get("workbuddy_quota")
    if isinstance(wb_quota, dict):
        for k, v in defaults["workbuddy_quota"].items():
            if k not in wb_quota:
                wb_quota[k] = v
                changed = True
    if changed:
        save_config(cfg)
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = CONFIG_PATH.with_suffix(".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    tmp_path.replace(CONFIG_PATH)
