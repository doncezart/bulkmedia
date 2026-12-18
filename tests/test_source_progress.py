"""What the Download screen shows before a run, and retrying chosen posts."""
import json
import os
import sys
from unittest import mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ig_download as ig  # noqa: E402


def post(code):
    return f"https://www.instagram.com/p/{code}/"


def entry(code, status="ok", **more):
    return {"url": post(code), "shortcode": code, "status": status, **more}


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def test_export_counts_match_what_a_run_would_do(tmp_path):
    picture = tmp_path / "A.jpg"
    picture.write_bytes(b"x")
    write(tmp_path / "1.json", {"items": [
        entry("A", saved_path=str(picture)),
        entry("B", saved_path=str(tmp_path / "gone.mp4")),
        entry("C", "failed", error_category="deleted_or_not_found"),
        entry("D", "failed", error_category="login_limit"),
        entry("E", "dry_run")]})
    export = write(tmp_path / "export.json", {"app": "bulkmedia-collector", "collections": {
        "1": [post(c) for c in "ABCDEF"], "2": [post("A")]}})
    got = ig.source_progress(export, str(tmp_path))
    assert got["1"] == {"total": 6, "saved": 2, "failed": 1, "new": 3,
                        "covers": [str(picture)], "left_out": 0, "next": ["D", "E", "F"]}
    assert got["2"]["new"] == 1  # the same post in another collection is its own job


def test_single_sources_use_their_log_name(tmp_path):
    write(tmp_path / "mine.json", {"items": [entry("A")]})
    links = tmp_path / "links.txt"
    links.write_text(post("A") + "\n" + post("B"))
    assert ig.source_progress(str(links), str(tmp_path), "mine")[""]["new"] == 1
    assert ig.source_progress(str(links), str(tmp_path), "other")[""]["new"] == 2
    export = write(tmp_path / "export.json", {"collections": {"1": [post("A")]}})
    assert ig.source_progress(export, str(tmp_path), "mine")["1"]["saved"] == 1


def test_a_log_is_compared_with_every_log(tmp_path):
    write(tmp_path / "one.json", {"items": [entry("A")]})
    write(tmp_path / "two.json", {"items": [entry("B", "failed", error_category="other_error")]})
    links = tmp_path / "links.txt"
    links.write_text("\n".join(post(c) for c in "ABC"))
    got = ig.source_progress(str(links), str(tmp_path), all_logs=True)[""]
    assert (got["saved"], got["failed"], got["new"]) == (1, 1, 1)


def test_retry_runs_only_the_chosen_posts_into_the_same_folder(tmp_path):
    pytest.importorskip("webview")
    import app
    out = tmp_path / "out"
    write(tmp_path / "1.json", {"items": [
        entry("A", saved_path=str(out / "Japan" / "A.mp4")),
        entry("B", "failed", error_category="private_or_restricted"),
        entry("C", "failed", error_category="deleted_or_not_found")]})
    seen = []

    def fake(url, output_dir, *args, **kwargs):
        seen.append((url, os.path.basename(output_dir)))
        return entry("B", saved_path=os.path.join(output_dir, "B.mp4"), platform="instagram")

    api = app.Api()
    app._EVENTS.clear()
    with mock.patch.object(app, "_data_dir", return_value=tmp_path), \
            mock.patch.object(ig, "download_url", fake):
        api.start_download({"mode": "retry", "posts": {"1": [post("B")]}, "pace": "off",
                            "output_base": str(out), "collect_metadata": False})
        api.worker.join(20)
    assert seen == [(post("B"), "Japan")]
    status = {i["shortcode"]: i["status"] for i in ig.load_log(str(tmp_path / "1.json"))["items"]}
    assert status == {"A": "ok", "B": "ok", "C": "failed"}
    done = [e for e in api.get_events() if e["type"] == "progress"]
    assert done[0]["saved_path"].endswith("B.mp4")


def test_only_web_pages_are_opened():
    pytest.importorskip("webview")
    import app
    with mock.patch("webbrowser.open", return_value=True) as opened:
        assert app.Api().open_link("https://www.instagram.com/p/A/")["ok"]
        for bad in ("file:///C:/x.exe", "javascript:1", "C:\\x.exe", "", None):
            assert not app.Api().open_link(bad)["ok"]
    assert opened.call_count == 1


def test_a_file_that_is_already_there_is_remembered(tmp_path):
    out = tmp_path / "out" / "mine"
    out.mkdir(parents=True)
    (out / "AAAAAAAAAAA.mp4").write_bytes(b"x")
    links = tmp_path / "links.txt"
    links.write_text(post("AAAAAAAAAAA"))
    with mock.patch.object(ig, "download_url", side_effect=AssertionError("no request needed")):
        ig.run_download(str(links), "mine", output_base=str(tmp_path / "out"), log_dir=str(tmp_path))
    got = ig.source_progress(str(links), str(tmp_path), "mine")[""]
    assert (got["saved"], got["new"], len(got["covers"])) == (1, 0, 1)


# -- previews and leaving posts out ------------------------------------------

