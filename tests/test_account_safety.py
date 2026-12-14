"""The login is used as little as possible, and photos need one lookup."""
import http.server
import json
import os
import threading

import pytest
import yt_dlp
from yt_dlp.extractor.instagram import InstagramIE

import ig_download as ig

JPEG = b"\xff\xd8\xff\xe0" + b"photo" * 400
WALL = ("ERROR: [Instagram] X: The webpage request was redirected to the login page. "
        "You have exceeded the rate-limit for accessing posts anonymously")
GATED = ("ERROR: [Instagram] X: This content isn't available to everyone: It can't be "
         "seen by certain audiences.")


def url_of(n):
    return f"https://www.instagram.com/p/POST{n:03d}/"


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    monkeypatch.setattr(ig, "_pace_wait", lambda *a, **k: None)
    monkeypatch.setattr(ig, "_wait_rate_limit", lambda *a, **k: True)
    yield
    ig.set_proxy(None)
    ig.set_login_budget(None)


def run(tmp_path, count, answer, monkeypatch, **kw):
    """Run ``count`` posts; ``answer(url, cookies)`` is an error text or None."""
    calls, events = [], []

    def once(url, output_dir, cookies, *a, **k):
        calls.append((url, cookies))
        error = answer(url, cookies)
        r = {"url": url, "platform": "instagram", "shortcode": ig.extract_media_id(url),
             "media_id": ig.extract_media_id(url), "status": "failed" if error else "ok"}
        if error:
            r.update(error_detail=error, error_category=ig.classify_error(error, "instagram"))
        return r

    def site_answers(url, cookies=None):
        return answer(url, cookies) is None

    monkeypatch.setattr(ig, "_download_url_once", once)
    monkeypatch.setattr(ig, "_site_answers", site_answers)
    links = tmp_path / "links.txt"
    links.write_text("\n".join(url_of(n) for n in range(count)))
    summary = ig.run_download(str(links), "col", log_dir=str(tmp_path),
                              output_base=str(tmp_path / "out"),
                              progress_cb=events.append, **{"cookies": "c.txt", **kw})
    return summary, [c for c in calls if c[1]], events


# ── no silent switch to the account ──────────────────────────────────────

def test_block_does_not_move_the_run_to_the_account(tmp_path, monkeypatch):
    seen = []

    def blocked_after_five(url, cookies):
        seen.append(url)
        return None if cookies or len(seen) <= 5 else WALL

    summary, with_login, events = run(tmp_path, 500, blocked_after_five, monkeypatch)
    assert with_login == []
    assert summary["ok"] == 5 and summary["stop_reason"] == "throttled"
    abort = next(e for e in events if e["type"] == "rate_limit_abort")
    assert abort["anonymous_block"] is True
    log = json.loads((tmp_path / "col.json").read_text(encoding="utf-8"))
    assert not ig._is_settled(log["items"][-1])  # the next run tries it again


def test_block_from_the_first_post_uses_the_login_three_times_at_most(tmp_path, monkeypatch):
    summary, with_login, _ = run(
        tmp_path, 500, lambda url, cookies: None if cookies else WALL, monkeypatch)
    assert len(with_login) == ig.LoginGate.UNPROVEN
    assert summary["aborted"]


def test_private_post_still_uses_the_login(tmp_path, monkeypatch):
    def one_private(url, cookies):
        return WALL if url == url_of(3) and not cookies else None

    summary, with_login, _ = run(tmp_path, 8, one_private, monkeypatch)
    assert summary["ok"] == 8
    assert with_login == [(url_of(3), "c.txt")]


def test_login_downloads_are_not_used_as_the_comparison(tmp_path, monkeypatch):
    # Posts 0-9 are all age-gated, then the connection is blocked. None of them
    # ever loaded without login, so they prove nothing about the block.
    summary, with_login, _ = run(
        tmp_path, 10, lambda url, cookies: None if cookies else GATED, monkeypatch)
    assert summary["ok"] == 10 and len(with_login) == 10


# ── daily limit ──────────────────────────────────────────────────────────

def test_daily_limit_holds_across_runs_and_days(tmp_path, monkeypatch):
    def gated(url, cookies):
        return None if cookies else GATED

    summary, with_login, events = run(tmp_path, 10, gated, monkeypatch, login_limit=4)
    assert len(with_login) == 4 and summary["ok"] == 4 and summary["failed"] == 6
    assert [e["type"] for e in events].count("login_limit") == 1
    assert ig.LoginBudget(str(tmp_path)).used() == 4

    _, again, _ = run(tmp_path, 10, gated, monkeypatch, login_limit=4)
    assert again == []

    usage = tmp_path / ig._LOGIN_USAGE_FILE
    usage.write_text('{"date": "2020-01-01", "count": 4}')
    summary, next_day, _ = run(tmp_path, 10, gated, monkeypatch, login_limit=4)
    assert len(next_day) == 4  # without "retry failed"


