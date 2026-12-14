"""Checks that a packaged BulkMedia has everything it needs.

    BulkMedia.exe --self-test result.json

Opens no window and contacts no website: it downloads a small file from a server it starts itself. The build runs this on every release.
"""

import http.server
import json
import os
import tempfile
import threading
import traceback

PAYLOAD = b"\0" * 4096


class _Handler(http.server.BaseHTTPRequestHandler):
    def _head(self):
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(PAYLOAD)))
        self.end_headers()

    def do_HEAD(self):
        self._head()

    def do_GET(self):
        self._head()
        self.wfile.write(PAYLOAD)

    def log_message(self, *args):
        pass


def run(app):
    import webview

    import engine_setup
    import ig_download as ig

    out = {"version": app.VERSION, "frozen": app.FROZEN,
           "data_dir": engine_setup.data_dir(),
           "bundled_ytdlp": engine_setup.bundled_version()}
    status = app.Api().system_status()
    out["status"] = status
    problems = []
    if not app.FRONTEND.exists():
        problems.append("the user interface is missing")
    if not status["ytdlp"]["ok"]:
        problems.append("yt-dlp does not load")
    if not out["bundled_ytdlp"]:
        problems.append("the yt-dlp version is unknown, so updates cannot work")
    if not status["impersonate"]["ok"] or ig._IMPERSONATE is None:
        problems.append("curl_cffi does not load")
    if not status["instaloader"]["ok"]:
        problems.append("instaloader does not load")
    try:
        import yt_dlp_ejs  # noqa: F401
    except ImportError:
        problems.append("yt-dlp-ejs is missing, YouTube would not work")
    if os.name == "nt":
        import webview.platforms.winforms  # noqa: F401 - loads .NET and WebView2
    out["window"] = webview.__name__

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory() as folder:
            result = ig.download_url(
                f"http://127.0.0.1:{server.server_port}/clip.mp4", folder, None, False,
                format_adv={"embed_metadata": False})
            out["download"] = {k: result.get(k) for k in ("status", "error_detail")}
            files = os.listdir(folder)
            if result["status"] != "ok" or len(files) != 1:
                problems.append("a test download failed")
    finally:
        server.shutdown()
        server.server_close()
    out["problems"] = problems
    return out


def main(path, app):
    try:
        out = run(app)
    except BaseException:
        out = {"problems": [traceback.format_exc()]}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    return 1 if out["problems"] else 0
