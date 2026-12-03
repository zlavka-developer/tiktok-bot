import pytest

import tiktok
from tiktok import TikTokError, extract_tiktok_url, parse_tikwm_response


@pytest.mark.parametrize(
    "text, expected",
    [
        ("https://vm.tiktok.com/ZMabc123/", "https://vm.tiktok.com/ZMabc123/"),
        ("глянь https://vt.tiktok.com/ZSxyz/ круто", "https://vt.tiktok.com/ZSxyz/"),
        (
            "https://www.tiktok.com/@user.name/video/7312345678901234567?is_from_webapp=1&sender_device=pc",
            "https://www.tiktok.com/@user.name/video/7312345678901234567?is_from_webapp=1&sender_device=pc",
        ),
        ("tiktok.com/@a/video/1.", "https://tiktok.com/@a/video/1"),
        ("https://m.tiktok.com/v/123.html", "https://m.tiktok.com/v/123.html"),
        ("https://youtube.com/watch?v=1", None),
        ("https://nottiktok.com.evil.org/x", None),
        ("", None),
        (None, None),
    ],
)
def test_extract_tiktok_url(text, expected):
    assert extract_tiktok_url(text) == expected


def test_parse_video_relative_urls():
    post = parse_tikwm_response(
        {
            "code": 0,
            "msg": "success",
            "data": {
                "play": "/video/media/play/123.mp4",
                "hdplay": "https://cdn.example/hd.mp4",
                "hd_size": 1000,
                "wmplay": "/video/media/wmplay/123.mp4",
                "title": " hello ",
                "duration": 15,
                "author": {"unique_id": "someone"},
            },
        }
    )
    assert post.video_url == tiktok.TIKWM_BASE + "/video/media/play/123.mp4"
    assert post.hd_video_url == "https://cdn.example/hd.mp4"
    assert post.author == "someone"
    assert post.title == "hello"
    assert post.duration == 15
    assert not post.is_slideshow


def test_parse_slideshow():
    post = parse_tikwm_response(
        {"code": 0, "data": {"images": ["https://a/1.jpg", "//a/2.jpg"], "music": "https://a/m.mp3"}}
    )
    assert post.is_slideshow
    assert post.images == ["https://a/1.jpg", "https://a/2.jpg"]
    assert post.music_url == "https://a/m.mp3"


@pytest.mark.parametrize(
    "payload",
    [
        {"code": -1, "msg": "Url parsing is failed!"},
        {"code": 0, "data": {}},
        {"code": 0, "data": None},
    ],
)
def test_parse_errors(payload):
    with pytest.raises(TikTokError):
        parse_tikwm_response(payload)
