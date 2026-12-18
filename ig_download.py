#!/usr/bin/env python3
"""
ig_download.py — Download Instagram posts from a URL list using yt-dlp + instaloader.

Usage:
    python ig_download.py urls.txt art
    python ig_download.py urls.txt art --cookies cookies.txt
    python ig_download.py urls.txt art --dry-run
    python ig_download.py urls.txt art --retry-failed

    Multi Collection mode (userscript export):
    python ig_download.py export.json
    python ig_download.py export.json --collections 123,456
    python ig_download.py export.json 123          # single collection from export

    New-posts mode (only what is not logged yet):
    python ig_download.py export.json new_stuff --new-posts
    python ig_download.py urls.txt new_stuff --new-posts --log-dir logs

Rate-limit protection: a throttled URL is retried after 30s, 60s, 120s and 300s.
If the site still refuses, the whole run stops and the next run continues there.

Log deduplication: each URL has at most one entry — retries overwrite the previous
result rather than creating a second entry.

Caption: actual post caption is now stored alongside the synthetic title.

Cookie policy: by default cookies are NOT used for normal downloads. They are
sent only as a fallback when a post fails because it is age-restricted or
private. Override with --cookies-mode always|never.
"""

import argparse
import io
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import time
import urllib.parse
from datetime import datetime, timezone

from engine_setup import data_dir

try:
    import yt_dlp
except ImportError:
    sys.exit("yt-dlp is not installed.\nRun: pip install yt-dlp")

try:
    import instaloader
    _INSTALOADER_AVAILABLE = True
except ImportError:
    _INSTALOADER_AVAILABLE = False

def _impersonate_target():
    """Chrome TLS fingerprint for anonymous Instagram API access.

    Without it Instagram answers anonymous Python requests with
    empty/login-walled responses and every public post fails. Verified
    2026-10-14: bare yt-dlp fails, impersonated yt-dlp downloads fine.
    Returns None when curl_cffi (or the API) is unavailable — callers then
    run without impersonation instead of crashing.
    """
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget
        from_str = getattr(ImpersonateTarget, "from_str", None)
        if from_str is None:
            return None
        import curl_cffi  # noqa: F401 — the impersonation backend
        return from_str("chrome")
    except ImportError:
        return None


_IMPERSONATE = _impersonate_target()


# ---------------------------------------------------------------------------
# Platform layer (BulkMedia: instagram + youtube + tiktok + generic)
# ---------------------------------------------------------------------------
#
# Everything downstream keys off two helpers:
#   detect_platform(url) -> "instagram" | "youtube" | "tiktok" | "generic"
#   extract_media_id(url) -> stable per-post id (never "" ; "unknown" only when
#                            nothing URL-like can be salvaged).
# shortcode_from_url() stays Instagram-only for backward compat; the download
# core uses extract_media_id() so YouTube/TikTok no longer collapse to
# "unknown" (which poisoned disk-skip matching and logs).

_PLATFORMS = ("instagram", "youtube", "tiktok", "generic")

_YT_ID_RES = (
    re.compile(r"[?&]v=([A-Za-z0-9_-]{6,})"),
    re.compile(r"youtu\.be/([A-Za-z0-9_-]{6,})"),
    re.compile(r"/shorts/([A-Za-z0-9_-]{6,})"),
    re.compile(r"/embed/([A-Za-z0-9_-]{6,})"),
    re.compile(r"/live/([A-Za-z0-9_-]{6,})"),
)
_TIKTOK_VIDEO_RE = re.compile(r"/video/(\d{5,})")
_GENERIC_SEGMENT_RE = re.compile(r"([A-Za-z0-9_-]{3,})")


def detect_platform(url):
    """Domain-based platform guess. Never raises; defaults to generic."""
    u = (url or "").lower()
    if "instagram.com" in u:
        return "instagram"
    if "youtube.com" in u or "youtu.be" in u:
        return "youtube"
    if "tiktok.com" in u:
        return "tiktok"
    return "generic"


def extract_media_id(url):
    """Stable media id for any supported URL.

    Instagram -> post shortcode (same as shortcode_from_url, "unknown" when
    the URL is not a post). YouTube -> video id (v= / youtu.be / shorts /
    embed / live). TikTok -> numeric video id after /video/. Generic ->
    last plausible path segment, else a short hash (never "unknown" for two
    different URLs, so disk-skip matching cannot collide).
    """
    u = url or ""
    platform = detect_platform(u)
    if platform == "instagram":
        return shortcode_from_url(u)
    if platform == "youtube":
        for rx in _YT_ID_RES:
            m = rx.search(u)
            if m:
                return m.group(1)
    elif platform == "tiktok":
        m = _TIKTOK_VIDEO_RE.search(u)
        if m:
            return m.group(1)
    # Generic fallback: last plausible path segment.
    try:
        from urllib.parse import urlparse
        path = urlparse(u).path or ""
        segs = [s for s in path.split("/") if s and s != "@"]
        for seg in reversed(segs):
            seg = seg.split(".")[0]
            if _GENERIC_SEGMENT_RE.fullmatch(seg):
                # Skip pure route words like "watch", "video", "channel".
                if seg.lower() not in {"watch", "video", "videos", "channel",
                                       "c", "user", "@", "embed", "live"}:
                    return seg
    except Exception:
        pass
    if u.strip():
        import hashlib
        digest = hashlib.sha1(u.strip().encode("utf-8")).hexdigest()[:12]
        return f"url-{digest}"
    return "unknown"

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_RATE_LIMIT_DELAYS = [30, 60, 120, 300]
# "Login required" and parse errors can be a throttle or just that one post, so a
# few in a row are logged and skipped before they are treated as a throttle.
_UNCLEAR_THROTTLE_GRACE = 3

# Instagram sometimes answers a JSON endpoint with an HTML login/consent/challenge
# page (HTTP 200) when it is throttling. yt-dlp's _parse_json() then raises
# "Failed to parse JSON (caused by JSONDecodeError(...))". That is a transient
# throttle/login-wall rather than a broken post, so it is backed off and retried
# exactly like an explicit rate limit instead of being logged as a hard failure.
_TRANSIENT_ERROR_CATEGORIES = frozenset({"rate_limited", "parse_error"})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_ANSI_RE = re.compile(r'\x1b\[[0-9;]*[mGKHABCDFJsu]')

def strip_ansi(s):
    return _ANSI_RE.sub('', s or '').strip()


def load_urls(path):
    # utf-8-sig: Notepad and PowerShell often save lists with a BOM, which would
    # otherwise stick to the first URL.
    with open(path, encoding="utf-8-sig") as f:
        lines = [l.strip() for l in f]
    lines = [l for l in lines if l and not l.startswith("#")]
    seen = set()
    unique = []
    for url in lines:
        if url not in seen:
            seen.add(url)
            unique.append(url)
    return unique


# ---------------------------------------------------------------------------
# Collection-export input scheme (userscript JSON)
# ---------------------------------------------------------------------------
#
# Multi Collection mode reads the export produced by the userscript:
#   {
#     "app": "bulkmedia-collector",   # v1 alias "ig-bulk-collector" accepted
#     "exportedAt": "2026-10-13T08:09:45.417Z",
#     "flavor": "total",            # "total" (multi) | "single" | "new"
#     "version": 2,                 # optional; absent == v1
#     "platform": "mixed",          # instagram|youtube|tiktok|mixed (v2)
#     "totalLinks": 8449,
#     "collections": { "<id>": ["https://.../", ...] },
#     "collection_names": { "<id>": "Japan trip" },            # v2 display names
#     "collection_meta": { "<id>": {"name": ..., "platform": ...} }, # v2 sidecar
#     "previews": { "<shortcode>": "https://...jpg" }    # optional, expire in days
#   }
# Keys stay stable IDs (never renamed to human names — names collide and hold
# path-unsafe chars); names are display-only. "uncategorized" holds saves
# without a collection. Values are canonical post/video URLs (any platform).
# The same URL may appear in more than one collection — each (collection, url)
# pair is its own download task with its own output folder and log entry.
#
# The loader is deliberately tolerant so the "single" and "new" flavors keep
# working before their exact shape is frozen:
#   single: {"collections": {<one id>: [...]}}  (same shape, one key) or
#           {"collection": "<id>", "urls": [...]} / {"links": [...]}
#   new:    {"urls": [...]} / {"links": [...]} / {"new_posts"|"posts": [...]} or
#           a bare JSON list [...] — the caller supplies the target collection.
# URL lists may also hold log-style {"url": ...} dicts (e.g. re-feeding a
# download log as a source). Unknown extra keys are ignored. Within each
# collection URLs are stripped, empties dropped, de-duplicated in order.

EXPORT_FLAVORS = ("total", "single", "new")

# Accepted collector app ids (v1 -> v2 rename keeps old files working).
EXPORT_APPS = ("bulkmedia-collector", "ig-bulk-collector",
               "tiktok-bulk-collector", "yt-bulk-collector", "unknown")

_LIST_KEYS = ("urls", "links", "new_posts", "newPosts", "posts")


def _coerce_to_urls(seq):
    """Strings (or log-style {"url": ...} dicts) -> deduped URL list, order kept."""
    out = []
    for entry in seq or []:
        if isinstance(entry, str):
            url = entry.strip()
        elif isinstance(entry, dict) and isinstance(entry.get("url"), str):
            url = entry["url"].strip()
        else:
            continue
        if url:
            out.append(url)
    seen = set()
    unique = []
    for url in out:
        if url not in seen:
            seen.add(url)
            unique.append(url)
    return unique


def _coerce_collection_names(value, source):
    """Sidecar {id: display-name} map -> cleaned dict (tolerant, never raises)."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for key, name in value.items():
        cid = str(key).strip() or "uncategorized"
        if isinstance(name, str) and name.strip():
            out[cid] = name.strip()
    return out


def _coerce_collection_meta(value, source):
    """Sidecar {id: {name, platform, source_kind}} map -> cleaned dict (tolerant)."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for key, meta in value.items():
        cid = str(key).strip() or "uncategorized"
        if not isinstance(meta, dict):
            continue
        entry = {}
        name = meta.get("name")
        if isinstance(name, str) and name.strip():
            entry["name"] = name.strip()
        plat = meta.get("platform")
        if isinstance(plat, str) and plat.strip().lower() in _PLATFORMS:
            entry["platform"] = plat.strip().lower()
        elif isinstance(plat, str) and plat.strip():
            entry["platform"] = "generic"
        kind = meta.get("source_kind") or meta.get("sourceKind") or meta.get("kind")
        if isinstance(kind, str) and kind.strip():
            entry["source_kind"] = kind.strip().lower()[:32]
        if entry:
            out[cid] = entry
    return out


# An export is a file anyone can make, so its preview links are only followed to
# Instagram's own picture servers.
_PREVIEW_HOSTS = (".cdninstagram.com", ".fbcdn.net")
_PREVIEW_CODE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def preview_url_ok(url):
    if not isinstance(url, str):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        return (parts.scheme == "https" and parts.netloc == parts.hostname
                and parts.hostname.endswith(_PREVIEW_HOSTS))
    except (ValueError, TypeError, AttributeError):
        return False


def _export_extras(data):
    """Optional v2 sidecars: version/platform/names/meta (defaults for v1)."""
    version = data.get("version") if isinstance(data, dict) else None
    try:
        version = int(version) if version is not None else None
    except (TypeError, ValueError):
        version = None
    platform = (data.get("platform") if isinstance(data, dict) else None) or "instagram"
    if isinstance(platform, str):
        platform = platform.strip().lower() or "instagram"
    if platform not in (*_PLATFORMS, "mixed"):
        platform = "generic"
    names = _coerce_collection_names(
        data.get("collection_names") if isinstance(data, dict) else None, "<export>")
    meta = _coerce_collection_meta(
        data.get("collection_meta") if isinstance(data, dict) else None, "<export>")
    # Meta wins on conflict; backfill names from meta so callers read one map.
    for cid, m in meta.items():
        if m.get("name") and cid not in names:
            names[cid] = m["name"]
    previews = data.get("previews") if isinstance(data, dict) else None
    return {"version": version, "platform": platform,
            "collection_names": names, "collection_meta": meta,
            "previews": {str(code): url for code, url in previews.items()
                         if _PREVIEW_CODE.match(str(code)) and preview_url_ok(url)}
            if isinstance(previews, dict) else {}}


def parse_collection_export(data, source="<export>"):
    """Parse already-loaded JSON into a normalized export dict.

    Returns {"app", "exportedAt", "flavor", "totalLinks", "collections",
             "version", "platform", "collection_names", "collection_meta"}.
    Old callers reading only the first five keys keep working; v1 files
    simply yield empty names/meta and platform "instagram".
    Raises ValueError with a human-readable reason on unrecognized structure.
    """
    if isinstance(data, list):
        urls = _coerce_to_urls(data)
        if not urls:
            raise ValueError(f"Collection export {source} holds an empty URL list.")
        base = {"app": "unknown", "exportedAt": None, "flavor": "single",
                "totalLinks": len(urls), "collections": {"uncategorized": urls}}
        base.update(_export_extras(data if isinstance(data, dict) else {}))
        return base
    if not isinstance(data, dict):
        raise ValueError(
            f"Unrecognized collection export in {source}: expected an object "
            f"with 'collections' or a URL list.")
    cols = data.get("collections")
    if isinstance(cols, dict) and cols:
        normalized = {}
        for key, value in cols.items():
            cid = str(key).strip() or "uncategorized"
            if not isinstance(value, list):
                raise ValueError(
                    f"Collection export {source}: collection {cid!r} is not a list.")
            normalized[cid] = _coerce_to_urls(value)
        flavor = data.get("flavor") or ("single" if len(normalized) == 1 else "total")
        actual = sum(len(v) for v in normalized.values())
        base = {"app": data.get("app", "unknown"), "exportedAt": data.get("exportedAt"),
                "flavor": flavor, "totalLinks": data.get("totalLinks", actual),
                "collections": normalized}
        base.update(_export_extras(data))
        return base
    for key in _LIST_KEYS:
        if isinstance(data.get(key), list):
            urls = _coerce_to_urls(data[key])
            coll = (data.get("collection") or data.get("collection_id")
                    or data.get("name") or "uncategorized")
            flavor = "new" if key in ("new_posts", "newPosts", "posts") else "single"
            base = {"app": data.get("app", "unknown"), "exportedAt": data.get("exportedAt"),
                    "flavor": data.get("flavor", flavor),
                    "totalLinks": data.get("totalLinks", len(urls)),
                    "collections": {str(coll).strip() or "uncategorized": urls}}
            base.update(_export_extras(data))
            return base
    if isinstance(data.get("items"), list):
        raise ValueError(
            f"{source} looks like a download log ('items'), not a collection "
            f"export. Use New-posts mode to re-feed a log, or pick the export file.")
    raise ValueError(
        f"Unrecognized collection export in {source}: expected a 'collections' "
        f"map or a URL list ({', '.join(_LIST_KEYS)}).")