def test_always_mode_stops_at_the_limit(tmp_path, monkeypatch):
    summary, with_login, _ = run(tmp_path, 10, lambda *a: None, monkeypatch,
                                 login_limit=4, cookies_mode="always")
    assert len(with_login) == 4
    assert summary["stop_reason"] == "login_limit" and summary["failed"] == 0


def test_zero_means_no_limit_but_still_counts(tmp_path, monkeypatch):
    _, with_login, _ = run(tmp_path, 60, lambda *a: None, monkeypatch,
                           login_limit=0, cookies_mode="always")
    assert len(with_login) == 60
    assert ig.LoginBudget(str(tmp_path)).used() == 60


def test_login_is_never_faster_than_gentle(tmp_path, monkeypatch):
    waits = []
    monkeypatch.setattr(ig, "_pace_wait", lambda pace, *a: waits.append(pace))
    run(tmp_path, 3, lambda url, cookies: GATED if url == url_of(0) and not cookies
        else None, monkeypatch, pace="fast")
    assert waits == [ig.PACE_PRESETS["gentle"], ig.PACE_PRESETS["fast"]]


def test_signed_in_detail_lookup_counts(tmp_path):
    ig.set_login_budget(ig.LoginBudget(str(tmp_path), 1))
    assert ig._may_use_login("instagram", "A")
    assert ig._may_use_login("instagram", "A")      # same post, counted once
    assert not ig._may_use_login("instagram", "B")
    assert ig._may_use_login("youtube", "C")
    assert ig._fetch_instagram_node("B", "c.txt") is None


# ── photos ───────────────────────────────────────────────────────────────

class _Server:
    """Serves images; also works as an HTTP proxy, and keeps what was asked."""

    def __init__(self, fail=()):
        self.asked = asked = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                ok = not any(f in self.path for f in fail)
                self.send_response(200 if ok else 500)
                self.send_header("Content-Length", str(len(JPEG) if ok else 0))
                self.end_headers()
                if ok:
                    self.wfile.write(JPEG)

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server(request):
    srv = _Server(getattr(request, "param", ()))
    yield srv
    srv.close()


def _media(base, name):
    return {"pk": "1", "media_type": 1, "image_versions2": {"candidates": [
        {"url": f"{base}/{name}-big.jpg", "width": 1080, "height": 1350},
        {"url": f"{base}/{name}-small.jpg", "width": 320, "height": 400}]}}


def _fake_post(monkeypatch, product):
    lookups = []

    def extract(self, url):
        lookups.append(url)
        info = self._extract_product(product, video_id="POST001", get_comments=False)
        if info.get("_type") != "playlist" and not info.get("formats"):
            self.raise_no_formats("There is no video in this post", expected=True)
        return {**info, "id": "POST001"}

    monkeypatch.setattr(InstagramIE, "_real_extract", extract)
    monkeypatch.setattr(InstagramIE, "_real_initialize", lambda self: None)
    monkeypatch.setattr(ig, "instaloader_download",
                        lambda *a, **k: pytest.fail("second lookup"))
    return lookups


USER = {"user": {"username": "maker", "full_name": "A Maker", "pk": "7"},
        "caption": {"text": "hello"}}


def test_photo_needs_one_lookup_and_follows_the_template(tmp_path, monkeypatch, server):
    lookups = _fake_post(monkeypatch, {**USER, **_media(server.base, "one")})
    r = ig.download_url(url_of(1), str(tmp_path), None, False, "{author}_{shortcode}",
                        collect_metadata=False)
    assert r["status"] == "ok", r["error_detail"]
    assert len(lookups) == 1
    assert server.asked == ["/one-big.jpg"]
    assert os.listdir(tmp_path) == ["maker_POST001.jpg"]
    assert (tmp_path / "maker_POST001.jpg").read_bytes() == JPEG


@pytest.mark.parametrize("order", [1, -1])
def test_full_picture_is_chosen_when_instagram_hides_the_sizes(
        tmp_path, monkeypatch, server, order):
    # What Instagram sends without a login: no width or height on any link.
    edits = ["dst-jpg_e35_tt6", "dst-jpg_e35_s480x480_tt6", "dst-jpg_e35_p1080x1080_tt6",
             "c0.135.1080.1080a_dst-jpg_e35_tt6", "c0.135.1080.1080a_dst-jpg_e35_s640x640_tt6"]
    links = [{"url": f"{server.base}/x.jpg?stp={e}"} for e in edits][::order]
    _fake_post(monkeypatch, {**USER, "pk": "1", "image_versions2": {"candidates": links}})
    r = ig.download_url(url_of(1), str(tmp_path), None, False, collect_metadata=False)
    assert r["status"] == "ok", r["error_detail"]
    assert server.asked == ["/x.jpg?stp=dst-jpg_e35_tt6"]


def test_photo_carousel_needs_one_lookup(tmp_path, monkeypatch, server):
    lookups = _fake_post(monkeypatch, {
        **USER, "pk": "1",
        "carousel_media": [_media(server.base, n) for n in ("a", "b", "c")]})
    r = ig.download_url(url_of(1), str(tmp_path), None, False, collect_metadata=False)
    assert r["status"] == "ok" and r["carousel_count"] == 3, r
    assert len(lookups) == 1
    assert sorted(os.listdir(tmp_path)) == [f"POST001_0{n}.jpg" for n in (1, 2, 3)]


