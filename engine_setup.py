#!/usr/bin/env python3
"""engine_setup.py - fetch and update the parts BulkMedia relies on (stdlib only).

- ffmpeg and Deno are not part of the app, because not everybody needs them. One
  click downloads them next to the app (Windows only; other systems have package
  managers).
- The Windows app comes with yt-dlp, but sites break yt-dlp far more often than
  BulkMedia changes. ``update_ytdlp`` puts a newer one in ``app-data/engine`` and
  ``activate_ytdlp`` makes the app use it from the next start.

Every download is checked against the SHA-256 its publisher lists. Nothing here runs
by itself: a download only happens when the user presses the button.
"""

import hashlib
import importlib
import importlib.metadata
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.request
import zipfile

_HEADERS = {"User-Agent": "BulkMedia"}

FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
FFMPEG_SHA_URL = FFMPEG_URL + ".sha256"
DENO_URL = ("https://github.com/denoland/deno/releases/latest/download/"
            "deno-x86_64-pc-windows-msvc.zip")
DENO_SHA_URL = DENO_URL + ".sha256sum"
PYPI_URL = "https://pypi.org/pypi/{name}/json"


def data_dir():
    """Folder for logs, downloads and tools.

    From source that is the project folder. The packaged app keeps everything next
    to its exe, or in the user's home folder when it may not write there (for
    example under Program Files).
    """
    if not getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(__file__))
    folder = os.path.dirname(os.path.abspath(sys.executable))
    try:
        with tempfile.TemporaryFile(dir=folder):
            return folder
    except OSError:
        folder = os.path.join(os.path.expanduser("~"), "BulkMedia")
        os.makedirs(folder, exist_ok=True)
        return folder


# ---------------------------------------------------------------------------
# Downloading
# ---------------------------------------------------------------------------

def _read(url, limit):
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read(limit)


def _published_sha256(url):
    found = re.search(r"\b[0-9a-fA-F]{64}\b", _read(url, 4096).decode("utf-8", "replace"))
    if not found:
        raise RuntimeError("could not read the published checksum")
    return found[0].lower()


def _download(url, dest, sha256, tool, progress_cb=None):
    digest = hashlib.sha256()
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        total = r.headers.get("Content-Length")
        total = int(total) if total and total.isdigit() else None
        done = 0
        while chunk := r.read(256 * 1024):
            f.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            if progress_cb:
                progress_cb({"type": "tool_progress", "tool": tool,
                             "done": done, "total": total})
    if digest.hexdigest() != sha256.lower():
        raise RuntimeError("the download does not match its checksum - try again")


def _install_programs(tool, url, sha_url, wanted, folder, progress_cb):
    """Download a zip and keep only the programs named in ``wanted``."""
    if os.name != "nt":
        raise RuntimeError(f"automatic download is Windows only - install {tool} with "
                           "your package manager")
    tmp_dir = tempfile.mkdtemp(prefix="bulkmedia-")
    try:
        archive = os.path.join(tmp_dir, "tool.zip")
        _download(url, archive, _published_sha256(sha_url), tool, progress_cb)
        if progress_cb:
            progress_cb({"type": "tool_extract", "tool": tool})
        os.makedirs(folder, exist_ok=True)
        with zipfile.ZipFile(archive) as z:
            members = {os.path.basename(m): m for m in z.namelist()
                       if os.path.basename(m) in wanted}
            if wanted[0] not in members:
                raise RuntimeError(f"{wanted[0]} is missing from the download")
            for name, member in members.items():
                final = os.path.join(folder, name)
                with z.open(member) as src, open(final + ".part", "wb") as out:
                    shutil.copyfileobj(src, out)
                os.replace(final + ".part", final)
        return os.path.join(folder, wanted[0])
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def download_ffmpeg(data_dir, progress_cb=None):
    """Put ffmpeg.exe and ffprobe.exe in data_dir. Raises on any problem."""
    return _install_programs("ffmpeg", FFMPEG_URL, FFMPEG_SHA_URL,
                             ("ffmpeg.exe", "ffprobe.exe"), data_dir, progress_cb)


def download_deno(data_dir, progress_cb=None):
    """Put deno.exe in data_dir. yt-dlp needs it for YouTube."""
    return _install_programs("deno", DENO_URL, DENO_SHA_URL, ("deno.exe",),
                             data_dir, progress_cb)


# ---------------------------------------------------------------------------
# yt-dlp updates
# ---------------------------------------------------------------------------

def _version(text):
    return tuple(int(n) for n in re.findall(r"\d+", text or ""))


