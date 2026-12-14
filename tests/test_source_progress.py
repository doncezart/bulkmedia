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
                        "covers": [str(picture)]}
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
