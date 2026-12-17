import hashlib
import re
from pathlib import Path
from typing import AsyncIterator

import edge_tts

from config import TTS_DIR

_TAIL_META_RE = re.compile(
    r"(?:\n>\s*\*\*D1[–-]D12[\s\S]*$|\n闸门快照｜[\s\S]*$|\n\*\*工具与产物汇报\*\*[\s\S]*$|\n本次(?:改造|修复|复用)了已有工具[\s\S]*$)"
)


def clean_text_for_speech(text: str) -> str:
    """Strip markdown blocks, file paths, and noisy punctuation for natural speech."""
    if not text:
        return ""
    cleaned = re.sub(r"```[\s\S]*?```", "（此处包含一段代码，请在屏幕上查看）", text)
    cleaned = re.sub(r"`([^`\n]{1,60})`", r"\1", cleaned)
    cleaned = re.sub(r"`[^`\n]+`", "代码片段", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"https?://\S+", "链接", cleaned)
    cleaned = re.sub(
        r"[A-Za-z]:\\(?:[^\s\\/:*?\"<>|\r\n]+\\)+[^\s\\/:*?\"<>|\r\n]*",
        "本地文件路径",
        cleaned,
    )
    cleaned = re.sub(r"^#{1,6}\s+", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"^\s*[-*+]\s+", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"^\s*\|.*\|\s*$", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"[*_~>|]+", " ", cleaned)
    cleaned = re.sub(r"\n{2,}", "。\n", cleaned)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    return cleaned.strip()


def fast_spoken_summary(text: str, max_chars: int = 220) -> str:
    """Build a crisp spoken Chinese summary locally in <1ms without spawning CLI."""
    if not text:
        return "任务已结束，暂无可播报文本。"
    trimmed = _TAIL_META_RE.sub("", text).strip() or text
    cleaned = clean_text_for_speech(trimmed)
    if not cleaned:
        return "任务已结束，暂无可播报文本。"
    if len(cleaned) <= max_chars:
        return cleaned

    segments = [
        seg.strip(" ，,;；:：")
        for seg in re.split(r"[。！？\n]+", cleaned)
        if seg.strip(" ，,;；:：")
    ]
    chosen: list[str] = []
    total = 0
    for seg in segments:
        if len(seg) < 4:
            continue
        add_len = len(seg) + 1
        if chosen and total + add_len > max_chars:
            break
        chosen.append(seg[:max_chars])
        total += len(chosen[-1]) + 1
        if len(chosen) >= 4 or total >= max_chars - 25:
            break

    if chosen:
        return "。".join(chosen) + "。"
    return cleaned[:max_chars].rstrip("，,；; ") + "。"


def get_tts_cache_path(
    cache_key: str,
    mode: str,
    voice: str = "zh-CN-XiaoxiaoNeural",
    rate: str = "+0%",
) -> Path:
    """Return deterministic cache path scoped by message key, mode, voice, and rate."""
    TTS_DIR.mkdir(parents=True, exist_ok=True)
    safe_mode = "summary" if mode == "summary" else "full"
    vtag = hashlib.md5(f"{voice}|{rate}".encode("utf-8")).hexdigest()[:6]
    return TTS_DIR / f"{cache_key}_{safe_mode}_{vtag}.mp3"


def _prepare_spoken_text(mode: str, text: str) -> str:
    safe_mode = "summary" if mode == "summary" else "full"
    spoken_text = (
        fast_spoken_summary(text) if safe_mode == "summary" else clean_text_for_speech(text)
    )
    if not spoken_text:
        return "暂无可朗读内容。"
    if len(spoken_text) > 6000:
        return spoken_text[:6000] + "。后续内容较长，请在页面查看完整文本。"
    return spoken_text


async def stream_tts_audio(
    cache_key: str,
    mode: str,
    text: str,
    voice: str = "zh-CN-XiaoxiaoNeural",
    rate: str = "+0%",
) -> AsyncIterator[bytes]:
    """Stream Edge-TTS audio chunks immediately while atomically caching to MP3 on disk."""
    out_path = get_tts_cache_path(cache_key, mode, voice=voice, rate=rate)
    if out_path.exists() and out_path.stat().st_size > 0:
        with out_path.open("rb") as f:
            while True:
                blk = f.read(32768)
                if not blk:
                    break
                yield blk
        return

    spoken_text = _prepare_spoken_text(mode, text)
    tmp_path = out_path.with_name(f"{out_path.stem}.tmp.{hashlib.md5(spoken_text.encode('utf-8')).hexdigest()[:6]}.mp3")
    total_bytes = 0
    completed = False
    try:
        communicate = edge_tts.Communicate(spoken_text, voice=voice, rate=rate)
        with tmp_path.open("wb") as f:
            async for chunk in communicate.stream():
                if chunk.get("type") == "audio":
                    data = chunk.get("data")
                    if data:
                        f.write(data)
                        total_bytes += len(data)
                        yield data
        completed = total_bytes > 0
    finally:
        if completed and tmp_path.exists():
            try:
                tmp_path.replace(out_path)
            except Exception:
                tmp_path.unlink(missing_ok=True)
        elif tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


async def ensure_tts_audio(
    cache_key: str,
    mode: str,
    text: str,
    voice: str = "zh-CN-XiaoxiaoNeural",
    rate: str = "+0%",
) -> Path:
    """Generate (or return cached) MP3 audio file for a message (used for pre-synthesis)."""
    out_path = get_tts_cache_path(cache_key, mode, voice=voice, rate=rate)
    if out_path.exists() and out_path.stat().st_size > 0:
        return out_path
    async for _ in stream_tts_audio(cache_key, mode, text, voice=voice, rate=rate):
        pass
    return out_path
