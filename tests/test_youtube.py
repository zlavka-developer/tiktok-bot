import shutil
import subprocess

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import youtube
from tiktok import FileTooLarge, extract_tiktok_url
from youtube import (
    YouTubeDownloader,
    candidate_formats,
    choose_format,
    extract_youtube_url,
    youtube_opts_from_env,
)

VID = "BZZk6qgpM8s"
WATCH = f"https://www.youtube.com/watch?v={VID}"


@pytest.mark.parametrize(
    "text, expected",
    [
        (f"https://youtube.com/shorts/{VID}?si=KvhlBonycpoxGLr-", WATCH),
        (f"глянь https://www.youtube.com/watch?v={VID}&list=PL123&t=42s", WATCH),
        (f"https://m.youtube.com/watch?feature=share&v={VID}", WATCH),
        (f"https://youtu.be/{VID}?t=10", WATCH),
        (f"youtube.com/shorts/{VID}", WATCH),
        (f"https://music.youtube.com/watch?v={VID}", WATCH),
        (f"https://www.youtube.com/live/{VID}", WATCH),
        ("https://www.youtube.com/@somechannel", None),
        ("https://www.youtube.com/playlist?list=PL123", None),
        (f"https://notyoutube.com/watch?v={VID}", None),
        (f"https://youtu.be/{VID}x", None),  # ID длиннее 11 символов
        ("https://vm.tiktok.com/ZMabc/", None),
        (None, None),
    ],
)
def test_extract_youtube_url(text, expected):
    assert extract_youtube_url(text) == expected


def test_tiktok_regex_rejects_lookalike_domains():
    assert extract_tiktok_url("https://eviltiktok.com/@a/video/1") is None
    assert extract_tiktok_url("https://vm.tiktok.com/ZMabc/") == "https://vm.tiktok.com/ZMabc/"


def fmt(fid, *, vcodec="none", acodec="none", ext="mp4", height=None, width=None, size=None,
        tbr=None, abr=None, protocol="https", approx=None):
    return {
        "format_id": fid, "vcodec": vcodec, "acodec": acodec, "ext": ext, "height": height,
        "width": width, "filesize": size, "filesize_approx": approx, "tbr": tbr, "abr": abr,
        "protocol": protocol,
    }


MB = 1024 * 1024
FORMATS = [
    fmt("140", acodec="mp4a.40.2", ext="m4a", size=2 * MB, abr=129),
    fmt("139", acodec="mp4a.40.5", ext="m4a", size=1 * MB, abr=48),
    fmt("251", acodec="opus", ext="webm", size=2 * MB, abr=130),
    fmt("18", vcodec="avc1.42001E", acodec="mp4a.40.2", height=360, size=8 * MB),
    fmt("137", vcodec="avc1.640028", height=1080, size=60 * MB),
    fmt("136", vcodec="avc1.4d401f", height=720, size=30 * MB),
    fmt("135", vcodec="avc1.4d401e", height=480, size=15 * MB),
    fmt("248", vcodec="vp9", ext="webm", height=1080, size=20 * MB),
    fmt("399", vcodec="av01.0.08M.08", height=1080, size=18 * MB),
    fmt("401", vcodec="avc1.640033", height=2160, size=5 * MB),  # больше 1080p — не берём
]


def test_choose_best_h264_that_fits():
    assert choose_format(FORMATS, 60, 50 * MB) == "136+140"


def test_choose_full_hd_when_it_fits():
    assert choose_format(FORMATS, 60, 100 * MB) == "137+140"


def test_choose_falls_back_to_progressive():
    assert choose_format(FORMATS, 60, 10 * MB) == "18"


def test_choose_nothing_fits():
    assert choose_format(FORMATS, 60, 5 * MB) is None


# Так YouTube отвечает клиенту web_embedded с сервера Railway (вертикальный Shorts):
# только HLS-потоки со звуком и формат 18, который на деле отдаёт 403.
EMBEDDED_SHORTS = [
    fmt("91", vcodec="avc1.4D400C", acodec="mp4a.40.5", width=144, height=256, approx=1.29 * MB, protocol="m3u8_native"),
    fmt("93", vcodec="avc1.4D401E", acodec="mp4a.40.2", width=360, height=640, approx=4.79 * MB, protocol="m3u8_native"),
    fmt("18", vcodec="avc1.42001E", acodec="mp4a.40.2", width=360, height=640, size=5.33 * MB),
    fmt("94", vcodec="avc1.4D401F", acodec="mp4a.40.2", width=480, height=854, approx=6.45 * MB, protocol="m3u8_native"),
    fmt("300", vcodec="avc1.4D4020", acodec="mp4a.40.2", width=720, height=1280, approx=27.06 * MB, protocol="m3u8_native"),
    fmt("301", vcodec="avc1.64002A", acodec="mp4a.40.2", width=1080, height=1920, approx=40.17 * MB, protocol="m3u8_native"),
]


def test_candidates_embedded_shorts():
    # 1080x1920 — это 1080p, а не "1920p": вертикальное видео не отбрасываем
    assert candidate_formats(EMBEDDED_SHORTS, 70, 50 * MB) == ["301", "300", "18"]


def test_candidates_embedded_shorts_small_limit():
    assert candidate_formats(EMBEDDED_SHORTS, 70, 30 * MB) == ["300", "94", "18"]


