"""Telegram-бот: присылаешь ссылку на TikTok — получаешь видео без водяного знака."""

from __future__ import annotations

import asyncio
import html
import logging
import os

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

log = logging.getLogger("tiktok-bot")

START_TEXT = (
    "Привет! 👋\n\n"
    "Пришли мне ссылку на видео из TikTok — я скачаю его "
    "<b>без водяного знака</b> и пришлю сюда.\n\n"
    "Подходят любые ссылки: <code>vm.tiktok.com/…</code>, "
    "<code>vt.tiktok.com/…</code>, <code>tiktok.com/@user/video/…</code>.\n"
    "Фото-карусели тоже работают."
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


async def _send_video(message: Message, data: bytes, author: str, duration: int | None) -> None:
    await message.answer_video(
        BufferedInputFile(data, filename="tiktok.mp4"),
        caption=_caption(author),
        duration=duration,
        supports_streaming=True,
    )


async def _process(message: Message, url: str, downloader: TikTokDownloader) -> None:
    async with ChatActionSender.upload_video(bot=message.bot, chat_id=message.chat.id):
        post: TikTokPost | None = None
        try:
            post = await downloader.fetch_info(url)
            if post.is_slideshow:
                await _send_slideshow(message, downloader, post)
                return
            data = await downloader.download_video(post)
            await _send_video(message, data, post.author, post.duration)
            return
        except FileTooLarge:
            raise
        except TikTokError as e:
            log.warning("tikwm не справился (%s), пробую yt-dlp", e)

        data, author = await downloader.download_with_ytdlp(url)
        await _send_video(message, data, author or (post.author if post else ""), None)


async def handle_message(
    message: Message,
    downloader: TikTokDownloader,
    limiter: asyncio.Semaphore,
) -> None:
    url = extract_tiktok_url(message.text or message.caption)
    if not url:
        if message.chat.type == ChatType.PRIVATE:
            await message.answer("Это не похоже на ссылку TikTok 🤔 Пришли ссылку на видео.")
        return

    status = await message.reply("⏳ Скачиваю видео без водяного знака…")
    try:
        async with limiter:
            await _process(message, url, downloader)
    except FileTooLarge as e:
        text = "😔 Видео слишком большое, Telegram не даёт боту отправить такой файл."
        if e.url:
            text += f'\n\n<a href="{html.escape(e.url)}">Скачать без водяного знака по ссылке</a>'
        await message.reply(text, parse_mode="HTML")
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


def build_dispatcher(downloader: TikTokDownloader, max_parallel: int = 4) -> Dispatcher:
    router = Router()
    router.message.register(cmd_start, CommandStart())
    router.message.register(cmd_start, Command("help"))
    router.message.register(handle_message, F.text | F.caption)

    dp = Dispatcher(downloader=downloader, limiter=asyncio.Semaphore(max_parallel))
    dp.include_router(router)
    dp.shutdown.register(downloader.close)
    return dp


async def main() -> None:
    load_dotenv()
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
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
    downloader = TikTokDownloader(max_file_size=max_mb * 1024 * 1024)
    dp = build_dispatcher(downloader, int(os.getenv("MAX_PARALLEL_DOWNLOADS", "4")))

    me = await bot.get_me()
    log.info("Бот @%s запущен", me.username)
    await bot.delete_webhook(drop_pending_updates=False)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
