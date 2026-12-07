"""Сквозной тест: бот общается с поддельными серверами Telegram и tikwm."""

import datetime

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.types import Update

import bot as bot_module
import tiktok
from tiktok import TikTokDownloader
from youtube import YouTubeDownloader, YouTubeVideo

TOKEN = "123456:TEST-token"
VIDEO_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"x" * 5000
HD_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"H" * 8000


class FakeWorld:
    def __init__(self):
        self.tg_calls: list[tuple[str, dict]] = []
        self.tikwm_requests: list[dict] = []
        self.tikwm_payload: dict = {}
        self.next_message_id = 100

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/api/", self.tikwm)
        app.router.add_get("/media/{name}", self.media)
        app.router.add_post(r"/bot{token}/{method}", self.telegram)
        return app

    async def tikwm(self, request: web.Request) -> web.Response:
        self.tikwm_requests.append(dict(await request.post()))
        return web.json_response(self.tikwm_payload)

    async def media(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]
        assert request.headers.get("Referer") == "https://www.tiktok.com/"
        body = {"play.mp4": VIDEO_BYTES, "hd.mp4": HD_BYTES}.get(name, b"IMG-" + name.encode())
        return web.Response(body=body, content_type="application/octet-stream")

    async def telegram(self, request: web.Request) -> web.Response:
        method = request.match_info["method"]
        form = await request.post()
        fields = {}
        for key, value in form.items():
            fields[key] = value.file.read() if hasattr(value, "file") else value
        # aiogram передаёт файлы как "attach://<имя части>"
        for key, value in list(fields.items()):
            if isinstance(value, str) and value.startswith("attach://"):
                fields[key] = fields[value.removeprefix("attach://")]
        self.tg_calls.append((method, fields))

        if method in ("deleteMessage", "sendChatAction"):
            return web.json_response({"ok": True, "result": True})
        self.next_message_id += 1
        msg = {
            "message_id": self.next_message_id,
            "date": 0,
            "chat": {"id": 1, "type": "private"},
        }
        result = [msg] if method == "sendMediaGroup" else msg
        return web.json_response({"ok": True, "result": result})

    def methods(self) -> list[str]:
        return [m for m, _ in self.tg_calls if m != "sendChatAction"]

    def call(self, method: str) -> dict:
        return next(f for m, f in self.tg_calls if m == method)


@pytest.fixture
async def world(monkeypatch):
    w = FakeWorld()
    server = TestServer(w.app())
    await server.start_server()
    base = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(tiktok, "TIKWM_BASE", base)
    monkeypatch.setattr(tiktok, "TIKWM_API", base + "/api/")
    w.base = base
    yield w
    await server.close()


@pytest.fixture
async def make_bot(world):
    created = []

    def _make(max_file_size=50 * 1024 * 1024):
        session = AiohttpSession(api=TelegramAPIServer.from_base(world.base))
        bot = Bot(token=TOKEN, session=session)
        downloader = TikTokDownloader(max_file_size=max_file_size, tikwm_min_interval=0)
        yt = YouTubeDownloader(max_file_size=max_file_size)
        dp = bot_module.build_dispatcher(downloader, yt)
        created.append((bot, downloader))
        bot.yt = yt
        return bot, dp, downloader

    yield _make
    for bot, downloader in created:
        await downloader.close()
        await bot.session.close()


def make_update(text: str) -> Update:
    return Update.model_validate(
        {
            "update_id": 1,
            "message": {
                "message_id": 5,
                "date": datetime.datetime.now(),
                "chat": {"id": 1, "type": "private"},
                "from": {"id": 1, "is_bot": False, "first_name": "Test"},
                "text": text,
            },
        }
    )


async def test_sends_video_without_watermark(world, make_bot):
    world.tikwm_payload = {
        "code": 0,
        "data": {
            "play": "/media/play.mp4",
            "wmplay": "/media/wm.mp4",
            "duration": 12,
            "author": {"unique_id": "creator"},
        },
    }
    bot, dp, _ = make_bot()
    await dp.feed_update(bot, make_update("смотри https://vm.tiktok.com/ZMabc/"))

    assert world.tikwm_requests == [{"url": "https://vm.tiktok.com/ZMabc/", "hd": "1"}]
    assert world.methods() == ["sendMessage", "sendVideo", "deleteMessage"]
    video = world.call("sendVideo")
    assert video["video"] == VIDEO_BYTES  # именно файл "play", а не "wmplay"
    assert video["caption"] == "🎬 @creator"
    assert video["duration"] == "12"


async def test_prefers_hd_when_it_fits(world, make_bot):
    world.tikwm_payload = {
        "code": 0,
        "data": {"play": "/media/play.mp4", "hdplay": "/media/hd.mp4", "hd_size": len(HD_BYTES)},
    }
    bot, dp, _ = make_bot()
    await dp.feed_update(bot, make_update("https://www.tiktok.com/@a/video/1"))
    assert world.call("sendVideo")["video"] == HD_BYTES


