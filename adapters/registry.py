from typing import Any

from adapters.antigravity import (
    get_antigravity_quota,
    get_antigravity_session_detail,
    get_antigravity_sidebar_tree,
    is_antigravity_desktop_running,
    list_antigravity_models,
    list_antigravity_projects,
    list_antigravity_running_tasks,
    run_antigravity_turn,
)
from adapters.workbuddy import (
    get_workbuddy_quota,
    get_workbuddy_session_detail,
    get_workbuddy_sidebar_tree,
    is_workbuddy_desktop_running,
    list_workbuddy_models,
    list_workbuddy_running_tasks,
    list_workbuddy_spaces,
    run_workbuddy_turn,
)
from config import AGY_EXE, CODEBUDDY_CMD

HARNESS_REGISTRY: dict[str, dict[str, Any]] = {
    "antigravity": {
        "engine_id": "antigravity",
        "display_name": "Antigravity",
        "cli_binary": str(AGY_EXE),
        "supports_desktop_sync": True,
        "list_projects": list_antigravity_projects,
        "get_sidebar_tree": get_antigravity_sidebar_tree,
        "list_running_tasks": list_antigravity_running_tasks,
        "get_session_detail": get_antigravity_session_detail,
        "list_models": list_antigravity_models,
        "get_quota": get_antigravity_quota,
        "run_turn": run_antigravity_turn,
        "is_desktop_running": is_antigravity_desktop_running,
        "resume_command": lambda sid: f"agy --resume {sid}",
    },
    "workbuddy": {
        "engine_id": "workbuddy",
        "display_name": "WorkBuddy",
        "cli_binary": str(CODEBUDDY_CMD),
        "supports_desktop_sync": True,
        "list_projects": list_workbuddy_spaces,
        "get_sidebar_tree": get_workbuddy_sidebar_tree,
        "list_running_tasks": list_workbuddy_running_tasks,
        "get_session_detail": get_workbuddy_session_detail,
        "list_models": list_workbuddy_models,
        "get_quota": get_workbuddy_quota,
        "run_turn": run_workbuddy_turn,
        "is_desktop_running": is_workbuddy_desktop_running,
        "resume_command": lambda sid: f'& "{CODEBUDDY_CMD}" --resume {sid}',
    },
}


def list_registered_harnesses() -> list[dict[str, Any]]:
    """Return metadata for all registered AI Harnesses."""
    out: list[dict[str, Any]] = []
    for key, meta in HARNESS_REGISTRY.items():
        out.append(
            {
                "engine_id": key,
                "display_name": meta["display_name"],
                "supports_desktop_sync": meta["supports_desktop_sync"],
                "capabilities": [
                    "run_turn",
                    "get_session_detail",
                    "list_models",
                    "get_quota",
                    "list_projects",
                    "get_sidebar_tree",
                ],
            }
        )
    return out