def load_collection_export(path):
    """Load + normalize a collection-export JSON file (see parse_collection_export)."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"Not a valid collection export: {path} ({e})") from e
    return parse_collection_export(data, source=path)


def is_collection_export(path):
    """True when path is JSON parsing as a collection export (any flavor)."""
    if not (isinstance(path, (str, os.PathLike))
            and str(path).lower().endswith(".json")):
        return False
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        parse_collection_export(data, source=path)
        return True
    except (OSError, ValueError):
        return False


def _platform_breakdown(urls, sample=200):
    """{platform: count} over a URL sample (for auto-detect badges)."""
    counts = {}
    for u in (urls or [])[:sample]:
        p = detect_platform(u if isinstance(u, str) else (u.get("url") if isinstance(u, dict) else ""))
        counts[p] = counts.get(p, 0) + 1
    return counts


def detect_source(path):
    """Auto-detect what a dropped/opened file is (for the guided UI).

    Returns a JSON-safe dict with kind/flavor/platform info and per-collection
    counts only (never full URL lists):
      export  -> {kind, app, flavor, version, platform, platforms, totalLinks,
                  actual_total, exportedAt, collections:[{id,name,platform,
                  source_kind,count}], suggested_mode}
      urllist -> {kind:"urllist", totalLinks, platforms, suggested_mode:"single"}
      log     -> {kind:"log", totalLinks, platforms, suggested_mode:"new"}
    Raises ValueError when the file is not a recognized source.
    """
    if not os.path.exists(str(path)):
        raise ValueError(f"File not found: {path}")
    if is_collection_export(path):
        export = load_collection_export(path)
        names = export.get("collection_names") or {}
        meta = export.get("collection_meta") or {}
        cols = []
        platforms = {}
        for cid, urls in export["collections"].items():
            m = meta.get(cid, {}) if isinstance(meta.get(cid), dict) else {}
            for _u in urls:
                _p = detect_platform(_u)
                platforms[_p] = platforms.get(_p, 0) + 1
            # Collection badge: explicit meta platform wins, else majority.
            counts = {}
            for _u in urls:
                _p = detect_platform(_u)
                counts[_p] = counts.get(_p, 0) + 1
            plat = (m.get("platform")
                    or (max(counts, key=counts.get) if counts else "instagram"))
            cols.append({"id": cid, "count": len(urls),
                         "name": names.get(cid) or m.get("name") or cid,
                         "platform": plat,
                         "source_kind": m.get("source_kind") or ""})
        cols.sort(key=lambda c: -c["count"])
        actual = sum(c["count"] for c in cols)
        if actual == 0:
            raise ValueError(f"No links found in {path} — every collection is empty.")
        n = len(cols)
        if n > 1:
            suggested = "multi"
        elif export.get("flavor") == "new":
            suggested = "new"
        else:
            suggested = "single"
        return {"ok": True, "kind": "export", "path": str(path),
                "app": export.get("app"), "flavor": export.get("flavor"),
                "version": export.get("version"),
                "platform": export.get("platform", "instagram"),
                "platforms": platforms, "totalLinks": export.get("totalLinks", actual),
                "actual_total": actual, "exportedAt": export.get("exportedAt"),
                "collections": cols, "suggested_mode": suggested,
                "previews": len(export["previews"])}
    if str(path).lower().endswith(".json"):
        try:
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            raise ValueError(f"Not a valid JSON source: {path} ({e})") from e
        if isinstance(data, dict) and isinstance(data.get("schema"), str) \
                and data["schema"].startswith("bulkmedia.media-metadata"):
            items = data.get("items") or []
            counts = data.get("counts") or {}
            return {"ok": True, "kind": "media_meta", "path": str(path),
                    "totalLinks": int(counts.get("total") or len(items)),
                    "platforms": {}, "counts": counts,
                    "collections_count": len(data.get("collections") or
                                            {i.get("collection") for i in items
                                             if i.get("collection")}),
                    "suggested_mode": "new"}
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            urls = _coerce_to_urls(data["items"])
            if not urls:
                raise ValueError(f"No links found in {path} — the log holds no URLs.")
            return {"ok": True, "kind": "log", "path": str(path),
                    "totalLinks": len(urls), "platforms": _platform_breakdown(urls),
                    "suggested_mode": "new"}
        raise ValueError(
            f"Unrecognized JSON in {path}: expected a collection export "
            f"or a download log.")
    urls = load_urls(path)
    if not urls:
        raise ValueError(f"No URLs found in {path}")
    return {"ok": True, "kind": "urllist", "path": str(path),
            "totalLinks": len(urls), "platforms": _platform_breakdown(urls),
            "suggested_mode": "single"}


def resolve_source_urls_flat(path):
    """Every URL in a source file, flattened across collections, deduped in order.

    Accepts .txt lists, any export flavor, and download logs ({items:[{url}]}).
    Used by New-posts mode, where the target collection is the output folder
    rather than a key to select.
    """
    if is_collection_export(path):
        export = load_collection_export(path)
        flat = []
        for urls in export["collections"].values():
            flat.extend(urls)
        return _coerce_to_urls(flat)
    if str(path).lower().endswith(".json"):
        try:
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            raise ValueError(f"Not a valid JSON source: {path} ({e})") from e
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            urls = _coerce_to_urls(data["items"])
            if not urls:
                raise ValueError(f"No URLs found in {path}")
            return urls
        raise ValueError(
            f"Unrecognized JSON source in {path}: expected a collection "
            f"export or a download log.")
    return load_urls(path)


# Name of the persisted co-author verdict cache (see the Instagram enrichment
# section). Defined here so the log helpers below can treat it as a sidecar.
_COAUTHOR_CACHE_FILE = "coauthor_cache.json"
# Today's number of Instagram posts fetched with the login (see LoginBudget).
_LOGIN_USAGE_FILE = "login_usage.json"

# JSON files that live beside the logs but are not download logs themselves.
SIDECAR_JSON = (
    "ig_logs_manifest.json",
    "bulkmedia_logs_manifest.json",
    "media_metadata.json",
    _COAUTHOR_CACHE_FILE,
    _LOGIN_USAGE_FILE,
)


def known_log_urls(log_dir, include_failed=True):
    """URLs already recorded in a log folder (for New-posts skip).

    Dry runs and throttled attempts never count: nothing was downloaded and the
    post itself is fine. Pass ``include_failed=False`` to leave out every failed
    post as well, so "retry failed" can pick them up again.
    """
    known = set()
    if not log_dir or not os.path.isdir(log_dir):
        return known
    for fname in os.listdir(log_dir):
        if (not fname.endswith(".json") or fname in SIDECAR_JSON
                or fname.endswith(".media.json") or ".corrupt-" in fname):
            continue
        try:
            log = load_log(os.path.join(log_dir, fname))
        except LogCorruptedError:
            continue
        for item in log.get("items", []):
            url = item.get("url") if isinstance(item, dict) else None
            if url and (item.get("status") == "ok"
                        or (include_failed and _is_settled(item))):
                known.add(url)
    return known


_COVER_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".webm", ".mov", ".m4v")


def post_state(item):
    """'new', 'saved' or 'failed': what a normal run makes of this log entry."""
    if item and item.get("status") == "ok":
        return "saved"
    return "failed" if item and _is_settled(item) else "new"


def _link_progress(urls, log_file, leave_out=()):
    """What a normal run over these links would still do, according to the log.

    leave_out: links the user does not want. They are not new and not failed.
    """
    try:
        items = {i.get("url"): i for i in load_log(log_file)["items"]
                 if isinstance(i, dict)}
    except (LogCorruptedError, OSError):
        items = {}
    states = {u: post_state(items.get(u)) for u in urls}
    saved = [items[u] for u in urls if states[u] == "saved"]
    left = {u for u in set(leave_out).intersection(urls) if states[u] != "saved"}
    fresh = [u for u in urls if states[u] == "new" and u not in left]
    failed = sum(1 for u in urls if states[u] == "failed" and u not in left)
    covers = []
    for item in sorted(saved, key=lambda i: str(i.get("timestamp") or ""), reverse=True):
        path = item.get("saved_path") or ""
        if path.lower().endswith(_COVER_EXTS) and os.path.isfile(path):
            covers.append(path)
            if len(covers) == 3:
                break
    return {"total": len(urls), "saved": len(saved), "failed": failed,
            "new": len(fresh), "left_out": len(left), "covers": covers,
            "next": [extract_media_id(u) for u in fresh[:3]]}


def source_progress(path, log_dir=".", log_name=None, all_logs=False, leave_out=None):
    """New, saved and failed posts of a source, per collection.

    log_name: the log of a link list or of an export with one collection. Exports
    with several use the collection ids, like run_download_multi.
    all_logs: compare with every log instead, like run_download_new.
    leave_out: {collection id: links the user does not want}.
    """
    leave_out = leave_out or {}
    if all_logs:
        urls = resolve_source_urls_flat(path)
        known, saved = known_log_urls(log_dir), known_log_urls(log_dir, include_failed=False)
        new = sum(1 for u in urls if u not in known)
        done = sum(1 for u in urls if u in saved)
        return {"": {"total": len(urls), "saved": done, "new": new,
                     "failed": len(urls) - new - done, "covers": []}}
    if not is_collection_export(path):
        return {"": _link_progress(load_urls(path), default_log_path(log_dir, log_name))}
    cols = load_collection_export(path)["collections"]
    return {cid: _link_progress(urls, default_log_path(
                log_dir, log_name if len(cols) == 1 and log_name else cid),
                leave_out.get(cid) or ())
            for cid, urls in cols.items()}


def source_posts(path, collection, log_dir=".", log_name=None):
    """[[link, shortcode, 'new' | 'saved' | 'failed', saved file]] of one collection."""
    cols = load_collection_export(path)["collections"]
    log_file = default_log_path(log_dir, log_name if len(cols) == 1 and log_name else collection)
    try:
        items = {i.get("url"): i for i in load_log(log_file)["items"] if isinstance(i, dict)}
    except (LogCorruptedError, OSError):
        items = {}
    return [[u, extract_media_id(u), post_state(items.get(u)),
             (items.get(u) or {}).get("saved_path")] for u in cols[collection]]


def needed_previews(path, log_dir=".", log_name=None):
    """The preview links of an export, without the posts that are already saved."""
    export = load_collection_export(path)
    if not export["previews"]:
        return {}
    needed = {code for cid in export["collections"]
              for _, code, state, saved in source_posts(path, cid, log_dir, log_name)
              if state != "saved" or not (saved and os.path.isfile(saved))}
    return {code: url for code, url in export["previews"].items() if code in needed}


def preview_file(folder, code):
    return os.path.join(folder, code + ".jpg")


def _preview_expired(url):
    end = re.search(r"[?&]oe=([0-9A-Fa-f]{6,12})(?:&|$)", url)
    return bool(end) and int(end.group(1), 16) < time.time()


_PREVIEW_MAX = 2 * 1024 * 1024


def _fetch_preview(url, proxy=None):
    """The picture behind a preview link, without any login."""
    from curl_cffi import requests as creq
    resp = creq.get(url, impersonate="chrome", timeout=20, proxy=proxy,
                    allow_redirects=False)
    if resp.status_code != 200:
        raise ValueError(f"HTTP {resp.status_code}")
    return resp.content


def save_previews(previews, folder, proxy=None, on_ready=None, stop_event=None):
    """Keep the pictures of an export before their links expire.

    Returns {"saved", "expired", "failed", "blocked"}. blocked: several in a row
    did not load, so the rest was not tried. on_ready({code: file}) is called as
    they arrive, from this thread.
    """
    from concurrent.futures import ThreadPoolExecutor
    os.makedirs(folder, exist_ok=True)
    proxy = normalize_proxy(proxy)
    result = {"saved": 0, "expired": 0, "failed": 0, "blocked": False}
    todo = []
    for code, url in previews.items():
        if not _PREVIEW_CODE.match(code) or not preview_url_ok(url):
            continue
        if os.path.isfile(preview_file(folder, code)):
            continue
        if _preview_expired(url):
            result["expired"] += 1
        else:
            todo.append((code, url))

    def fetch(job):
        code, url = job
        if stop_event is not None and stop_event.is_set():
            return code, None
        try:
            data = _fetch_preview(url, proxy)
            if len(data) > _PREVIEW_MAX or not data.startswith((b"\xff\xd8\xff", b"RIFF", b"\x89PNG")):
                return code, None
            target = preview_file(folder, code)
            part = target + ".part"
            with open(part, "wb") as f:
                f.write(data)
            os.replace(part, target)
            return code, target
        except Exception:
            return code, None

    in_a_row = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        for at in range(0, len(todo), 16):
            if stop_event is not None and stop_event.is_set():
                break
            ready = {}
            for code, target in pool.map(fetch, todo[at:at + 16]):
                in_a_row = 0 if target else in_a_row + 1
                if target:
                    ready[code] = target
                else:
                    result["failed"] += 1
            result["saved"] += len(ready)
            if ready and on_ready:
                on_ready(ready)
            if in_a_row >= 16:
                result["blocked"] = True
                break
    return result


def _is_settled(item):
    """True when a log entry is a final answer a normal run should not repeat.

    ``dry_run`` entries downloaded nothing, and a clear throttle or a used-up login
    limit says nothing about the post, so the next run picks them up again.
    """
    status = item.get("status")
    if status == "dry_run" or item.get("error_category") == "login_limit":
        return False
    return not (status == "failed" and _is_explicit_throttle(item))


def _is_explicit_throttle(result):
    """True when the site clearly said "slow down".

    yt-dlp also reports private posts as "rate-limit reached or login required",
    so that wording alone proves nothing. ``anonymous_block`` is set once a post
    that worked before stopped loading too, which does prove it.
    """
    return (result.get("error_category") == "rate_limited"
            and (bool(result.get("anonymous_block"))
                 or "login" not in (result.get("error_detail") or "").lower()))


def default_log_path(log_dir, collection):
    """``<collection>.json`` in log_dir, never on top of a file that isn't a log.

    Logs share a folder with the user's exports, so a collection called "saved"
    must not replace an export called ``saved.json``. Such names (and our own
    sidecar files) get ``<collection>.log.json`` instead.
    """
    base = log_dir or "."
    plain = f"{collection}.json"
    path = os.path.join(base, plain)
    alt = os.path.join(base, f"{collection}.log.json")
    if plain in SIDECAR_JSON or plain.endswith(".media.json") or os.path.exists(alt):
        return alt
    if os.path.exists(path) and os.path.getsize(path):
        try:
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return path  # damaged log: load_log_or_backup keeps a copy
        if not (isinstance(data, dict) and isinstance(data.get("items"), list)):
            return alt
    return path


class LogCorruptedError(Exception):
    """Raised when an existing log file cannot be parsed.

    We never silently treat a corrupt log as empty, because the next save would
    overwrite it and destroy the download history.
    """

    def __init__(self, path, reason):
        super().__init__(f"Log file is not valid JSON: {path} ({reason})")
        self.path = path
        self.reason = reason


def load_log(path):
    """Load and dedupe the log (latest entry wins per URL).

    Raises LogCorruptedError if the file exists but is not a valid log - the
    caller must decide what to do rather than losing the data.
    """
    if not os.path.exists(path):
        return {"items": [], "summary": {}}
    if os.path.getsize(path) == 0:
        return {"items": [], "summary": {}}
    try:
        with open(path, encoding="utf-8-sig") as f:
            raw = f.read()
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise LogCorruptedError(path, e) from e

    if not (isinstance(data, dict) and isinstance(data.get("items"), list)):
        raise LogCorruptedError(path, "unexpected structure (missing 'items' list)")

    seen = {}
    for item in data["items"]:
        key = item.get("url") or item.get("shortcode") or f"__{len(seen)}"
        seen[key] = item
    data["items"] = list(seen.values())
    return data


def load_log_or_backup(path):
    """Load the log, but if it is corrupt move it aside to <path>.corrupt-<ts>
    and start a fresh one instead of overwriting history."""
    try:
        return load_log(path)
    except LogCorruptedError as e:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = f"{path}.corrupt-{stamp}"
        try:
            os.replace(path, backup)
            print(f"WARNING: {path} is corrupt ({e}); moved it to {backup} "
                  f"and starting a new log.", file=sys.stderr)
        except OSError:
            print(f"WARNING: {path} is corrupt and could not be backed up; "
                  f"starting a new log (the old file was left untouched).", file=sys.stderr)
        return {"items": [], "summary": {}}


def save_log(log, path):
    """Write the log atomically: a crash can never leave a half-written file.

    The JSON is written to a temp file in the same directory, flushed to disk,
    then os.replace()d over the target. os.replace is atomic on one filesystem,
    so readers always see either the old file or the complete new one.
    """
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".iglog-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(log, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def upsert_log_entry(log, result):
    """Insert or update a log entry keyed by URL. Prevents duplicates on retry runs."""
    url = result.get("url")
    for i, item in enumerate(log["items"]):
        if item.get("url") == url:
            log["items"][i] = result
            return
    log["items"].append(result)


_SHORTCODE_RE = re.compile(
    r"instagram\.com/(?:[^/?#]+/)?(?:p|reel|reels|tv|share)/"
    r"(?P<code>[A-Za-z0-9_-]+)(?=[/?#]|$)",
    re.IGNORECASE,
)


def shortcode_from_url(url):
    """Extract the post shortcode from common Instagram URL shapes.

    Handles /p/, /reel/, /reels/, /tv/, /share/ and the /<user>/p/... form,
    and ignores query strings and fragments. Returns "unknown" if nothing
    matches.
    """
    m = _SHORTCODE_RE.search(url or "")
    return m.group("code") if m else "unknown"


def already_done(log, url):
    return any(item["url"] == url and item.get("status") == "ok" for item in log["items"])


def already_attempted(log, url):
    return any(item["url"] == url and _is_settled(item) for item in log["items"])


# ---------------------------------------------------------------------------
# Input validation (paths)
# ---------------------------------------------------------------------------

_INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def validate_collection(name):
    """A collection becomes a single directory name, so reject anything that
    could escape the output folder or is invalid as a folder name."""
    name = (name or "").strip()
    if not name:
        raise ValueError("Collection name must not be empty.")
    if name in (".", "..") or os.path.isabs(name) or os.path.basename(name) != name:
        raise ValueError(f"Collection name must not contain path separators or be absolute: {name!r}")
    if _INVALID_NAME_CHARS.search(name):
        raise ValueError(f"Collection name contains characters invalid in a folder name: {name!r}")
    if name.upper() in _WINDOWS_RESERVED:
        raise ValueError(f"Collection name is a reserved system name: {name!r}")
    return name


def folder_name_for(cid, name=None):
    """Readable, filesystem-safe folder name for a collection.

    Uses the display name when it survives sanitising, else the id. Logs keep
    the id as their key either way; only the media folder changes.
    """
    n = _INVALID_NAME_CHARS.sub(" ", str(name or ""))
    n = re.sub(r"\s+", " ", n).strip()[:80].rstrip(". ")
    if not n or n in (".", "..") or n.upper() in _WINDOWS_RESERVED:
        return str(cid)
    return n


def build_folder_map(ids, names=None):
    """{collection id: folder} with collisions made unique by the id."""
    names = names or {}
    out, used = {}, set()
    for cid in ids:
        folder = folder_name_for(cid, names.get(cid))
        if folder.lower() in used:
            folder = f"{folder} ({cid})"
        used.add(folder.lower())
        out[cid] = folder
    return out


# Pause between URLs. Instagram flags fast, regular bursts; a random pause
# per URL keeps long runs (thousands of posts) under the radar.
PACE_PRESETS = {
    "off": None,
    "fast": (0.5, 1.5),
    "balanced": (2.0, 5.0),
    "gentle": (5.0, 12.0),
}


def normalize_pace(pace):
    """Preset name, (min, max) seconds or None -> (min, max) or None."""
    if pace is None or pace is False:
        return None
    if isinstance(pace, str):
        key = pace.strip().lower()
        if key not in PACE_PRESETS:
            raise ValueError(f"pace must be one of {tuple(PACE_PRESETS)}, got {pace!r}")
        return PACE_PRESETS[key]
    lo, hi = (float(pace[0]), float(pace[1]))
    if lo < 0 or hi < lo:
        raise ValueError(f"pace range must be 0 <= min <= max, got {pace!r}")
    return (lo, hi) if hi > 0 else None


def _pace_wait(pace, stop_event=None):
    """Sleep a random time inside the pace range; returns early on stop."""
    import random
    secs = random.uniform(pace[0], pace[1])
    if stop_event is not None:
        stop_event.wait(secs)
    else:
        time.sleep(secs)


def validate_filename_template(template):
    """The template is turned into a file path, so it must not escape the
    output folder."""
    template = (template or "").strip() or "{shortcode}"
    if os.path.isabs(template) or "/" in template or "\\" in template:
        raise ValueError(f"Filename template must not contain path separators: {template!r}")
    if ".." in template:
        raise ValueError(f"Filename template must not contain '..': {template!r}")
    if any(ord(c) < 32 for c in template):
        raise ValueError("Filename template must not contain control characters.")
    # Without the id two posts can resolve to the same name; the second would be
    # reported as saved while only the first exists.
    if not any(tok in template for tok in ("{shortcode}", "{media_id}", "{id}")):
        template += "_{shortcode}"
    return template


def resolve_output_dir(output_base, collection):
    """Join base + collection and refuse to leave the base folder."""
    output_base = (output_base or "downloads").strip() or "downloads"
    base_abs = os.path.abspath(output_base)
    output_dir = os.path.join(base_abs, collection)
    if os.path.commonpath([base_abs, os.path.abspath(output_dir)]) != base_abs:
        raise ValueError(f"Resolved output folder escapes the base folder: {output_dir!r}")
    return output_dir


def ffmpeg_exe():
    """Best ffmpeg binary: sidecar next to exe/repo, then PATH, then imageio-ffmpeg.

    Returns an absolute path string or None. No downloads here — see
    engine_setup.py for the on-demand fetch.
    """
    sidecar = os.path.join(data_dir(), "ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if os.path.isfile(sidecar):
        return sidecar
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # optional, not a hard dependency
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass
    return None


def ffmpeg_available():
    """yt-dlp needs ffmpeg on PATH to merge best video + audio into one mp4."""
    return ffmpeg_exe() is not None


def _apply_ffmpeg(opts):
    exe = ffmpeg_exe()
    if exe:
        opts["ffmpeg_location"] = exe
    return opts


_RE_RATE = re.compile(r"rate[- ]limit reached|too many requests|\b429\b|"
                      r"please wait a few minutes")
_RE_RESTRICTED = re.compile(
    r"private|login|log in|logged[\s_-]?in|not available|isn't available|\bage\b|"
    r"certain audiences|available to everyone|restricted|sign in|authentication|"
    r"registered users|follow this account|empty media response|"
    r"cookies-from-browser")
_RE_DELETED = re.compile(r"does not exist|sorry|removed|deleted|not found|unavailable")
_RE_UNSUPPORTED = re.compile(r"unsupported url")
_RE_IMAGE = re.compile(r"no video|\bimage\b|\bphoto\b|no formats")
_RE_NETWORK = re.compile(r"network|connect|timed out|http error")
_RE_PARSE = re.compile(r"failed to parse json|jsondecodeerror|unable to extract.*json")


def classify_error(msg, platform=None):
    m = (msg or "").lower()
    if _RE_RATE.search(m):
        return "rate_limited"
    if _RE_RESTRICTED.search(m):
        return "private_or_restricted"
    # Platform-phrased gates yt-dlp emits without Instagram wording.
    if platform in ("youtube", "tiktok", None):
        if ("private video" in m or "age" in m and "restrict" in m
                or "sign in to confirm" in m or "login required" in m):
            return "private_or_restricted"
    if _RE_DELETED.search(m):
        return "deleted_or_not_found"
    if _RE_UNSUPPORTED.search(m):
        return "unsupported_url"
    if _RE_IMAGE.search(m):
        return "image_only"
    if _RE_NETWORK.search(m):
        return "network_error"
    if _RE_PARSE.search(m):
        # Instagram served HTML where JSON was expected (throttle / consent /
        # login wall). Treated as transient by _TRANSIENT_ERROR_CATEGORIES.
        return "parse_error"
    return "other_error"


def _instaloader_category(exc):
    """instaloader failures keep their own category unless Instagram throttled us."""
    return ("rate_limited" if _RE_RATE.search(str(exc).lower())
            else "instaloader_error")


# ---------------------------------------------------------------------------
# Cookie policy
# ---------------------------------------------------------------------------

# How the cookies file is used:
#   "fallback" (default) - never sent on the first attempt; retried with cookies
#                          ONLY when the post is age-restricted or private.
#   "always"             - sent on the first attempt.
#   "never"              - the cookies file is ignored entirely.
COOKIES_MODE_FALLBACK = "fallback"
COOKIES_MODE_ALWAYS = "always"
COOKIES_MODE_NEVER = "never"
COOKIES_MODES = (COOKIES_MODE_FALLBACK, COOKIES_MODE_ALWAYS, COOKIES_MODE_NEVER)

# Categories/details that mean "this failed because of an age gate or a
# private/login requirement" - the only time cookies are allowed to be used.
_RESTRICTED_ERROR_CATEGORIES = {"private_or_restricted"}
_RESTRICTED_ERROR_MARKERS = (
    "private",
    "private video",
    "login",
    "log in",
    "require_login",
    "registered users",
    "follow this account",
    "authentication",
    "sign in",
    "sign in to confirm",
    "age-restricted",
    "age restricted",
    "confirm your age",
    "isn't available to everyone",
    "not available to everyone",
    "available to everyone",
    "certain audiences",
    "only available to logged",
    "logged-in users",
    "logged-in",
    "logged in",
    "empty media response",
    "cookies-from-browser",
    "18+",
    "nsfw",
    "restricted",
)


def is_restricted_error(result):
    """True when a failed download was blocked by an age gate or a
    private/login requirement.

    Network, rate-limit, deleted-post and JSON/parse errors deliberately do NOT
    qualify - cookies are not sent for those.
    """
    if not result or result.get("status") != "failed":
        return False
    if result.get("error_category") in _RESTRICTED_ERROR_CATEGORIES:
        return True
    detail = (result.get("error_detail") or "").lower()
    return any(marker in detail for marker in _RESTRICTED_ERROR_MARKERS)


# Wording that is about this one post. Everything else that mentions a login
# ("empty media response", "redirected to the login page", "confirm you're not a
# bot") is also what a blocked connection looks like.
_POST_NEEDS_LOGIN_MARKERS = (
    "available to everyone",
    "certain audiences",
    "confirm your age",
    "age-restricted",
    "age restricted",
    "restricted video",
    "private video",
    "video is private",
    "account is private",
    "registered users who follow",
    "follow this account",
)


def post_needs_login(result):
    """True when the site said that this particular post needs a login."""
    detail = (result.get("error_detail") or "").lower()
    return any(marker in detail for marker in _POST_NEEDS_LOGIN_MARKERS)


class LoginGate:
    """Decides whether a post that failed without login may use the account.

    When Instagram blocks a connection, every post fails with "login required".
    Retrying those with the cookies would push the whole run through the user's
    account, so an unclear error is checked first against a post that loaded
    without login before.
    """

    # With nothing to compare against, this many unclear posts in a row may use
    # the login before the rest is treated as a block.
    UNPROVEN = 3

    def __init__(self, known_good=None):
        self.known_good = dict(known_good or {})  # platform -> URL
        self.unproven = 0

    def worked(self, platform, url):
        self.known_good[platform] = url
        self.unproven = 0

    def allows(self, result):
        if post_needs_login(result):
            return True
        sample = self.known_good.get(result.get("platform"))
        if sample:
            return _site_answers(sample)
        self.unproven += 1
        return self.unproven <= self.UNPROVEN


LOGIN_LIMIT_DEFAULT = 50


class LoginBudget:
    """How many Instagram posts may still use the login today.

    The count lives next to the logs, so it survives restarts. A limit of 0 or
    None only counts.
    """

    def __init__(self, log_dir=None, limit=LOGIN_LIMIT_DEFAULT):
        self.path = os.path.join(log_dir or ".", _LOGIN_USAGE_FILE)
        self.limit = int(limit or 0)
        if self.limit < 0:
            raise ValueError("The daily login limit cannot be negative.")
        self._seen = set()

    def used(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("date") == datetime.now().strftime("%Y-%m-%d"):
                return max(0, int(data.get("count") or 0))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return 0

    def take(self, media_id):
        """Count one post. False when today's limit is already used up."""
        if media_id in self._seen:
            return True
        used = self.used()
        if self.limit and used >= self.limit:
            return False
        self._seen.add(media_id)
        try:
            tmp = f"{self.path}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"date": datetime.now().strftime("%Y-%m-%d"),
                           "count": used + 1}, f)
            os.replace(tmp, self.path)
        except OSError:
            pass
        return True


