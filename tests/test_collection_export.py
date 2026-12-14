"""Tests for the collection-export scheme (Multi / Single / New-posts modes).

Run either way:
    python -m pytest tests -q
    python tests/test_collection_export.py

No network access is required (downloads are monkeypatched).
"""

import json
import os
import shutil
import sys
import tempfile
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import ig_download as ig  # noqa: E402


def _write(path, data):
    with open(path, "w", encoding="utf-8") as f:
        if isinstance(data, str):
            f.write(data)
        else:
            json.dump(data, f)


def _export_file(tmp, collections, **extra):
    p = os.path.join(tmp, "export.json")
    payload = {"app": "ig-bulk-collector", "exportedAt": "2026-10-13T08:09:45.417Z",
               "flavor": "total", "totalLinks": sum(len(v) for v in collections.values()),
               "collections": collections}
    payload.update(extra)
    _write(p, payload)
    return p


# ─────────────────────────────────────────────────────────────────────────
# parsing: total flavor (the documented extension shape)
# ─────────────────────────────────────────────────────────────────────────

def test_parse_total_export():
    d = tempfile.mkdtemp(prefix="igdl_exp_")
    try:
        p = _export_file(d, {
            "123": ["https://www.instagram.com/reel/AAA/",
                    "https://www.instagram.com/reel/AAA/",  # dup -> one
                    "  ",  # empty -> dropped
                    "https://www.instagram.com/p/BBB/"],
            "uncategorized": ["https://www.instagram.com/reel/CCC/"],
        })
        e = ig.load_collection_export(p)
        assert e["flavor"] == "total"
        assert e["app"] == "ig-bulk-collector"
        assert e["collections"]["123"] == ["https://www.instagram.com/reel/AAA/",
                                           "https://www.instagram.com/p/BBB/"]
        assert e["collections"]["uncategorized"] == ["https://www.instagram.com/reel/CCC/"]
        assert ig.is_collection_export(p)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_parse_tolerates_single_and_new_shapes():
    d = tempfile.mkdtemp(prefix="igdl_exp2_")
    try:
        # single: collection + urls
        p1 = os.path.join(d, "s.json")
        _write(p1, {"collection": "mycoll", "urls": ["https://www.instagram.com/p/A/"]})
        e = ig.load_collection_export(p1)
        assert list(e["collections"]) == ["mycoll"]

        # new: bare list, caller supplies the target later
        p2 = os.path.join(d, "n.json")
        _write(p2, ["https://www.instagram.com/p/A/", "https://www.instagram.com/p/A/"])
        e = ig.load_collection_export(p2)
        assert e["collections"]["uncategorized"] == ["https://www.instagram.com/p/A/"]

        # new_posts key
        p3 = os.path.join(d, "w.json")
        _write(p3, {"new_posts": ["https://www.instagram.com/reel/Z/"]})
        assert ig.is_collection_export(p3)

        # one-key collections map == single flavor default
        p4 = os.path.join(d, "o.json")
        _write(p4, {"collections": {"only": ["https://www.instagram.com/p/Q/"]}})
        assert ig.load_collection_export(p4)["flavor"] == "single"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_parse_rejects_garbage():
    d = tempfile.mkdtemp(prefix="igdl_exp3_")
    try:
        p = os.path.join(d, "bad.json")
        _write(p, {"hello": "world"})
        try:
            ig.load_collection_export(p)
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")
        assert not ig.is_collection_export(p)
        assert not ig.is_collection_export(os.path.join(d, "nope.txt"))

        logp = os.path.join(d, "log.json")
        _write(logp, {"items": [{"url": "https://www.instagram.com/p/A/"}]})
        assert not ig.is_collection_export(logp)  # logs are not exports
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ─────────────────────────────────────────────────────────────────────────
# multi runner (download_url monkeypatched)
# ─────────────────────────────────────────────────────────────────────────

def _fake_ok(url, output_dir, cookies_file, dry_run, filename_template="{shortcode}",
             file_index=0, cookies_mode="fallback", *args, **kwargs):
    return {"url": url, "shortcode": ig.shortcode_from_url(url), "status": "ok",
            "used_cookies": False, "cookie_fallback": False, "author": "x"}


