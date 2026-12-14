"""Regression tests for bugs found in the pre-1.0 review. No network access."""

import json
import os
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ig_download as ig  # noqa: E402

URLS = [f"https://www.instagram.com/p/AAA{i}/" for i in range(3)]


def _result(url, **extra):
    return {"url": url, "shortcode": ig.extract_media_id(url), "status": "ok", **extra}


def _list_file(folder, urls=URLS, encoding="utf-8"):
    path = os.path.join(folder, "in.txt")
    with open(path, "w", encoding=encoding) as f:
        f.write("\n".join(urls) + "\n")
    return path


def _run(fn, *args, download, **kwargs):
    """Run an engine entry point with download_url replaced; returns (summary, urls)."""
    calls = []

    def fake(url, output_dir, cookies, dry_run, *a, **k):
        calls.append(url)
        return download(url, dry_run)

    with mock.patch.object(ig, "download_url", fake):
        return fn(*args, **kwargs), calls


def _ok(url, dry_run):
    return _result(url, status="dry_run" if dry_run else "ok")


def _fail(category, detail=""):
    return lambda url, dry_run: _result(url, status="failed", error_category=category,
                                        error_detail=detail)


# ── what counts as done ──────────────────────────────────────────────────

def test_real_run_after_dry_run_downloads(tmp_path):
    src, kw = _list_file(tmp_path), dict(log_dir=str(tmp_path), output_base=str(tmp_path / "o"))
    _run(ig.run_download, src, "c", download=_ok, dry_run=True, **kw)
    summary, calls = _run(ig.run_download, src, "c", download=_ok, **kw)
    assert calls == URLS and summary["ok"] == 3


def test_summary_is_not_left_over_from_the_previous_run(tmp_path):
    src, kw = _list_file(tmp_path), dict(log_dir=str(tmp_path), output_base=str(tmp_path / "o"))
    _run(ig.run_download, src, "c", download=_ok, **kw)
    summary, calls = _run(ig.run_download, src, "c", download=_ok, **kw)
    assert calls == [] and summary["ok"] == 0 and summary["skipped_auto"] == 3


def test_new_posts_mode_can_retry_failed(tmp_path):
    src, kw = _list_file(tmp_path), dict(log_dir=str(tmp_path), output_base=str(tmp_path / "o"))
    _run(ig.run_download_new, src, "c", download=_fail("other_error"), **kw)
    _, calls = _run(ig.run_download_new, src, "c", download=_ok, **kw)
    assert calls == []
    _, calls = _run(ig.run_download_new, src, "c", download=_ok, retry_failed=True, **kw)
    assert calls == URLS


def test_leftovers_do_not_count_as_downloaded(tmp_path):
    for name in ("AAA0.mp4.part", "AAA0.mp4.ytdl", "AAA0.f137.mp4", "AAA0.fdash-1v.mp4",
                 "AAA0.temp.mp4", "AAA0.mp4.part-Frag3"):
        (tmp_path / name).write_bytes(b"")
    assert not ig.file_exists_on_disk(str(tmp_path), "AAA0")
    (tmp_path / "AAA0.mp4").write_bytes(b"")
    assert ig.file_exists_on_disk(str(tmp_path), "AAA0")


# ── throttling ───────────────────────────────────────────────────────────

def test_throttle_waits_grow_then_stop_the_whole_batch(tmp_path):
    export = {"collections": {c: [f"https://www.instagram.com/p/{c}{i}/" for i in range(5)]
                              for c in "xyz"}}
    waits = []
    with mock.patch.object(ig, "_wait_rate_limit", lambda n, **k: waits.append(n) or True):
        summary, calls = _run(ig.run_download_multi, export,
                              download=_fail("rate_limited", "HTTP Error 429"),
                              log_dir=str(tmp_path), output_base=str(tmp_path / "o"))
    assert waits == [1, 2, 3, 4]
    assert [ig._RATE_LIMIT_DELAYS[n - 1] for n in waits] == [30, 60, 120, 300]
    assert set(calls) == {"https://www.instagram.com/p/x0/"}
    assert summary["stopped"] and summary["aborted"] and summary["processed_collections"] == 1
    # the throttled post is picked up again by the next run
    _, calls = _run(ig.run_download_multi, export, download=_ok,
                    log_dir=str(tmp_path), output_base=str(tmp_path / "o"))
    assert calls[0] == "https://www.instagram.com/p/x0/" and len(calls) == 15