# Set for the duration of a run; None means nothing is counted (single calls).
_LOGIN_BUDGET = None


def set_login_budget(budget):
    global _LOGIN_BUDGET
    _LOGIN_BUDGET = budget
    return budget


def _may_use_login(platform, media_id):
    return (platform != "instagram" or _LOGIN_BUDGET is None
            or _LOGIN_BUDGET.take(media_id))


# ---------------------------------------------------------------------------
# Proxy
# ---------------------------------------------------------------------------
#
# Used for every request WITHOUT the login and never for one with it: the login
# already says whose request it is, and an unfamiliar address next to it looks
# more suspicious, not less. When the proxy fails the request fails; nothing
# falls back to the real address.
_PROXY = None
PROXY_SCHEMES = ("http", "https", "socks4", "socks4a", "socks5", "socks5h")


def normalize_proxy(value):
    """``host:port`` or ``scheme://[user:pass@]host:port`` -> URL, "" -> None."""
    text = (value or "").strip()
    if not text:
        return None
    if "://" not in text:
        text = "http://" + text
    try:
        parts = urllib.parse.urlsplit(text)
        host, port = parts.hostname, parts.port
    except ValueError:
        host = port = None
        parts = urllib.parse.urlsplit("")
    scheme = parts.scheme.lower()
    if scheme not in PROXY_SCHEMES or not host or not port:
        raise ValueError("The proxy must look like host:port, http://host:port or "
                         "socks5://user:password@host:port.")
    # The "h"/"a" variants let the proxy look up host names too, so the names do
    # not go to the local DNS server.
    scheme = {"socks5": "socks5h", "socks4": "socks4a"}.get(scheme, scheme)
    return f"{scheme}://{parts.netloc}"


def set_proxy(value):
    """Set the proxy for requests without login (None/"" = no proxy)."""
    global _PROXY
    _PROXY = normalize_proxy(value)
    return _PROXY


def _hide_proxy_password(text):
    """Keep proxy logins out of logs and error messages."""
    if not _PROXY or not text:
        return text
    auth = urllib.parse.urlsplit(_PROXY).netloc.rpartition("@")[0]
    return text.replace(auth, "***") if auth else text


def check_proxy(timeout=20):
    """None when Instagram can be reached through the proxy, else the reason."""
    if not _PROXY:
        return None
    opts = _ydl_opts(skip_download=True)
    opts["socket_timeout"] = timeout
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.urlopen("https://www.instagram.com/robots.txt").read()
    except Exception as e:
        if getattr(e, "status", None):  # the site itself answered
            return None
        return _hide_proxy_password(strip_ansi(str(e))) or type(e).__name__
    return None


def _require_proxy():
    """Stop before the first post when the proxy is set but does not work."""
    reason = check_proxy()
    if reason:
        raise ValueError("The proxy does not work, so nothing was downloaded and your "
                         f"own address was not used. ({reason[:200]})")


# ---------------------------------------------------------------------------
# Filename template system
# ---------------------------------------------------------------------------

# Tokens yt-dlp itself can expand at download time. Order matters: the more
# specific names are replaced before their shorter aliases.
_TEMPLATE_TO_YTDLP = {
    "{shortcode}":     "%(id)s",
    "{media_id}":      "%(id)s",
    "{id}":            "%(id)s",
    "{author}":        "%(uploader_id)s",
    "{uploader}":      "%(uploader)s",
    "{channel}":       "%(channel)s",
    "{title}":         "%(title)s",
    "{upload_date}":   "%(upload_date)s",
    "{like_count}":    "%(like_count)s",
    "{comment_count}": "%(comment_count)s",
    "{view_count}":    "%(view_count)s",
    "{duration}":      "%(duration)s",
    "{resolution}":    "%(resolution)s",
}

# Output format modes: mp4 (video) vs mp3 (audio-only extract).
MEDIA_FORMATS = ("mp4", "mp3")

# Advanced format knobs (UI "Format > Advanced", CLI flags). All optional;
# None means "yt-dlp default / current behavior" for backward compat.
MERGE_CONTAINERS = ("mp4", "mkv", "webm")
VIDEO_QUALITIES = ("best", "1080p", "720p", "480p")
AUDIO_QUALITIES = ("192", "256", "320")


def default_format_adv():
    return {"container": "mp4", "video_quality": "best",
            "audio_quality": "192", "embed_metadata": True,
            "embed_thumbnail": False}


def normalize_format_adv(adv):
    """Clean an advanced-format dict from UI/CLI; unknown keys dropped."""
    base = default_format_adv()
    if not isinstance(adv, dict):
        return base
    out = dict(base)
    cont = str(adv.get("container") or "").lower()
    if cont in MERGE_CONTAINERS:
        out["container"] = cont
    vq = str(adv.get("video_quality") or "").lower()
    if vq in VIDEO_QUALITIES:
        out["video_quality"] = vq
    aq = str(adv.get("audio_quality") or "")
    if aq in AUDIO_QUALITIES:
        out["audio_quality"] = aq
    if "embed_metadata" in adv:
        out["embed_metadata"] = bool(adv.get("embed_metadata"))
    if "embed_thumbnail" in adv:
        out["embed_thumbnail"] = bool(adv.get("embed_thumbnail"))
    return out


def _video_format_string(video_quality):
    vq = (video_quality or "best").lower()
    if vq == "best":
        return "bestvideo+bestaudio/best"
    height = {"1080p": 1080, "720p": 720, "480p": 480}.get(vq, 720)
    return (f"bestvideo[height<={height}]+bestaudio/best[height<={height}]/best")

FILENAME_PRESETS = {
    "{shortcode}":                              "Post ID",
    "{author}_{shortcode}":                     "Creator, post ID",
    "{date}_{shortcode}":                       "Download date, post ID",
    "{index:04d}_{shortcode}":                  "Number, post ID",
    "{upload_date}_{shortcode}":                "Post date, post ID",
    "{author}_{upload_date}_{shortcode}":       "Creator, post date, post ID",
    "{date}_{index:04d}_{author}_{shortcode}": "Download date, number, creator, post ID",
}

FILENAME_VARIABLE_DOCS = """
Available template variables
────────────────────────────
{shortcode}      Post shortcode / video id, e.g. DYFgyOEuIRN (alias {media_id}, {id})
{media_id}       Same as {shortcode} — platform-neutral name
{author}         Uploader username (e.g. natgeo)
{title}          Post title as reported by yt-dlp
{upload_date}    Original upload date in YYYYMMDD format (e.g. 20240318)
{date}           Today's date in YYYY-MM-DD format (e.g. 2026-05-18)
{index}          Sequential number within the current run (0-based)
{index:04d}      Zero-padded index, width 4  →  0001, 0002, …
{index:03d}      Zero-padded index, width 3  →  001, 002, …
{platform}       Platform guess (instagram, youtube, tiktok, generic)
{uploader}       Uploader display name
{channel}        Channel / account name (YouTube channel, IG handle)
{like_count}     Like count as reported by the platform
{comment_count}  Comment count as reported by the platform
{view_count}     View / play count as reported by the platform
{duration}       Media duration in seconds
{resolution}     Pixel size, e.g. 1080x1920

The file extension (.mp4/.mp3, .jpg, …) is always appended automatically.
For carousel posts the per-slide index (_01, _02, …) is appended before the ext.
"""

# Machine-readable tag catalogue for the drag-and-drop filename builder in the
# UI (single source of truth so the engine and the picker never drift apart).
FILENAME_TAGS = (
    {"token": "{shortcode}",     "label": "Post ID",       "group": "Identity",
     "example": "DYFgyOEuIRN", "hint": "Post shortcode / video id (default)"},
    {"token": "{media_id}",      "label": "Media ID",      "group": "Identity",
     "example": "DYFgyOEuIRN", "hint": "Platform-neutral id (same as shortcode)"},
    {"token": "{platform}",      "label": "Platform",      "group": "Identity",
     "example": "instagram", "hint": "instagram / youtube / tiktok / generic"},
    {"token": "{author}",        "label": "Creator",       "group": "Who",
     "example": "natgeo", "hint": "Uploader username"},
    {"token": "{uploader}",      "label": "Full name",     "group": "Who",
     "example": "National Geographic", "hint": "Uploader display name"},
    {"token": "{channel}",       "label": "Channel",       "group": "Who",
     "example": "natgeo", "hint": "Channel / account handle"},
    {"token": "{upload_date}",   "label": "Post date",     "group": "When",
     "example": "20240318", "hint": "Original upload date (YYYYMMDD)"},
    {"token": "{date}",          "label": "Download date", "group": "When",
     "example": "2026-10-17", "hint": "Download date (YYYY-MM-DD)"},
    {"token": "{index}",         "label": "Number",        "group": "Order",
     "example": "7", "hint": "Position in this run (0-based)"},
    {"token": "{index:03d}",     "label": "Number 007",    "group": "Order",
     "example": "007", "hint": "Zero-padded index (width 3)"},
    {"token": "{index:04d}",     "label": "Number 0007",   "group": "Order",
     "example": "0007", "hint": "Zero-padded index (width 4)"},
    {"token": "{title}",         "label": "Title",         "group": "Content",
     "example": "Sunset", "hint": "Post title / caption snippet"},
    {"token": "{like_count}",    "label": "Likes",         "group": "Stats",
     "example": "29624", "hint": "Like count (when available)"},
    {"token": "{comment_count}", "label": "Comments",      "group": "Stats",
     "example": "81", "hint": "Comment count (when available)"},
    {"token": "{view_count}",    "label": "Views",         "group": "Stats",
     "example": "1200000", "hint": "View / play count (when available)"},
    {"token": "{duration}",      "label": "Duration",      "group": "Content",
     "example": "15", "hint": "Duration in seconds"},
    {"token": "{resolution}",    "label": "Resolution",    "group": "Content",
     "example": "1080x1920", "hint": "Pixel size"},
)

# Characters offered next to the tags in the filename builder. All of them are
# allowed in file names on Windows, macOS and Linux.
FILENAME_SEPARATORS = ("_", "-", " ", ".", ",", "+", "=", "~", "#", "@", "&", "!", "(", ")", "[", "]")


def build_outtmpl(template: str, output_dir: str, file_index: int = 0,
                  platform: str = "instagram") -> str:
    """Convert our {var} template to a yt-dlp output path string."""
    today = datetime.now().strftime("%Y-%m-%d")
    t = template
    # Pre-substitute non-yt-dlp variables
    t = re.sub(r"\{index:(\d+)d\}", lambda m: f"{file_index:0{int(m.group(1))}d}", t)
    t = t.replace("{index}", str(file_index))
    t = t.replace("{date}", today)
    t = t.replace("{platform}", platform or "generic")
    # Sites disagree on which field holds the @handle: Instagram keeps a numeric
    # id in uploader_id and TikTok keeps the handle in uploader.
    handle = {"instagram": "%(channel,uploader_id)s",
              "tiktok": "%(uploader,uploader_id)s"}.get(platform)
    if handle:
        t = t.replace("{author}", handle)
    # Map our var names to yt-dlp %(...)s placeholders
    for our_var, ytdlp_var in _TEMPLATE_TO_YTDLP.items():
        t = t.replace(our_var, ytdlp_var)
    return os.path.join(output_dir, t + ".%(ext)s")


def extract_author_from_title(title, fallback):
    if title and " by " in title:
        return title.split(" by ")[-1].strip()
    return fallback or "unknown"


def _wait_rate_limit(consecutive, stop_event=None, progress_cb=None):
    """Sleep with countdown. Returns True if completed, False if stop_event fired."""
    delay = _RATE_LIMIT_DELAYS[min(consecutive - 1, len(_RATE_LIMIT_DELAYS) - 1)]
    print(f"\n  WARNING Throttled ({consecutive}x in a row) - waiting {delay}s before retrying...", flush=True)
    if progress_cb:
        progress_cb({"type": "rate_limited", "wait_seconds": delay, "consecutive": consecutive})
    deadline = time.monotonic() + delay
    while True:
        if stop_event and stop_event.is_set():
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        print(f"\r  Waiting: {int(remaining):3d}s remaining...  ", end="", flush=True)
        if progress_cb:
            progress_cb({"type": "rate_limit_tick", "remaining": int(remaining)})
        time.sleep(min(1.0, remaining))
    print(f"\r  Resuming...                   ", flush=True)
    return True


def _site_answers(url, cookies_file=None):
    """True when a post that downloaded before can still be read."""
    try:
        yt_extract_info(url, cookies_file)
        return True
    except Exception:
        return False


def update_manifest(log_path):
    log_dir = os.path.dirname(os.path.abspath(log_path)) or "."
    try:
        files = sorted(
            f for f in os.listdir(log_dir)
            if f.endswith(".json")
            and not f.endswith(".media.json")
            and f not in SIDECAR_JSON
        )
        payload = {"files": files, "updated": datetime.now(timezone.utc).isoformat()}
        # bulkmedia_* is canonical; ig_* stays as a legacy alias so old
        # frontends/bookmarks keep working during the rename.
        for name in ("bulkmedia_logs_manifest.json", "ig_logs_manifest.json"):
            try:
                with open(os.path.join(log_dir, name), "w", encoding="utf-8") as fh:
                    json.dump(payload, fh, indent=2)
            except OSError:
                pass
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Quiet logger
# ---------------------------------------------------------------------------

class _QuietLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


# ---------------------------------------------------------------------------
# Capturing the Instagram media payload yt-dlp already downloads
# ---------------------------------------------------------------------------
#
# yt-dlp fetches Instagram's `api/graphql` (and sometimes `api/v1/media/…`) to
# extract a post. That same response contains everything the extra metadata
# pass used to re-fetch: co-authors, tagged users, location, accessibility
# caption, like/comment counts and music. By tee-ing the body we get all of it
# with ZERO additional requests — no installoader lookup and no public-page
# fetch for posts yt-dlp can extract at all.
_IG_CAPTURE_URLS = ("instagram.com/api/graphql", "instagram.com/api/v1/media",
                    "i.instagram.com/api/v1/media")


class _TeeResponse:
    """Wrap a response so its body can be read once more (for capture)."""

    def __init__(self, resp, data):
        self._resp = resp
        self._data = data
        self._served = False

    def read(self, *args):
        if not self._served:
            self._served = True
            return self._data
        return b""

    def close(self):
        try:
            self._resp.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __getattr__(self, name):
        return getattr(self._resp, name)


def _make_capturing_ydl(opts, sink):
    """Build a YoutubeDL subclass that stashes Instagram JSON bodies on read."""

    class _CapturingYoutubeDL(yt_dlp.YoutubeDL):
        def urlopen(self, req):
            resp = super().urlopen(req)
            try:
                url = getattr(req, "url", "") or ""
                if sink is not None and any(u in url for u in _IG_CAPTURE_URLS):
                    body = resp.read()
                    if isinstance(body, (bytes, bytearray)):
                        sink.setdefault("_ig_bodies", [])
                        if len(sink["_ig_bodies"]) < 4:
                            sink["_ig_bodies"].append(bytes(body))
                    return _TeeResponse(resp, body)
            except Exception:
                pass  # never let capture break the extraction
            return resp

    return _CapturingYoutubeDL(opts)


def _find_media_node(obj):
    """Recursively locate the media node inside a captured Instagram payload."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if "coauthor_producers" in cur or ("code" in cur and "media_type" in cur):
                return cur
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return None


def _parse_captured_ig_node(sink):
    """Parse the captured bodies into a single media node (or None)."""
    if not sink:
        return None
    for body in reversed(sink.get("_ig_bodies") or []):
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        node = _find_media_node(data)
        if node:
            return node
    return None


# ---------------------------------------------------------------------------
# yt-dlp wrappers
# ---------------------------------------------------------------------------

def _cookie_stream(cookies_file):
    """The cookies file as an in-memory stream for yt-dlp.

    yt-dlp writes its cookie jar back when it closes, and drops an expired
    Instagram session from it. Handing it a copy keeps the user's file as it was.
    """
    with open(cookies_file, encoding="utf-8-sig", errors="replace") as f:
        return io.StringIO(f.read())


def js_runtime():
    """JavaScript runtime for YouTube as (name, path), or None."""
    local = os.path.join(data_dir(), "deno.exe" if os.name == "nt" else "deno")
    if os.path.isfile(local):
        return "deno", local
    for name in ("deno", "node"):
        found = shutil.which(name)
        if found:
            return name, found
    return None


def _embed_postprocessors(opts, adv):
    """Embedding steps, in yt-dlp's own order. All of them need ffmpeg."""
    if not ffmpeg_available():
        return []
    pp = []
    if adv["embed_metadata"]:
        pp.append({"key": "FFmpegMetadata", "add_metadata": True,
                   "add_chapters": True})
    if adv["embed_thumbnail"]:
        opts["writethumbnail"] = True  # removed again once it is embedded
        pp.append({"key": "EmbedThumbnail", "already_have_thumbnail": False})
    return pp


def _ydl_opts(outtmpl=None, cookies_file=None, skip_download=False, noplaylist=True,
             media_format="mp4", thumbnail_only=False, format_adv=None):
    adv = normalize_format_adv(format_adv)
    opts = {
        "logger": _QuietLogger(),
        "quiet": True,
        "no_warnings": True,
        "noplaylist": noplaylist,
    }
    pp = []
    if thumbnail_only:
        opts["skip_download"] = True
        opts["writethumbnail"] = True
    elif skip_download:
        opts["skip_download"] = True
    elif (media_format or "mp4").lower() == "mp3":
        opts["format"] = "bestaudio/best"
        pp.append({
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": adv["audio_quality"],
        })
        pp += _embed_postprocessors(opts, adv)
    else:
        opts["format"] = _video_format_string(adv["video_quality"])
        opts["merge_output_format"] = adv["container"]
        if adv["container"] == "webm":  # yt-dlp cannot put cover art in webm
            adv = {**adv, "embed_thumbnail": False}
        pp += _embed_postprocessors(opts, adv)
    if pp:
        opts["postprocessors"] = pp
    if _IMPERSONATE:
        opts["impersonate"] = _IMPERSONATE
    if outtmpl:
        opts["outtmpl"] = outtmpl
    if cookies_file:
        opts["cookiefile"] = _cookie_stream(cookies_file)
    elif _PROXY:
        opts["proxy"] = _PROXY
    runtime = js_runtime()
    if runtime:  # by itself yt-dlp only looks for deno, and only on PATH
        opts["js_runtimes"] = {runtime[0]: {"path": runtime[1]}}
    return _apply_ffmpeg(opts)


