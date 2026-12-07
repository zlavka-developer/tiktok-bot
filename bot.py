"""Telegram-бот: присылаешь ссылку на TikTok или YouTube — получаешь видео.

TikTok приходит без водяного знака, YouTube — в лучшем качестве, которое
пролезает в лимит Telegram.
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
import sys

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    InputMediaDocument,
    InputMediaPhoto,
    Message,
)
from aiogram.utils.chat_action import ChatActionSender
from dotenv import load_dotenv

from tiktok import (
    FileTooLarge,
    TikTokDownloader,
    TikTokError,
    TikTokPost,
    extract_tiktok_url,
)
from youtube import (
    YouTubeBlocked,
    YouTubeDownloader,
    extract_youtube_url,
    youtube_opts_from_env,
)

log = logging.getLogger("tiktok-bot")

START_TEXT = (
    "Привет! 👋\n\n"
    "Пришли мне ссылку на видео — я скачаю его и пришлю сюда.\n\n"
    "🎵 <b>TikTok</b> — без водяного знака, фото-карусели тоже работают.\n"
    "▶️ <b>YouTube</b> — Shorts и обычные видео (до 50 МБ — это лимит Telegram)."
)


async def cmd_start(message: Message) -> None:
    await message.answer(START_TEXT, parse_mode="HTML")


def _caption(author: str) -> str | None:
    return f"🎬 @{author}" if author else None


async def _send_slideshow(message: Message, downloader: TikTokDownloader, post: TikTokPost) -> None:
    images: list[bytes] = []
    for url in post.images:
        images.append(await downloader.download_bytes(url))

    caption = _caption(post.author)
    # в одной медиагруппе не больше 10 элементов
    for start in range(0, len(images), 10):
        chunk = images[start : start + 10]
        files = [
            BufferedInputFile(data, filename=f"{start + i + 1}.jpg")
            for i, data in enumerate(chunk)
        ]
        first_caption = caption if start == 0 else None
        try:
            await message.answer_media_group(
                [
                    InputMediaPhoto(media=f, caption=first_caption if i == 0 else None)
                    for i, f in enumerate(files)
                ]
            )
        except TelegramBadRequest:
            # если Telegram не принял картинки как фото — шлём файлами
            await message.answer_media_group(
                [
                    InputMediaDocument(media=f, caption=first_caption if i == 0 else None)
                    for i, f in enumerate(files)
                ]
            )

    if post.music_url:
        try:
            audio = await downloader.download_bytes(post.music_url)
            await message.answer_audio(BufferedInputFile(audio, filename="sound.mp3"))
        except Exception as e:  # музыка — необязательная часть
            log.info("Не удалось отправить звук карусели: %s", e)


async def _send_video(
    message: Message,
    data: bytes,
    caption: str | None,
    duration: int | None,
    width: int | None = None,
    height: int | None = None,
) -> None:
    await message.answer_video(
        BufferedInputFile(data, filename="video.mp4"),
        caption=caption,
        duration=duration,
        width=width,
        height=height,
        supports_streaming=True,
    )


async def _process_tiktok(message: Message, url: str, downloader: TikTokDownloader) -> None:
    async with ChatActionSender.upload_video(bot=message.bot, chat_id=message.chat.id):
        post: TikTokPost | None = None
        try:
            post = await downloader.fetch_info(url)
            if post.is_slideshow:
                await _send_slideshow(message, downloader, post)
                return
            data = await downloader.download_video(post)
            await _send_video(message, data, _caption(post.author), post.duration)
            return
        except FileTooLarge:
            raise
        except TikTokError as e:
            log.warning("tikwm не справился (%s), пробую yt-dlp", e)

        data, author = await downloader.download_with_ytdlp(url)
        await _send_video(message, data, _caption(author or (post.author if post else "")), None)


def _youtube_caption(title: str, channel: str) -> str | None:
    parts = [p for p in (title, channel and f"📺 {channel}") if p]
    if not parts:
        return None
    text = "▶️ " + "\n".join(parts)
    return text if len(text) <= 1000 else text[:999] + "…"


async def _process_youtube(message: Message, url: str, youtube: YouTubeDownloader) -> None:
    async with ChatActionSender.upload_video(bot=message.bot, chat_id=message.chat.id):
        video = await youtube.download(url)
        await _send_video(
            message,
            video.data,
            _youtube_caption(video.title, video.channel),
            video.duration,
            video.width,
            video.height,
        )


async def handle_message(
    message: Message,
    downloader: TikTokDownloader,
    youtube: YouTubeDownloader,
    limiter: asyncio.Semaphore,
) -> None:
    text = message.text or message.caption
    tiktok_url = extract_tiktok_url(text)
    youtube_url = None if tiktok_url else extract_youtube_url(text)
    url = tiktok_url or youtube_url
    if not url:
        if message.chat.type == ChatType.PRIVATE:
            await message.answer(
                "Это не похоже на ссылку на видео 🤔 Пришли ссылку из TikTok или YouTube."
            )
        return

    status = await message.reply(
        "⏳ Скачиваю видео без водяного знака…" if tiktok_url else "⏳ Скачиваю видео с YouTube…"
    )
    try:
        async with limiter:
            if tiktok_url:
                await _process_tiktok(message, tiktok_url, downloader)
            else:
                await _process_youtube(message, youtube_url, youtube)
    except FileTooLarge as e:
        reply = "😔 Видео слишком большое: Telegram не даёт боту отправлять файлы больше 50 МБ."
        if e.url:
            reply += f'\n\n<a href="{html.escape(e.url)}">Скачать без водяного знака по ссылке</a>'
        await message.reply(reply, parse_mode="HTML")
    except YouTubeBlocked:
        log.warning("YouTube не пустил сервер (проверка на бота): %s", url)
        await message.reply(
            "😔 YouTube сейчас не пускает сервер бота: включил защиту от ботов. "
            "Обычно это временно, попробуй ещё раз через несколько минут."
        )
    except Exception:
        log.exception("Не удалось обработать %s", url)
        await message.reply(
            "❌ Не получилось скачать видео. Проверь, что ссылка правильная "
            "и видео не приватное, и попробуй ещё раз."
        )
    finally:
        try:
            await status.delete()
        except TelegramBadRequest:
            pass


def build_dispatcher(
    downloader: TikTokDownloader, youtube: YouTubeDownloader, max_parallel: int = 4
) -> Dispatcher:
    router = Router()
    router.message.register(cmd_start, CommandStart())
    router.message.register(cmd_start, Command("help"))
    router.message.register(handle_message, F.text | F.caption)

    dp = Dispatcher(
        downloader=downloader, youtube=youtube, limiter=asyncio.Semaphore(max_parallel)
    )
    dp.include_router(router)
    dp.shutdown.register(downloader.close)
    return dp


async def main() -> None:
    load_dotenv()
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,  # иначе Railway помечает все строки лога как ошибки
    )

    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("Не задан BOT_TOKEN (токен от @BotFather). См. .env.example")

    # Свой Bot API сервер (telegram-bot-api) позволяет отправлять файлы до 2 ГБ
    api_url = os.getenv("TELEGRAM_API_URL")
    session = None
    if api_url:
        session = AiohttpSession(api=TelegramAPIServer.from_base(api_url, is_local=True))
    default_limit_mb = 2000 if api_url else 50
    max_mb = int(os.getenv("MAX_FILE_MB", default_limit_mb))

    bot = Bot(token=token, session=session)
    max_bytes = max_mb * 1024 * 1024
    downloader = TikTokDownloader(max_file_size=max_bytes)
    youtube = YouTubeDownloader(max_file_size=max_bytes, extra_opts=youtube_opts_from_env())
    dp = build_dispatcher(downloader, youtube, int(os.getenv("MAX_PARALLEL_DOWNLOADS", "4")))

    me = await bot.get_me()
    log.info("Бот @%s запущен", me.username)
    await bot.delete_webhook(drop_pending_updates=False)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
