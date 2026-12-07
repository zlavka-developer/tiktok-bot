"""Скачивание видео с YouTube (обычные ролики и Shorts) через yt-dlp.

Водяных знаков в YouTube-видео нет, поэтому просто берём оригинал в
формате, который Telegram показывает везде (mp4 / h264 + aac), и в самом
лучшем качестве, которое влезает в лимит размера файла.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from tiktok import FileTooLarge, TikTokError

log = logging.getLogger(__name__)

# youtube.com/shorts/ID, youtube.com/watch?v=ID, youtu.be/ID, m.youtube.com/..., /live/ID
YOUTUBE_URL_RE = re.compile(
    r"(?<![\w.-])(?:https?://)?(?:(?:www|m|music)\.)?"
    r"(?:youtube\.com/(?:shorts/|live/|embed/|v/|watch\?(?:[^\s#]*?&)?v=)|youtu\.be/)"
    r"(?P<id>[A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])",
    re.IGNORECASE,
)

# до 1080p по короткой стороне (у вертикальных видео это ширина)
MAX_RESOLUTION = 1080
DEFAULT_PLAYER_CLIENTS = "web_embedded,mweb"
MAX_ATTEMPTS = 4


class YouTubeBlocked(TikTokError):
    """YouTube не пускает сервер: "Sign in to confirm you're not a bot"."""


def _is_bot_check(error: Exception) -> bool:
    text = str(error).lower()
    return "not a bot" in text or "sign in to confirm" in text


@dataclass
class YouTubeVideo:
    data: bytes
    title: str
    channel: str
    width: int | None
    height: int | None
    duration: int | None


def extract_youtube_url(text: str | None) -> str | None:
    """Достаёт ссылку на YouTube-видео и приводит её к виду watch?v=ID.

    Лишние параметры (плейлист, ?si=, таймкод) отбрасываются, чтобы yt-dlp
    не пытался качать целый плейлист.
    """
    if not text:
        return None
    match = YOUTUBE_URL_RE.search(text)
    if not match:
        return None
    return f"https://www.youtube.com/watch?v={match.group('id')}"


def _estimated_size(fmt: dict, duration: float | None) -> float | None:
    size = fmt.get("filesize") or fmt.get("filesize_approx")
    if size:
        return float(size)
    if fmt.get("tbr") and duration:
        return fmt["tbr"] * 1000 / 8 * duration
    return None


def _resolution(fmt: dict) -> int:
    """Качество по короткой стороне: у вертикального Shorts 1080x1920 это 1080."""
    sides = [x for x in (fmt.get("width"), fmt.get("height")) if x]
    return min(sides) if sides else 0


def _has_video(fmt: dict) -> bool:
    return fmt.get("vcodec") not in (None, "none")


def _has_audio(fmt: dict) -> bool:
    return fmt.get("acodec") not in (None, "none")


def _is_h264(fmt: dict) -> bool:
    return str(fmt.get("vcodec") or "").startswith("avc1")


def candidate_formats(formats: list[dict], duration: float | None, max_size: int) -> list[str]:
    """Форматы для скачивания, от лучшего к запасным; все влезают в max_size.

    1. Отдельные дорожки h264 + aac по https (так отдают обычные клиенты YouTube).
    2. HLS-потоки, где видео и звук уже вместе (так отдаёт клиент web_embedded,
       который пускает облачные серверы).
    3. Готовый mp4 со звуком (формат 18, 360p).
    Если формат не скачается, берётся следующий.
    """
    budget = max_size * 0.95  # запас на контейнер и неточные оценки размера

    def fits(size: float | None) -> bool:
        return size is None or size <= budget

    def best_first(items: list[dict]) -> list[dict]:
        return sorted(items, key=lambda f: (_resolution(f), f.get("tbr") or 0), reverse=True)

    candidates: list[str] = []

    audios = [
        f for f in formats
        if not _has_video(f) and _has_audio(f) and f.get("ext") == "m4a"
        and f.get("protocol") in ("https", "http")
    ]
    audio = max(audios, key=lambda f: f.get("abr") or f.get("tbr") or 0, default=None)
    if audio is not None:
        audio_size = _estimated_size(audio, duration) or 0
        videos = best_first([
            f for f in formats
            if _is_h264(f) and not _has_audio(f) and f.get("ext") == "mp4"
            and f.get("protocol") in ("https", "http") and _resolution(f) <= MAX_RESOLUTION
        ])
        fitting = [
            v for v in videos
            if (size := _estimated_size(v, duration)) is None or size + audio_size <= budget
        ]
        candidates += [f"{v['format_id']}+{audio['format_id']}" for v in fitting[:2]]

    hls = best_first([
        f for f in formats
        if _is_h264(f) and _has_audio(f) and str(f.get("protocol") or "").startswith("m3u8")
        and _resolution(f) <= MAX_RESOLUTION
    ])
    candidates += [f["format_id"] for f in hls if fits(_estimated_size(f, duration))][:2]

    progressive = best_first([
        f for f in formats
        if _has_video(f) and _has_audio(f) and f.get("ext") == "mp4"
        and f.get("protocol") in ("https", "http")
    ])
    candidates += [f["format_id"] for f in progressive if fits(_estimated_size(f, duration))][:1]
    return candidates


def choose_format(formats: list[dict], duration: float | None, max_size: int) -> str | None:
    candidates = candidate_formats(formats, duration, max_size)
    return candidates[0] if candidates else None


def youtube_opts_from_env() -> dict:
    """Дополнительные настройки yt-dlp для YouTube из переменных окружения.

    YouTube часто не пускает облачные серверы ("Sign in to confirm you're not
    a bot"). Обойти это можно прокси (YOUTUBE_PROXY) или cookies аккаунта
    (YOUTUBE_COOKIES — содержимое cookies.txt в формате Netscape).
    """
    opts: dict = {}
    if proxy := os.getenv("YOUTUBE_PROXY"):
        opts["proxy"] = proxy
    if cookies := os.getenv("YOUTUBE_COOKIES"):
        fd, path = tempfile.mkstemp(prefix="yt_cookies_", suffix=".txt")
        with os.fdopen(fd, "w") as f:
            f.write(cookies.replace("\\n", "\n").strip() + "\n")
        opts["cookiefile"] = path
    # Обычные клиенты YouTube на облачных серверах упираются в "Sign in to confirm
    # you're not a bot", а web_embedded и mweb пропускают (проверено на Railway).
    # YOUTUBE_PLAYER_CLIENT=default вернёт набор клиентов yt-dlp по умолчанию.
    clients = os.getenv("YOUTUBE_PLAYER_CLIENT") or DEFAULT_PLAYER_CLIENTS
    opts["extractor_args"] = {
        "youtube": {"player_client": [c.strip() for c in clients.split(",") if c.strip()]}
    }
    if os.getenv("YOUTUBE_FORCE_IPV6", "").lower() in ("1", "true", "yes"):
        opts["source_address"] = "::"
    return opts


class YouTubeDownloader:
    def __init__(self, max_file_size: int, extra_opts: dict | None = None):
        self.max_file_size = max_file_size
        self.extra_opts = extra_opts or {}

    async def download(self, url: str) -> YouTubeVideo:
        return await asyncio.to_thread(self._download_sync, url)

    def _base_opts(self, tmp: str) -> dict:
        faststart = ["-movflags", "+faststart"]
        return {
            "outtmpl": os.path.join(tmp, "%(id)s.%(ext)s"),
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,  # иначе прогресс HLS-загрузки засыпает логи
            "noplaylist": True,
            "merge_output_format": "mp4",
            # moov-атом в начало файла, чтобы видео в Telegram сразу начинало играть
            "postprocessor_args": {"merger": faststart, "fixupm3u8": faststart},
            **self.extra_opts,
        }

    def _download_sync(self, url: str) -> YouTubeVideo:
        import yt_dlp

        with tempfile.TemporaryDirectory(prefix="yt_") as tmp:
            opts = self._base_opts(tmp)
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
            except yt_dlp.utils.DownloadError as e:
                if _is_bot_check(e):
                    raise YouTubeBlocked(str(e)) from e
                raise TikTokError(f"yt-dlp: {e}") from e
            if info.get("is_live"):
                raise TikTokError("это прямая трансляция, её нельзя скачать")

            candidates = candidate_formats(
                info.get("formats") or [], info.get("duration"), self.max_file_size
            )
            if not candidates:
                raise FileTooLarge(None)

            last_error: Exception | None = None
            for fmt in candidates[:MAX_ATTEMPTS]:
                for leftover in Path(tmp).iterdir():
                    leftover.unlink()
                try:
                    with yt_dlp.YoutubeDL({**opts, "format": fmt}) as ydl:
                        result = ydl.process_ie_result(copy.deepcopy(info), download=True)
                except yt_dlp.utils.DownloadError as e:
                    log.warning("YouTube %s: формат %s не скачался: %s", info.get("id"), fmt, e)
                    last_error = e
                    continue

                files = [p for p in Path(tmp).iterdir() if p.is_file() and p.suffix == ".mp4"]
                if not files:
                    last_error = TikTokError("yt-dlp ничего не скачал")
                    continue
                path = max(files, key=lambda p: p.stat().st_size)
                if path.stat().st_size > self.max_file_size:
                    last_error = FileTooLarge(None, path.stat().st_size)
                    continue

                log.info("YouTube %s: отправляю формат %s", info.get("id"), fmt)
                return YouTubeVideo(
                    data=path.read_bytes(),
                    title=(result.get("title") or "").strip(),
                    channel=result.get("channel") or result.get("uploader") or "",
                    width=result.get("width"),
                    height=result.get("height"),
                    duration=int(result["duration"]) if result.get("duration") else None,
                )

            if isinstance(last_error, FileTooLarge):
                raise last_error
            if last_error is not None and _is_bot_check(last_error):
                raise YouTubeBlocked(str(last_error))
            raise TikTokError(f"yt-dlp: {last_error}")
