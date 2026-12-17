"""
Template adapter for adding a new AI CLI Harness (e.g. Codex CLI, Claude Code, Gemini CLI, OpenCode).

Steps to integrate a new Harness:
1. Copy this file to `adapters/<your_harness>.py` and implement the 6 core methods.
2. Register your adapter inside `adapters/registry.py`.
3. Add a route branch or dynamic lookup in `server.py`.
"""

import asyncio
from pathlib import Path
from typing import Any


class ExampleHarnessAdapter:
    engine_id = "example_cli"
    display_name = "Example CLI"
    supports_desktop_sync = False

    def is_desktop_running(self) -> bool:
        return False

    def list_projects(self) -> list[dict[str, Any]]:
        """Discover project directories from local CLI config/session logs."""
        home = Path.home()
        return [{"id": str(home), "name": home.name, "path": str(home), "engine": self.engine_id}]

    def get_sidebar_tree(self) -> dict[str, Any]:
        """Return grouped project/session tree (`{"groups": [...], "recent": [...]}`)."""
        return {"groups": [], "recent": []}

    def list_running_tasks(self) -> list[dict[str, Any]]:
        """Inspect recent local lockfiles/SQLite/JSONL transcripts for active sessions."""
        return []

    def get_session_detail(self, session_id: str) -> dict[str, Any] | None:
        """Parse transcript messages and context window usage for `session_id`."""
        return None

    def list_models(self) -> list[dict[str, str]]:
        return [
            {"id": "", "label": "默认模型（自动）"},
            # {"id": "o3", "label": "OpenAI o3"},
        ]

    def get_quota(self) -> dict[str, Any]:
        """Return remaining credits/quota or local usage telemetry."""
        return {"engine": self.engine_id, "status": "ok", "remaining": None, "summary": "按本地日志统计"}

    async def run_turn(
        self,
        prompt: str,
        workspace: str,
        *,
        session_id: str | None = None,
        project_id: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Invoke the CLI non-interactively (e.g. `codex exec --json` or `claude -p --output-format json`)."""
        _ = (prompt, workspace, session_id, project_id, model)
        await asyncio.sleep(0)
        return {
            "ok": False,
            "needs_login": False,
            "waiting_input": False,
            "session_id": session_id,
            "content": "Example adapter is not configured.",
        }

    def resume_command(self, session_id: str) -> str:
        return f"example-cli --resume {session_id}"