JPEG = b"\xff\xd8\xff" + b"0" * 50


def preview(code, end="FFFFFFFF", host="scontent.cdninstagram.com"):
    return f"https://{host}/v/{code}.jpg?stp=x&oe={end}"


def test_preview_links_only_lead_to_instagrams_picture_servers():
    assert ig.preview_url_ok(preview("A"))
    assert ig.preview_url_ok(preview("A", host="instagram.fotp3-1.fna.fbcdn.net"))
    for bad in (preview("A", host="127.0.0.1"), preview("A", host="evilcdninstagram.com"),
                preview("A").replace("https", "http"), "file:///C:/secret.jpg", None, 5,
                preview("A", host="user@scontent.cdninstagram.com"),
                preview("A", host="scontent.cdninstagram.com:8080"), "https://["):
        assert not ig.preview_url_ok(bad), bad
    export = ig.parse_collection_export({
        "collections": {"1": [post("A")]},
        "previews": {"A": preview("A"), "../B": preview("B"), "C": "https://example.com/C.jpg"}})
    assert list(export["previews"]) == ["A"]
    assert ig.parse_collection_export({"collections": {"1": [post("A")]}, "previews": 5})["previews"] == {}


def test_previews_are_kept_and_not_fetched_twice(tmp_path):
    links = {c: preview(c) for c in "ABC"} | {"OLD": preview("OLD", end="5F000000")}
    asked, ready = [], {}

    def fetch(url, proxy=None):
        asked.append((url, proxy))
        return b"<html>" if "/C.jpg" in url else JPEG
    with mock.patch.object(ig, "_fetch_preview", fetch):
        first = ig.save_previews(links, str(tmp_path), "socks5://127.0.0.1:9", ready.update)
        again = ig.save_previews({"A": links["A"], "OLD": links["OLD"]}, str(tmp_path))
    assert first == {"saved": 2, "expired": 1, "failed": 1, "blocked": False}
    assert sorted(ready) == ["A", "B"] and open(ready["A"], "rb").read() == JPEG
    assert len(asked) == 3 and {p for _, p in asked} == {"socks5h://127.0.0.1:9"}
    assert again["saved"] == 0 and sorted(os.listdir(tmp_path)) == ["A.jpg", "B.jpg"]


def test_previews_stop_when_nothing_loads(tmp_path):
    asked = []

    def fetch(url, proxy=None):
        asked.append(url)
        raise OSError("no connection")
    with mock.patch.object(ig, "_fetch_preview", fetch):
        result = ig.save_previews({f"P{n}": preview(n) for n in range(200)}, str(tmp_path))
    assert result["blocked"] and len(asked) == 16


def test_posts_left_out_are_not_counted_or_downloaded(tmp_path):
    export = write(tmp_path / "export.json", {"collections": {
        "1": [post("A"), post("B"), post("C")], "2": [post("A"), post("D")]}})
    write(tmp_path / "1.json", {"items": [entry("C")]})
    out = {"1": [post("A"), post("C")]}
    state = ig.source_progress(export, str(tmp_path), leave_out=out)
    assert (state["1"]["new"], state["1"]["left_out"], state["1"]["saved"]) == (1, 1, 1)
    assert state["1"]["next"] == ["B"] and state["2"]["new"] == 2
    assert [(p[1], p[2]) for p in ig.source_posts(export, "1", str(tmp_path))] == [
        ("A", "new"), ("B", "new"), ("C", "saved")]

    seen = []

    def download(url, output_dir, *args, **kwargs):
        seen.append(url)
        return {**ig._result_base(url, ig.extract_media_id(url), "instagram"), "status": "ok"}
    with mock.patch.object(ig, "download_url", download):
        ig.run_download_multi(export, log_dir=str(tmp_path), cookies_mode="never",
                              output_base=str(tmp_path / "out"), collect_metadata=False, leave_out=out)
        assert seen == [post("B"), post("A"), post("D")]
        seen.clear()
        links = tmp_path / "links.txt"
        links.write_text("\n".join([post("X"), post("Y")]), encoding="utf-8")
        ig.run_download(str(links), "single", log_dir=str(tmp_path), cookies_mode="never",
                        output_base=str(tmp_path / "out"), collect_metadata=False, leave_out=[post("X")])
    assert seen == [post("Y")]
    # not in the log, so it can still be downloaded later
    assert ig.source_progress(export, str(tmp_path))["1"]["new"] == 1


def test_saved_posts_need_no_preview(tmp_path):
    kept = tmp_path / "A.jpg"
    kept.write_bytes(JPEG)
    export = write(tmp_path / "export.json", {
        "collections": {"1": [post("A"), post("B"), post("C")], "2": [post("D")]},
        "previews": {c: preview(c) for c in "ABCDX"}})
    write(tmp_path / "1.json", {"items": [entry("A", saved_path=str(kept)),
                                          entry("B", saved_path=str(tmp_path / "gone.jpg"))]})
    assert sorted(ig.needed_previews(export, str(tmp_path))) == ["B", "C", "D"]