def yt_extract_info(url, cookies_file, sink=None, capture=False):
    # noplaylist=False so carousels/playlists return their full entries list.
    # With capture=True the Instagram JSON body is tee'd into `sink` so the
    # metadata layer can read co-authors etc. without a second request.
    opts = _ydl_opts(skip_download=True, cookies_file=cookies_file, noplaylist=False)
    if detect_platform(url) == "instagram":
        # Photos have no "formats". Without this yt-dlp throws away everything it
        # just read about the post, and it has to be looked up a second time.
        opts["ignore_no_formats_error"] = True
    cap_sink = sink if (capture and sink is not None) else None
    ydl = (_make_capturing_ydl(opts, cap_sink) if cap_sink is not None
           else yt_dlp.YoutubeDL(opts))
    with ydl:
        try:
            info = ydl.extract_info(url, download=False)
        finally:
            # Parse whatever was captured even when extraction raised, so a
            # post yt-dlp could not fully handle still yields co-authors.
            if cap_sink is not None:
                node = _parse_captured_ig_node(cap_sink)
                if node:
                    cap_sink["ig_media"] = node
    if info is None:
        raise RuntimeError("yt-dlp returned no info")
    return info


def yt_download(url, outtmpl, cookies_file, media_format="mp4", format_adv=None,
                info=None):
    """Download one video.

    ``info`` is what yt_extract_info already returned. Reusing it (the way
    yt-dlp's own --load-info-json does) saves a second round of API requests per
    post; if those links no longer work the URL is extracted again.
    """
    with yt_dlp.YoutubeDL(_ydl_opts(outtmpl=outtmpl, cookies_file=cookies_file,
                                   media_format=media_format,
                                   format_adv=format_adv)) as ydl:
        if info:
            try:
                ydl.process_ie_result(ydl.sanitize_info(info, True), download=True)
                return
            except yt_dlp.utils.DownloadError as e:
                if classify_error(strip_ansi(str(e))) == "rate_limited":
                    raise
        retcode = ydl.download([url])
    if retcode != 0:
        raise RuntimeError(f"yt-dlp download failed with return code {retcode}")


def yt_download_thumbnail(url, outtmpl, cookies_file, format_adv=None):
    """YouTube thumbnail mode: save cover art only, no video bytes."""
    with yt_dlp.YoutubeDL(_ydl_opts(outtmpl=outtmpl, cookies_file=cookies_file,
                                   thumbnail_only=True,
                                   format_adv=format_adv)) as ydl:
        retcode = ydl.download([url])
    if retcode != 0:
        raise RuntimeError(f"yt-dlp thumbnail download failed ({retcode})")


def is_playlist_info(info):
    """True when yt-dlp saw a playlist/channel (profile) rather than one post."""
    if not isinstance(info, dict):
        return False
    # yt-dlp reports an Instagram carousel as a playlist of its slides. Profiles
    # and tags use other extractors ("instagram:user", ...) and stay playlists.
    if str(info.get("extractor_key") or info.get("extractor") or "").lower() == "instagram":
        return False
    if info.get("_type") in ("playlist", "playlist_from_search"):
        return True
    entries = info.get("entries")
    if isinstance(entries, list) and len(entries) > 1:
        ids = {str(e.get("id") or e.get("webpage_url") or "") for e in entries
               if isinstance(e, dict)}
        return len(ids) > 1
    return False


_YT_TAB_RE = re.compile(r"youtube\.com/.+/(?:videos|shorts|streams)/?$")


def _flat_entries(url, cookies_file, limit, depth=0):
    """Video URLs listed on a profile/channel/playlist page, without opening them."""
    opts = _ydl_opts(skip_download=True, cookies_file=cookies_file, noplaylist=False)
    opts["extract_flat"] = "in_playlist"
    if limit:
        opts["playlistend"] = limit
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    out = []

    def walk(entries):
        for entry in entries or []:
            if limit and len(out) >= limit:
                return
            if not isinstance(entry, dict):
                continue
            if entry.get("entries") is not None:
                walk(entry["entries"])
                continue
            page = entry.get("webpage_url") or entry.get("url")
            if not isinstance(page, str) or not page:
                continue
            # A bare channel URL lists its tabs (Videos, Shorts, Live), not videos.
            if depth == 0 and _YT_TAB_RE.search(page):
                left = limit - len(out) if limit else None
                out.extend(_flat_entries(page, cookies_file, left, depth + 1))
            else:
                out.append(page)

    walk(info.get("entries") if isinstance(info, dict) else None)
    return _coerce_to_urls(out)


def expand_profile_url(profile_url, cookies_file=None, max_items=None):
    """Expand a profile/channel/playlist URL into per-video URLs.

    Only the listing is read; videos are opened later, one by one. Stops at
    max_items when given. Returns [profile_url] when it is really a single post.
    """
    if (detect_platform(profile_url) == "instagram"
            and shortcode_from_url(profile_url) == "unknown"):
        raise ValueError("Instagram profiles cannot be listed from here. Collect them "
                         "with the userscript and load its export instead.")
    return _flat_entries(profile_url, cookies_file, max_items) or [profile_url]


def _list_profile(profile_url, cookies, cookies_mode, max_items):
    """expand_profile_url with the same cookie policy as the downloads."""
    if not cookies or cookies_mode == COOKIES_MODE_NEVER:
        return expand_profile_url(profile_url, None, max_items)
    if cookies_mode == COOKIES_MODE_FALLBACK:
        try:
            return expand_profile_url(profile_url, None, max_items)
        except yt_dlp.utils.DownloadError as e:
            detail = strip_ansi(str(e))
            if not is_restricted_error({"status": "failed", "error_detail": detail,
                                        "error_category": classify_error(detail)}):
                raise
    return expand_profile_url(profile_url, cookies, max_items)


def yt_download_carousel(url, output_dir, shortcode, cookies_file,
                         filename_template="{shortcode}", file_index=0,
                         platform="instagram", media_format="mp4", format_adv=None):
    base = build_outtmpl(filename_template, output_dir, file_index, platform)
    # For carousels, %(id)s is the per-item media ID, not the post shortcode.
    # Replace it with the actual shortcode so all slides share a consistent prefix.
    base = base.replace("%(id)s", shortcode)
    # Insert per-slide index before the extension
    outtmpl = base.replace(".%(ext)s", "_%(playlist_index)02d.%(ext)s")
    opts = _ydl_opts(outtmpl=outtmpl, cookies_file=cookies_file, noplaylist=False,
                     media_format=media_format, format_adv=format_adv)
    opts["ignoreerrors"] = True
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    return find_saved_files(output_dir, shortcode)


# ---------------------------------------------------------------------------
# Instagram posts, saved from the first lookup
# ---------------------------------------------------------------------------

def _post_slides(info):
    """Slides of an Instagram post as yt-dlp returned them, or [] if incomplete."""
    slides = info.get("entries")
    slides = [info] if slides is None else list(slides)
    if any(not s or not (s.get("formats") or s.get("thumbnails")) for s in slides):
        return []
    return slides


def _image_ext(data):
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1"):
        return "heic"
    if data[4:12] == b"ftypavif":
        return "avif"
    return None


_RE_IMAGE_CROP = re.compile(r"(?:^|_)c\d+\.\d")
_RE_IMAGE_SIZE = re.compile(r"(?:^|_)[sp](\d+)x(\d+)")


def _image_rank(thumb):
    """Sort key for one picture link: uncropped first, then the largest.

    Without a login Instagram leaves out the sizes, and yt-dlp's own order is then
    alphabetical. The link still says what was done to the picture: ``s480x480``
    is a smaller copy, ``c0.135.1080.1080a`` a crop, and neither means the full one.
    """
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(thumb["url"]).query)
    edits = (query.get("stp") or [""])[0]
    if thumb.get("width") and thumb.get("height"):
        area = thumb["width"] * thumb["height"]
    else:
        size = _RE_IMAGE_SIZE.search(edits)
        area = int(size[1]) * int(size[2]) if size else float("inf")
    return (not _RE_IMAGE_CROP.search(edits), area)


def _save_image(ydl, slide):
    """Save the largest picture of one slide and return its path."""
    url = max(slide["thumbnails"], key=_image_rank)["url"]
    request = yt_dlp.networking.Request(
        url, headers={"Referer": "https://www.instagram.com/"})
    with ydl.urlopen(request) as resp:
        data = resp.read()
        expected = resp.headers.get("Content-Length")
        encoded = resp.headers.get("Content-Encoding")
    if not encoded and expected and expected.isdigit() and int(expected) != len(data):
        raise RuntimeError(f"image incomplete: {len(data)} of {expected} bytes")
    ext = _image_ext(data)
    if not ext:
        raise RuntimeError("Instagram did not send an image")
    title = slide.get("title") or ""
    if title.startswith("Video by "):  # yt-dlp's name for every post
        title = "Post by " + title[len("Video by "):]
    path = ydl.prepare_filename({**slide, "ext": ext, "title": title})
    with open(path + ".part", "wb") as f:
        f.write(data)
    os.replace(path + ".part", path)
    return path


def save_instagram_post(info, output_dir, shortcode, cookies_file=None,
                        filename_template="{shortcode}", file_index=0,
                        media_format="mp4", format_adv=None, cover_only=False):
    """Save every slide of a post from ``info``, without looking it up again.

    yt-dlp reads photos but does not download them, so those are fetched here from
    the links it found; videos still go through yt-dlp. Either the whole post is
    saved or an error is raised and nothing of it is left behind: a post with
    missing slides must not look finished to the next run.
    """
    slides = _post_slides(info)
    if not slides:
        raise RuntimeError("Instagram sent no media links for this post")
    numbered = len(slides) > 1 and not cover_only
    if cover_only:
        slides = slides[:1]
    os.makedirs(output_dir, exist_ok=True)
    # A slide's own id is not the post's, so all slides share the shortcode.
    base = build_outtmpl(filename_template, output_dir, file_index, "instagram")
    base = base.replace("%(id)s", shortcode)
    before = set(_finished_files(output_dir))
    try:
        for n, slide in enumerate(slides, 1):
            outtmpl = (base.replace(".%(ext)s", f"_{n:02d}.%(ext)s")
                       if numbered else base)
            is_video = bool(slide.get("formats")) and not cover_only
            opts = _ydl_opts(outtmpl=outtmpl, cookies_file=cookies_file,
                             media_format=media_format if is_video else "mp4",
                             format_adv=format_adv)
            with yt_dlp.YoutubeDL(opts) as ydl:
                if not is_video:
                    _save_image(ydl, slide)
                    continue
                try:
                    ydl.process_ie_result(ydl.sanitize_info(slide, True), download=True)
                except yt_dlp.utils.DownloadError:
                    # "Audio only" has nothing to take from a silent clip.
                    if not (numbered and media_format == "mp3"
                            and all(f.get("acodec") == "none" for f in slide["formats"])):
                        raise
        saved = [f for f in _finished_files(output_dir)
                 if f not in before or shortcode in f]
        if not saved:
            raise RuntimeError("nothing was saved for this post")
        return [os.path.join(output_dir, f) for f in saved]
    except Exception:
        for name in _finished_files(output_dir):
            if name not in before and shortcode in name:
                try:
                    os.remove(os.path.join(output_dir, name))
                except OSError:
                    pass
        raise


# ---------------------------------------------------------------------------
# instaloader wrapper (backup for posts yt-dlp cannot read)
# ---------------------------------------------------------------------------

def _apply_instaloader_cookies(L, cookies_file):
    """Load a Netscape cookies.txt into an instaloader session (best effort).

    Returns True when cookies were loaded. instaloader refuses to follow an
    authenticated redirect unless ``context.is_logged_in`` is true, so when a
    ``sessionid`` cookie is present we also mark the context as authenticated.
    Only ever called when the caller has decided cookies are required.
    """
    if not cookies_file or not os.path.exists(cookies_file):
        return False
    try:
        import http.cookiejar
        jar = http.cookiejar.MozillaCookieJar(cookies_file)
        jar.load(ignore_discard=True, ignore_expires=True)
        L.context._session.cookies.update(jar)
        names = {c.name for c in L.context._session.cookies}
        if "sessionid" in names and not L.context.username:
            ds = next((c.value for c in L.context._session.cookies
                       if c.name == "ds_user_id"), None)
            L.context.username = ds or "cookies"
        return True
    except Exception:
        return False


def instaloader_download(url, output_dir, cookies_file=None, download_videos=False):
    """Download a post using instaloader.

    Works without authentication for public posts. When ``cookies_file`` is
    supplied the session is authenticated with it - used as a fallback for
    age-restricted or private content only. Set ``download_videos=True`` when
    yt-dlp could not extract the post at all, so mixed carousels keep their
    videos instead of silently dropping them.
    """
    if not _INSTALOADER_AVAILABLE:
        raise RuntimeError("instaloader is not installed. Run: pip install instaloader")
    if _PROXY and not cookies_file:
        # instaloader opens new connections that ignore the session's proxy.
        raise RuntimeError("yt-dlp could not read this post, and the backup "
                           "(instaloader) does not support the proxy")
    shortcode = shortcode_from_url(url)
    if shortcode == "unknown":
        raise RuntimeError(f"Cannot extract shortcode from URL: {url}")
    os.makedirs(output_dir, exist_ok=True)
    L = instaloader.Instaloader(
        dirname_pattern=output_dir,
        filename_pattern="{shortcode}",
        download_videos=download_videos,
        download_video_thumbnails=False,
        download_geotags=False,
        download_comments=False,
        save_metadata=False,
        post_metadata_txt_pattern="",
        quiet=True,
        max_connection_attempts=1,  # this app does its own waiting
    )
    _apply_instaloader_cookies(L, cookies_file)
    try:
        before = set(os.listdir(output_dir))
    except OSError:
        before = set()
    try:
        post = instaloader.Post.from_shortcode(L.context, shortcode)
        L.download_post(post, target=pathlib.Path(output_dir))
    except instaloader.exceptions.InstaloaderException as e:
        raise RuntimeError(f"instaloader: {e}")
    try:
        after = set(os.listdir(output_dir))
        return sorted(
            os.path.join(output_dir, f)
            for f in (after - before)
            if os.path.splitext(f)[1].lower() in {'.jpg', '.jpeg', '.png', '.mp4', '.webp'}
        )
    except OSError:
        return []


# Leftovers of an interrupted download: partial files, fragments and the separate
# video/audio streams yt-dlp keeps until it has merged them.
_RE_UNFINISHED = re.compile(
    r"\.(?:part|ytdl|tmp)$|\.part-Frag\d+|\.temp\.\w+$|"
    r"\.f(?:\d+|dash-|hls-)[\w-]*\.\w{2,4}$", re.IGNORECASE)


def _finished_files(output_dir):
    """File names in output_dir without leftovers of interrupted downloads."""
    try:
        return sorted(f for f in os.listdir(output_dir) if not _RE_UNFINISHED.search(f))
    except OSError:
        return []


def _disk_names(output_dir):
    """Every finished file name as one string, for fast "is this id here" tests."""
    return "\n".join(_finished_files(output_dir))


def find_saved_files(output_dir, shortcode):
    if not shortcode or shortcode == "unknown":
        return []
    return [os.path.join(output_dir, f) for f in _finished_files(output_dir)
            if shortcode in f]


def file_exists_on_disk(output_dir, shortcode):
    return bool(find_saved_files(output_dir, shortcode))


# ---------------------------------------------------------------------------
# Rich media metadata + creators (co-authors)
# ---------------------------------------------------------------------------
#
# The download log keeps a compact record per post (author, caption, status,
# errors). On top of that we enrich every entry with everything yt-dlp and
# instaloader can tell us about the media — likes, comments, views, duration,
# resolution, hashtags, mentions, tagged users, location, sponsors and, for
# Instagram collaborations, *every* creator rather than just the first.
#
# `creators` is always a list so multi-creator posts (Instagram collabs) are
# represented fully; `author`/`username` stay for backwards compatibility and
# point at the primary creator.
_MEDIA_META_DEFAULTS = {
    "creators": [],          # [{"username","id","role","full_name"}]
    "creator_count": None,   # total known creators (None = not determined)
    "coauthor_check": None,  # "detected" | "none_found" | "unavailable"
    "duration": None,        # seconds
    "width": None,
    "height": None,
    "resolution": None,      # "1080x1920"
    "fps": None,
    "ext": None,
    "filesize": None,
    "upload_date": None,     # YYYYMMDD
    "upload_timestamp": None,
    "like_count": None,
    "comment_count": None,
    "view_count": None,
    "repost_count": None,
    "carousel_count": None,
    "hashtags": [],
    "mentions": [],
    "tagged_users": [],
    "sponsors": [],
    "is_sponsored": None,
    "location": None,        # {"id","name"}
    "accessibility_caption": None,
    "music": None,           # Instagram audio/track title
    "webpage_url": None,
    "thumbnail": None,
    "extractor": None,
    "age_limit": None,
    "availability": None,
    "live_status": None,
    "channel": None,
    "channel_id": None,
    "metadata_sources": [],
}


def _clean_user(u):
    if u is None:
        return None
    s = str(u).strip().lstrip("@").strip()
    return s or None


def _creator(username, uid=None, role="author", full_name=None):
    return {
        "username": _clean_user(username),
        "id": str(uid) if uid not in (None, "", 0) else None,
        "role": role,
        "full_name": (str(full_name).strip() or None) if full_name else None,
    }


def _merge_creators(*lists):
    """Merge creator lists keeping order; the first author wins the role."""
    out, seen = [], {}
    for lst in lists:
        for c in lst or []:
            if not isinstance(c, dict):
                continue
            user = _clean_user(c.get("username"))
            uid = str(c.get("id")) if c.get("id") not in (None, "") else None
            if not user and not uid:
                continue
            key = (user or "", uid or "")
            if key in seen:
                cur = seen[key]
                if c.get("role") == "author":
                    cur["role"] = "author"
                if not cur.get("full_name") and c.get("full_name"):
                    cur["full_name"] = c["full_name"]
                continue
            entry = {"username": user, "id": uid,
                     "role": c.get("role") or "author",
                     "full_name": c.get("full_name") or None}
            seen[key] = entry
            out.append(entry)
    return out


def _pick_handle(info):
    """Best human handle from a yt-dlp info dict.

    yt-dlp is inconsistent across sites: Instagram puts the numeric pk in
    ``uploader_id`` and the handle in ``channel``; YouTube puts the handle/id in
    ``uploader_id`` and a display name in ``channel``/``uploader``. Prefer the
    value that looks like a handle (no spaces, not purely digits).
    """
    candidates = [info.get("channel"), info.get("uploader_id"), info.get("uploader")]
    for cand in candidates:
        s = _clean_user(cand)
        if s and not s.isdigit() and " " not in s:
            return s
    for cand in candidates:
        s = _clean_user(cand)
        if s:
            return s
    return None


def _creators_from_ydl_info(info):
    """Creators yt-dlp can name: primary uploader/channel + any co-author keys."""
    if not isinstance(info, dict):
        return []
    out = []
    username = _pick_handle(info)
    if username:
        uid = info.get("channel_id") or info.get("uploader_id")
        display = info.get("uploader") or info.get("channel")
        out.append(_creator(username, uid, "author",
                            display if display and display != username else None))
    # yt-dlp occasionally surfaces Instagram co-authors under different names.
    for key in ("coauthor_producers", "coauthors", "collaborators"):
        val = info.get(key)
        if isinstance(val, list):
            for c in val:
                if isinstance(c, dict):
                    out.append(_creator(c.get("username"), c.get("id") or c.get("pk"),
                                        "coauthor", c.get("full_name")))
                elif isinstance(c, str):
                    out.append(_creator(c, None, "coauthor"))
    return out


def _creators_from_ig_node(node):
    """Co-authors from a raw Instagram media node (coauthor_producers et al.)."""
    if not isinstance(node, dict):
        return []
    out = []
    for key in ("coauthor_producers", "coauthors", "collaborators"):
        val = node.get(key)
        if isinstance(val, list):
            for c in val:
                if isinstance(c, dict):
                    out.append(_creator(c.get("username"), c.get("id") or c.get("pk"),
                                        "coauthor", c.get("full_name")))
                elif isinstance(c, str):
                    out.append(_creator(c, None, "coauthor"))
    return out


def _extract_embedded_json(html, key):
    """Parse the JSON value that follows `"key":` in a page blob.

    Instagram server-renders the media object into the public post page; this
    pulls one field out of it without loading the whole (huge) document as JSON.
    Returns the parsed value or None.
    """
    if not html:
        return None
    m = re.search(r'"' + re.escape(key) + r'"\s*:\s*', html)
    if not m:
        return None
    i = m.end()
    if i >= len(html):
        return None
    ch = html[i]
    if ch not in "[{":
        m2 = re.match(r'[^,}\]]+', html[i:])
        if not m2:
            return None
        raw = m2.group(0).strip()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw.strip('"')
    open_c, close_c = ch, "]" if ch == "[" else "}"
    depth, j, in_str, esc = 0, i, False, False
    while j < len(html):
        c = html[j]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        else:
            if c == '"':
                in_str = True
            elif c == open_c:
                depth += 1
            elif c == close_c:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(html[i:j + 1])
                    except json.JSONDecodeError:
                        return None
        j += 1
    return None


def _creators_from_public(public):
    """Co-authors from the anonymous public page payload."""
    if not isinstance(public, dict):
        return []
    out = []
    for c in (public.get("coauthors") or []):
        if isinstance(c, dict):
            out.append(_creator(c.get("username"), c.get("id") or c.get("pk"),
                                "coauthor", c.get("full_name")))
        elif isinstance(c, str):
            out.append(_creator(c, None, "coauthor"))
    return out


