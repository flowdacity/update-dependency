"""Makes the scripts importable, and provides an upstream repository for the tests."""

import base64
import html
import json
import os
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import github_api  # noqa: F401
import pr_body  # noqa: F401
import update_dependency  # noqa: F401
from versions import VersionFormat, sort_key  # noqa: F401

REPO = "acme/lib"
ZWSP = "\u200b"


class Upstream:
    """The GitHub API of one upstream repository, served over HTTP."""

    def __init__(self):
        self.releases = []
        self.tags = {}  # tag: message, or None for a lightweight tag
        self.files = {}
        self.commits = []  # oldest first
        self.failures = {}  # path pattern: HTTP status
        self.tokens = set()

        upstream = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                url = urllib.parse.urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                upstream.tokens.add(self.headers.get("Authorization"))
                path = urllib.parse.unquote(url.path)
                status, content = upstream.handle(path, dict(urllib.parse.parse_qsl(url.query)), body)
                data = content.encode() if isinstance(content, str) else json.dumps(content).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def add_release(self, tag, body="", name=None, draft=False, prerelease=False):
        """Adds a release; the newest one has to be added last, like on GitHub."""
        url = f"https://github.com/{REPO}/releases/tag/{tag}"
        release = {"tag_name": tag, "name": name or tag, "body": body, "html_url": url}
        self.releases.insert(0, {**release, "draft": draft, "prerelease": prerelease})

    def handle(self, path, query, body):
        for pattern, status in self.failures.items():
            if re.fullmatch(pattern, path):
                return status, {"message": "failed"}
        if path == "/markdown":
            return 200, "<p>" + html.escape(json.loads(body)["text"], quote=False) + "</p>"
        if not path.startswith(f"/repos/{REPO}/"):
            return 404, {"message": "Not Found"}
        path = path.removeprefix(f"/repos/{REPO}/")

        lists = {"releases": self.releases, "tags": [{"name": tag} for tag in self.tags]}
        if path in lists:
            size, page = int(query.get("per_page", 30)), int(query.get("page", 1))
            return 200, lists[path][(page - 1) * size : page * size]
        if path.startswith("git/ref/tags/"):
            tag = path.removeprefix("git/ref/tags/")
            if tag in self.tags:
                return 200, {"object": {"type": "tag" if self.tags[tag] else "commit", "sha": tag}}
        if path.startswith("git/tags/"):
            return 200, {"message": self.tags[path.removeprefix("git/tags/")]}
        if path == "contents":
            return 200, [{"type": "file", "name": name} for name in self.files]
        if path.removeprefix("contents/") in self.files:
            content = self.files[path.removeprefix("contents/")]
            return 200, {"encoding": "base64", "content": base64.b64encode(content.encode()).decode()}
        if path.startswith("compare/") and self.commits:
            commits = [{"sha": f"{i:040x}", "commit": {"message": text}} for i, text in enumerate(self.commits)]
            return 200, {"total_commits": len(commits), "commits": commits}
        return 404, {"message": "Not Found"}
