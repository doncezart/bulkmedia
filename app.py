#!/usr/bin/env python3
"""app.py — pywebview shell for the unified BulkMedia UI.

Opens frontend/index.html in a native window and exposes a small
Python API to JS (start/stop downloads, pick paths, list/load logs).

Requires: pip install pywebview
Without it, use ig_download.py directly from the command line.
"""

import json
import os
import sys
import threading
import time
from datetime import date
from pathlib import Path

import engine_setup

VERSION = "1.0.0"
FROZEN = bool(getattr(sys, "frozen", False))

if FROZEN:
    # A windowed exe has no console, so there is nowhere to print to.
    for _name in ("stdout", "stderr"):
        if getattr(sys, _name) is None:
            setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))

try:
    import webview
except ImportError:
    raise SystemExit("pywebview is not installed.\nRun: pip install pywebview")

if FROZEN:
    # Must come before the next import, which loads yt-dlp.
    engine_setup.activate_ytdlp(engine_setup.data_dir())

import ig_download  # noqa: E402

ROOT = Path(__file__).parent.resolve()


def _resource(*parts):
    """Bundled read-only files (frontend). Works source + PyInstaller."""
    if FROZEN:
        return Path(sys._MEIPASS, *parts)
    return ROOT.joinpath(*parts)


def _data_dir():
    """Writable folder for logs and downloads (see engine_setup.data_dir)."""
    return Path(engine_setup.data_dir())


FRONTEND = _resource("frontend", "index.html")

# NOTE: pywebview reflects over the js_api object. Never store a Window
# (or anything holding window.native COM objects) on Api — it makes the
# bridge recurse over AccessibilityObject/ModifierKeys until
# "maximum recursion depth exceeded" and freezes the app.
_WINDOWS = []
_EVENTS: list = []
_EVENTS_LOCK = threading.Lock()


# "Open file" takes its path from log files, which can come from someone else.
# Only media and text files are ever handed to the OS, never programs or shortcuts.
_OPENABLE = {
    ".mp4", ".mkv", ".webm", ".mov", ".m4v", ".mp3", ".m4a", ".aac", ".opus",
    ".ogg", ".wav", ".flac", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic",
    ".avif", ".txt", ".json",
}


def _emit_threadsafe(ev: dict):
    with _EVENTS_LOCK:
        _EVENTS.append(ev)


def _previews_dir():
    return _data_dir() / "app-data" / "previews"


def _folders_used(collections, names=None):
    """{collection: folder} where its earlier posts went, so a retry adds to them."""
    folders = dict(names) if isinstance(names, dict) else {}
    for cid in collections:
        try:
            items = ig_download.load_log(
                ig_download.default_log_path(str(_data_dir()), cid))["items"]
        except (ig_download.LogCorruptedError, OSError):
            continue
        paths = [i["saved_path"] for i in items if i.get("saved_path")]
        if paths:
            folders[cid] = os.path.basename(os.path.dirname(paths[-1]))
    return folders


def _main_window():
    return _WINDOWS[0] if _WINDOWS else None