def test_private_posts_do_not_stop_a_run(tmp_path):
    """yt-dlp words private posts as "rate-limit reached or login required"."""
    urls = [f"https://www.instagram.com/p/P{i}/" for i in range(12)]
    detail = "Requested content is not available, rate-limit reached or login required"

    def download(url, dry_run):
        return _ok(url, dry_run) if url == urls[0] else _fail("rate_limited", detail)(url, dry_run)

    with mock.patch.object(ig, "_wait_rate_limit", side_effect=AssertionError("waited")), \
            mock.patch.object(ig, "_site_answers", return_value=True):
        summary, calls = _run(ig.run_download, _list_file(tmp_path, urls), "c", download=download,
                              log_dir=str(tmp_path), output_base=str(tmp_path / "o"))
    assert calls == urls and summary["failed"] == 11 and not summary["aborted"]


# ── files on disk ────────────────────────────────────────────────────────

def test_log_never_replaces_an_export(tmp_path):
    export = tmp_path / "saved.json"
    content = json.dumps({"collections": {"saved": URLS}})
    export.write_text(content, encoding="utf-8")
    for expected in (URLS, []):  # the second run finds its own log again
        _, calls = _run(ig.run_download, str(export), "saved", download=_ok,
                        log_dir=str(tmp_path), output_base=str(tmp_path / "o"))
        assert calls == expected
    assert export.read_text(encoding="utf-8") == content
    assert (tmp_path / "saved.log.json").exists()


def test_list_with_bom(tmp_path):
    assert ig.load_urls(_list_file(tmp_path, encoding="utf-8-sig")) == URLS


def test_template_always_keeps_the_id():
    assert ig.validate_filename_template("{author}") == "{author}_{shortcode}"
    assert ig.validate_filename_template("{media_id}") == "{media_id}"


def test_author_token_is_the_handle():
    info = {"id": "X", "ext": "mp4", "channel": "natgeo", "uploader_id": "787132"}
    tmpl = os.path.basename(ig.build_outtmpl("{author}_{shortcode}", "o", platform="instagram"))
    with ig.yt_dlp.YoutubeDL({"quiet": True}) as ydl:
        assert ydl.evaluate_outtmpl(tmpl, info) == "natgeo_X.mp4"


# ── cookies ──────────────────────────────────────────────────────────────

def _lookup_cookies(mode):
    seen = []
    with mock.patch.object(ig, "_download_url_once_impl",
                           lambda url, *a, **k: _result(url, platform="instagram")), \
            mock.patch.object(ig, "_fetch_instagram_node", lambda sc, c=None: seen.append(c)), \
            mock.patch.object(ig, "_fetch_instagram_public", lambda *a, **k: None):
        ig.reset_meta_state()
        ig.download_url(URLS[0], ".", "cookies.txt", False, cookies_mode=mode,
                        cookies_for_meta="cookies.txt")
        ig.reset_meta_state()
    return seen


def test_details_lookup_follows_the_cookie_mode():
    assert _lookup_cookies("never") == []
    assert _lookup_cookies("fallback") == []
    assert _lookup_cookies("always") == ["cookies.txt"]


def test_httponly_login_cookie_is_read(tmp_path):
    path = tmp_path / "cookies.txt"
    path.write_text("# Netscape HTTP Cookie File\n"
                    "#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tFAKE\n"
                    ".notinstagram.example\tTRUE\t/\tTRUE\t0\tother\tFAKE\n", encoding="utf-8")
    assert ig._netscape_cookie_header(str(path)) == "sessionid=FAKE"


def test_ytdlp_gets_a_copy_of_the_cookies(tmp_path):
    path = tmp_path / "cookies.txt"
    path.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    assert not isinstance(ig._ydl_opts(cookies_file=str(path))["cookiefile"], str)