def test_candidates_prefer_dash_then_hls():
    formats = FORMATS + EMBEDDED_SHORTS[-1:]
    assert candidate_formats(formats, 60, 50 * MB) == ["136+140", "135+140", "301", "18"]


def test_choose_estimates_size_from_bitrate():
    formats = [
        fmt("140", acodec="mp4a", ext="m4a", tbr=128),
        fmt("137", vcodec="avc1", height=1080, tbr=4000),   # 4 Мбит/с * 600 с = 300 МБ
        fmt("134", vcodec="avc1", height=360, tbr=300),     # ~22 МБ
    ]
    assert choose_format(formats, 600, 50 * MB) == "134+140"


def test_opts_from_env(monkeypatch):
    monkeypatch.setenv("YOUTUBE_PROXY", "http://user:pass@proxy:8080")
    monkeypatch.setenv("YOUTUBE_PLAYER_CLIENT", "web_safari, mweb")
    monkeypatch.setenv("YOUTUBE_FORCE_IPV6", "1")
    monkeypatch.setenv("YOUTUBE_COOKIES", "# Netscape HTTP Cookie File\\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc")
    opts = youtube_opts_from_env()
    assert opts["proxy"] == "http://user:pass@proxy:8080"
    assert opts["extractor_args"] == {"youtube": {"player_client": ["web_safari", "mweb"]}}
    assert opts["source_address"] == "::"
    with open(opts["cookiefile"]) as f:
        assert f.read().splitlines() == [
            "# Netscape HTTP Cookie File",
            ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc",
        ]


def test_opts_from_env_defaults(monkeypatch):
    for name in ("YOUTUBE_PROXY", "YOUTUBE_COOKIES", "YOUTUBE_PLAYER_CLIENT", "YOUTUBE_FORCE_IPV6"):
        monkeypatch.delenv(name, raising=False)
    assert youtube_opts_from_env() == {
        "extractor_args": {"youtube": {"player_client": ["web_embedded", "mweb"]}}
    }


# ---------- настоящий yt-dlp + ffmpeg на локальных файлах ----------

@pytest.fixture(scope="module")
def media_files(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("нужен ffmpeg")
    d = tmp_path_factory.mktemp("media")
    video, audio = d / "v.mp4", d / "a.m4a"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=360x640:rate=25",
         "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(video)],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440",
         "-t", "2", "-c:a", "aac", "-vn", str(audio)],
        check=True,
    )
    return video, audio


async def test_download_merges_video_and_audio(media_files, monkeypatch):
    video, audio = media_files
    app = web.Application()
    async def serve_video(request):
        return web.FileResponse(video)

    async def serve_audio(request):
        return web.FileResponse(audio)

    async def forbidden(request):
        return web.Response(status=403)

    app.router.add_get("/v.mp4", serve_video)
    app.router.add_get("/a.m4a", serve_audio)
    app.router.add_get("/forbidden.mp4", forbidden)
    server = TestServer(app)
    await server.start_server()
    base = str(server.make_url("")).rstrip("/")

    fake_info = {
        "id": VID, "title": "Тестовое видео", "channel": "Канал", "duration": 2,
        "width": 360, "height": 640, "extractor": "youtube", "extractor_key": "Youtube",
        "webpage_url": WATCH,
        "formats": [
            {"format_id": "140", "url": f"{base}/a.m4a", "ext": "m4a", "vcodec": "none",
             "acodec": "mp4a.40.2", "abr": 128, "protocol": "http", "filesize": audio.stat().st_size},
            {"format_id": "134", "url": f"{base}/v.mp4", "ext": "mp4", "vcodec": "avc1.4d401e",
             "acodec": "none", "height": 640, "width": 360, "protocol": "http",
             "filesize": video.stat().st_size},
            # лучший по качеству, но отвечает 403 — бот должен перейти к следующему
            {"format_id": "137", "url": f"{base}/forbidden.mp4", "ext": "mp4", "vcodec": "avc1.640028",
             "acodec": "none", "height": 1920, "width": 1080, "protocol": "http", "filesize": 1000},
        ],
    }

    import yt_dlp

    def fake_extract_info(self, url, download=True, **kwargs):
        assert url == WATCH
        return self.process_ie_result(dict(fake_info), download=download)

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", fake_extract_info)
    try:
        result = await YouTubeDownloader(50 * MB).download(WATCH)
        assert result.title == "Тестовое видео"
        assert result.channel == "Канал"
        assert (result.width, result.height, result.duration) == (360, 640, 2)
        assert result.data[4:8] == b"ftyp"
        # faststart: moov-атом идёт до mdat
        assert result.data.find(b"moov") < result.data.find(b"mdat")
        out = video.parent / "out.mp4"
        out.write_bytes(result.data)
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(out)],
            capture_output=True, text=True, check=True,
        )
        assert sorted(probe.stdout.split()) == ["aac", "h264"]

        with pytest.raises(FileTooLarge):
            await YouTubeDownloader(1000).download(WATCH)
    finally:
        await server.close()


async def test_bot_check_raises_blocked(monkeypatch):
    import yt_dlp

    def blocked(self, url, download=True, **kwargs):
        raise yt_dlp.utils.DownloadError(
            "ERROR: [youtube] BZZk6qgpM8s: Sign in to confirm you’re not a bot."
        )

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", blocked)
    with pytest.raises(youtube.YouTubeBlocked):
        await YouTubeDownloader(50 * MB).download(WATCH)