class Api:
    def __init__(self):
        self.stop_event = None
        self.worker = None
        self._out = None  # last resolved output folder
        self._previews_stop = None

    def _in_output(self, target):
        base = os.path.normcase(self._out or "").rstrip("\\/")
        return bool(base) and (os.path.normcase(target) + os.sep).startswith(base + os.sep)

    # -- events -> JS (pull, not push) -------------------------------------
    # The download worker runs on a background thread. Calling
    # window.evaluate_js from there touches CoreWebView2 off the UI thread
    # ("can only be accessed from the UI thread") and freezes. So the
    # worker only appends to a queue; JS polls get_events() ~6x/sec.
    def get_events(self):
        with _EVENTS_LOCK:
            evs = list(_EVENTS)
            _EVENTS.clear()
        return evs

    # -- downloads --------------------------------------------------------
    def start_download(self, opts: dict):
        if self.worker and self.worker.is_alive():
            return {"error": "already running"}
        self.stop_event = threading.Event()
        mode = (opts.get("mode") or "single").strip().lower()
        log_dir = str(_data_dir())
        base = (opts.get("output_base") or "downloads").strip() or "downloads"
        if not os.path.isabs(base):
            # Resolve relative to the app folder so the folder shown in the UI
            # is exactly the folder the engine writes into.
            base = os.path.join(log_dir, base)
        fmt = (opts.get("media_format") or opts.get("format") or "mp4").lower()
        if fmt not in ("mp4", "mp3"):
            fmt = "mp4"
        thumb = bool(opts.get("thumbnail_only") or opts.get("youtube_thumbnail"))
        profile = (opts.get("profile_url") or opts.get("profile") or "").strip() or None
        max_items = opts.get("max_profile_items") or None
        try:
            max_items = int(max_items) if max_items else None
        except (TypeError, ValueError):
            max_items = None
        fmt_adv = ig_download.normalize_format_adv(
            opts.get("format_adv") or opts.get("formatAdv") or {
                "container": opts.get("merge_container"),
                "video_quality": opts.get("video_quality"),
                "audio_quality": opts.get("audio_quality"),
                "embed_metadata": opts.get("embed_metadata"),
                "embed_thumbnail": opts.get("embed_thumbnail"),
            })
        collect_meta = opts.get("collect_metadata")
        collect_meta = True if collect_meta is None else bool(collect_meta)
        pace = (opts.get("pace") or "off")
        try:
            ig_download.normalize_pace(pace)
        except ValueError:
            pace = "off"
        folder_names = opts.get("folder_names") or None
        try:
            login_limit = max(0, int(opts.get("login_limit")))
        except (TypeError, ValueError):
            login_limit = ig_download.LOGIN_LIMIT_DEFAULT
        proxy = (opts.get("proxy") or "").strip() or None
        # Engine-level strategy for Instagram co-author resolution. Set before
        # the worker starts so the whole run uses it (see COAUTHOR_SOURCES).
        ig_download.set_coauthor_source(opts.get("coauthor_source"))

        def _run():
            try:
                if mode in ("multi", "retry"):
                    export = opts.get("export_file") or opts.get("url_file")
                    retry = bool(opts.get("retry_failed"))
                    names = folder_names
                    if mode == "retry":  # chosen posts from the logs
                        export = {"collections": opts.get("posts") or {},
                                  "collection_names": opts.get("collection_names") or {}}
                        retry, names = True, _folders_used(export["collections"], names)
                    only = opts.get("collections") or None
                    if only is not None:
                        only = [str(c).strip() for c in only if str(c).strip()]
                    ig_download.run_download_multi(
                        export_path=export,
                        collections=only or None,
                        log_dir=log_dir,
                        cookies=opts.get("cookies") or None,
                        cookies_mode=opts.get("cookies_mode") or "fallback",
                        output_base=base,
                        retry_failed=retry,
                        dry_run=bool(opts.get("dry_run")),
                        filename_template=opts.get("filename_template") or "{shortcode}",
                        progress_cb=_emit_threadsafe,
                        stop_event=self.stop_event,
                        media_format=fmt,
                        format_adv=fmt_adv,
                        thumbnail_only=thumb,
                        collect_metadata=collect_meta,
                        pace=pace,
                        login_limit=login_limit,
                        proxy=proxy,
                        folder_names=names,
                        leave_out=opts.get("leave_out") or None,
                    )
                elif mode == "new":
                    source = opts.get("source_file") or opts.get("url_file")
                    ig_download.run_download_new(
                        source_path=source,
                        collection=opts.get("collection"),
                        log_dir=log_dir,
                        cookies=opts.get("cookies") or None,
                        cookies_mode=opts.get("cookies_mode") or "fallback",
                        output_base=base,
                        retry_failed=bool(opts.get("retry_failed")),
                        dry_run=bool(opts.get("dry_run")),
                        filename_template=opts.get("filename_template") or "{shortcode}",
                        progress_cb=_emit_threadsafe,
                        stop_event=self.stop_event,
                        media_format=fmt,
                        format_adv=fmt_adv,
                        thumbnail_only=thumb,
                        profile_url=profile,
                        max_profile_items=max_items,
                        collect_metadata=collect_meta,
                        pace=pace,
                        login_limit=login_limit,
                        proxy=proxy,
                    )
                else:
                    ig_download.run_download(
                        url_file=opts.get("url_file"),
                        collection=opts.get("collection"),
                        log_file=None,
                        log_dir=log_dir,
                        cookies=opts.get("cookies") or None,
                        cookies_mode=opts.get("cookies_mode") or "fallback",
                        output_base=base,
                        retry_failed=bool(opts.get("retry_failed")),
                        dry_run=bool(opts.get("dry_run")),
                        filename_template=opts.get("filename_template") or "{shortcode}",
                        progress_cb=_emit_threadsafe,
                        stop_event=self.stop_event,
                        media_format=fmt,
                        format_adv=fmt_adv,
                        thumbnail_only=thumb,
                        profile_url=profile,
                        max_profile_items=max_items,
                        collect_metadata=collect_meta,
                        pace=pace,
                        login_limit=login_limit,
                        proxy=proxy,
                        leave_out=opts.get("leave_out") or None,
                    )
            except Exception as exc:  # surfaced in live log
                _emit_threadsafe({"type": "error", "message": str(exc)})

        self.worker = threading.Thread(target=_run, daemon=True)
        self.worker.start()
        return {"started": True, "mode": mode}

    def inspect_export(self, path: str):
        """Preview of an export file for Multi mode: counts only, never full lists."""
        try:
            export = ig_download.load_collection_export(path)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        names = export.get("collection_names") or {}
        meta = export.get("collection_meta") or {}
        cols = [{"id": cid, "count": len(urls),
                 "name": names.get(cid) or meta.get(cid, {}).get("name") or cid,
                 "platform": meta.get(cid, {}).get("platform")
                 or ig_download.detect_platform((urls or [None])[0])}
                for cid, urls in export["collections"].items()]
        cols.sort(key=lambda c: -c["count"])
        actual = sum(c["count"] for c in cols)
        return {"ok": True, "app": export.get("app"), "flavor": export.get("flavor"),
                "platform": export.get("platform", "instagram"),
                "exportedAt": export.get("exportedAt"),
                "totalLinks": export.get("totalLinks", actual),
                "actual_total": actual, "collections": cols}

    def detect_source(self, path: str):
        """Guided-flow entry: what is this file? (export/urllist/log + platforms)."""
        try:
            return ig_download.detect_source(path)
        except UnicodeDecodeError:
            return {"ok": False, "error": "This is not a list of links or a file from the collector."}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def source_progress(self, opts: dict):
        """New, saved and failed posts per collection, for the Download screen."""
        try:
            return {"ok": True, "collections": ig_download.source_progress(
                opts.get("path"), str(_data_dir()), opts.get("log_name"),
                bool(opts.get("all_logs")), opts.get("leave_out"))}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # -- previews ----------------------------------------------------------
    def source_posts(self, opts: dict):
        """The posts of one collection, for the picture grid."""
        try:
            return {"ok": True, "posts": ig_download.source_posts(
                opts.get("path"), opts.get("collection"), str(_data_dir()),
                opts.get("log_name"))}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def load_previews(self, opts: dict):
        """Previews already kept, and get the rest in the background.

        They arrive as `previews` events, then one `previews_done`.
        """
        try:
            path, proxy = opts.get("path"), (opts.get("proxy") or "").strip() or None
            wanted = ig_download.needed_previews(path, str(_data_dir()), opts.get("log_name"))
            folder = str(_previews_dir())
            have = {code: ig_download.preview_file(folder, code) for code in wanted
                    if os.path.isfile(ig_download.preview_file(folder, code))}
            ig_download.normalize_proxy(proxy)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        self.stop_previews()
        stop = self._previews_stop = threading.Event()

        def _run():
            def ready(files):
                if not stop.is_set():
                    _emit_threadsafe({"type": "previews", "path": path, "ready": files})
            try:
                result = ig_download.save_previews(wanted, folder, proxy, ready, stop)
            except Exception as exc:
                result = {"error": str(exc)}
            if not stop.is_set():
                _emit_threadsafe({"type": "previews_done", "path": path, **result})

        if len(have) < len(wanted):
            threading.Thread(target=_run, daemon=True).start()
        return {"ok": True, "ready": have, "total": len(wanted)}

    def stop_previews(self):
        if self._previews_stop:
            self._previews_stop.set()
        return {"ok": True}

    def previews_info(self):
        files = [f for f in os.scandir(_previews_dir()) if f.is_file()] if _previews_dir().is_dir() else []
        return {"ok": True, "count": len(files), "bytes": sum(f.stat().st_size for f in files)}

    def clear_previews(self):
        """Remove the kept previews. Downloads are not touched."""
        self.stop_previews()
        folder = _previews_dir()
        try:
            for f in list(os.scandir(folder)) if folder.is_dir() else []:
                if f.is_file() and f.name.endswith((".jpg", ".part")):
                    os.remove(f.path)
            return {"ok": True}
        except OSError as exc:
            return {"ok": False, "error": str(exc)}

    def system_status(self):
        """Sidebar STATUS: engine dependency health (ffmpeg, yt-dlp, ...)."""
        import ig_download
        ff = self.ffmpeg_status()
        try:
            import yt_dlp
            version = yt_dlp.version.__version__
            ytdlp = {"ok": True, "version": version, "can_update": FROZEN}
            try:  # yt-dlp versions are dates
                released = date(*(int(n) for n in version.split(".")[:3]))
                ytdlp["age_days"] = max(0, (date.today() - released).days)
            except (TypeError, ValueError):
                pass
        except Exception as exc:
            ytdlp = {"ok": False, "error": str(exc)}
        try:
            import curl_cffi  # noqa: F401
            impersonate = {"ok": True}
        except ImportError:
            impersonate = {"ok": False,
                           "error": "curl_cffi missing — Instagram may wall requests"}
        runtime = ig_download.js_runtime()
        try:
            import yt_dlp_ejs  # noqa: F401
            ejs = True
        except ImportError:
            ejs = False
        if runtime and ejs:
            js = {"ok": True, "name": runtime[0]}
        elif runtime:
            js = {"ok": False, "error": 'run: pip install -U "yt-dlp[default]"'}
        else:
            js = {"ok": False, "error": "Deno is missing",
                  "can_download": os.name == "nt"}
        return {"version": VERSION, "ffmpeg": ff, "ytdlp": ytdlp, "jsruntime": js,
                "instaloader": {"ok": ig_download._INSTALOADER_AVAILABLE},
                "impersonate": impersonate}

    def detect_platform(self, url: str):
        """Auto-detect badge helper: platform + media id for a pasted URL."""
        try:
            return {"platform": ig_download.detect_platform(url),
                    "media_id": ig_download.extract_media_id(url)}
        except Exception as exc:
            return {"platform": "generic", "media_id": "unknown", "error": str(exc)}

    # -- path + cookies + template helpers --------------------------------
    def resolve_output_path(self, base: str = None):
        """Absolute, resolved output folder — shown verbatim in the UI.

        A relative base is resolved against the app folder (the same place the
        engine writes to), never hard-coded and never against an unknown cwd.
        """
        raw = (base or "").strip() or "downloads"
        if not os.path.isabs(raw):
            raw = os.path.join(str(_data_dir()), raw)
        raw = os.path.abspath(os.path.normpath(raw))
        self._out = raw
        return {"ok": True, "path": raw, "exists": os.path.isdir(raw),
                "writable": os.access(os.path.dirname(raw) or raw, os.W_OK)}

    def scan_cookies(self):
        """Auto-discover cookies.txt next to the app and in common places."""
        base = str(_data_dir())
        seen, dirs = set(), []
        for d in (base, os.path.dirname(base), str(_data_dir() / "downloads"),
                  os.getcwd()):
            d = os.path.abspath(d)
            if d and d not in seen:
                seen.add(d)
                dirs.append(d)
        found = []
        for path in ig_download.scan_cookies(*dirs):
            entry = {"path": path, "name": os.path.basename(path)}
            try:
                st = os.stat(path)
                entry["size"] = st.st_size
            except OSError:
                pass
            found.append(entry)
        return {"found": found, "default": found[0]["path"] if found else None,
                "dirs": dirs}

    def template_tags(self):
        """Catalogue for the drag-and-drop filename builder (engine-owned)."""
        return {
            "tags": [dict(t) for t in ig_download.FILENAME_TAGS],
            "separators": list(ig_download.FILENAME_SEPARATORS),
            "presets": dict(ig_download.FILENAME_PRESETS),
        }

    def resolve_collection_names(self, opts: dict = None):
        """Look up saved-collection names on Instagram (needs valid cookies).

        This is how a legacy export that only carries numeric collection ids
        gets human-readable names in the picker.
        """
        opts = opts or {}
        cookies = (opts.get("cookies") or "").strip() or None
        if not cookies:
            base = str(_data_dir())
            cookies = ig_download.find_cookies_file(base, os.path.dirname(base),
                                                    os.getcwd())
        try:
            return ig_download.resolve_collection_names(cookies)
        except Exception as exc:
            return {"ok": False, "names": {}, "count": 0, "error": str(exc)}

    def stop_download(self):
        if self.stop_event:
            self.stop_event.set()
        return {"stopped": True}

    # -- account safety + proxy --------------------------------------------
    def login_usage(self):
        """Instagram posts downloaded with the login today."""
        return {"used": ig_download.LoginBudget(str(_data_dir())).used()}

    def test_proxy(self, value: str):
        """Try to reach Instagram through a proxy, without login."""
        if self.worker and self.worker.is_alive():
            return {"ok": False, "error": "wait until the download is done"}
        try:
            if not ig_download.set_proxy(value):
                return {"ok": False, "error": "no proxy entered"}
            reason = ig_download.check_proxy()
            return {"ok": not reason, "error": reason}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            ig_download.set_proxy(None)  # every run sets its own

    # -- co-author / metadata controls ------------------------------------
    def coauthor_source(self):
        """Current Instagram co-author strategy + the valid choices."""
        return {"current": ig_download.get_coauthor_source(),
                "sources": list(ig_download.COAUTHOR_SOURCES)}

    def clear_coauthor_cache(self):
        """Delete coauthor_cache.json and drop the in-memory verdicts."""
        removed = ig_download.clear_coauthor_cache(str(_data_dir()))
        return {"removed": bool(removed)}

    # -- file helpers -----------------------------------------------------
    def open_path(self, path: str = None):
        """Reveal a folder (or file) in the OS file manager."""
        target = (path or "").strip() or str(_data_dir() / "downloads")
        if not os.path.isabs(target):
            target = os.path.join(str(_data_dir()), target)
        target = os.path.abspath(target)
        if target.startswith("\\\\") and not self._in_output(target):
            return {"ok": False, "error": "That network path is outside the output folder."}
        if not os.path.exists(target):
            return {"ok": False, "error": f"Not found: {target}"}
        if not os.path.isdir(target) \
                and os.path.splitext(target)[1].lower() not in _OPENABLE:
            return {"ok": False, "error": "Only media and text files can be opened from here."}
        try:
            if sys.platform.startswith("win"):
                os.startfile(target)  # noqa: S606 - local folder chosen by the user
            elif sys.platform == "darwin":
                import subprocess
                subprocess.Popen(["open", target])
            else:
                import subprocess
                subprocess.Popen(["xdg-open", target])
            return {"ok": True, "path": target}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_link(self, url: str):
        """Open a web page in the user's own browser."""
        if not str(url or "").lower().startswith(("https://", "http://")):
            return {"ok": False, "error": "Not a web address."}
        import webbrowser
        return {"ok": bool(webbrowser.open(url))}

    def save_pasted_links(self, text: str, name: str = None):
        """Pasted links -> a .txt list in the app folder, then detect it."""
        lines = []
        seen = set()
        for raw in str(text or "").replace(",", " ").split():
            u = raw.strip().strip("<>\"'")
            if u.startswith(("http://", "https://")) and u not in seen:
                seen.add(u)
                lines.append(u)
        if not lines:
            return {"ok": False, "error": "No links found - paste full URLs (https://...)."}
        folder = _data_dir() / "pasted"
        folder.mkdir(exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = folder / f"links-{stamp}.txt"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        info = self.detect_source(str(path))
        info["path"] = str(path)
        return info

    def pick_path(self, kind: str):
        window = _main_window()
        if not window:
            return None
        if kind == "output":
            found = window.create_file_dialog(webview.FileDialog.FOLDER,
                                              directory=str(_data_dir()))
        else:
            types = {"export": ("JSON exports (*.json)",),
                     "cookies": ("Text files (*.txt)",)}.get(
                         kind, ("Link lists and exports (*.txt;*.json)",))
            found = window.create_file_dialog(
                webview.FileDialog.OPEN, directory=str(_data_dir()),
                file_types=(*types, "All files (*.*)"))
        return (found if isinstance(found, str) else found[0]) if found else None

    def list_logs(self):
        def is_log(path):
            # Logs share the folder with collector exports, which have no items.
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                return False
            return isinstance(data, dict) and isinstance(data.get("items"), list)

        return sorted(
            f.name for f in _data_dir().glob("*.json")
            if f.name not in ig_download.SIDECAR_JSON
            and not f.name.endswith(".media.json") and is_log(f)
        )

    def load_log(self, name: str):
        # Guard traversal: logs live flat in the data dir.
        path = _data_dir() / Path(name).name
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"items": [], "error": str(exc)}

    # -- engine parts: ffmpeg, Deno, yt-dlp --------------------------------
    def ffmpeg_status(self):
        import ig_download
        exe = ig_download.ffmpeg_exe()
        if not exe:
            return {"ok": False, "path": None, "source": "none"}
        base = str(_data_dir())
        if os.path.abspath(exe).startswith(os.path.abspath(base)):
            source = "sidecar"
        elif "imageio" in exe.lower():
            source = "imageio"
        else:
            source = "path"
        return {"ok": True, "path": exe, "source": source}

    def install_tool(self, tool: str):
        """Download ffmpeg or Deno, or update yt-dlp. Progress arrives as events."""
        base = str(_data_dir())

        def _run():
            try:
                if tool == "ffmpeg":
                    engine_setup.download_ffmpeg(base, _emit_threadsafe)
                    done = {}
                elif tool == "deno":
                    engine_setup.download_deno(base, _emit_threadsafe)
                    done = {}
                elif tool == "ytdlp" and FROZEN:
                    import yt_dlp
                    done = {"version": engine_setup.update_ytdlp(
                        base, yt_dlp.version.__version__, _emit_threadsafe)}
                else:
                    raise ValueError(f"cannot install {tool!r}")
                _emit_threadsafe({"type": "tool_done", "tool": tool, **done})
            except Exception as exc:
                _emit_threadsafe({"type": "tool_error", "tool": tool,
                                  "message": str(exc)})
        threading.Thread(target=_run, daemon=True).start()
        return {"started": True}

    def restart(self):
        """Start the packaged app again, to use a new yt-dlp."""
        if not FROZEN:
            return {"ok": False, "error": "only in the packaged app"}
        if self.worker and self.worker.is_alive():
            return {"ok": False, "error": "wait until the download is done"}
        import subprocess
        # Without this the new process would share this one's temporary state.
        subprocess.Popen([sys.executable],
                         env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
        window = _main_window()
        if window:
            window.destroy()
        return {"ok": True}

    # -- frameless window controls (custom titlebar) ----------------------
    def is_frameless(self):
        # Custom titlebar is opt-in only. Native frame is default because
        # frameless+easy_drag crashes some WebView2 builds with:
        #  AccessibilityObject.Bounds ... maximum recursion depth exceeded
        return False

    def window_minimize(self):
        win = _main_window()
        if win:
            try:
                win.minimize()
            except Exception:
                pass
        return True

    def window_toggle_maximize(self):
        win = _main_window()
        if win:
            try:
                win.toggle_fullscreen()
                # toggle_fullscreen is the most portable maximize across
                # pywebview backends; on Windows Edge it fills the work area.
            except Exception:
                try:
                    if win.is_maximized:
                        win.restore()
                    else:
                        win.maximize()
                except Exception:
                    pass
        return True

    def window_close(self):
        win = _main_window()
        if win:
            try:
                win.destroy()
            except Exception:
                pass
        return True


def main():
    api = Api()
    window = webview.create_window(
        "BulkMedia — Batch Media Downloader", url=FRONTEND.as_uri(),
        width=1200, height=800, min_size=(960, 640),
        background_color="#161617",
        js_api=api,
    )
    _WINDOWS.append(window)

    def _bind_drop():
        # WebView2 hides real paths from JS File objects. Registering a Python
        # drop handler makes pywebview attach `pywebviewFullPath` to them, and
        # we also queue the path so JS never has to guess.
        try:
            from webview.dom import DOMEventHandler

            def _on_drop(e):
                files = ((e or {}).get("dataTransfer") or {}).get("files") or []
                for f in files:
                    full = f.get("pywebviewFullPath")
                    if full:
                        _emit_threadsafe({"type": "file_dropped", "path": full})
                        break

            window.dom.document.events.drop += DOMEventHandler(_on_drop, True, True)
        except Exception as exc:  # older pywebview: JS falls back to reading text
            print(f"drop handler unavailable: {exc}", file=sys.stderr)

    window.events.loaded += _bind_drop
    # The default (private mode) forgets every setting when the window closes.
    webview.start(debug=False, private_mode=False,
                  storage_path=str(_data_dir() / "app-data" / "window"))


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        import self_test
        sys.exit(self_test.main(sys.argv[-1], sys.modules[__name__]))
    if not FRONTEND.exists():
        raise SystemExit(f"frontend not found: {FRONTEND}")
    main()
