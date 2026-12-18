"""A tiny stand-in for Instagram's saved-posts pages, to try the userscript safely.

    python tests/fake_instagram.py          # then open the printed address

No account and no requests to Instagram are involved. The page loads
userscript/ig-bulk-collector.user.js exactly as it is on disk.

Change the fake account while the page is open:
    /test?posts=230     start over with this many saved posts
    /test?add=3         save 3 new posts on top
    /test?fail=2        answer the next 2 feed requests with HTTP 429
    /test?names=0       switch the folder-name endpoint off (1 = on)
    /test?slow=1        delay every feed page by this many seconds

Posts carry preview links that look real but lead nowhere; every tenth has expired.
"""

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT = 8767
SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "userscript", "ig-bulk-collector.user.js")
FOLDERS = {"17800000000000001": "Café ☕ & Co", "17800000000000002": "Travel-Ideas 2026"}
PAGE = """<!doctype html><meta charset="utf-8"><title>Fake Instagram</title>
<body style="background:#000;color:#ccc;font-family:sans-serif"><h1>Fake saved posts</h1>
<script src="/script.js"></script></body>"""

state = {"posts": [], "next": 1, "fail": 0, "names": True, "slow": 0.0, "feed_calls": 0}


def add_posts(count):
    ids = list(FOLDERS)
    for _ in range(count):
        n = state["next"]
        state["next"] += 1
        # every third post is in no folder, the others alternate between the two
        folders = [] if n % 3 == 0 else [ids[n % 2]]
        state["posts"].insert(0, {"media": {
            "pk": str(n), "code": f"CODE{n:05d}", "media_type": 2 if n % 2 else 1,
            "saved_collection_ids": folders, **pictures(n)}})


def pictures(n):
    end = int(time.time()) + (-60 if n % 10 == 0 else 4 * 86400)
    sizes = {"image_versions2": {"candidates": [
        {"width": w, "height": w * 5 // 4,
         "url": f"https://scontent.cdninstagram.com/v/{w}/CODE{n:05d}.jpg?oe={end:X}"}
        for w in (1080, 640, 320, 240)]}}
    # posts with several slides only have pictures on the slides
    return {"carousel_media": [sizes, sizes]} if n % 7 == 0 else sizes


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, kind="application/json", status=200):
        data = (body if isinstance(body, str) else json.dumps(body)).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/script.js":
            with open(SCRIPT, encoding="utf-8") as f:
                return self.reply(f.read(), "text/javascript")
        if url.path == "/test":
            if "posts" in query:
                state.update(posts=[], next=1, feed_calls=0)
                add_posts(int(query["posts"]))
            add_posts(int(query.get("add", 0)))
            state["fail"] = int(query.get("fail", state["fail"]))
            state["slow"] = float(query.get("slow", state["slow"]))
            state["names"] = query.get("names", str(int(state["names"]))) == "1"
            return self.reply({**state, "posts": len(state["posts"])})
        if url.path == "/api/v1/feed/saved/posts/":
            return self.feed(query)
        if url.path == "/api/v1/collections/list/":
            if not state["names"]:
                return self.reply({"status": "fail"}, status=400)
            return self.reply({"more_available": False, "items": [
                {"collection_id": i, "collection_name": n} for i, n in FOLDERS.items()]})
        if url.path == "/":
            self.send_response(302)
            self.send_header("Location", "/tester/saved/all-posts/")
            return self.end_headers()
        return self.reply(PAGE, "text/html")

    def feed(self, query):
        state["feed_calls"] += 1
        time.sleep(state["slow"])
        if state["fail"] > 0:
            state["fail"] -= 1
            return self.reply({"status": "fail"}, status=429)
        posts = state["posts"]
        start = 0
        if query.get("max_id"):  # the cursor names the last post already sent
            start = next((i + 1 for i, p in enumerate(posts)
                          if p["media"]["pk"] == query["max_id"]), len(posts))
        page = posts[start:start + int(query.get("count", 20))]
        more = start + len(page) < len(posts)
        out = {"items": page, "more_available": more}
        if page:
            out["next_max_id"] = page[-1]["media"]["pk"]
        return self.reply(out)


if __name__ == "__main__":
    add_posts(230)
    print(f"Fake Instagram: http://localhost:{PORT}/")
    try:
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)