# ── yt-dlp options and classification ────────────────────────────────────

def test_embedding_options_are_real():
    with mock.patch.object(ig, "ffmpeg_exe", return_value="ffmpeg"):
        opts = ig._ydl_opts(format_adv={"embed_metadata": True, "embed_thumbnail": True})
        assert [p["key"] for p in opts["postprocessors"]] == ["FFmpegMetadata", "EmbedThumbnail"]
        assert opts["writethumbnail"] is True
    with mock.patch.object(ig, "ffmpeg_exe", return_value=None):
        assert "postprocessors" not in ig._ydl_opts(format_adv={"embed_metadata": True})


def test_instagram_carousel_is_not_a_playlist():
    info = {"_type": "playlist", "extractor": "Instagram", "extractor_key": "Instagram",
            "entries": [{"id": "a"}, {"id": "b"}]}
    assert not ig.is_playlist_info(info)
    assert ig.is_playlist_info({**info, "extractor": "instagram:user",
                                "extractor_key": "InstagramUser"})
    assert ig.is_playlist_info({"_type": "playlist", "extractor": "youtube:tab", "entries": []})


class _FakeYDL:
    """Stands in for yt_dlp.YoutubeDL; `pages` maps URL -> info."""
    pages, created = {}, []

    def __init__(self, opts):
        self.opts = opts
        _FakeYDL.created.append(opts)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        return self.pages[url]


def test_profile_listing_is_flat_and_capped():
    root = "https://www.youtube.com/@ch"
    _FakeYDL.created = []
    _FakeYDL.pages = {
        root: {"entries": [{"url": root + "/videos"}, {"url": root + "/shorts"}]},
        root + "/videos": {"entries": [{"url": f"https://www.youtube.com/watch?v=V{i}"}
                                       for i in range(2)]},
        root + "/shorts": {"entries": [{"url": f"https://www.youtube.com/shorts/S{i}"}
                                       for i in range(5)]},
    }
    with mock.patch.object(ig.yt_dlp, "YoutubeDL", _FakeYDL):
        urls = ig.expand_profile_url(root, max_items=3)
    assert urls == ["https://www.youtube.com/watch?v=V0", "https://www.youtube.com/watch?v=V1",
                    "https://www.youtube.com/shorts/S0"]
    assert all(o["extract_flat"] and o["playlistend"] for o in _FakeYDL.created)


def test_video_is_extracted_once():
    calls = []

    class Once(_FakeYDL):
        def sanitize_info(self, info, remove_private_keys=False):
            return info

        def process_ie_result(self, info, download):
            calls.append(("info", info["id"]))

        def download(self, urls):
            calls.append(("url", urls))
            return 0

    with mock.patch.object(ig.yt_dlp, "YoutubeDL", Once):
        ig.yt_download("u", "t", None, info={"id": "X"})
    assert calls == [("info", "X")]


# ── app shell ────────────────────────────────────────────────────────────

def test_library_lists_logs_but_not_exports(tmp_path):
    try:
        import app
    except SystemExit:  # pywebview not installed
        return
    (tmp_path / "saved.json").write_text('{"collections": {}}', encoding="utf-8")
    (tmp_path / "run.json").write_text('{"items": []}', encoding="utf-8")
    (tmp_path / "broken.json").write_text('{', encoding="utf-8")
    with mock.patch.object(app, "_data_dir", return_value=tmp_path):
        assert app.Api().list_logs() == ["run.json"]


def test_open_path_refuses_programs_and_foreign_shares(tmp_path):
    try:
        import app
    except SystemExit:  # pywebview not installed
        return
    api = app.Api()
    program = tmp_path / "evil.exe"
    program.write_bytes(b"")
    with mock.patch.object(app.os, "startfile", create=True) as start, \
            mock.patch("subprocess.Popen") as popen:
        assert not api.open_path(str(program))["ok"]
        if os.name == "nt":
            assert not api.open_path(r"\\example.invalid\share\x.mp4")["ok"]
        assert not start.called and not popen.called
        video = tmp_path / "ok.mp4"
        video.write_bytes(b"")
        assert api.open_path(str(video))["ok"]


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
