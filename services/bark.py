from typing import Any

import httpx


async def send_bark_notification(
    bark_url: str,
    title: str,
    body: str,
    *,
    jump_url: str | None = None,
    group: str = "AI-Mobile-Hub",
    sound: str = "bell",
) -> dict[str, Any]:
    """Send a push notification via Bark (https://api.day.app/<key>)."""
    url = (bark_url or "").strip().rstrip("/")
    if not url:
        return {"sent": False, "reason": "bark_url_empty"}

    payload: dict[str, Any] = {
        "title": title[:80],
        "body": body[:240],
        "group": group,
    }
    if sound:
        payload["sound"] = sound
    if jump_url:
        payload["url"] = jump_url

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, json=payload)
        if 200 <= resp.status_code < 300:
            return {"sent": True, "status_code": resp.status_code}
        return {"sent": False, "status_code": resp.status_code, "detail": resp.text[:200]}
    except Exception as exc:
        return {"sent": False, "reason": str(exc)}
