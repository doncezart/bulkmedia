"""Tests for BulkMedia multi-site support (no network).

Run: python tests/test_bulkmedia.py  /  python -m pytest tests -q
"""
import os
import sys
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import ig_download as ig  # noqa: E402


def test_detect_platform():
    assert ig.detect_platform("https://www.instagram.com/p/AAA/") == "instagram"
    assert ig.detect_platform("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "youtube"
    assert ig.detect_platform("https://youtu.be/dQw4w9WgXcQ") == "youtube"
    assert ig.detect_platform("https://www.youtube.com/shorts/abc123XYZ_-") == "youtube"
    assert ig.detect_platform("https://www.tiktok.com/@u/video/1234567890123456789") == "tiktok"
    assert ig.detect_platform("https://example.com/x") == "generic"


def test_extract_media_id():
    assert ig.extract_media_id("https://www.instagram.com/p/ABC123/") == "ABC123"
    assert ig.extract_media_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert ig.extract_media_id("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert ig.extract_media_id("https://www.youtube.com/shorts/abc123XYZ_-") == "abc123XYZ_-"
    assert ig.extract_media_id("https://www.tiktok.com/@u/video/1234567890123456789") == "1234567890123456789"
    # generic: distinct URLs never collapse to the same id
    a = ig.extract_media_id("https://example.com/articles/hello-world")
    b = ig.extract_media_id("https://example.com/articles/other-thing")
    assert a != b and a != "unknown" and b != "unknown"


def test_shortcode_stays_instagram_only():
    assert ig.shortcode_from_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "unknown"


def test_export_v2_names_and_meta():
    data = {
        "app": "bulkmedia-collector", "flavor": "total", "version": 2,
        "platform": "mixed", "totalLinks": 2,
        "collections": {
            "1785": ["https://www.instagram.com/p/AAA/"],
            "yt1": ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"],
        },
        "collection_names": {"1785": "Japan trip"},
        "collection_meta": {
            "1785": {"name": "Japan trip", "platform": "instagram"},
            "yt1": {"name": "Lo-fi", "platform": "youtube"},
        },
    }
    e = ig.parse_collection_export(data, source="t")
    assert e["platform"] == "mixed"
    assert e["collection_names"]["1785"] == "Japan trip"
    assert e["collection_names"]["yt1"] == "Lo-fi"  # backfilled from meta
    assert e["collection_meta"]["yt1"]["platform"] == "youtube"
    assert e["collections"]["1785"] == ["https://www.instagram.com/p/AAA/"]


def test_export_v1_defaults():
    e = ig.parse_collection_export(
        {"app": "ig-bulk-collector", "collections": {"1": ["https://www.instagram.com/p/AAA/"]}},
        source="t")
    assert e["platform"] == "instagram"
    assert e["collection_names"] == {} and e["collection_meta"] == {}


def test_mp3_opts_has_postprocessor():
    opts = ig._ydl_opts(media_format="mp3")
    assert opts["format"] == "bestaudio/best"
    assert any(p.get("key") == "FFmpegExtractAudio" for p in opts.get("postprocessors", []))


def test_thumbnail_opts():
    opts = ig._ydl_opts(thumbnail_only=True)
    assert opts.get("writethumbnail") and opts.get("skip_download")


def test_template_platform_var():
    out = ig.build_outtmpl("{platform}_{shortcode}", "/tmp/x", 0, "youtube")
    assert out.startswith(os.path.join("/tmp/x", "youtube_"))


def test_non_instagram_skips_instaloader():
    seen = {}

    def fake_info(url, cookies_file, *args, **kwargs):
        seen["url"] = url
        return {"id": "dQw4w9WgXcQ", "title": "t", "uploader_id": "u",
                "formats": [], "extractor": "youtube"}

    def boom(*a, **k):
        raise AssertionError("instaloader must not run for youtube")

    with mock.patch.object(ig, "yt_extract_info", fake_info):
        with mock.patch.object(ig, "instaloader_download", boom):
            r = ig._download_url_once("https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                                     "/tmp", None, True)
    assert r["platform"] == "youtube" and r["media_id"] == "dQw4w9WgXcQ"
    assert r["shortcode"] == "dQw4w9WgXcQ" and r["status"] == "dry_run"


def test_expand_profile_url():
    info = {"_type": "playlist",
            "entries": [{"webpage_url": "https://www.youtube.com/watch?v=AAA111"},
                        {"webpage_url": "https://www.youtube.com/watch?v=BBB222"}]}
    fake = mock.MagicMock()
    fake.return_value.__enter__.return_value.extract_info.return_value = info
    with mock.patch.object(ig.yt_dlp, "YoutubeDL", fake):
        urls = ig.expand_profile_url("https://www.youtube.com/@ch/videos", None)
    assert urls == ["https://www.youtube.com/watch?v=AAA111",
                    "https://www.youtube.com/watch?v=BBB222"]


def test_detect_source_export_txt_log(tmp_path=None):
    import tempfile, json as _json
    d = tempfile.mkdtemp(prefix="bm_detect_")
    try:
        exp = os.path.join(d, "exp.json")
        with open(exp, "w", encoding="utf-8") as f:
            _json.dump({
                "app": "bulkmedia-collector", "flavor": "total", "version": 2,
                "platform": "mixed",
                "collections": {
                    "c1": ["https://www.instagram.com/p/AAA/",
                           "https://www.youtube.com/watch?v=dQw4w9WgXcQ"],
                },
                "collection_names": {"c1": "Mix"},
                "collection_meta": {"c1": {"name": "Mix", "platform": "instagram",
                                           "source_kind": "saved"}},
            }, f)
        info = ig.detect_source(exp)
        assert info["ok"] and info["kind"] == "export"
        assert info["suggested_mode"] == "single"  # one collection
        assert info["platforms"].get("instagram") == 1
        assert info["platforms"].get("youtube") == 1
        assert info["collections"][0]["source_kind"] == "saved"

        txt = os.path.join(d, "u.txt")
        with open(txt, "w", encoding="utf-8") as f:
            f.write("https://youtu.be/dQw4w9WgXcQ\n")
        tinfo = ig.detect_source(txt)
        assert tinfo["kind"] == "urllist" and tinfo["suggested_mode"] == "single"

        logp = os.path.join(d, "c1.json")
        ig.save_log({"items": [{"url": "https://youtu.be/dQw4w9WgXcQ",
                                "status": "ok"}]}, logp)
        linfo = ig.detect_source(logp)
        assert linfo["kind"] == "log" and linfo["suggested_mode"] == "new"
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)


def test_format_adv_normalize_and_opts():
    adv = ig.normalize_format_adv({"container": "mkv", "video_quality": "720p",
                                   "audio_quality": "320", "embed_thumbnail": True,
                                   "bogus": 1})
    assert adv == {"container": "mkv", "video_quality": "720p",
                   "audio_quality": "320", "embed_metadata": True,
                   "embed_thumbnail": True}
    assert ig.normalize_format_adv(None)["container"] == "mp4"
    opts = ig._ydl_opts(media_format="mp4", format_adv=adv)
    assert opts["merge_output_format"] == "mkv"
    assert "720" in opts["format"]
    assert any(p.get("key") == "EmbedThumbnail" for p in opts.get("postprocessors", []))
    mp3 = ig._ydl_opts(media_format="mp3", format_adv=adv)
    assert any(p.get("preferredquality") == "320" for p in mp3.get("postprocessors", []))


if __name__ == "__main__":
    tests = sorted((n, f) for n, f in globals().items()
                   if n.startswith("test_") and callable(f))
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("PASS", name)
        except Exception as e:  # noqa: BLE001
            failed += 1
            print("FAIL", name, "->", repr(e))
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    raise SystemExit(1 if failed else 0)
