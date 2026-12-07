"""Получение TikTok-видео без водяного знака.

Основной способ — публичный API tikwm.com, который отдаёт прямую ссылку на
ролик без вотермарки (а для фото-каруселей — ссылки на картинки).
Запасной способ — yt-dlp, у которого форматы с водяным знаком помечены
и отфильтровываются.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp

log = logging.getLogger(__name__)

TIKWM_BASE = "https://www.tikwm.com"
TIKWM_API = f"{TIKWM_BASE}/api/"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

# vm.tiktok.com/xxx, vt.tiktok.com/xxx, www.tiktok.com/@user/video/123, m.tiktok.com/...
TIKTOK_URL_RE = re.compile(
    r"(?<![\w.-])(?:https?://)?(?:[\w-]+\.)*tiktok\.com/[^\s<>\"']+",
    re.IGNORECASE,
)


class TikTokError(Exception):
    """Ошибка, текст которой можно показать пользователю."""


class FileTooLarge(TikTokError):
    def __init__(self, url: str | None, size: int | None = None):
        super().__init__("file too large")
        self.url = url
        self.size = size


@dataclass
class TikTokPost:
    video_url: str | None = None          # ссылка на видео без водяного знака
    hd_video_url: str | None = None       # HD-версия, если есть
    hd_size: int | None = None
    images: list[str] = field(default_factory=list)  # фото-карусель
    music_url: str | None = None
    title: str = ""
    author: str = ""
    duration: int | None = None

    @property
    def is_slideshow(self) -> bool:
        return bool(self.images)


def extract_tiktok_url(text: str | None) -> str | None:
    """Достаёт первую ссылку на TikTok из произвольного текста."""
    if not text:
        return None
    match = TIKTOK_URL_RE.search(text)
    if not match:
        return None
    url = match.group(0).rstrip(".,!?)]}»")
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    return url


def _absolute(url: str | None) -> str | None:
    if not url:
        return None
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/"):
        return TIKWM_BASE + url
    return url


def parse_tikwm_response(payload: dict) -> TikTokPost:
    """Разбирает JSON-ответ tikwm в TikTokPost."""
    if payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
        raise TikTokError(payload.get("msg") or "tikwm вернул ошибку")

    data = payload["data"]
    author = data.get("author") or {}
    music_info = data.get("music_info") or {}

    post = TikTokPost(
        video_url=_absolute(data.get("play")),
        hd_video_url=_absolute(data.get("hdplay")),
        hd_size=data.get("hd_size") or None,
        images=[u for u in (_absolute(i) for i in data.get("images") or []) if u],
        music_url=_absolute(data.get("music") or music_info.get("play")),
        title=(data.get("title") or "").strip(),
        author=author.get("unique_id") or "",
        duration=data.get("duration") or None,
    )
    if not post.images and not post.video_url:
        raise TikTokError("в ответе tikwm нет ссылки на видео")
    return post


class TikTokDownloader:
    def __init__(self, max_file_size: int, tikwm_min_interval: float = 1.1):
        self.max_file_size = max_file_size
        # бесплатный tikwm пускает ~1 запрос в секунду
        self._tikwm_min_interval = tikwm_min_interval
        self._tikwm_lock = asyncio.Lock()
        self._tikwm_last_call = 0.0
        self._session: aiohttp.ClientSession | None = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"User-Agent": USER_AGENT},
                timeout=aiohttp.ClientTimeout(total=120, connect=15),
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    # ---------- tikwm ----------

    async def fetch_info(self, url: str, attempts: int = 3) -> TikTokPost:
        session = await self._get_session()
        last_error: Exception | None = None
        for attempt in range(attempts):
            async with self._tikwm_lock:
                wait = self._tikwm_min_interval - (time.monotonic() - self._tikwm_last_call)
                if wait > 0:
                    await asyncio.sleep(wait)
                try:
                    async with session.post(
                        TIKWM_API, data={"url": url, "hd": "1"}
                    ) as resp:
                        resp.raise_for_status()
                        payload = await resp.json(content_type=None)
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
                    last_error = e
                    payload = None
                finally:
                    self._tikwm_last_call = time.monotonic()

            if payload is not None:
                try:
                    return parse_tikwm_response(payload)
                except TikTokError as e:
                    last_error = e
                    msg = str(payload.get("msg", "")).lower()
                    # на лимит запросов имеет смысл повторить, на остальное — нет
                    if "limit" not in msg:
                        break
            await asyncio.sleep(1 + attempt)
        raise TikTokError(f"tikwm: {last_error}")

    async def download_bytes(self, url: str) -> bytes:
        """Скачивает файл в память, не превышая лимит размера."""
        session = await self._get_session()
        headers = {"Referer": "https://www.tiktok.com/"}
        async with session.get(url, headers=headers) as resp:
            resp.raise_for_status()
            if resp.content_length and resp.content_length > self.max_file_size:
                raise FileTooLarge(url, resp.content_length)
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.content.iter_chunked(256 * 1024):
                total += len(chunk)
                if total > self.max_file_size:
                    raise FileTooLarge(url, total)
                chunks.append(chunk)
        data = b"".join(chunks)
        if not data:
            raise TikTokError("скачан пустой файл")
        return data

    async def download_video(self, post: TikTokPost) -> bytes:
        """Скачивает видео без водяного знака: сначала HD, если влезает в лимит."""
        candidates: list[str] = []
        if post.hd_video_url and (not post.hd_size or post.hd_size <= self.max_file_size):
            candidates.append(post.hd_video_url)
        if post.video_url and post.video_url not in candidates:
            candidates.append(post.video_url)

        last_error: Exception | None = None
        for candidate in candidates:
            try:
                return await self.download_bytes(candidate)
            except FileTooLarge as e:
                last_error = e
            except (aiohttp.ClientError, asyncio.TimeoutError, TikTokError) as e:
                log.warning("Не удалось скачать %s: %s", candidate, e)
                last_error = e
        if isinstance(last_error, FileTooLarge):
            raise last_error
        raise TikTokError(f"не удалось скачать видео: {last_error}")

    # ---------- yt-dlp (запасной вариант) ----------

    async def download_with_ytdlp(self, url: str) -> tuple[bytes, str]:
        """Возвращает (байты видео, имя автора)."""
        return await asyncio.to_thread(self._ytdlp_sync, url)

    def _ytdlp_sync(self, url: str) -> tuple[bytes, str]:
        import yt_dlp

        limit_mb = self.max_file_size // (1024 * 1024)
        with tempfile.TemporaryDirectory(prefix="tt_") as tmp:
            opts = {
                "outtmpl": os.path.join(tmp, "%(id)s.%(ext)s"),
                # форматы с водяным знаком yt-dlp помечает как "watermarked";
                # "?" — чтобы не отбрасывать форматы вообще без format_note
                "format": (
                    f"b[format_note!*=?watermarked][filesize<?{limit_mb}M]"
                    f"/b[format_note!*=?watermarked]"
                ),
                # h264 воспроизводится в Telegram везде, h265 — не везде
                "format_sort": ["vcodec:h264"],
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "http_headers": {"User-Agent": USER_AGENT},
            }
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=True)
            except yt_dlp.utils.DownloadError as e:
                raise TikTokError(f"yt-dlp: {e}") from e

            files = [p for p in Path(tmp).iterdir() if p.is_file()]
            if not files:
                raise TikTokError("yt-dlp ничего не скачал")
            path = max(files, key=lambda p: p.stat().st_size)
            if path.stat().st_size > self.max_file_size:
                raise FileTooLarge(None, path.stat().st_size)
            author = (info or {}).get("uploader") or (info or {}).get("channel") or ""
            return path.read_bytes(), author