def _engine_dir(data_dir):
    return os.path.join(data_dir, "app-data", "engine")


def bundled_version():
    """Version of the yt-dlp that came with the app, without importing it."""
    # Unpacking a new BulkMedia over an old one leaves the old record behind too.
    found = [d.version for d in importlib.metadata.distributions(name="yt-dlp")]
    return max(found, key=_version, default=None)


def downloaded_version(data_dir):
    """Version that update_ytdlp installed last, or None."""
    try:
        with open(os.path.join(_engine_dir(data_dir), "current.json"), encoding="utf-8") as f:
            version = json.load(f)["version"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(version, str) or not re.fullmatch(r"\d+(\.\d+)*", version):
        return None
    return version if os.path.isdir(os.path.join(_engine_dir(data_dir), version)) else None


def _forget_ytdlp():
    for name in list(sys.modules):
        if name.split(".")[0] in ("yt_dlp", "yt_dlp_ejs"):
            del sys.modules[name]


def activate_ytdlp(data_dir):
    """Use the downloaded yt-dlp when it is newer than the bundled one.

    Call this before anything imports yt_dlp. A download that does not load is
    removed, so a bad update can never stop the app from starting.
    """
    engine = _engine_dir(data_dir)
    version = downloaded_version(data_dir)
    if not version:
        return None
    if _version(version) <= _version(bundled_version()):
        shutil.rmtree(engine, ignore_errors=True)  # the app itself has caught up
        return None
    folder = os.path.join(engine, version)
    sys.path.insert(0, folder)
    importlib.invalidate_caches()
    try:
        _forget_ytdlp()
        module = importlib.import_module("yt_dlp")
        if not os.path.abspath(module.__file__).startswith(os.path.abspath(folder)):
            raise ImportError("another yt-dlp was loaded")
    except Exception:
        sys.path.remove(folder)
        _forget_ytdlp()
        importlib.invalidate_caches()
        shutil.rmtree(engine, ignore_errors=True)
        return None
    for name in os.listdir(engine):  # versions from earlier updates
        if name not in (version, "current.json"):
            shutil.rmtree(os.path.join(engine, name), ignore_errors=True)
    return version


def _release(name, version=None):
    url = PYPI_URL.format(name=f"{name}/{version}" if version else name)
    data = json.loads(_read(url, 64 * 1024 * 1024))
    wheel = next((f for f in data["urls"] if f["packagetype"] == "bdist_wheel"
                  and f["filename"].endswith("-none-any.whl") and not f.get("yanked")), None)
    if not wheel:
        raise RuntimeError(f"no usable download of {name} {version or ''} was found")
    return data["info"], wheel


def update_ytdlp(data_dir, current, progress_cb=None):
    """Download the newest yt-dlp. Returns its version, or None when up to date.

    ``current`` is the version in use now. The new one is used from the next start.
    """
    info, wheel = _release("yt-dlp")
    version = info["version"]
    newest = max(_version(current), _version(downloaded_version(data_dir)))
    if _version(version) <= newest:
        return None
    needs = re.search(r">=\s*(\d+)\.(\d+)", info.get("requires_python") or "")
    if needs and sys.version_info[:2] < (int(needs[1]), int(needs[2])):
        raise RuntimeError(f"yt-dlp {version} needs a newer BulkMedia")
    wheels = [wheel]
    # The YouTube part is a separate package that must match exactly.
    for line in info.get("requires_dist") or []:
        pin = re.match(r"yt-dlp-ejs\s*\(?==\s*([0-9.]+)", line)
        if pin:
            wheels.append(_release("yt-dlp-ejs", pin[1])[1])
            break

    engine = _engine_dir(data_dir)
    os.makedirs(engine, exist_ok=True)
    tmp_dir = tempfile.mkdtemp(prefix="new-", dir=engine)
    try:
        unpacked = os.path.join(tmp_dir, "files")
        for n, item in enumerate(wheels):
            archive = os.path.join(tmp_dir, f"{n}.whl")
            _download(item["url"], archive, item["digests"]["sha256"], "ytdlp", progress_cb)
            with zipfile.ZipFile(archive) as z:
                z.extractall(unpacked)
        final = os.path.join(engine, version)
        shutil.rmtree(final, ignore_errors=True)
        os.replace(unpacked, final)
        pointer = os.path.join(engine, "current.json")
        with open(pointer + ".part", "w", encoding="utf-8") as f:
            json.dump({"version": version}, f)
        os.replace(pointer + ".part", pointer)
        return version
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
