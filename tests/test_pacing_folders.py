"""Request pacing, batched log writes and readable collection folders.

    python -m pytest tests -q

No network access (download_url is monkeypatched).
"""

import json
import os
import shutil
import sys
import tempfile
import threading
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import ig_download as ig  # noqa: E402


def _fake_ok(url, output_dir, *args, **kwargs):
    return {"url": url, "shortcode": ig.shortcode_from_url(url), "status": "ok",
            "used_cookies": False, "cookie_fallback": False, "author": "x"}


def _export(tmp, collections, names=None):
    p = os.path.join(tmp, "export.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"app": "bulkmedia-collector", "version": 2,
                   "collections": collections,
                   "collection_names": names or {}}, f)
    return p


def test_folder_name_sanitises_and_falls_back():
    assert ig.folder_name_for("123", "Japan 2026") == "Japan 2026"
    assert ig.folder_name_for("123", 'a/b:c*?') == "a b c"
    assert ig.folder_name_for("123", "   ") == "123"
    assert ig.folder_name_for("123", "CON") == "123"
    assert ig.folder_name_for("123", "trailing. ") == "trailing"
    assert ig.folder_name_for("123", None) == "123"


def test_folder_map_collisions_are_unique():
    m = ig.build_folder_map(["1", "2", "3"], {"1": "Food", "2": "food", "3": ""})
    assert m == {"1": "Food", "2": "food (2)", "3": "3"}


def test_normalize_pace():
    assert ig.normalize_pace(None) is None
    assert ig.normalize_pace("off") is None
    assert ig.normalize_pace("balanced") == (2.0, 5.0)
    assert ig.normalize_pace((1, 2)) == (1.0, 2.0)
    assert ig.normalize_pace((0, 0)) is None
    for bad in ("warp", (3, 1), (-1, 2)):
        try:
            ig.normalize_pace(bad)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {bad!r}")


def test_multi_named_folders_keep_id_logs():
    d = tempfile.mkdtemp(prefix="bm_named_")
    try:
        exp = _export(d, {"111": ["https://www.instagram.com/p/AAA/"],
                          "222": ["https://www.instagram.com/p/BBB/"]},
                      {"111": "Japan 2026"})
        logs = os.path.join(d, "logs")
        os.makedirs(logs)
        with mock.patch.object(ig, "download_url", _fake_ok):
            ig.run_download_multi(exp, log_dir=logs, output_base=os.path.join(d, "out"),
                                  folder_names={"222": "Recipes"})
        assert os.path.isdir(os.path.join(d, "out", "Japan 2026"))
        assert os.path.isdir(os.path.join(d, "out", "Recipes"))
        assert not os.path.isdir(os.path.join(d, "out", "111"))
        # logs stay keyed by id so New-posts / resume never change
        assert os.path.exists(os.path.join(logs, "111.json"))
        assert os.path.exists(os.path.join(logs, "222.json"))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_multi_default_folders_are_ids():
    d = tempfile.mkdtemp(prefix="bm_ids_")
    try:
        exp = _export(d, {"111": ["https://www.instagram.com/p/AAA/"]}, {"111": "Japan"})
        with mock.patch.object(ig, "download_url", _fake_ok):
            ig.run_download_multi(exp, log_dir=d, output_base=os.path.join(d, "out"))
        assert os.path.isdir(os.path.join(d, "out", "111"))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_pace_waits_between_urls_not_after_last():
    d = tempfile.mkdtemp(prefix="bm_pace_")
    try:
        urls = [f"https://www.instagram.com/p/C{i}/" for i in range(3)]
        waits = []
        with mock.patch.object(ig, "download_url", _fake_ok), \
                mock.patch.object(ig, "_pace_wait", lambda pace, ev=None: waits.append(pace)):
            ig._run_url_list(urls, "c", os.path.join(d, "c.json"), os.path.join(d, "out"),
                             pace="fast", write_media_json=False)
        assert waits == [(0.5, 1.5)] * 2
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_pace_wait_returns_early_on_stop():
    ev = threading.Event()
    ev.set()
    ig._pace_wait((30, 30), ev)  # would hang 30 s if the stop was ignored


def test_log_is_complete_after_batched_writes():
    d = tempfile.mkdtemp(prefix="bm_flush_")
    try:
        urls = [f"https://www.instagram.com/p/F{i}/" for i in range(23)]
        logf = os.path.join(d, "c.json")
        saves = []
        real_save = ig.save_log

        def counting_save(log, path):
            saves.append(len(log.get("items", [])))
            return real_save(log, path)

        with mock.patch.object(ig, "download_url", _fake_ok), \
                mock.patch.object(ig, "save_log", counting_save):
            ig._run_url_list(urls, "c", logf, os.path.join(d, "out"),
                             write_media_json=False)
        assert len(ig.load_log(logf)["items"]) == 23
        assert len(saves) < 23  # batched, not once per URL
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_stop_mid_run_still_flushes_log():
    d = tempfile.mkdtemp(prefix="bm_stop_")
    try:
        urls = [f"https://www.instagram.com/p/S{i}/" for i in range(5)]
        stop = threading.Event()
        calls = {"n": 0}

        def stop_after_two(url, *a, **k):
            calls["n"] += 1
            if calls["n"] == 2:
                stop.set()
            return _fake_ok(url, None)

        logf = os.path.join(d, "c.json")
        with mock.patch.object(ig, "download_url", stop_after_two):
            ig._run_url_list(urls, "c", logf, os.path.join(d, "out"),
                             stop_event=stop, write_media_json=False)
        assert len(ig.load_log(logf)["items"]) == 2
    finally:
        shutil.rmtree(d, ignore_errors=True)