@pytest.mark.parametrize("server", [("/b-",)], indirect=True)
def test_incomplete_carousel_is_failed_and_leaves_nothing(tmp_path, monkeypatch, server):
    _fake_post(monkeypatch, {
        **USER, "pk": "1",
        "carousel_media": [_media(server.base, n) for n in ("a", "b", "c")]})
    (tmp_path / "other.jpg").write_bytes(JPEG)
    r = ig.download_url(url_of(1), str(tmp_path), None, False, collect_metadata=False)
    assert r["status"] == "failed"
    assert os.listdir(tmp_path) == ["other.jpg"]


def test_mixed_carousel_keeps_videos_and_photos_in_order(tmp_path, monkeypatch, server):
    clip = {**_media(server.base, "v"), "media_type": 2,
            "video_versions": [{"url": f"{server.base}/v.mp4", "type": 101}]}
    lookups = _fake_post(monkeypatch, {
        **USER, "pk": "1", "carousel_media": [_media(server.base, "a"), clip]})
    r = ig.download_url(url_of(1), str(tmp_path), None, False, collect_metadata=False,
                        format_adv={"embed_metadata": False})
    assert r["status"] == "ok", r["error_detail"]
    assert len(lookups) == 1
    assert sorted(os.listdir(tmp_path)) == ["POST001_01.jpg", "POST001_02.mp4"]


def test_cover_only_takes_the_first_slide(tmp_path, monkeypatch, server):
    lookups = _fake_post(monkeypatch, {
        **USER, "pk": "1",
        "carousel_media": [_media(server.base, n) for n in ("a", "b")]})
    r = ig.download_url(url_of(1), str(tmp_path), None, False, thumbnail_only=True,
                        collect_metadata=False)
    assert r["status"] == "ok", r["error_detail"]
    assert len(lookups) == 1 and os.listdir(tmp_path) == ["POST001.jpg"]


def test_slide_count_comes_from_the_slides():
    node = {"media_type": 8, "carousel_media": [{}, {}, {}]}
    assert ig._ig_node_fields(node)["carousel_count"] == 3


# ── proxy ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("given, want", [
    ("", None), (None, None),
    ("10.0.0.1:8080", "http://10.0.0.1:8080"),
    ("socks5://u:p@host:1080", "socks5h://u:p@host:1080"),
    ("https://host:443", "https://host:443"),
])
def test_proxy_formats(given, want):
    assert ig.normalize_proxy(given) == want


@pytest.mark.parametrize("bad", ["host", "ftp://host:21", "http://host:port", "://", "a b"])
def test_bad_proxy_is_refused(bad):
    with pytest.raises(ValueError):
        ig.normalize_proxy(bad)


def test_proxy_is_used_without_login_only(tmp_path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n")
    ig.set_proxy("127.0.0.1:9")
    assert ig._ydl_opts()["proxy"] == "http://127.0.0.1:9"
    assert "proxy" not in ig._ydl_opts(cookies_file=str(cookies))


def test_photo_goes_through_the_proxy(tmp_path, monkeypatch, server):
    _fake_post(monkeypatch, {**USER, **_media("http://cdn.invalid", "one")})
    ig.set_proxy(server.base)
    r = ig.download_url(url_of(1), str(tmp_path), None, False, collect_metadata=False)
    assert r["status"] == "ok", r["error_detail"]
    assert server.asked == ["http://cdn.invalid/one-big.jpg"]


def test_backup_downloader_never_bypasses_the_proxy(tmp_path):
    ig.set_proxy("127.0.0.1:9")
    with pytest.raises(RuntimeError, match="does not support the proxy"):
        ig.instaloader_download(url_of(1), str(tmp_path))
    assert ig._fetch_instagram_node("POST001") is None


def test_dead_proxy_stops_before_the_first_post(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="proxy does not work"):
        run(tmp_path, 3, lambda *a: pytest.fail("a post was requested"), monkeypatch,
            proxy="127.0.0.1:9")


def test_proxy_that_dies_stops_the_run(tmp_path, monkeypatch):
    state = iter([None] + ["connection refused"] * 9)
    monkeypatch.setattr(ig, "check_proxy", lambda *a: next(state))
    summary, _, events = run(tmp_path, 50, lambda *a: "Unable to connect to proxy",
                             monkeypatch, proxy="127.0.0.1:9", cookies=None)
    assert summary["stop_reason"] == "proxy" and summary["processed"] == 0
    assert any(e["type"] == "proxy_failed" for e in events)


def test_proxy_password_stays_out_of_messages():
    ig.set_proxy("http://me:secret@127.0.0.1:9")
    assert "secret" not in ig._hide_proxy_password("no route to http://me:secret@127.0.0.1:9")
    assert "secret" not in (ig.check_proxy(3) or "")