async def test_slideshow(world, make_bot):
    world.tikwm_payload = {
        "code": 0,
        "data": {
            "images": [f"/media/{i}.jpg" for i in range(12)],
            "music": "/media/sound.mp3",
            "author": {"unique_id": "pics"},
        },
    }
    bot, dp, _ = make_bot()
    await dp.feed_update(bot, make_update("https://vt.tiktok.com/ZS1/"))
    assert world.methods() == [
        "sendMessage",
        "sendMediaGroup",  # 10 фото
        "sendMediaGroup",  # оставшиеся 2
        "sendAudio",
        "deleteMessage",
    ]


async def test_falls_back_to_ytdlp(world, make_bot, monkeypatch):
    world.tikwm_payload = {"code": -1, "msg": "Url parsing is failed!"}
    bot, dp, downloader = make_bot()
    calls = []

    async def fake_ytdlp(url):
        calls.append(url)
        return b"YTDLP-VIDEO", "fromytdlp"

    monkeypatch.setattr(downloader, "download_with_ytdlp", fake_ytdlp)
    await dp.feed_update(bot, make_update("https://vm.tiktok.com/x/"))
    assert calls == ["https://vm.tiktok.com/x/"]
    assert world.call("sendVideo")["video"] == b"YTDLP-VIDEO"
    assert world.call("sendVideo")["caption"] == "🎬 @fromytdlp"


async def test_too_large_sends_link(world, make_bot):
    world.tikwm_payload = {"code": 0, "data": {"play": "/media/play.mp4?a=1&b=2"}}
    bot, dp, _ = make_bot(max_file_size=100)
    await dp.feed_update(bot, make_update("https://vm.tiktok.com/big/"))
    assert "sendVideo" not in world.methods()
    replies = [f["text"] for m, f in world.tg_calls if m == "sendMessage"]
    assert "слишком большое" in replies[-1]
    assert f'{world.base}/media/play.mp4?a=1&amp;b=2' in replies[-1]


async def test_error_message(world, make_bot, monkeypatch):
    world.tikwm_payload = {"code": -1, "msg": "nope"}
    bot, dp, downloader = make_bot()

    async def broken(url):
        raise tiktok.TikTokError("yt-dlp: private video")

    monkeypatch.setattr(downloader, "download_with_ytdlp", broken)
    await dp.feed_update(bot, make_update("https://vm.tiktok.com/private/"))
    replies = [f["text"] for m, f in world.tg_calls if m == "sendMessage"]
    assert replies[-1].startswith("❌")
    assert world.methods()[-1] == "deleteMessage"


async def test_non_link_and_start(world, make_bot):
    bot, dp, _ = make_bot()
    await dp.feed_update(bot, make_update("/start"))
    await dp.feed_update(bot, make_update("привет"))
    texts = [f["text"] for m, f in world.tg_calls if m == "sendMessage"]
    assert "без водяного знака" in texts[0]
    assert "не похоже на ссылку" in texts[1]
    assert world.tikwm_requests == []


async def test_youtube_link(world, make_bot, monkeypatch):
    bot, dp, _ = make_bot()
    calls = []

    async def fake_download(url):
        calls.append(url)
        return YouTubeVideo(b"YT-VIDEO", "Мой шортс", "Канал", 720, 1280, 15)

    monkeypatch.setattr(bot.yt, "download", fake_download)
    await dp.feed_update(bot, make_update("https://youtube.com/shorts/BZZk6qgpM8s?si=KvhlBonycpoxGLr-"))
    assert calls == ["https://www.youtube.com/watch?v=BZZk6qgpM8s"]
    assert world.tikwm_requests == []
    assert world.methods() == ["sendMessage", "sendVideo", "deleteMessage"]
    assert "YouTube" in world.call("sendMessage")["text"]
    video = world.call("sendVideo")
    assert video["video"] == b"YT-VIDEO"
    assert video["caption"] == "▶️ Мой шортс\n📺 Канал"
    assert (video["width"], video["height"], video["duration"]) == ("720", "1280", "15")


async def test_youtube_too_large(world, make_bot, monkeypatch):
    bot, dp, _ = make_bot()

    async def too_big(url):
        raise tiktok.FileTooLarge(None)

    monkeypatch.setattr(bot.yt, "download", too_big)
    await dp.feed_update(bot, make_update("https://youtu.be/BZZk6qgpM8s"))
    replies = [f["text"] for m, f in world.tg_calls if m == "sendMessage"]
    assert "слишком большое" in replies[-1]
    assert "href" not in replies[-1]


async def test_youtube_blocked_message(world, make_bot, monkeypatch):
    from youtube import YouTubeBlocked

    bot, dp, _ = make_bot()

    async def blocked(url):
        raise YouTubeBlocked("Sign in to confirm you're not a bot")

    monkeypatch.setattr(bot.yt, "download", blocked)
    await dp.feed_update(bot, make_update("https://youtu.be/BZZk6qgpM8s"))
    replies = [f["text"] for m, f in world.tg_calls if m == "sendMessage"]
    assert "защиту от ботов" in replies[-1]
    assert world.methods()[-1] == "deleteMessage"
