from typing import Any, Protocol


class HarnessAdapter(Protocol):
    """Standard plugin contract for integrating an AI CLI / Desktop Harness."""

    engine_id: str
    display_name: str
    supports_desktop_sync: bool

    def is_desktop_running(self) -> bool:
        """Return whether the desktop client for this harness is currently active."""
        ...

    def list_projects(self) -> list[dict[str, Any]]:
        """Return flat workspace/project items for the task composer selector."""
        ...

    def get_sidebar_tree(self) -> dict[str, Any]:
        """Return grouped project/session hierarchy matching the desktop sidebar."""
        ...

    def list_running_tasks(self) -> list[dict[str, Any]]:
        """Return currently running desktop/background tasks for live monitoring."""
        ...

    def get_session_detail(self, session_id: str) -> dict[str, Any] | None:
        """Return live telemetry, context usage, and conversation messages."""
        ...

    def list_models(self) -> list[dict[str, str]]:
        """Return selectable model options `[{"id": "...", "label": "..."}]`."""
        ...

    def get_quota(self) -> dict[str, Any]:
        """Return quota/credit status for scheduling comparison."""
        ...

    async def run_turn(
        self,
        prompt: str,
        workspace: str,
        *,
        session_id: str | None = None,
        project_id: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Execute one non-interactive prompt turn and return status + content."""
        ...

    def resume_command(self, session_id: str) -> str:
        """Return CLI command string for resuming this session in a PC terminal."""
        ...
