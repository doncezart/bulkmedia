#!/usr/bin/env python3
"""ffmpeg_setup.py — on-demand ffmpeg fetch (stdlib only).

Keeps the exe lean: instead of bundling ~25MB for everyone, the app
ships without ffmpeg and offers a one-click download. Users who already
have ffmpeg on PATH skip it entirely.

Source: Gyan.dev release essentials (Windows 64-bit static build), checked
against the SHA-256 published next to it. Only ffmpeg.exe and ffprobe.exe are
kept. Other systems install ffmpeg from their package manager.
"""

import hashlib
import os
import shutil
import sys
import tempfile
import urllib.request
import zipfile

FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
FFMPEG_SHA_URL = FFMPEG_URL + ".sha256"
FFMPEG_NAME = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
_WANTED = ("ffmpeg.exe", "ffprobe.exe")
_HEADERS = {"User-Agent": "BulkMedia"}


def dest_path(data_dir=None):
    if data_dir is None:
        if getattr(sys, "frozen", False):
            data_dir = os.path.dirname(os.path.abspath(sys.executable))
        else:
            data_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(data_dir, FFMPEG_NAME)


def _expected_sha256():
    req = urllib.request.Request(FFMPEG_SHA_URL, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=30) as r:
        text = r.read(4096).decode("ascii", "replace").split()
    digest = text[0].lower() if text else ""
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise RuntimeError("could not read the ffmpeg checksum")
    return digest


def download_ffmpeg(data_dir=None, progress_cb=None):
    """Download + extract ffmpeg.exe next to the app. Returns final path.

    progress_cb(ev) receives {"type": "ffmpeg_progress", "done": int,
    "total": int|None} and {"type": "ffmpeg_extract"}.
    Raises on network/zip errors — caller surfaces the message in UI.
    """
    if os.name != "nt":
        raise RuntimeError("automatic download is Windows only - install ffmpeg with your "
                           "package manager (brew install ffmpeg, apt install ffmpeg)")
    dest = dest_path(data_dir)
    tmp_dir = tempfile.mkdtemp(prefix="igdl-ffmpeg-")
    zpath = os.path.join(tmp_dir, "ffmpeg.zip")
    try:
        expected = _expected_sha256()
        digest = hashlib.sha256()
        req = urllib.request.Request(FFMPEG_URL, headers=_HEADERS)
        with urllib.request.urlopen(req, timeout=60) as r, \
                open(zpath, "wb") as f:
            total = r.getheader("Content-Length")
            total = int(total) if total and total.isdigit() else None
            done = 0
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if progress_cb:
                    progress_cb({"type": "ffmpeg_progress",
                                 "done": done, "total": total})
        if digest.hexdigest() != expected:
            raise RuntimeError("the ffmpeg download does not match its checksum - try again")
        if progress_cb:
            progress_cb({"type": "ffmpeg_extract"})
        folder = os.path.dirname(dest)
        os.makedirs(folder, exist_ok=True)
        with zipfile.ZipFile(zpath) as z:
            members = {os.path.basename(m): m for m in z.namelist()
                       if os.path.basename(m) in _WANTED}
            if FFMPEG_NAME not in members:
                raise RuntimeError("ffmpeg binary not found inside the downloaded zip")
            for name, member in members.items():
                final = os.path.join(folder, name)
                with z.open(member) as src, open(final + ".part", "wb") as out:
                    shutil.copyfileobj(src, out)
                os.replace(final + ".part", final)
        return dest
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