def test_run_download_multi_subset_and_logs():
    d = tempfile.mkdtemp(prefix="igdl_multi_")
    try:
        exp = _export_file(d, {
            "c1": ["https://www.instagram.com/p/AAA/", "https://www.instagram.com/p/BBB/"],
            "c2": ["https://www.instagram.com/reel/CCC/"],
            "empty": [],
        })
        events = []
        log_dir = os.path.join(d, "logs")
        os.makedirs(log_dir)
        with mock.patch.object(ig, "download_url", _fake_ok):
            summary = ig.run_download_multi(
                exp, log_dir=log_dir, output_base=os.path.join(d, "out"),
                progress_cb=events.append)
        assert summary["total_links"] == 3
        assert summary["ok"] == 3 and not summary["stopped"]
        assert set(summary["per_collection"]) == {"c1", "c2", "empty"}
        # one folder + one log per collection, entries tagged
        for cid in ("c1", "c2"):
            assert os.path.isdir(os.path.join(d, "out", cid))
            log = ig.load_log(os.path.join(log_dir, f"{cid}.json"))
            assert log["items"] and all(i["collection"] == cid for i in log["items"])
        kinds = [e["type"] for e in events]
        assert kinds[0] == "multi_start"
        assert "collection_done" in kinds and kinds[-1] == "done"
        assert "collection_empty" in kinds  # empty collection skipped cleanly

        # subset selection
        events2 = []
        with mock.patch.object(ig, "download_url", _fake_ok):
            s2 = ig.run_download_multi(
                exp, collections=["c2"], log_dir=os.path.join(d, "logs2"),
                output_base=os.path.join(d, "out2"), progress_cb=events2.append)
        assert s2["total_links"] == 1 and set(s2["per_collection"]) == {"c2"}

        # unknown collection -> clear error
        try:
            with mock.patch.object(ig, "download_url", _fake_ok):
                ig.run_download_multi(exp, collections=["nope"],
                                      output_base=os.path.join(d, "out3"))
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError for unknown collection")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_single_from_export_and_rename():
    d = tempfile.mkdtemp(prefix="igdl_single_exp_")
    try:
        exp = _export_file(d, {"c1": ["https://www.instagram.com/p/AAA/"]})
        with mock.patch.object(ig, "download_url", _fake_ok):
            s = ig.run_download(exp, "renamed", log_file=os.path.join(d, "r.json"),
                                output_base=os.path.join(d, "out"))
        assert s["ok"] == 1 and s["collection"] == "renamed"
        assert ig.load_log(os.path.join(d, "r.json"))["items"][0]["url"].endswith("/AAA/")

        multi = _export_file(d, {"a": ["https://www.instagram.com/p/AAA/"],
                                 "b": ["https://www.instagram.com/p/BBB/"]})
        try:
            with mock.patch.object(ig, "download_url", _fake_ok):
                ig.run_download(multi, "missing", output_base=os.path.join(d, "out"))
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError listing available collections")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_new_posts_skips_logged():
    d = tempfile.mkdtemp(prefix="igdl_new_")
    try:
        log_dir = os.path.join(d, "logs")
        os.makedirs(log_dir)
        ig.save_log({"items": [{"url": "https://www.instagram.com/p/OLD/",
                                "status": "ok"}]}, os.path.join(log_dir, "c1.json"))
        src = os.path.join(d, "urls.txt")
        with open(src, "w", encoding="utf-8") as f:
            f.write("https://www.instagram.com/p/OLD/\nhttps://www.instagram.com/p/FRESH/\n")
        seen = []
        events = []

        def fake(url, output_dir, cookies_file, dry_run, filename_template="{shortcode}",
                 file_index=0, cookies_mode="fallback", *args, **kwargs):
            seen.append(url)
            return dict(_fake_ok(url, output_dir, cookies_file, dry_run))

        with mock.patch.object(ig, "download_url", fake):
            s = ig.run_download_new(src, "incoming", log_dir=log_dir,
                                   output_base=os.path.join(d, "out"),
                                   progress_cb=events.append)
        assert seen == ["https://www.instagram.com/p/FRESH/"]
        assert s["ok"] == 1
        assert events[0]["type"] == "new_start" and events[0]["already_known"] == 1

        # nothing new -> zero summary, still done
        with mock.patch.object(ig, "download_url", fake):
            s2 = ig.run_download_new(src, "incoming", log_dir=log_dir,
                                    output_base=os.path.join(d, "out"))
        assert s2["ok"] == 0 and s2["processed"] == 0
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_flatten_and_known_urls():
    d = tempfile.mkdtemp(prefix="igdl_flat_")
    try:
        exp = _export_file(d, {"a": ["https://www.instagram.com/p/A/"],
                               "b": ["https://www.instagram.com/p/A/",
                                     "https://www.instagram.com/p/B/"]})
        flat = ig.resolve_source_urls_flat(exp)
        assert flat == ["https://www.instagram.com/p/A/", "https://www.instagram.com/p/B/"]
        assert ig.known_log_urls(os.path.join(d, "nonexistent")) == set()
    finally:
        shutil.rmtree(d, ignore_errors=True)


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