def _hashtags_mentions(text):
    text = text or ""
    tags = sorted({t.lower() for t in re.findall(r"#([\w\u00c0-\uffff]+)", text)})
    mentions = sorted({m.lower() for m in re.findall(r"@([A-Za-z0-9._]+)", text)})
    return tags, mentions


def _ydl_meta(info):
    """Compact metadata projected from a yt-dlp info dict."""
    if not isinstance(info, dict):
        return {}
    res = info.get("resolution")
    width, height = info.get("width"), info.get("height")
    if not res and width and height:
        res = f"{width}x{height}"
    return {
        "duration": _num(info.get("duration")),
        "width": width, "height": height, "resolution": res,
        "fps": _num(info.get("fps")),
        "ext": info.get("ext"),
        "filesize": info.get("filesize") or info.get("filesize_approx"),
        "upload_date": info.get("upload_date"),
        "upload_timestamp": info.get("timestamp"),
        "like_count": _num(info.get("like_count")),
        "comment_count": _num(info.get("comment_count")),
        "view_count": _num(info.get("view_count") or info.get("play_count")),
        "repost_count": _num(info.get("repost_count")),
        "channel": info.get("channel"), "channel_id": info.get("channel_id"),
        "webpage_url": info.get("webpage_url") or info.get("original_url"),
        "thumbnail": info.get("thumbnail"),
        "extractor": info.get("extractor"),
        "age_limit": info.get("age_limit"),
        "availability": info.get("availability"),
        "live_status": info.get("live_status"),
        "metadata_sources": ["yt-dlp"],
    }


def _num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Instagram enrichment — co-authors + platform-only fields
# ---------------------------------------------------------------------------
#
# yt-dlp names only the first creator of an Instagram collab and drops the
# like / location / tagged-user data. We recover all of it from, in order of
# cost:
#
#   capture  the JSON yt-dlp already downloads while extracting the post
#            (coauthor_producers, usertags, counts, location, music).
#            ZERO extra requests — see _make_capturing_ydl.
#   cookies  the raw media node via instaloader (one credentialed request).
#   web      the anonymous public post page (one request, no login).
#
# Results are cached per shortcode (memory + coauthor_cache.json) so a URL that
# appears in several collections, or a re-run, is never resolved twice. A post
# we cannot read is remembered as "unavailable" for the current run only, so a
# later run may retry it. `--coauthor-source` / the UI picks a strategy:
#
#   auto     capture -> cookies -> web        (default; usually free)
#   ytdlp    capture only                     (never any extra request)
#   cookies  capture -> cookies               (never the anonymous page)
#   web      web only                         (ignores the free capture)
#   off      no enrichment at all
COAUTHOR_SOURCES = ("auto", "ytdlp", "cookies", "web", "off")
_COAUTHOR_SOURCE = "auto"

_COAUTHOR_TTL = 30 * 24 * 3600           # 30 days for a hit/miss verdict
_IG_ENRICH_CACHE = {}                    # shortcode -> enrichment dict
_IG_ENRICH_DIRTY = False

_IG_NODE_CACHE = {}                      # shortcode -> instaloader node / None
_IG_NODE_FAILS = 0
_IG_NODE_MAX_FAILS = 3                   # stop asking once clearly throttled
_IG_PUB_CACHE = {}                       # shortcode -> public payload / None
_IG_PUB_FAILS = 0
_IG_PUB_MAX_FAILS = 5


def set_coauthor_source(source):
    """Select where co-author data comes from (see COAUTHOR_SOURCES)."""
    global _COAUTHOR_SOURCE
    source = (source or "auto").strip().lower()
    _COAUTHOR_SOURCE = source if source in COAUTHOR_SOURCES else "auto"
    return _COAUTHOR_SOURCE


def get_coauthor_source():
    """The active co-author strategy (see COAUTHOR_SOURCES)."""
    return _COAUTHOR_SOURCE


def reset_meta_state():
    """Forget all cached enrichment and failure counters (tests / fresh run)."""
    global _IG_NODE_CACHE, _IG_NODE_FAILS, _IG_PUB_CACHE, _IG_PUB_FAILS
    global _IG_ENRICH_CACHE, _IG_ENRICH_DIRTY
    _IG_NODE_CACHE = {}
    _IG_NODE_FAILS = 0
    _IG_PUB_CACHE = {}
    _IG_PUB_FAILS = 0
    _IG_ENRICH_CACHE = {}
    _IG_ENRICH_DIRTY = False


def clear_coauthor_cache(log_dir=None):
    """Forget the cached verdicts and delete coauthor_cache.json (UI control).

    Returns True when a cache file was actually removed.
    """
    reset_meta_state()
    if not log_dir:
        return False
    path = os.path.join(str(log_dir), _COAUTHOR_CACHE_FILE)
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def _enrich_get(shortcode):
    entry = _IG_ENRICH_CACHE.get(shortcode)
    if not entry:
        return None
    if entry.get("coauthor_check") == "unavailable":
        return entry                    # in-memory only; safe within a run
    if time.time() - entry.get("ts", 0) > _COAUTHOR_TTL:
        _IG_ENRICH_CACHE.pop(shortcode, None)
        return None
    return entry


def _enrich_set(shortcode, entry):
    global _IG_ENRICH_DIRTY
    entry = dict(entry)
    entry["ts"] = time.time()
    _IG_ENRICH_CACHE[shortcode] = entry
    # Don't persist "unavailable": a later run may get a readable page.
    if entry.get("coauthor_check") != "unavailable":
        _IG_ENRICH_DIRTY = True
    return entry


def load_coauthor_cache(log_dir):
    """Merge a saved coauthor cache into memory (best effort)."""
    global _IG_ENRICH_DIRTY
    if not log_dir:
        return 0
    path = os.path.join(str(log_dir), _COAUTHOR_CACHE_FILE)
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return 0
    now, loaded = time.time(), 0
    for shortcode, entry in (data.get("entries") or {}).items():
        if not isinstance(entry, dict):
            continue
        if now - entry.get("ts", 0) > _COAUTHOR_TTL:
            continue
        _IG_ENRICH_CACHE.setdefault(shortcode, entry)
        loaded += 1
    return loaded


def save_coauthor_cache(log_dir):
    """Persist the co-author cache so re-runs cost zero extra requests."""
    global _IG_ENRICH_DIRTY
    if not _IG_ENRICH_DIRTY or not log_dir:
        return None
    now = time.time()
    entries = {sc: e for sc, e in _IG_ENRICH_CACHE.items()
               if e.get("coauthor_check") != "unavailable"
               and now - e.get("ts", 0) <= _COAUTHOR_TTL}
    payload = {"schema": "bulkmedia.coauthor-cache/1",
               "updated": datetime.now(timezone.utc).isoformat(),
               "entries": entries}
    path = os.path.join(str(log_dir), _COAUTHOR_CACHE_FILE)
    try:
        _atomic_write_json(payload, path)
        _IG_ENRICH_DIRTY = False
        return path
    except OSError:
        return None


def _fetch_instagram_node(shortcode, cookies_file=None):
    """Raw Instagram media node for one post, or None. Never raises."""
    if not _INSTALOADER_AVAILABLE or not shortcode or shortcode == "unknown":
        return None
    if cookies_file and not _may_use_login("instagram", shortcode):
        return None  # today's login limit is used up
    if _PROXY and not cookies_file:
        return None  # instaloader would bypass the proxy
    try:
        import instaloader
        L = instaloader.Instaloader(
            quiet=True, download_pictures=False, download_videos=False,
            download_video_thumbnails=False, download_geotags=False,
            download_comments=False, save_metadata=False,
            post_metadata_txt_pattern="", max_connection_attempts=1)
        if cookies_file:
            _apply_instaloader_cookies(L, cookies_file)
        post = instaloader.Post.from_shortcode(L.context, shortcode)
        node = dict(getattr(post, "_node", {}) or {})
        # Pull a stay-in-memory snapshot of the attributes we care about (the
        # instaloader Post pulls lazily and may need extra requests).
        try:
            node.setdefault("_likes", post.likes)
            node.setdefault("_comments", post.comments)
            node.setdefault("_video_view_count", post.video_view_count)
            node.setdefault("_tagged_users", list(post.tagged_users or []))
            node.setdefault("_is_sponsored", post.is_sponsored)
            node.setdefault("_sponsors", [p.username for p in post.sponsor_users])
            node.setdefault("_accessibility_caption", post.accessibility_caption)
            node.setdefault("_typename", post.typename)
            node.setdefault("_mediacount", post.mediacount)
            loc = post.location
            if loc is not None:
                node.setdefault("_location", {"id": str(loc.id), "name": loc.name})
        except Exception:
            pass
        return node
    except Exception:
        return None


def get_instagram_node(shortcode, cookies_file=None):
    """Cached, failure-limited wrapper around _fetch_instagram_node."""
    global _IG_NODE_FAILS
    if not shortcode or shortcode == "unknown":
        return None
    if shortcode in _IG_NODE_CACHE:
        return _IG_NODE_CACHE[shortcode]
    if _IG_NODE_FAILS >= _IG_NODE_MAX_FAILS:
        return None
    node = _fetch_instagram_node(shortcode, cookies_file)
    if node is None:
        _IG_NODE_FAILS += 1
    _IG_NODE_CACHE[shortcode] = node
    return node


_IG_PUBLIC_URLS = (
    "https://www.instagram.com/p/{sc}/",
    "https://www.instagram.com/reel/{sc}/",
)


