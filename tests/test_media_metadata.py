"""Tests for the media-metadata, creators and cookies-scan features.

Run either way:
    python -m pytest tests -q
    python tests/test_media_metadata.py

No network access is required.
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


def test_filename_tags_catalogue_matches_engine():
    tokens = {t["token"] for t in ig.FILENAME_TAGS}
    # every offered tag must be resolvable by the template builder or yt-dlp
    mapping = dict(ig._TEMPLATE_TO_YTDLP)
    computed = {"{date}", "{platform}", "{index}", "{index:03d}", "{index:04d}"}
    for token in tokens:
        if token in computed:
            continue
        assert token in mapping, f"tag {token} has no yt-dlp mapping"


def test_offered_characters_survive_in_the_file_name(tmp_path):
    import yt_dlp
    info = {"id": "ABC123", "ext": "mp4", "channel": "some.creator", "title": "t"}
    for char in (*ig.FILENAME_SEPARATORS, "'", "$", "Ț", "🎬"):
        template = ig.validate_filename_template("{author}" + char + "{shortcode}")
        with yt_dlp.YoutubeDL({"outtmpl": ig.build_outtmpl(template, str(tmp_path)), "quiet": True}) as ydl:
            name = os.path.basename(ydl.prepare_filename(info))
        assert name == f"some.creator{char}ABC123.mp4"


def test_build_outtmpl_new_tokens():
    out = ig.build_outtmpl("{channel}_{like_count}_{resolution}", "/tmp/x", 0, "youtube")
    assert "%(channel)s" in out and "%(like_count)s" in out and "%(resolution)s" in out


def test_scan_and_find_cookies():
    d = tempfile.mkdtemp(prefix="bm_cookies_")
    try:
        open(os.path.join(d, "cookies.txt"), "w").write("# netscape\n")
        open(os.path.join(d, "site_cookies_222.txt"), "w").write("#x\n")
        open(os.path.join(d, "readme.txt"), "w").write("hi\n")
        found = [os.path.basename(p) for p in ig.scan_cookies(d)]
        assert found[0] == "cookies.txt"          # preferred name first
        assert "site_cookies_222.txt" in found
        assert "readme.txt" not in found
        assert os.path.basename(ig.find_cookies_file(d)) == "cookies.txt"
        assert ig.find_cookies_file(os.path.join(d, "nope")) is None
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_resolve_collection_names_without_cookies():
    res = ig.resolve_collection_names(None)
    assert res["ok"] is False and res["names"] == {} and res["error"]


def test_merge_creators_dedupes_and_keeps_author():
    merged = ig._merge_creators(
        [ig._creator("alice", "1", "author")],
        [ig._creator("alice", "1", "coauthor"), ig._creator("bob", "2", "coauthor")],
    )
    assert [c["username"] for c in merged] == ["alice", "bob"]
    assert merged[0]["role"] == "author" and merged[1]["role"] == "coauthor"


def test_creators_from_instagram_node_includes_all_coauthors():
    node = {
        "coauthor_producers": [
            {"username": "creator.one", "id": "1000000001", "full_name": "Creator One"},
            {"username": "coauthor.account", "id": "999"},
        ]
    }
    creators = ig._creators_from_ig_node(node)
    assert [c["username"] for c in creators] == ["creator.one", "coauthor.account"]
    assert all(c["role"] == "coauthor" for c in creators)
    assert creators[0]["id"] == "1000000001"


def test_collect_media_metadata_merges_sources_without_network():
    info = {"uploader_id": "creator.one", "channel_id": "1000000001",
            "uploader": "Creator One", "title": "Video by creator.one",
            "like_count": 10, "comment_count": 2, "duration": 15,
            "width": 1080, "height": 1920, "ext": "mp4", "extractor": "instagram",
            "webpage_url": "https://www.instagram.com/p/EXAMPLE0001/"}
    meta = ig.collect_media_metadata("https://www.instagram.com/p/EXAMPLE0001/",
                                     "instagram", info, want_instagram=False)
    assert meta["resolution"] == "1080x1920"
    assert meta["like_count"] == 10
    assert meta["creators"][0]["username"] == "creator.one"
    assert "yt-dlp" in meta["metadata_sources"]


def test_extract_embedded_json():
    html = 'x"coauthor_producers":[{"username":"a","id":"1"}],"like_count":5,'
    assert ig._extract_embedded_json(html, "coauthor_producers") == [{"username": "a", "id": "1"}]
    assert ig._extract_embedded_json(html, "like_count") == 5
    assert ig._extract_embedded_json(html, "missing") is None
    nested = '"owner":{"a":{"b":1},"c":2},"z":1'
    assert ig._extract_embedded_json(nested, "owner") == {"a": {"b": 1}, "c": 2}
    # a quote inside a string must not end the object early
    tricky = '"k":{"s":"a}b","n":2},"after":1'
    assert ig._extract_embedded_json(tricky, "k") == {"s": "a}b", "n": 2}


def test_creators_from_public():
    pub = {"coauthors": [{"username": "creator.two", "id": "1000000002",
                          "full_name": "Creator Two"}]}
    creators = ig._creators_from_public(pub)
    assert creators[0]["username"] == "creator.two"
    assert creators[0]["role"] == "coauthor"


def test_collect_metadata_anonymous_coauthor_detected():
    ig.reset_meta_state()
    info = {"uploader_id": "creator.one", "uploader": "Creator One",
            "channel_id": "1000000001", "extractor": "instagram"}
    public = {"found": True, "like_count": 29625, "comment_count": 81,
              "taken_at": 1791702696,
              "coauthors": [{"username": "creator.two", "id": "1000000002",
                             "full_name": "Creator Two"}]}
    with mock.patch.object(ig, "get_instagram_public", lambda sc, timeout=20: public):
        meta = ig.collect_media_metadata("https://www.instagram.com/p/EXAMPLE0001/",
                                         "instagram", info, want_instagram=True)
    assert meta["coauthor_check"] == "detected"
    assert meta["creator_count"] == 2
    assert {c["username"] for c in meta["creators"]} == {"creator.one", "creator.two"}
    assert meta["like_count"] == 29625          # filled from the public page
    assert "instagram-web" in meta["metadata_sources"]


def test_parse_captured_ig_node():
    payload = {"data": {"x": {"items": [
        {"code": "SC", "media_type": 2,
         "coauthor_producers": [{"username": "a"}]}]}}}
    sink = {"_ig_bodies": [json.dumps(payload).encode("utf-8")]}
    node = ig._parse_captured_ig_node(sink)
    assert node and node["code"] == "SC"
    assert ig._parse_captured_ig_node({}) is None


def test_ig_node_fields():
    node = {"media_type": 2, "like_count": 5, "comment_count": 1,
            "taken_at": 1791702696,
            "usertags": {"in": [{"user": {"username": "Tagged"}}]},
            "location": {"pk": 100, "name": "Melbourne, Australia"},
            "caption": {"text": "hi #moto @friend"},
            "clips_metadata": {"original_sound_info": {
                "original_audio_title": "Original audio",
                "ig_artist": {"username": "creator.one"}}}}
    m = ig._ig_node_fields(node)
    assert m["like_count"] == 5 and m["comment_count"] == 1
    assert m["tagged_users"] == ["tagged"]
    assert m["location"] == {"id": "100", "name": "Melbourne, Australia"}
    assert m["hashtags"] == ["moto"] and m["mentions"] == ["friend"]
    assert "Original audio" in m["music"]


def test_captured_node_needs_no_extra_request():
    """The yt-dlp payload gives co-authors for free: no network fallback runs."""
    ig.reset_meta_state()
    node = {"code": "SC", "media_type": 2,
            "coauthor_producers": [{"username": "co", "id": "9", "full_name": "Co"}],
            "like_count": 5, "comment_count": 1,
            "usertags": {"in": [{"user": {"username": "tagged"}}]},
            "location": {"pk": 1, "name": "Melbourne"}}
    info = {"uploader_id": "u", "uploader": "U", "extractor": "instagram"}

    def boom(*a, **k):
        raise AssertionError("no network should be used when a node is captured")

    with mock.patch.object(ig, "get_instagram_public", boom), \
            mock.patch.object(ig, "get_instagram_node", boom):
        meta = ig.collect_media_metadata("https://www.instagram.com/p/SC/", "instagram",
                                         info, want_instagram=True, ig_node=node)
    assert meta["coauthor_check"] == "detected"
    assert meta["creator_count"] == 2
    assert "yt-dlp-api" in meta["metadata_sources"]
    assert meta["location"] == {"id": "1", "name": "Melbourne"}
    assert "tagged" in meta["tagged_users"]


def test_coauthor_source_ytdlp_makes_no_fallback_call():
    ig.reset_meta_state()

    def boom(*a, **k):
        raise AssertionError("ytdlp source must not fall back to the network")

    info = {"uploader_id": "u", "extractor": "instagram"}
    with mock.patch.object(ig, "get_instagram_public", boom), \
            mock.patch.object(ig, "get_instagram_node", boom):
        # no captured node + source "ytdlp" -> nothing to look at, no request
        meta = ig.collect_media_metadata("https://www.instagram.com/p/NOCAP/",
                                         "instagram", info, want_instagram=True,
                                         coauthor_source="ytdlp")
    assert meta["coauthor_check"] is None
    assert ig.set_coauthor_source("ytdlp") == "ytdlp"
    assert ig.set_coauthor_source("bogus") == "auto"


def test_collect_metadata_anonymous_no_coauthor_and_unavailable():
    ig.reset_meta_state()
    info = {"uploader_id": "creator.one", "uploader": "Creator One",
            "channel_id": "1", "extractor": "instagram"}
    with mock.patch.object(ig, "get_instagram_public",
                           lambda sc, timeout=20: {"found": True, "coauthors": None}):
        meta = ig.collect_media_metadata("https://www.instagram.com/p/A/", "instagram",
                                         info, want_instagram=True)
    assert meta["coauthor_check"] == "none_found"
    assert meta["creator_count"] == 1

    # a login wall / age gate -> we cannot tell, but we say so explicitly
    with mock.patch.object(ig, "get_instagram_public", lambda sc, timeout=20: None):
        meta2 = ig.collect_media_metadata("https://www.instagram.com/p/B/", "instagram",
                                          info, want_instagram=True)
    assert meta2["coauthor_check"] == "unavailable"


def test_write_media_metadata_records_coauthor_check():
    d = tempfile.mkdtemp(prefix="bm_meta3_")
    try:
        log = {"items": [{"url": "u", "media_id": "SC", "platform": "instagram",
                          "status": "ok", "creators": [
                              {"username": "a", "id": "1", "role": "author"},
                              {"username": "b", "id": "2", "role": "coauthor"}],
                          "creator_count": 2, "coauthor_check": "detected"}]}
        logf = os.path.join(d, "c.json")
        ig.save_log(log, logf)
        path = ig.write_media_metadata(log, logf, "c", "C", "instagram")
        rec = json.load(open(path, encoding="utf-8"))["items"][0]
        assert rec["coauthor_check"] == "detected" and rec["creator_count"] == 2
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_write_media_metadata_and_combined():
    d = tempfile.mkdtemp(prefix="bm_meta_")
    try:
        log = {"items": [
            {"url": "u1", "media_id": "SC1", "platform": "instagram", "status": "ok",
             "author": "a", "username": "a", "caption": "hi #tag @b",
             "creators": [
                 {"username": "a", "id": "1", "role": "author", "full_name": None},
                 {"username": "b", "id": "2", "role": "coauthor", "full_name": None},
             ], "hashtags": ["tag"], "mentions": ["b"], "like_count": 5},
            {"url": "u2", "media_id": "SC2", "platform": "instagram", "status": "failed",
             "error_category": "private_or_restricted", "error_detail": "login required",
             "creators": []},
        ]}
        logf = os.path.join(d, "Japan.json")
        ig.save_log(log, logf)
        path = ig.write_media_metadata(log, logf, "coll1", "Japan 2026", "instagram")
        assert path.endswith("Japan.media.json")
        data = json.load(open(path, encoding="utf-8"))
        assert data["schema"].startswith("bulkmedia.media-metadata")
        assert data["collection_name"] == "Japan 2026"
        assert data["counts"] == {"total": 2, "ok": 1, "failed": 1,
                                  "dry_run": 0, "skipped": 0}
        assert len(data["items"][0]["creators"]) == 2
        assert data["items"][1]["error_category"] == "private_or_restricted"
        assert data["items"][1]["error_detail"] == "login required"

        combined = ig.write_combined_metadata(d, {"coll1": "Japan 2026"})
        assert combined.endswith("media_metadata.json")
        cdata = json.load(open(combined, encoding="utf-8"))
        assert len(cdata["items"]) == 2 and cdata["collection_names"]["coll1"] == "Japan 2026"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_media_metadata_not_listed_as_log():
    d = tempfile.mkdtemp(prefix="bm_meta2_")
    try:
        log = {"items": [{"url": "u1", "media_id": "SC1", "status": "ok"}]}
        logf = os.path.join(d, "c.json")
        ig.save_log(log, logf)
        ig.write_media_metadata(log, logf, "c", "C", "instagram")
        ig.update_manifest(logf)
        manifest = json.load(open(os.path.join(d, "bulkmedia_logs_manifest.json"),
                                  encoding="utf-8"))
        assert "c.json" in manifest["files"]
        assert not any(f.endswith(".media.json") for f in manifest["files"])
        assert "media_metadata.json" not in manifest["files"]
        info = ig.detect_source(os.path.join(d, "c.media.json"))
        assert info["kind"] == "media_meta"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_coauthor_source_select_and_get():
    assert ig.set_coauthor_source("cookies") == "cookies"
    assert ig.get_coauthor_source() == "cookies"
    assert ig.set_coauthor_source("nonsense") == "auto"   # invalid -> default
    assert ig.set_coauthor_source(None) == "auto"
    assert set(ig.COAUTHOR_SOURCES) == {"auto", "ytdlp", "cookies", "web", "off"}


def test_clear_coauthor_cache():
    d = tempfile.mkdtemp(prefix="bm_coauth_")
    try:
        ig.reset_meta_state()
        ig._enrich_set("SCX", {"creators": [], "coauthor_check": "none_found",
                               "source": "yt-dlp-api", "extra": {}})
        path = ig.save_coauthor_cache(d)
        assert path and os.path.exists(path)
        ig.reset_meta_state()
        assert ig.load_coauthor_cache(d) == 1
        assert ig.clear_coauthor_cache(d) is True
        assert not os.path.exists(path)
        assert ig.clear_coauthor_cache(d) is False   # nothing left to remove
    finally:
        ig.reset_meta_state()
        shutil.rmtree(d, ignore_errors=True)


def test_cookies_source_uses_node_and_never_web():
    ig.reset_meta_state()
    node = {"edge_media_to_caption": {"edges": [{"node": {"text": "hi #tag"}}]},
            "_likes": 7, "_comments": 2,
            "coauthor_producers": [{"username": "co", "id": "9"}]}

    def boom(*a, **k):
        raise AssertionError("cookies source must never hit the public page")

    with mock.patch.object(ig, "get_instagram_node", lambda sc, ck=None: node), \
            mock.patch.object(ig, "get_instagram_public", boom):
        meta = ig.collect_media_metadata(
            "https://www.instagram.com/p/SC/", "instagram",
            {"uploader_id": "u", "uploader": "U", "extractor": "instagram"},
            cookies_file="cookies.txt", want_instagram=True, coauthor_source="cookies")
    assert "instaloader" in meta["metadata_sources"]
    assert meta["like_count"] == 7
    assert meta["coauthor_check"] == "detected"
    assert {c["username"] for c in meta["creators"]} == {"u", "co"}


def test_off_source_skips_every_lookup():
    ig.reset_meta_state()

    def boom(*a, **k):
        raise AssertionError("source 'off' must not look anything up")

    with mock.patch.object(ig, "get_instagram_node", boom), \
            mock.patch.object(ig, "get_instagram_public", boom):
        meta = ig.collect_media_metadata(
            "https://www.instagram.com/p/OFF/", "instagram",
            {"uploader_id": "u", "extractor": "instagram"},
            want_instagram=True, coauthor_source="off")
    assert meta["coauthor_check"] is None
    assert meta["metadata_sources"] == ["yt-dlp"]


def test_capture_wins_over_cookies_in_auto():
    ig.reset_meta_state()
    node = {"code": "SC", "media_type": 2,
            "coauthor_producers": [{"username": "co", "id": "9"}]}

    def boom(*a, **k):
        raise AssertionError("capture should satisfy 'auto' with zero extra calls")

    with mock.patch.object(ig, "get_instagram_node", boom), \
            mock.patch.object(ig, "get_instagram_public", boom):
        meta = ig.collect_media_metadata(
            "https://www.instagram.com/p/SC/", "instagram",
            {"uploader_id": "u", "uploader": "U"},
            cookies_file="cookies.txt", want_instagram=True, ig_node=node)
    assert meta["coauthor_check"] == "detected"
    assert "yt-dlp-api" in meta["metadata_sources"]
    assert "instaloader" not in meta["metadata_sources"]


def test_unavailable_verdict_is_not_persisted():
    d = tempfile.mkdtemp(prefix="bm_unavail_")
    try:
        ig.reset_meta_state()
        ig._enrich_set("SCU", {"creators": [], "coauthor_check": "unavailable",
                               "source": None, "extra": {}})
        assert ig.save_coauthor_cache(d) is None       # nothing worth persisting
        assert not os.path.exists(os.path.join(d, "coauthor_cache.json"))
    finally:
        ig.reset_meta_state()
        shutil.rmtree(d, ignore_errors=True)


def test_sidecar_json_excludes_cache_file():
    assert ig._COAUTHOR_CACHE_FILE in ig.SIDECAR_JSON
    d = tempfile.mkdtemp(prefix="bm_side_")
    try:
        with open(os.path.join(d, "coauthor_cache.json"), "w") as f:
            f.write("{}")
        with open(os.path.join(d, "real.json"), "w") as f:
            f.write('{"items": []}')
        ig.update_manifest(os.path.join(d, "real.json"))
        manifest = json.load(open(os.path.join(d, "bulkmedia_logs_manifest.json"),
                                  encoding="utf-8"))
        assert "real.json" in manifest["files"]
        assert "coauthor_cache.json" not in manifest["files"]
        assert ig.known_log_urls(d) == set()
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