def _fetch_instagram_public(shortcode, timeout=20):
    """Fetch the public post page and pull the fields we care about.

    Works without cookies for public posts — this is how co-authors are known
    anonymously. Returns a dict (possibly empty) or None on hard failure.
    """
    html = None
    try:
        from curl_cffi import requests as creq
        headers = {
            "User-Agent": _IG_BROWSER_UA,
            "Accept-Language": "en-US,en;q=0.9",
            "X-IG-App-ID": IG_WEB_APP_ID,
            "Referer": "https://www.instagram.com/",
        }
        for tmpl in _IG_PUBLIC_URLS:
            try:
                resp = creq.get(tmpl.format(sc=shortcode), headers=headers,
                                impersonate="chrome", timeout=timeout,
                                proxy=_PROXY)
            except Exception:
                continue
            if resp.status_code != 200:
                continue
            if html is None:
                html = resp.text  # keep the first readable page
            if "coauthor_producers" in resp.text or "web_info" in resp.text:
                html = resp.text  # richer page: stop searching
                break
    except ImportError:
        # No impersonation backend: try a plain fetch as a last resort.
        if _PROXY:
            return None  # urllib cannot use every kind of proxy
        try:
            import urllib.request
            req = urllib.request.Request(
                _IG_PUBLIC_URLS[0].format(sc=shortcode),
                headers={"User-Agent": _IG_BROWSER_UA, "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
            import gzip as _gzip
            try:
                raw = _gzip.decompress(raw)
            except OSError:
                pass
            html = raw.decode("utf-8", "replace")
        except Exception:
            return None
    except Exception:
        return None
    if not html:
        return None
    return {
        "found": "coauthor_producers" in html or "web_info" in html,
        "coauthors": _extract_embedded_json(html, "coauthor_producers") or
                     _extract_embedded_json(html, "coauthors"),
        "like_count": _num(_extract_embedded_json(html, "like_count")),
        "comment_count": _num(_extract_embedded_json(html, "comment_count")),
        "taken_at": _num(_extract_embedded_json(html, "taken_at")),
        "media_type": _extract_embedded_json(html, "media_type"),
        "product_type": _extract_embedded_json(html, "product_type"),
    }


def get_instagram_public(shortcode, timeout=20):
    """Cached, failure-limited wrapper around _fetch_instagram_public."""
    global _IG_PUB_FAILS
    if not shortcode or shortcode == "unknown":
        return None
    if shortcode in _IG_PUB_CACHE:
        return _IG_PUB_CACHE[shortcode]
    if _IG_PUB_FAILS >= _IG_PUB_MAX_FAILS:
        return None
    public = _fetch_instagram_public(shortcode, timeout)
    if public is None:
        _IG_PUB_FAILS += 1
    _IG_PUB_CACHE[shortcode] = public
    return public


def _ig_caption(node):
    """Caption text from any Instagram media-node shape, or None."""
    if not isinstance(node, dict):
        return None
    try:
        edge = node.get("edge_media_to_caption") or {}
        if edge.get("edges"):
            return edge["edges"][0]["node"].get("text")
        cap = node.get("caption")
        if isinstance(cap, dict):
            return cap.get("text")
        if isinstance(cap, str):
            return cap
    except Exception:
        pass
    return None


def _ig_music(node):
    """Track title from an Instagram media node (clips_metadata), or None."""
    cm = node.get("clips_metadata") if isinstance(node, dict) else None
    if not isinstance(cm, dict):
        return None
    for key in ("music_info", "original_sound_info"):
        info = cm.get(key)
        if not isinstance(info, dict):
            continue
        asset = info.get("music_asset_info")
        title = artist = None
        if isinstance(asset, dict):
            title = asset.get("title")
            artist = asset.get("display_artist") or asset.get("subtitle")
        title = title or info.get("original_audio_title")
        if not artist and isinstance(info.get("ig_artist"), dict):
            artist = info["ig_artist"].get("username")
        if title:
            return f"{title} — {artist}" if artist else str(title)
    return None


def _ig_tagged_users(node):
    """Tagged usernames from any node shape (lowercased, deduped, sorted)."""
    names = set()
    for user in (node.get("_tagged_users") or []):
        if isinstance(user, dict):
            user = user.get("username")
        if user:
            names.add(str(user).strip().lstrip("@").lower())
    usertags = node.get("usertags")
    if isinstance(usertags, dict):
        for tag in (usertags.get("in") or []):
            username = ((tag or {}).get("user") or {}).get("username")
            if username:
                names.add(str(username).lower())
    edges = (node.get("edge_media_to_tagged_user") or {}).get("edges")
    for edge in (edges or []):
        username = (((edge or {}).get("node") or {}).get("user") or {}).get("username")
        if username:
            names.add(str(username).lower())
    return sorted(n for n in names if n)


def _ig_location(node):
    """Normalised ``{"id","name"}`` location from any node shape, or None."""
    loc = node.get("_location")
    if isinstance(loc, dict) and (loc.get("id") or loc.get("name")):
        return {"id": str(loc["id"]) if loc.get("id") else None, "name": loc.get("name")}
    loc = node.get("location")
    if isinstance(loc, dict):
        lid = loc.get("id") or loc.get("pk")
        if lid is not None or loc.get("name"):
            return {"id": str(lid) if lid is not None else None, "name": loc.get("name")}
    return None


def _drop_empty(d):
    """Strip None / empty-list / empty-string values (keep 0 and False)."""
    return {k: v for k, v in d.items() if v not in (None, [], "")}


def _ig_node_fields(node):
    """Canonical field map for any Instagram media node, or ``{}``.

    Deliberately shape-agnostic: it reads the raw API/GraphQL node captured
    from yt-dlp *and* the instaloader snapshot (whose derived values live under
    ``_likes`` / ``_tagged_users`` / ...). It says nothing about provenance —
    ``_enrich_from_node`` attaches the source.
    """
    if not isinstance(node, dict):
        return {}
    caption = _ig_caption(node)
    tags, mentions = _hashtags_mentions(caption)
    carousel = _num(node.get("_mediacount") or node.get("carousel_media_count"))
    if carousel is None and isinstance(node.get("carousel_media"), list):
        carousel = len(node["carousel_media"]) or None
    if carousel is None and node.get("media_type") == 8:
        carousel = 0  # a carousel, but this shape omits the slide count
    return _drop_empty({
        "like_count": _num(node.get("_likes") or node.get("like_count")),
        "comment_count": _num(node.get("_comments") or node.get("comment_count")),
        "view_count": _num(node.get("_video_view_count")
                           or node.get("video_view_count")
                           or node.get("play_count") or node.get("view_count")),
        "carousel_count": carousel,
        "tagged_users": _ig_tagged_users(node),
        "location": _ig_location(node),
        "accessibility_caption": (node.get("_accessibility_caption")
                                  or node.get("accessibility_caption")),
        "sponsors": sorted(set(node.get("_sponsors") or [])),
        "is_sponsored": node.get("_is_sponsored") or node.get("is_paid_partnership"),
        "music": _ig_music(node),
        "upload_timestamp": _num(node.get("taken_at")) or node.get("timestamp") or None,
        "hashtags": tags,
        "mentions": mentions,
        "ig_caption": caption,
    })


def _enrich_from_node(node, source):
    """A cacheable enrichment record built from one raw Instagram media node."""
    extra = _ig_node_fields(node)
    coauthors = _creators_from_ig_node(node)
    return {
        "creators": coauthors,
        "coauthor_check": "detected" if coauthors else "none_found",
        "like_count": extra.pop("like_count", None),
        "comment_count": extra.pop("comment_count", None),
        "view_count": extra.pop("view_count", None),
        "source": source,
        "extra": extra,
    }


def _fetch_ig_enrichment(shortcode, cookies_file, source, ig_node=None):
    """Resolve co-authors + platform-only fields for one Instagram shortcode.

    Returns a cacheable record, or None when we did not look (source "off", a
    missing/unknown shortcode, or cookies required but absent). A record with
    ``coauthor_check == "unavailable"`` means we looked but the post was behind
    a login wall; anything else carries the creators and stats.
    """
    if source == "off" or not shortcode or shortcode == "unknown":
        return None
    # 1. capture: the media JSON yt-dlp already downloaded. Zero extra requests.
    if ig_node and source in ("auto", "ytdlp", "cookies"):
        return _enrich_from_node(ig_node, "yt-dlp-api")
    if source == "ytdlp":
        return None  # capture-only source, and nothing was captured
    # 2. cookies: the raw media node via instaloader.
    if source in ("auto", "cookies") and cookies_file:
        node = get_instagram_node(shortcode, cookies_file)
        if node:
            return _enrich_from_node(node, "instaloader")
    if source == "cookies":
        return None  # cookies were requested but yielded nothing
    # 3. web: the anonymous public post page.
    public = get_instagram_public(shortcode)
    if public and public.get("found"):
        coauthors = _creators_from_public(public)
        return {"creators": coauthors,
                "coauthor_check": "detected" if public.get("coauthors") else "none_found",
                "like_count": public.get("like_count"),
                "comment_count": public.get("comment_count"),
                "taken_at": public.get("taken_at"),
                "source": "instagram-web", "extra": {}}
    # Only source auto/web reaches here: a login wall / age gate. We looked but
    # genuinely cannot tell, so the verdict is "unavailable", not "none_found".
    return {"creators": [], "coauthor_check": "unavailable",
            "source": None, "extra": {}}


def collect_media_metadata(url, platform, info=None, cookies_file=None,
                           want_instagram=False, coauthor_source=None, ig_node=None):
    """Merge everything we know about one media item into a metadata dict.

    ``info`` is the yt-dlp info dict (may be None on failure). ``ig_node`` is
    the Instagram media JSON captured from yt-dlp's OWN request (see
    ``_make_capturing_ydl``) — when present it is used for free, with no extra
    network call. Otherwise ``coauthor_source`` picks a fallback (see
    COAUTHOR_SOURCES); the result is cached so a URL saved in several
    collections, or a re-run, never pays for it twice.
    """
    meta = dict(_MEDIA_META_DEFAULTS)
    meta.update({k: v for k, v in _ydl_meta(info).items()})
    creators = _creators_from_ydl_info(info) if info else []
    sources = ["yt-dlp"] if info else []

    if platform == "instagram" and want_instagram:
        shortcode = extract_media_id(url)
        source = (coauthor_source or _COAUTHOR_SOURCE or "auto").strip().lower()
        if source not in COAUTHOR_SOURCES:
            source = "auto"
        if source == "off":
            enrich = None
        elif ig_node and source in ("auto", "ytdlp", "cookies"):
            # Free: reuse the payload yt-dlp already fetched.
            enrich = _enrich_set(shortcode, _enrich_from_node(ig_node, "yt-dlp-api"))
        else:
            enrich = _enrich_get(shortcode)
            if enrich is None:
                enrich = _fetch_ig_enrichment(shortcode, cookies_file, source)
                if enrich is not None:
                    enrich = _enrich_set(shortcode, enrich)
        if enrich:
            creators = _merge_creators(creators, enrich.get("creators"))
            if enrich.get("coauthor_check"):
                meta["coauthor_check"] = enrich["coauthor_check"]
            if enrich.get("source"):
                sources.append(enrich["source"])
            for key in ("like_count", "comment_count", "view_count"):
                if enrich.get(key) is not None and meta.get(key) is None:
                    meta[key] = enrich[key]
            if enrich.get("taken_at") and meta.get("upload_timestamp") is None:
                meta["upload_timestamp"] = enrich["taken_at"]
            for key, val in (enrich.get("extra") or {}).items():
                if val not in (None, [], "") and meta.get(key) in (None, [], ""):
                    meta[key] = val

    meta["creators"] = _merge_creators(creators)
    if meta["creators"]:
        meta["creator_count"] = len(meta["creators"])
    elif meta.get("coauthor_check") == "none_found":
        meta["creator_count"] = 1          # single creator, just not named
    else:
        meta["creator_count"] = None
    meta["metadata_sources"] = sorted(set(meta.get("metadata_sources") or []) | set(sources))
    return meta


def write_media_metadata(log, log_file, collection, collection_name=None,
                         platform=None, title=None):
    """Write the per-collection ``<collection>.media.json`` details file.

    Projects every log entry into a stable, human-readable record: creators
    (all of them), usernames + ids, captions, stats, hashes and errors.
    Returns the path written (or None when there is nothing to write).
    """
    items = []
    counts = {"total": 0, "ok": 0, "failed": 0, "dry_run": 0, "skipped": 0}
    for it in (log or {}).get("items", []):
        if not isinstance(it, dict):
            continue
        status = it.get("status") or "unknown"
        counts["total"] += 1
        if status in counts:
            counts[status] += 1
        creators = it.get("creators") or []
        record = {
            "url": it.get("url"),
            "media_id": it.get("media_id") or it.get("shortcode"),
            "platform": it.get("platform"),
            "status": status,
            "media_type": it.get("media_type"),
            "format": it.get("format"),
            "collection": it.get("collection") or collection,
            "creators": creators,
            "creator_count": it.get("creator_count") or (len(creators) or None),
            "coauthor_check": it.get("coauthor_check"),
            "primary_creator": creators[0]["username"] if creators else (it.get("username")),
            "author": it.get("author"),
            "username": it.get("username"),
            "title": it.get("title"),
            "caption": it.get("caption"),
            "upload_date": it.get("upload_date"),
            "upload_timestamp": it.get("upload_timestamp"),
            "duration": it.get("duration"),
            "width": it.get("width"), "height": it.get("height"),
            "resolution": it.get("resolution"), "fps": it.get("fps"),
            "ext": it.get("ext"), "filesize": it.get("filesize"),
            "like_count": it.get("like_count"),
            "comment_count": it.get("comment_count"),
            "view_count": it.get("view_count"),
            "repost_count": it.get("repost_count"),
            "carousel_count": it.get("carousel_count"),
            "hashtags": it.get("hashtags") or [],
            "mentions": it.get("mentions") or [],
            "tagged_users": it.get("tagged_users") or [],
            "sponsors": it.get("sponsors") or [],
            "is_sponsored": it.get("is_sponsored"),
            "location": it.get("location"),
            "accessibility_caption": it.get("accessibility_caption"),
            "music": it.get("music"),
            "channel": it.get("channel"),
            "webpage_url": it.get("webpage_url"),
            "thumbnail": it.get("thumbnail"),
            "saved_path": it.get("saved_path"),
            "used_cookies": bool(it.get("used_cookies")),
            "cookie_fallback": bool(it.get("cookie_fallback")),
            "timed_out": bool(it.get("timed_out")),
            "error_category": it.get("error_category"),
            "error_detail": it.get("error_detail"),
            "metadata_sources": it.get("metadata_sources") or [],
            "timestamp": it.get("timestamp"),
        }
        items.append(record)
    if not items:
        return None
    payload = {
        "schema": "bulkmedia.media-metadata/1",
        "collection": collection,
        "collection_name": collection_name or collection,
        "platform": platform or "mixed",
        "generated": datetime.now(timezone.utc).isoformat(),
        "counts": counts,
        "items": items,
    }
    base = os.path.splitext(os.path.abspath(log_file))[0]
    path = base + ".media.json"
    _atomic_write_json(payload, path)
    return path


def write_combined_metadata(log_dir, collection_names=None, per_collection=None):
    """Merge all ``*.media.json`` in a folder into one ``media_metadata.json``."""
    if not log_dir or not os.path.isdir(log_dir):
        return None
    collection_names = collection_names or {}
    merged, total = [], {"total": 0, "ok": 0, "failed": 0, "dry_run": 0, "skipped": 0}
    for fname in sorted(os.listdir(log_dir)):
        if not fname.endswith(".media.json"):
            continue
        try:
            with open(os.path.join(log_dir, fname), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        merged.extend(data.get("items", []))
        for k in total:
            total[k] += int((data.get("counts") or {}).get(k, 0) or 0)
    if not merged:
        return None
    payload = {
        "schema": "bulkmedia.media-metadata/1",
        "generated": datetime.now(timezone.utc).isoformat(),
        "collections": sorted({i.get("collection") for i in merged if i.get("collection")}),
        "collection_names": collection_names,
        "counts": total,
        "items": merged,
    }
    path = os.path.join(os.path.abspath(log_dir), "media_metadata.json")
    _atomic_write_json(payload, path)
    return path


def _atomic_write_json(payload, path):
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".media-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# cookies.txt auto-discovery
# ---------------------------------------------------------------------------

# Preferred file names, then any *.txt whose name mentions "cookie".
_COOKIE_PREFERRED = ("cookies.txt", "cookie.txt", "cookies-netscape.txt",
                     "instagram-cookies.txt", "www.instagram.com_cookies.txt")


def scan_cookies(*dirs):
    """Find candidate cookies.txt files in the given folders (never raises).

    Returns a list of absolute paths, preferred names first, de-duplicated.
    """
    found, seen = [], set()
    dirs = [d for d in dirs if d]
    for preferred in (True, False):
        for d in dirs:
            try:
                names = os.listdir(d)
            except OSError:
                continue
            for name in sorted(names):
                low = name.lower()
                if not low.endswith(".txt") or "cookie" not in low:
                    continue
                is_preferred = name in _COOKIE_PREFERRED
                if is_preferred != preferred:
                    continue
                path = os.path.abspath(os.path.join(d, name))
                if path in seen:
                    continue
                seen.add(path)
                found.append(path)
    return found


def find_cookies_file(*dirs):
    """First auto-discovered cookies file among the dirs, or None."""
    candidates = scan_cookies(*dirs)
    return candidates[0] if candidates else None


# ---------------------------------------------------------------------------
# Instagram collection-name resolution (for legacy exports without names)
# ---------------------------------------------------------------------------

IG_WEB_APP_ID = "936619743392459"
_IG_BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


def _netscape_cookie_header(path):
    """Build a Cookie: header string from a Netscape cookies.txt file."""
    pairs = []
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                # Many exporters mark the login cookie "#HttpOnly_<domain>";
                # that is a cookie line, not a comment.
                if line.startswith("#HttpOnly_"):
                    line = line[len("#HttpOnly_"):]
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) >= 7 and parts[0].lstrip(".").endswith("instagram.com"):
                    pairs.append(f"{parts[5]}={parts[6]}")
    except OSError:
        return ""
    return "; ".join(pairs)


def resolve_collection_names(cookies_file=None, timeout=20):
    """Ask Instagram for the signed-in user's saved-collection names.

    Returns {"ok": bool, "names": {id: name}, "count": n, "error": str|None}.
    Best-effort: needs a valid cookies.txt for the logged-in account. This is
    how a legacy export that only carries collection IDs gets human names.
    """
    if not cookies_file or not os.path.exists(cookies_file):
        return {"ok": False, "names": {}, "count": 0,
                "error": "No cookies.txt found — sign in and export your cookies first."}
    cookie_header = _netscape_cookie_header(cookies_file)
    if not cookie_header:
        return {"ok": False, "names": {}, "count": 0,
                "error": "cookies.txt has no instagram cookies."}
    import urllib.request
    import urllib.error
    urls = (
        "https://www.instagram.com/api/v1/collections/list/"
        "?collection_type=ALL_MEDIA_AUTO_COLLECTION",
        "https://i.instagram.com/api/v1/collections/list/",
    )
    headers = {
        "User-Agent": _IG_BROWSER_UA,
        "X-IG-App-ID": IG_WEB_APP_ID,
        "Accept": "*/*",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": "https://www.instagram.com/",
        "Cookie": cookie_header,
    }
    last_err = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except Exception as exc:  # network / auth / parse — try next endpoint
            last_err = str(exc)
            continue
        names = {}
        for item in (data.get("items") or []):
            if not isinstance(item, dict):
                continue
            cid = item.get("collection_id") or item.get("id")
            name = item.get("collection_name") or item.get("name")
            if cid is not None and name:
                names[str(cid)] = str(name)
        if names:
            return {"ok": True, "names": names, "count": len(names), "error": None}
        last_err = "Instagram returned no collections (are cookies still valid?)"
    return {"ok": False, "names": {}, "count": 0, "error": last_err or "unknown error"}


# ---------------------------------------------------------------------------
# Core per-URL handler
# ---------------------------------------------------------------------------

def _result_base(url, media_id, platform, username=None, author=None, title=None,
                 caption="", media_type="unknown", media_format="mp4"):
    base = {"url": url, "shortcode": media_id, "media_id": media_id,
            "platform": platform, "username": username, "author": author,
            "title": title, "caption": caption, "media_type": media_type,
            "format": (media_format or "mp4").lower(),
            "timestamp": datetime.now(timezone.utc).isoformat()}
    for key, value in _MEDIA_META_DEFAULTS.items():
        base.setdefault(key, list(value) if isinstance(value, list) else value)
    return base


def _download_url_once_impl(url, output_dir, cookies_file, dry_run,
                            filename_template="{shortcode}", file_index=0,
                            media_format="mp4", thumbnail_only=False,
                            format_adv=None, sink=None, capture_meta=False):
    platform = detect_platform(url)
    media_id = extract_media_id(url)
    shortcode = media_id  # legacy alias; logs/UI read both keys
    timestamp = datetime.now(timezone.utc).isoformat()
    fmt = (media_format or "mp4").lower()
    if fmt not in MEDIA_FORMATS:
        fmt = "mp4"

    username = None
    title = None
    author = None
    caption = ""
    media_type = "unknown"

    try:
        info = yt_extract_info(url, cookies_file, sink=sink,
                               capture=(capture_meta and platform == "instagram"))
        username = (info.get("uploader_id") or info.get("uploader") or "unknown").lstrip("@")
        title = info.get("title") or shortcode
        author = extract_author_from_title(title, username)
        caption = (info.get("description") or "").strip()

        if sink is not None:
            sink["info"] = info

        if thumbnail_only and platform in ("youtube", "tiktok", "generic", "instagram"):
            media_type = "thumbnail"
        elif is_playlist_info(info):
            media_type = "playlist"
        else:
            entries = info.get("entries")
            formats = info.get("formats") or []
            if entries is not None:
                media_type = "carousel"
            elif not formats:
                media_type = "image_only"
            else:
                media_type = "video"

    except yt_dlp.utils.DownloadError as e:
        err_str = strip_ansi(str(e))
        cat = classify_error(err_str, platform)
        if cat == "image_only" and platform == "instagram":
            if dry_run:
                r = _result_base(url, media_id, platform, username, author, title,
                                 caption, "image", fmt)
                r.update({"status": "dry_run", "timestamp": timestamp})
                return r
            try:
                saved = instaloader_download(url, output_dir, cookies_file,
                                             download_videos=True)
                r = _result_base(url, media_id, platform, username, author, title,
                                 caption, "image", fmt)
                r.update({"status": "ok", "saved_path": saved[0] if saved else None,
                          "timestamp": timestamp})
                return r
            except Exception as insta_err:
                r = _result_base(url, media_id, platform, username, author, title,
                                 caption, "image", fmt)
                r.update({"status": "failed", "error_category": _instaloader_category(insta_err),
                          "error_detail": str(insta_err), "timestamp": timestamp})
                return r
        r = _result_base(url, media_id, platform, username, author, title,
                         caption, media_type, fmt)
        r.update({"status": "failed", "error_category": cat,
                  "error_detail": err_str, "timestamp": timestamp})
        return r
    except Exception as e:
        r = _result_base(url, media_id, platform, username, author, title,
                         caption, media_type, fmt)
        r.update({"status": "failed", "error_category": "extract_error",
                  "error_detail": strip_ansi(str(e)), "timestamp": timestamp})
        return r

    if dry_run:
        r = _result_base(url, media_id, platform, username, author, title,
                         caption, media_type, fmt)
        r.update({"status": "dry_run", "timestamp": timestamp})
        return r

    if thumbnail_only:
        try:
            if platform == "instagram" and _post_slides(info):
                save_instagram_post(info, output_dir, shortcode, cookies_file,
                                    filename_template, file_index, cover_only=True)
            else:
                outtmpl = build_outtmpl(filename_template, output_dir, file_index, platform)
                yt_download_thumbnail(url, outtmpl, cookies_file, format_adv)
            saved_files = find_saved_files(output_dir, shortcode)
            # Thumbnail ext is .jpg/.webp — fall back to any new image file.
            if not saved_files:
                try:
                    saved_files = sorted(
                        os.path.join(output_dir, f) for f in os.listdir(output_dir)
                        if os.path.splitext(f)[1].lower() in
                        {".jpg", ".jpeg", ".png", ".webp"})
                except OSError:
                    saved_files = []
            r = _result_base(url, media_id, platform, username, author, title,
                             caption, "thumbnail", fmt)
            r.update({"status": "ok",
                      "saved_path": saved_files[0] if saved_files else None,
                      "timestamp": timestamp})
            return r
        except Exception as e:
            r = _result_base(url, media_id, platform, username, author, title,
                             caption, "thumbnail", fmt)
            r.update({"status": "failed", "error_category": "other_error",
                      "error_detail": strip_ansi(str(e)), "timestamp": timestamp})
            return r

    if platform == "instagram" and media_type in ("image_only", "carousel") \
            and _post_slides(info):
        kind = "carousel" if media_type == "carousel" else "image"
        r = _result_base(url, media_id, platform, username, author, title,
                         caption, kind, fmt)
        r["timestamp"] = timestamp
        try:
            saved = save_instagram_post(info, output_dir, shortcode, cookies_file,
                                        filename_template, file_index, fmt, format_adv)
            r.update({"status": "ok", "saved_path": saved[0]})
            if kind == "carousel":
                r["carousel_count"] = len(saved)
        except Exception as e:
            detail = strip_ansi(str(e))
            cat = classify_error(detail, platform)
            r.update({"status": "failed", "error_detail": detail,
                      "error_category": cat if cat in ("rate_limited", "network_error")
                      else "no_files_saved"})
        return r

    if media_type == "image_only":
        if platform != "instagram":
            # yt-dlp says no downloadable formats and instaloader is IG-only:
            # keep the entry, don't crash on Post.from_shortcode.
            r = _result_base(url, media_id, platform, username, author, title,
                             caption, "image", fmt)
            r.update({"status": "failed", "error_category": "image_only",
                      "error_detail": "No downloadable video/audio formats found "
                                      "(image or gated post).",
                      "timestamp": timestamp})
            return r
        try:
            saved_files = instaloader_download(url, output_dir, cookies_file)
            r = _result_base(url, media_id, platform, username, author, title,
                             caption, "image", fmt)
            r.update({"status": "ok",
                      "saved_path": saved_files[0] if saved_files else None,
                      "timestamp": timestamp})
            return r
        except Exception as e:
            r = _result_base(url, media_id, platform, username, author, title,
                             caption, "image", fmt)
            r.update({"status": "failed", "error_category": _instaloader_category(e),
                      "error_detail": str(e), "timestamp": timestamp})
            return r

    if media_type == "playlist":
        # Profile/channel/playlist URL pasted directly: let yt-dlp fetch the
        # whole list (noplaylist=False) into the collection folder.
        try:
            base = build_outtmpl(filename_template, output_dir, file_index, platform)
            before = set(_finished_files(output_dir))
            opts = _ydl_opts(outtmpl=base, cookies_file=cookies_file, noplaylist=False,
                             media_format=fmt, format_adv=format_adv)
            opts["ignoreerrors"] = True  # one broken video must not end the list
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
            saved = [os.path.join(output_dir, f)
                     for f in _finished_files(output_dir) if f not in before]
            r = _result_base(url, media_id, platform, username, author, title,
                             caption, "playlist", fmt)
            if not saved:
                r.update({"status": "failed", "error_category": "no_files_saved",
                          "error_detail": "yt-dlp saved no new files for this list",
                          "timestamp": timestamp})
                return r
            r.update({"status": "ok", "playlist_count": len(saved),
                      "saved_path": saved[0] if saved else None,
                      "timestamp": timestamp})
            return r
        except Exception as e:
            r = _result_base(url, media_id, platform, username, author, title,
                             caption, "playlist", fmt)
            r.update({"status": "failed", "error_category": "other_error",
                      "error_detail": strip_ansi(str(e)), "timestamp": timestamp})
            return r

    if media_type == "carousel":
        try:
            saved = yt_download_carousel(url, output_dir, shortcode, cookies_file,
                                         filename_template, file_index,
                                         platform, fmt, format_adv)
            if saved:
                r = _result_base(url, media_id, platform, username, author, title,
                                 caption, "carousel", fmt)
                r.update({"status": "ok", "carousel_count": len(saved),
                          "saved_path": saved[0], "timestamp": timestamp})
                return r
            if platform == "instagram":
                # yt-dlp got nothing — likely an image-only carousel; try instaloader
                saved_insta = instaloader_download(url, output_dir, cookies_file,
                                                   download_videos=True)
                if saved_insta:
                    r = _result_base(url, media_id, platform, username, author, title,
                                     caption, "carousel", fmt)
                    r.update({"status": "ok", "carousel_count": len(saved_insta),
                              "saved_path": saved_insta[0], "timestamp": timestamp})
                    return r
            r = _result_base(url, media_id, platform, username, author, title,
                             caption, "carousel", fmt)
            r.update({"status": "failed", "error_category": "no_files_saved",
                      "error_detail": "yt-dlp saved no files for this carousel",
                      "timestamp": timestamp})
            return r
        except Exception as e:
            r = _result_base(url, media_id, platform, username, author, title,
                             caption, "carousel", fmt)
            r.update({"status": "failed", "error_category": "other_error",
                      "error_detail": strip_ansi(str(e)), "timestamp": timestamp})
            return r

    outtmpl = build_outtmpl(filename_template, output_dir, file_index, platform)
    try:
        yt_download(url, outtmpl, cookies_file, fmt, format_adv, info=info)
        saved_files = find_saved_files(output_dir, shortcode)
        r = _result_base(url, media_id, platform, username, author, title,
                         caption, "video", fmt)
        r.update({"status": "ok",
                  "saved_path": saved_files[0] if saved_files else None,
                  "timestamp": timestamp})
        return r
    except yt_dlp.utils.DownloadError as e:
        err_str = strip_ansi(str(e))
        cat = classify_error(err_str, platform)
        if cat == "image_only" and platform == "instagram":
            try:
                saved_files = instaloader_download(url, output_dir, cookies_file,
                                                   download_videos=True)
                r = _result_base(url, media_id, platform, username, author, title,
                                 caption, "image", fmt)
                r.update({"status": "ok",
                          "saved_path": saved_files[0] if saved_files else None,
                          "timestamp": timestamp})
                return r
            except Exception as insta_err:
                r = _result_base(url, media_id, platform, username, author, title,
                                 caption, "image", fmt)
                r.update({"status": "failed", "error_category": _instaloader_category(insta_err),
                          "error_detail": str(insta_err), "timestamp": timestamp})
                return r
        r = _result_base(url, media_id, platform, username, author, title,
                         caption, "video", fmt)
        r.update({"status": "failed", "error_category": cat,
                  "error_detail": err_str, "timestamp": timestamp})
        return r
    except Exception as e:
        r = _result_base(url, media_id, platform, username, author, title,
                         caption, "video", fmt)
        r.update({"status": "failed", "error_category": "other_error",
                  "error_detail": strip_ansi(str(e)), "timestamp": timestamp})
        return r


def _download_url_once(url, output_dir, cookies_file, dry_run,
                       filename_template="{shortcode}", file_index=0,
                       media_format="mp4", thumbnail_only=False, format_adv=None,
                       collect_metadata=True, cookies_for_meta=None):
    """Download one URL, then enrich the result with rich media metadata.

    Thin wrapper around :func:`_download_url_once_impl`: the implementation
    does the download and returns the compact result, while this layer merges
    everything yt-dlp/instaloader know about the item (creators incl.
    co-authors, stats, hashtags, location, errors). The Instagram media JSON
    yt-dlp already downloaded is captured too, so no extra request is made for
    posts it can extract; ``collect_metadata=False`` skips enrichment entirely.
    """
    sink = {}
    result = _download_url_once_impl(
        url, output_dir, cookies_file, dry_run, filename_template, file_index,
        media_format, thumbnail_only, format_adv, sink,
        capture_meta=collect_metadata)
    platform = result.get("platform") or detect_platform(url)
    # Instagram enrichment, in order of cost: the media JSON yt-dlp already
    # fetched (captured in `sink`, zero extra requests) -> the credentialed
    # node -> the public page. `collect_metadata=False` skips all of it.
    # A failed post is not worth more requests: use the capture or nothing.
    want_ig = (platform == "instagram" and collect_metadata
               and (result.get("status") != "failed" or bool(sink.get("ig_media"))))
    meta = collect_media_metadata(url, platform, sink.get("info"),
                                  cookies_file=(cookies_for_meta or cookies_file),
                                  want_instagram=want_ig,
                                  ig_node=sink.get("ig_media"))
    ig_caption = meta.pop("ig_caption", None)
    if ig_caption and not (result.get("caption") or "").strip():
        result["caption"] = ig_caption
    # What the download itself found out wins over "unknown".
    result.update({k: v for k, v in meta.items()
                   if v is not None or result.get(k) is None})
    if result.get("error_detail"):
        result["error_detail"] = _hide_proxy_password(result["error_detail"])
    # Keep the actor keys consistent with the resolved creator list: the
    # primary handle wins over yt-dlp's raw (often numeric) uploader_id.
    creators = result.get("creators") or []
    if creators and creators[0].get("username"):
        primary = creators[0]
        result["username"] = primary["username"]
        result["author"] = primary.get("full_name") or primary["username"]
    return result


def download_url(url, output_dir, cookies_file, dry_run,
                 filename_template="{shortcode}", file_index=0,
                 cookies_mode=COOKIES_MODE_FALLBACK,
                 media_format="mp4", thumbnail_only=False, format_adv=None,
                 collect_metadata=True, cookies_for_meta=None, login_gate=None):
    """Download a single URL, applying the cookie policy.

    Default policy (``"fallback"``): the first attempt always runs WITHOUT
    cookies. Cookies are sent on a second attempt only when the first one
    failed because the content is age-restricted or private/login-gated.
    ``"always"`` uses cookies on the first attempt; ``"never"`` ignores them.

    ``login_gate`` (a LoginGate) can veto that second attempt when the site is
    blocking the connection rather than the post: the result then comes back as
    ``rate_limited`` with ``anonymous_block``. A used-up daily limit gives
    ``login_limit``.

    Every returned result carries ``used_cookies`` and ``cookie_fallback`` so
    callers (and the log) can tell exactly what happened.
    """
    if cookies_mode == COOKIES_MODE_NEVER or not cookies_file:
        result = _download_url_once(url, output_dir, None, dry_run,
                                    filename_template, file_index,
                                    media_format, thumbnail_only, format_adv,
                                    collect_metadata=collect_metadata,
                                    cookies_for_meta=None)
        result["used_cookies"] = False
        result["cookie_fallback"] = False
        return result

    platform, media_id = detect_platform(url), extract_media_id(url)
    limit_text = ("Needs your login, but today's login limit is used up. "
                  "It is picked up again by a later run.")

    if cookies_mode == COOKIES_MODE_ALWAYS:
        if not _may_use_login(platform, media_id):
            result = _result_base(url, media_id, platform, None, None, None, "",
                                  "unknown", (media_format or "mp4").lower())
            result.update({"status": "failed", "error_category": "login_limit",
                           "error_detail": limit_text, "used_cookies": False,
                           "cookie_fallback": False,
                           "timestamp": datetime.now(timezone.utc).isoformat()})
            return result
        result = _download_url_once(url, output_dir, cookies_file, dry_run,
                                    filename_template, file_index,
                                    media_format, thumbnail_only, format_adv,
                                    collect_metadata=collect_metadata,
                                    cookies_for_meta=cookies_for_meta)
        result["used_cookies"] = True
        result["cookie_fallback"] = False
        return result

    # Default: try unauthenticated first, fall back to cookies only if the
    # failure is due to an age gate or private/login-gated content. The details
    # lookup follows the same rule, unless "cookies" was picked as its source.
    meta_cookies = cookies_for_meta if _COAUTHOR_SOURCE == "cookies" else None
    result = _download_url_once(url, output_dir, None, dry_run,
                                filename_template, file_index,
                                media_format, thumbnail_only, format_adv,
                                collect_metadata=collect_metadata,
                                cookies_for_meta=meta_cookies)
    result["used_cookies"] = False
    result["cookie_fallback"] = False

    if is_restricted_error(result):
        if login_gate is not None and not login_gate.allows(result):
            result["error_category"] = "rate_limited"
            result["anonymous_block"] = True
            return result
        if not _may_use_login(platform, media_id):
            result["first_error_category"] = result.get("error_category")
            result["first_error_detail"] = result.get("error_detail")
            result["error_category"] = "login_limit"
            result["error_detail"] = limit_text
            return result
        retry = _download_url_once(url, output_dir, cookies_file, dry_run,
                                   filename_template, file_index,
                                   media_format, thumbnail_only, format_adv,
                                   collect_metadata=collect_metadata,
                                   cookies_for_meta=cookies_for_meta)
        retry["used_cookies"] = True
        retry["cookie_fallback"] = True
        retry["first_error_category"] = result.get("error_category")
        retry["first_error_detail"] = result.get("error_detail")
        return retry
    return result


# ---------------------------------------------------------------------------
# Programmatic entry points
# ---------------------------------------------------------------------------

def _scoped_cb(progress_cb, collection):
    """Tag every progress event with its collection.

    Additive only — single-collection UI ignores the extra key, while Multi
    mode uses it to attribute per-collection progress.
    """
    if progress_cb is None:
        return None

    def _cb(ev):
        if isinstance(ev, dict) and "collection" not in ev:
            ev = {**ev, "collection": collection}
        return progress_cb(ev)

    return _cb


def _warn_no_ffmpeg(progress_cb):
    if not ffmpeg_available():
        msg = ("ffmpeg was not found - yt-dlp cannot merge best video+audio, "
               "so video/reel downloads may be single-stream or fail.\n"
               "In the app: click 'Download ffmpeg'. Manual install: "
               "https://ffmpeg.org/download.html")
        print(f"Warning: {msg}\n", file=sys.stderr)
        if progress_cb:
            progress_cb({"type": "warning",
                         "message": "ffmpeg not found - video/audio merging may fail"})


def _warn_no_instaloader():
    if not _INSTALOADER_AVAILABLE:
        print("Warning: instaloader not installed. It is the backup for some photo posts.\n"
              "Install with: pip install instaloader", file=sys.stderr)


def _resolve_single_source(url_file, collection):
    """URL list for one collection from a .txt file or an export JSON.

    With an export file the collection picks its key; a single-collection
    export also accepts a rename (caller name wins, file URLs are used).
    """
    if is_collection_export(url_file):
        export = load_collection_export(url_file)
        cols = export["collections"]
        if collection in cols:
            return list(cols[collection])
        if len(cols) == 1:
            return list(next(iter(cols.values())))
        raise ValueError(
            f"Collection {collection!r} not in export {url_file}; "
            f"available: {sorted(cols)}")
    if str(url_file).lower().endswith(".json"):
        # Valid JSON but neither export nor (handled below) — never silently
        # treat structured data as a URL-per-line text file.
        try:
            with open(url_file, encoding="utf-8-sig") as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            raise ValueError(f"Not a valid JSON source: {url_file} ({e})") from e
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            raise ValueError(
                f"{url_file} looks like a download log ('items'), not a URL "
                f"source. Use New-posts mode to re-feed a log.")
        raise ValueError(
            f"Unrecognized JSON source in {url_file}: expected a .txt URL "
            f"list or a collection export.")
    return load_urls(url_file)


_LOG_FLUSH_EVERY = 10       # save the log at least every N URLs
_LOG_FLUSH_SECONDS = 5.0    # ...or every N seconds, whichever comes first


def _run_url_list(
    urls,
    collection,
    log_file,
    output_dir,
    cookies=None,
    cookies_mode=COOKIES_MODE_FALLBACK,
    retry_failed=False,
    dry_run=False,
    filename_template="{shortcode}",
    progress_cb=None,
    stop_event=None,
    media_format="mp4",
    thumbnail_only=False,
    format_adv=None,
    collect_metadata=True,
    collection_name=None,
    write_media_json=True,
    pace=None,
):
    """Core loop over an already-loaded URL list into one output folder.

    Returns the per-collection summary dict. All progress events and every
    log entry carry the collection name (plus platform/media_id for multi-site
    UI; shortcode stays as a legacy alias). After the run a
    ``<collection>.media.json`` details file is written (creators, captions,
    stats, errors) unless ``write_media_json`` is False.
    """
    progress_cb = _scoped_cb(progress_cb, collection)
    log = load_log_or_backup(log_file)
    if "items" not in log:
        log["items"] = []

    total = len(urls)

    before = len(urls)
    if retry_failed:
        urls = [u for u in urls if not already_done(log, u)]
    else:
        urls = [u for u in urls if not already_attempted(log, u)]
    skipped_auto = before - len(urls)

    if skipped_auto:
        print(f"Skipping {skipped_auto} already-processed URL(s) - {len(urls)} remaining.")
        if progress_cb:
            progress_cb({"type": "skip_info", "skipped": skipped_auto, "remaining": len(urls)})

    os.makedirs(output_dir, exist_ok=True)

    counts = {}
    skipped_disk = 0
    throttle_waits = 0
    unclear_streak = 0
    # Posts that loaded without login: what "is it me or the post?" is tested on.
    known_good = {}
    for it in log["items"]:
        if (it.get("status") == "ok" and it.get("url") and not it.get("used_cookies")
                and not it.get("found_on_disk")):
            known_good[it.get("platform") or detect_platform(it["url"])] = it["url"]
    gate = LoginGate(known_good)
    last_ok = next((it.get("url") for it in reversed(log["items"])
                    if it.get("status") == "ok" and not it.get("found_on_disk")
                    and (cookies_mode == COOKIES_MODE_ALWAYS
                         or not it.get("used_cookies"))), None)
    aborted = False
    stop_reason = None
    limit_told = False
    cookie_fallbacks = 0
    wall_streak = 0  # consecutive login-wall failures with no cookies in play
    i = 0
    pace = normalize_pace(pace)
    # Rewriting the whole log after every URL is O(n^2) on big runs; flush in
    # batches instead (still atomic, and always once more after the loop).
    dirty = 0
    last_flush = time.monotonic()

    # One directory listing per run instead of one per URL.
    on_disk = _disk_names(output_dir)

    def _summary(handled):
        return {
            "collection": collection,
            "total_in_file": total,
            "processed": skipped_auto + handled,
            "ok": counts.get("ok", 0),
            "failed": counts.get("failed", 0),
            "dry_run": counts.get("dry_run", 0),
            "skipped_auto": skipped_auto,
            "skipped_disk": skipped_disk,
            "cookie_fallbacks": cookie_fallbacks,
            "aborted": aborted,
            "stop_reason": stop_reason,
            "last_updated": datetime.now(timezone.utc).isoformat(),
        }

    if progress_cb:
        progress_cb({"type": "start", "total": total, "to_process": len(urls),
                     "log_file": log_file, "collection": collection})

    while i < len(urls):
        if stop_event and stop_event.is_set():
            print("\n  Download stopped by user.")
            if progress_cb:
                progress_cb({"type": "stopped"})
            break

        url = urls[i]
        media_id = extract_media_id(url)
        platform = detect_platform(url)
        shortcode = media_id

        if not dry_run and shortcode != "unknown" and shortcode in on_disk:
            skipped_disk += 1
            print(f"[{i + 1 + skipped_auto}/{total}] {url}")
            print(f"  -> {shortcode} already on disk, skipping")
            # Remember it, or it would count as new in every later run.
            saved = find_saved_files(output_dir, shortcode)
            upsert_log_entry(log, {**_result_base(url, media_id, platform),
                                   "status": "ok", "collection": collection,
                                   "saved_path": saved[0] if saved else None,
                                   "found_on_disk": True})
            dirty += 1
            if progress_cb:
                progress_cb({"type": "skipped_disk", "url": url, "shortcode": shortcode,
                             "media_id": media_id, "platform": platform,
                             "index": i + skipped_auto, "total": total})
            i += 1
            continue

        print(f"[{i + 1 + skipped_auto}/{total}] {url}", flush=True)
        if progress_cb:
            progress_cb({"type": "downloading", "url": url, "shortcode": shortcode,
                         "media_id": media_id, "platform": platform,
                         "index": i + skipped_auto, "total": total})

        result = download_url(url, output_dir, cookies, dry_run, filename_template,
                              i + skipped_auto, cookies_mode=cookies_mode,
                              media_format=media_format,
                              thumbnail_only=thumbnail_only,
                              format_adv=format_adv,
                              collect_metadata=collect_metadata,
                              cookies_for_meta=cookies, login_gate=gate)
        result["collection"] = collection

        if result.get("error_category") == "login_limit":
            used_up = _LOGIN_BUDGET.limit if _LOGIN_BUDGET else 0
            if cookies_mode == COOKIES_MODE_ALWAYS:
                aborted, stop_reason = True, "login_limit"
                print(f"\n  Daily login limit reached ({used_up} posts) - stopping.")
                if progress_cb:
                    progress_cb({"type": "login_limit", "limit": used_up, "stopped": True})
                break
            if not limit_told:
                limit_told = True
                print(f"  Daily login limit reached ({used_up} posts): posts that need "
                      "it are left for a later run.")
                if progress_cb:
                    progress_cb({"type": "login_limit", "limit": used_up, "stopped": False})

        if (_PROXY and result.get("status") == "failed" and not result.get("used_cookies")
                and (result.get("error_category") == "network_error"
                     or "proxy" in (result.get("error_detail") or "").lower())):
            reason = check_proxy()
            if reason:
                aborted, stop_reason = True, "proxy"
                print(f"\n  The proxy stopped working - stopping. {reason[:200]}")
                if progress_cb:
                    progress_cb({"type": "proxy_failed", "detail": reason[:300]})
                break

        if result.get("cookie_fallback"):
            cookie_fallbacks += 1
            print("  RETRY with cookies (post is age/private restricted)")
            if progress_cb:
                progress_cb({"type": "cookie_fallback", "url": url, "shortcode": shortcode,
                             "first_error_category": result.get("first_error_category")})

        throttled = False
        if result.get("error_category") in _TRANSIENT_ERROR_CATEGORIES:
            throttled = throttle_waits > 0 or _is_explicit_throttle(result)
            if not throttled:
                unclear_streak += 1
                if unclear_streak > _UNCLEAR_THROTTLE_GRACE:
                    # Ask for a post that worked before: if it still loads, these
                    # are simply posts we may not see.
                    unclear_streak = 0
                    throttled = not (last_ok and _site_answers(
                        last_ok, cookies if cookies_mode == COOKIES_MODE_ALWAYS else None))
            if throttled:
                # Throttled: wait 30 s, 60 s, 120 s, 300 s on the same URL, then
                # give up. Stopping here protects the account; the URL stays
                # unsettled in the log, so the next run starts with it.
                throttle_waits += 1
                if throttle_waits > len(_RATE_LIMIT_DELAYS):
                    print(f"\n  Still throttled after {len(_RATE_LIMIT_DELAYS)} waits - saving progress and aborting.")
                    aborted, stop_reason = True, "throttled"
                    if progress_cb:
                        progress_cb({"type": "rate_limit_abort",
                                     "consecutive": throttle_waits,
                                     "anonymous_block": bool(result.get("anonymous_block"))})
                    upsert_log_entry(log, result)
                    counts["failed"] = counts.get("failed", 0) + 1
                    dirty += 1
                    break
                if not _wait_rate_limit(throttle_waits, stop_event=stop_event,
                                        progress_cb=progress_cb):
                    if progress_cb:
                        progress_cb({"type": "stopped"})
                    break
                continue  # retry same URL
        else:
            throttle_waits = 0
            unclear_streak = 0
        upsert_log_entry(log, result)
        if result.get("status") == "ok":
            if not result.get("used_cookies"):
                gate.worked(result.get("platform") or platform, url)
                last_ok = url
            elif cookies_mode == COOKIES_MODE_ALWAYS:
                last_ok = url

        status = result["status"]
        counts[status] = counts.get(status, 0) + 1

        # Login-wall early warning: a platform blocking anonymous API access
        # with "login required"-style errors on EVERY post. That is not rate
        # limiting — cookies are needed. Say so once, early, instead of
        # failing hundreds of posts in silence.
        if ((not cookies or cookies_mode == COOKIES_MODE_NEVER)
                and status == "failed" and is_restricted_error(result)):
            wall_streak += 1
        else:
            wall_streak = 0
        if wall_streak == 3 and counts.get("ok", 0) == 0 and progress_cb:
            plat = (result.get("platform") or "instagram")
            progress_cb({
                "type": "warning",
                "message": (f"{plat.capitalize()} is requiring login on every post — this is "
                            "NOT rate-limiting. Add a cookies.txt (export it from your "
                            f"browser while logged into {plat.capitalize()}) in the Cookies field "
                            "and re-run."),
            })

        if status == "ok":
            display = result.get("author") or result.get("username") or "?"
            print(f"  OK {display} - {result.get('saved_path', '')}")
        elif status == "failed":
            print(f"  FAIL [{result.get('error_category', 'error')}] {result.get('error_detail', '')[:120]}")
        elif status == "dry_run":
            display = result.get("author") or result.get("username") or "?"
            print(f"  DRY {display} / {result.get('media_type', '?')}")

        if progress_cb:
            progress_cb({"type": "progress", "index": i + skipped_auto, "total": total,
                         "url": url, "shortcode": shortcode,
                         "media_id": result.get("media_id", shortcode),
                         "platform": result.get("platform", platform),
                         "status": status,
                         "media_type": result.get("media_type"),
                         "saved_path": result.get("saved_path"),
                         "duration": result.get("duration"),
                         "creators": [c.get("username") for c in (result.get("creators") or [])
                                      if c.get("username")],
                         "author": result.get("author") or result.get("username") or "?",
                         "error_category": result.get("error_category"),
                         "error_detail": (result.get("error_detail") or "")[:300],
                         "used_cookies": bool(result.get("used_cookies")),
                         "cookie_fallback": bool(result.get("cookie_fallback"))})

        log["summary"] = _summary(i + 1)
        dirty += 1
        if (dirty >= _LOG_FLUSH_EVERY
                or time.monotonic() - last_flush >= _LOG_FLUSH_SECONDS):
            save_log(log, log_file)
            update_manifest(log_file)
            dirty = 0
            last_flush = time.monotonic()
        i += 1
        # Requests with the login are never sent faster than the gentle pace.
        wait = pace
        if result.get("used_cookies") and platform == "instagram" and _LOGIN_BUDGET:
            wait = max(pace or (0, 0), PACE_PRESETS["gentle"])
        if wait and i < len(urls) and not (stop_event and stop_event.is_set()):
            _pace_wait(wait, stop_event)

    final_summary = _summary(i)
    if dirty:
        log["summary"] = final_summary
        save_log(log, log_file)
        update_manifest(log_file)

    # Per-collection details file: creators (incl. co-authors), captions,
    # stats, hashtags, locations and errors — one record per logged post.
    media_path = None
    if write_media_json and log.get("items"):
        plat = "instagram"
        try:
            plats = {}
            for _it in log.get("items", []):
                _p = (_it or {}).get("platform")
                if _p:
                    plats[_p] = plats.get(_p, 0) + 1
            if plats:
                plat = max(plats, key=plats.get)
        except Exception:
            pass
        try:
            media_path = write_media_metadata(log, log_file, collection,
                                              collection_name, plat)
        except Exception as exc:  # never fail a finished run over metadata
            if progress_cb:
                progress_cb({"type": "warning",
                             "message": f"Could not write media metadata: {exc}"})
    if media_path and progress_cb:
        progress_cb({"type": "media_metadata", "path": media_path,
                     "collection": collection})

    print("\n--- Done ---")
    print(f"  OK:      {counts.get('ok', 0)}")
    print(f"  Failed:  {counts.get('failed', 0)}")
    print(f"  Skipped: {skipped_auto} (already in log)")
    if skipped_disk:
        print(f"  Skipped: {skipped_disk} (file already on disk)")
    if cookie_fallbacks:
        print(f"  Cookies: {cookie_fallbacks} restricted post(s) retried with cookies")
    if dry_run:
        print(f"  Dry-run: {counts.get('dry_run', 0)}")
    print(f"  Output:  {output_dir}")
    print(f"  Log:     {log_file}")
    if media_path:
        print(f"  Details: {media_path}")

    if progress_cb:
        progress_cb({"type": "done", "summary": final_summary})

    return final_summary


def _use_proxy(proxy, cookies, cookies_mode):
    """Set this run's proxy, and stop right away if it is needed but broken."""
    set_proxy(proxy)
    if not (cookies and cookies_mode == COOKIES_MODE_ALWAYS):
        _require_proxy()


def run_download(
    url_file,
    collection,
    log_file=None,
    cookies=None,
    cookies_mode=COOKIES_MODE_FALLBACK,
    output_base="downloads",
    retry_failed=False,
    dry_run=False,
    filename_template="{shortcode}",
    progress_cb=None,
    stop_event=None,
    log_dir=None,
    media_format="mp4",
    thumbnail_only=False,
    profile_url=None,
    max_profile_items=None,
    format_adv=None,
    collect_metadata=True,
    collection_name=None,
    pace=None,
    login_limit=LOGIN_LIMIT_DEFAULT,
    proxy=None,
    leave_out=None,
):
    """
    Download URLs from url_file into <output_base>/<collection>/ (Single mode).

    url_file is a .txt URL list or a collection-export .json (the collection
    argument then selects its key; a single-collection export also accepts a
    rename). profile_url optionally expands a profile/channel/playlist into
    per-video URLs (used instead of url_file when given). Each collection
    becomes a subfolder of output_base with its own <collection>.json log
    (inside log_dir when given, else the workdir).

    cookies_mode: when to use the cookies file - see COOKIES_MODE_*. The
                  default "fallback" sends cookies only for posts that fail
                  because they are age-restricted or private.
    filename_template: how to name output files — see FILENAME_VARIABLE_DOCS.
    media_format: "mp4" (video) or "mp3" (audio-only extract via ffmpeg).
    thumbnail_only: save cover art only (YouTube thumbnail mode), no media.
    login_limit: Instagram posts per day that may use the cookies (0 = no limit).
    proxy: HTTP/SOCKS proxy for requests without login (see normalize_proxy).
    progress_cb: optional callable(event_dict) for real-time progress reporting.
    stop_event:  optional threading.Event; set to cancel cleanly mid-run.
    Returns the final summary dict.
    """
    # Validate anything that becomes a filesystem path before doing real work.
    collection = validate_collection(collection)
    filename_template = validate_filename_template(filename_template)
    output_base = (output_base or "downloads").strip() or "downloads"
    fmt = (media_format or "mp4").lower()
    if fmt not in MEDIA_FORMATS:
        raise ValueError(f"media_format must be one of {MEDIA_FORMATS}, got {media_format!r}")

    _warn_no_instaloader()
    if not dry_run and not thumbnail_only:
        _warn_no_ffmpeg(progress_cb)

    # Derive log file name from collection if not specified
    if log_file is None:
        log_file = default_log_path(log_dir, collection)

    _use_proxy(proxy, cookies, cookies_mode)
    if profile_url:
        urls = _list_profile(profile_url, cookies, cookies_mode, max_profile_items)
    else:
        urls = _resolve_single_source(url_file, collection)
    if leave_out:
        unwanted = set(leave_out)
        urls = [u for u in urls if u not in unwanted]
    if not urls:
        raise ValueError(f"No URLs found in {url_file or profile_url}")

    output_dir = resolve_output_dir(output_base, collection)
    os.makedirs(output_dir, exist_ok=True)

    reset_meta_state()
    load_coauthor_cache(log_dir)
    set_login_budget(LoginBudget(log_dir, login_limit))
    summary = _run_url_list(
        urls, collection, log_file, output_dir,
        cookies=cookies, cookies_mode=cookies_mode,
        retry_failed=retry_failed, dry_run=dry_run,
        filename_template=filename_template,
        progress_cb=progress_cb, stop_event=stop_event,
        media_format=fmt, thumbnail_only=thumbnail_only,
        format_adv=format_adv,
        collect_metadata=collect_metadata,
        collection_name=collection_name,
        pace=pace,
    )
    save_coauthor_cache(log_dir)
    return summary


def run_download_multi(
    export_path,
    collections=None,
    log_dir=None,
    cookies=None,
    cookies_mode=COOKIES_MODE_FALLBACK,
    output_base="downloads",
    retry_failed=False,
    dry_run=False,
    filename_template="{shortcode}",
    progress_cb=None,
    stop_event=None,
    media_format="mp4",
    thumbnail_only=False,
    format_adv=None,
    collect_metadata=True,
    pace=None,
    folder_names=None,
    login_limit=LOGIN_LIMIT_DEFAULT,
    proxy=None,
    leave_out=None,
):
    """Download a whole collection export, one folder + log per collection.

    folder_names: True to name media folders after the collection names in the
    export, or a {id: name} map (e.g. renames from the UI). Logs stay keyed by
    id so New-posts and resume logic never change.

    leave_out: {collection id: links to skip}. They are not logged, so they can
    still be downloaded later.

    export_path is an export .json file or an already-parsed export dict.
    collections selects a subset of collection IDs (default: all, in export
    order). The same URL saved in two collections downloads into both
    folders — each (collection, url) pair is an independent task with its
    own log entry. Empty collections are recorded and skipped, never an error.
    Display names from collection_names/meta do not change folder/log keys.

    Emits the usual per-URL events (each tagged with its collection) plus:
    multi_start, collection_done / collection_empty, and a final done whose
    summary carries per_collection summaries and a stopped flag.
    Returns the combined summary dict.
    """
    export = (load_collection_export(export_path)
              if isinstance(export_path, (str, os.PathLike))
              else export_path)
    if not (isinstance(export, dict) and isinstance(export.get("collections"), dict)):
        raise ValueError("run_download_multi needs an export dict with 'collections'.")
    all_ids = list(export["collections"])
    if collections:
        only = [str(c).strip() for c in collections if str(c).strip()]
        unknown = [c for c in only if c not in export["collections"]]
        if unknown:
            raise ValueError(
                f"Unknown collection(s) {unknown}; available: {sorted(all_ids)}")
    else:
        only = all_ids
    if leave_out:
        unwanted = {(cid, u) for cid, urls in leave_out.items() for u in urls}
        export = {**export, "collections": {
            cid: [u for u in urls if (cid, u) not in unwanted]
            for cid, urls in export["collections"].items()}}
    # Fail fast on bad output names before hours of downloading.
    for cid in only:
        validate_collection(cid)
    filename_template = validate_filename_template(filename_template)
    output_base = (output_base or "downloads").strip() or "downloads"
    fmt = (media_format or "mp4").lower()
    if fmt not in MEDIA_FORMATS:
        raise ValueError(f"media_format must be one of {MEDIA_FORMATS}, got {media_format!r}")

    _warn_no_instaloader()
    if not dry_run and not thumbnail_only:
        _warn_no_ffmpeg(progress_cb)

    _use_proxy(proxy, cookies, cookies_mode)
    if folder_names:
        names = dict(export.get("collection_names") or {})
        if isinstance(folder_names, dict):
            names.update({str(k): v for k, v in folder_names.items() if v})
        folders = build_folder_map(only, names)
    else:
        folders = {cid: cid for cid in only}

    # Reset once per run (not per collection) and reuse the on-disk co-author
    # cache so a URL saved in several collections is only looked up once.
    reset_meta_state()
    load_coauthor_cache(log_dir)
    set_login_budget(LoginBudget(log_dir, login_limit))

    counts = {cid: len(export["collections"][cid]) for cid in only}
    grand = sum(counts.values())
    if progress_cb:
        progress_cb({"type": "multi_start", "collections": only,
                     "counts": counts, "total_links": grand,
                     "flavor": export.get("flavor"),
                     "platform": export.get("platform", "instagram")})

    per_collection = {}
    combined = {"ok": 0, "failed": 0, "dry_run": 0, "skipped_auto": 0,
                "cookie_fallbacks": 0}
    stopped = aborted = False
    for cid in only:
        if stop_event and stop_event.is_set():
            stopped = True
            break
        urls = export["collections"][cid]
        if not urls:
            summary = {"collection": cid, "total_in_file": 0, "processed": 0,
                       "ok": 0, "failed": 0, "dry_run": 0, "skipped_auto": 0,
                       "cookie_fallbacks": 0,
                       "last_updated": datetime.now(timezone.utc).isoformat()}
            per_collection[cid] = summary
            if progress_cb:
                progress_cb({"type": "collection_empty", "collection": cid})
            continue
        log_file = default_log_path(log_dir, cid)
        output_dir = resolve_output_dir(output_base, folders[cid])
        os.makedirs(output_dir, exist_ok=True)
        summary = _run_url_list(
            list(urls), cid, log_file, output_dir,
            cookies=cookies, cookies_mode=cookies_mode,
            retry_failed=retry_failed, dry_run=dry_run,
            filename_template=filename_template,
            progress_cb=progress_cb, stop_event=stop_event,
            media_format=fmt, thumbnail_only=thumbnail_only,
            format_adv=format_adv,
            collect_metadata=collect_metadata,
            collection_name=(export.get("collection_names") or {}).get(cid),
            pace=pace,
        )
        per_collection[cid] = summary
        for key in ("ok", "failed", "dry_run", "skipped_auto", "cookie_fallbacks"):
            combined[key] += summary.get(key, 0)
        if progress_cb:
            progress_cb({"type": "collection_done", "collection": cid,
                         "summary": summary})
        if summary.get("aborted"):
            # The site is still refusing us; the next collection would only add
            # more requests on top.
            stopped = aborted = True
            break
        if stop_event and stop_event.is_set():
            stopped = True
            break

    final = {"collections": only, "per_collection": per_collection,
             "total_links": grand, "stopped": stopped, "aborted": aborted,
             "processed_collections": len(per_collection),
             "last_updated": datetime.now(timezone.utc).isoformat(),
             **combined}
    save_coauthor_cache(log_dir)
    print("\n--- Multi done ---")
    print(f"  Collections: {len(per_collection)}/{len(only)}"
          f"{' (stopped)' if stopped else ''}")
    print(f"  OK:      {combined['ok']}")
    print(f"  Failed:  {combined['failed']}")
    # One combined details file for the whole batch (per-collection files are
    # written by _run_url_list). Written last so it sees every collection.
    combined_path = None
    try:
        combined_path = write_combined_metadata(
            log_dir or ".", export.get("collection_names") or {})
    except Exception:
        combined_path = None
    if combined_path and progress_cb:
        progress_cb({"type": "media_metadata", "path": combined_path,
                     "collection": None, "combined": True})
    if progress_cb:
        progress_cb({"type": "done", "summary": final,
                     "per_collection": per_collection, "stopped": stopped})
    return final


def run_download_new(
    source_path,
    collection,
    log_dir=None,
    cookies=None,
    cookies_mode=COOKIES_MODE_FALLBACK,
    output_base="downloads",
    retry_failed=False,
    dry_run=False,
    filename_template="{shortcode}",
    progress_cb=None,
    stop_event=None,
    media_format="mp4",
    thumbnail_only=False,
    profile_url=None,
    max_profile_items=None,
    format_adv=None,
    collect_metadata=True,
    pace=None,
    login_limit=LOGIN_LIMIT_DEFAULT,
    proxy=None,
):
    """Download only posts not already recorded in any log (New-posts mode).

    source_path is any URL source (.txt list, any export flavor, or even a
    download log); it is flattened to one URL list, anything already present
    in log_dir's logs is subtracted, and the remainder downloads into
    <output_base>/<collection>/ with its own log. profile_url optionally
    supplies the source instead (expanded, then subtracted). Nothing new ->
    a zero summary, not an error.
    """
    collection = validate_collection(collection)
    filename_template = validate_filename_template(filename_template)
    output_base = (output_base or "downloads").strip() or "downloads"
    fmt = (media_format or "mp4").lower()
    if fmt not in MEDIA_FORMATS:
        raise ValueError(f"media_format must be one of {MEDIA_FORMATS}, got {media_format!r}")

    _warn_no_instaloader()
    if not dry_run and not thumbnail_only:
        _warn_no_ffmpeg(progress_cb)

    _use_proxy(proxy, cookies, cookies_mode)
    if profile_url:
        urls = _list_profile(profile_url, cookies, cookies_mode, max_profile_items)
    else:
        urls = resolve_source_urls_flat(source_path)
    known = known_log_urls(log_dir or ".", include_failed=not retry_failed)
    fresh = [u for u in urls if u not in known]
    if progress_cb:
        progress_cb({"type": "new_start", "collection": collection,
                     "source_total": len(urls),
                     "already_known": len(urls) - len(fresh),
                     "to_download": len(fresh)})
    if not fresh:
        summary = {"collection": collection, "total_in_file": len(urls),
                   "processed": 0, "ok": 0, "failed": 0, "dry_run": 0,
                   "skipped_auto": len(urls), "cookie_fallbacks": 0,
                   "last_updated": datetime.now(timezone.utc).isoformat()}
        print("Nothing new — every source URL is already logged.")
        if progress_cb:
            progress_cb({"type": "done", "summary": summary})
        return summary

    log_file = default_log_path(log_dir, collection)
    output_dir = resolve_output_dir(output_base, collection)
    os.makedirs(output_dir, exist_ok=True)

    reset_meta_state()
    load_coauthor_cache(log_dir)
    set_login_budget(LoginBudget(log_dir, login_limit))
    summary = _run_url_list(
        fresh, collection, log_file, output_dir,
        cookies=cookies, cookies_mode=cookies_mode,
        retry_failed=retry_failed, dry_run=dry_run,
        filename_template=filename_template,
        progress_cb=progress_cb, stop_event=stop_event,
        media_format=fmt, thumbnail_only=thumbnail_only,
        format_adv=format_adv,
        collect_metadata=collect_metadata,
        pace=pace,
    )
    save_coauthor_cache(log_dir)
    return summary


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Download media posts from a URL list, profile, or collection "
                    "export using yt-dlp (+ instaloader for Instagram images)."
    )
    parser.add_argument("url_file", nargs="?",
                        help=".txt URL list, collection-export .json, or (with "
                             "--new-posts) any URL source incl. download logs "
                             "(not needed with --profile)")
    parser.add_argument("collection", nargs="?", default=None,
                        help="Collection/output name. Single .txt mode: required. "
                             "Export mode: one collection key for a single "
                             "download, else all collections. --new-posts: "
                             "required output name.")
    parser.add_argument("--collections", default=None, metavar="IDS",
                        help="Comma-separated collection IDs for Multi mode "
                             "(default: all collections in the export)")
    parser.add_argument("--new-posts", action="store_true",
                        help="Only download source URLs not already recorded "
                             "in any log under --log-dir (default: workdir).")
    parser.add_argument("--profile", default=None, metavar="URL",
                        help="Profile/channel/playlist URL to expand into "
                             "per-video URLs (YouTube channel or "
                             "playlist, TikTok user). Used instead of url_file.")
    parser.add_argument("--max-profile-items", type=int, default=None, metavar="N",
                        help="Cap how many profile entries to take (default: all).")
    parser.add_argument("--format", dest="media_format", choices=MEDIA_FORMATS,
                        default="mp4",
                        help="Output container: mp4 video (default) or mp3 audio-only.")
    parser.add_argument("--thumbnail-only", action="store_true",
                        help="Save cover art only (YouTube thumbnail mode), no media.")
    parser.add_argument("--merge-container", choices=MERGE_CONTAINERS, default="mp4",
                        help="Video container for merged files (default: mp4).")
    parser.add_argument("--video-quality", choices=VIDEO_QUALITIES, default="best",
                        help="Video quality cap (default: best).")
    parser.add_argument("--audio-quality", choices=AUDIO_QUALITIES, default="192",
                        help="MP3 bitrate kbps for --format mp3 (default: 192).")
    parser.add_argument("--no-embed-metadata", action="store_true",
                        help="Do not embed metadata/chapters into output files.")
    parser.add_argument("--embed-thumbnail", action="store_true",
                        help="Embed cover art into output files.")
    parser.add_argument("--log-dir", default=None, metavar="DIR",
                        help="Folder for per-collection .json logs "
                             "(default: workdir)")
    parser.add_argument("-l", "--log", default=None,
                        help="Log file path (default: <collection>.json)")
    parser.add_argument("--cookies", default=None, metavar="FILE",
                        help=("Path to a cookies.txt file. Only used when a post is "
                              "age-restricted or private (see --cookies-mode)."))
    parser.add_argument("--cookies-mode", choices=COOKIES_MODES,
                        default=COOKIES_MODE_FALLBACK,
                        help=("When to use the cookies file. 'fallback' (default): "
                              "only for age/private restricted posts. 'always': on "
                              "every request. 'never': ignore the cookies file."))
    parser.add_argument("--output-dir", default="downloads", metavar="DIR",
                        help=("Base folder for downloads (default: downloads). "
                              "Each collection is created as a subfolder."))
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--filename-template", default="{shortcode}",
                        metavar="TEMPLATE",
                        help=(
                            "Output filename template. Default: {shortcode}. "
                            "Variables: {shortcode} {media_id} {author} {uploader} "
                            "{channel} {title} {upload_date} {platform} {date} "
                            "{index} {index:04d} {like_count} {comment_count} "
                            "{view_count} {duration} {resolution}. "
                            "Example: --filename-template '{author}_{shortcode}'"
                        ))
    parser.add_argument("--no-metadata", action="store_true",
                        help=("Skip Instagram enrichment entirely. By default the "
                              "co-author/rich-metadata data is taken from the JSON "
                              "yt-dlp already downloads (no extra requests)."))
    parser.add_argument("--coauthor-source", choices=COAUTHOR_SOURCES, default="auto",
                        metavar="SOURCE",
                        help=("Where co-author data comes from: 'auto' (default, the "
                              "yt-dlp payload then cookies then the public page), "
                              "'ytdlp' (only the free yt-dlp payload), 'cookies' "
                              "(credentialed node, never the anonymous page), "
                              "'web' (always the public page), 'off' (never)."))
    parser.add_argument("--pace", choices=tuple(PACE_PRESETS), default="off",
                        help=("Random pause between URLs: off, fast (0.5-1.5 s), "
                              "balanced (2-5 s) or gentle (5-12 s). Use balanced "
                              "or gentle for runs of hundreds of posts."))
    parser.add_argument("--login-limit", type=int, default=LOGIN_LIMIT_DEFAULT,
                        metavar="N",
                        help=("Instagram posts per day that may use your cookies "
                              f"(default: {LOGIN_LIMIT_DEFAULT}, 0 = no limit)."))
    parser.add_argument("--proxy", metavar="URL",
                        help=("Proxy for requests without your login, e.g. "
                              "socks5://127.0.0.1:1080. Requests with your login "
                              "never use it. Can also be set as BULKMEDIA_PROXY."))
    parser.add_argument("--named-folders", action="store_true",
                        help=("Multi mode: name media folders after the "
                              "collection names instead of their numeric ids."))
    args = parser.parse_args()
    set_coauthor_source(args.coauthor_source)

    shared = dict(cookies=args.cookies, cookies_mode=args.cookies_mode,
                  output_base=args.output_dir, retry_failed=args.retry_failed,
                  dry_run=args.dry_run, filename_template=args.filename_template,
                  media_format=args.media_format, thumbnail_only=args.thumbnail_only,
                  collect_metadata=not args.no_metadata,
                  pace=args.pace, login_limit=args.login_limit,
                  proxy=args.proxy or os.environ.get("BULKMEDIA_PROXY"),
                  format_adv={"container": args.merge_container,
                              "video_quality": args.video_quality,
                              "audio_quality": args.audio_quality,
                              "embed_metadata": not args.no_embed_metadata,
                              "embed_thumbnail": args.embed_thumbnail})

    if args.new_posts:
        if not args.collection:
            parser.error("--new-posts requires a COLLECTION output name.")
        if not args.url_file and not args.profile:
            parser.error("--new-posts needs a source file or --profile.")
        run_download_new(args.url_file or args.profile, args.collection,
                         log_dir=args.log_dir,
                         profile_url=args.profile,
                         max_profile_items=args.max_profile_items, **shared)
        return

    if args.profile:
        if not args.collection:
            parser.error("--profile requires a COLLECTION output name.")
        run_download(None, args.collection, log_file=args.log,
                     log_dir=args.log_dir, profile_url=args.profile,
                     max_profile_items=args.max_profile_items, **shared)
        return

    if not args.url_file:
        parser.error("URL_FILE is required (or use --profile).")

    if is_collection_export(args.url_file):
        export = load_collection_export(args.url_file)
        if args.log:
            parser.error("--log is single-collection only; Multi mode writes "
                         "one log per collection — use --log-dir to place them.")
        if args.collections:
            only = [c.strip() for c in args.collections.split(",") if c.strip()]
            run_download_multi(export, collections=only,
                               log_dir=args.log_dir,
                               folder_names=args.named_folders, **shared)
        elif args.collection and args.collection in export["collections"]:
            run_download(args.url_file, args.collection,
                         log_dir=args.log_dir, **shared)
        elif args.collection:
            parser.error(
                f"Collection {args.collection!r} not in export; available: "
                f"{sorted(export['collections'])} (or omit it for Multi mode).")
        elif len(export["collections"]) == 1:
            only_key = next(iter(export["collections"]))
            run_download(args.url_file, only_key,
                         log_dir=args.log_dir, **shared)
        else:
            run_download_multi(export, log_dir=args.log_dir,
                               folder_names=args.named_folders, **shared)
        return

    if not args.collection:
        parser.error("COLLECTION is required for .txt input.")
    run_download(
        url_file=args.url_file,
        collection=args.collection,
        log_file=args.log,
        log_dir=args.log_dir,
        **shared,
    )


if __name__ == "__main__":
    main()
