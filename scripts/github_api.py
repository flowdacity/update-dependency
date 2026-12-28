"""Read access to the GitHub REST API with the standard library."""

import json
import urllib.error
import urllib.parse
import urllib.request

API_URL = "https://api.github.com"  # the upstream repositories are always on github.com


def quote(value):
    return urllib.parse.quote(value, safe="")


class Api:
    def __init__(self, token):
        self.token = token

    def _request(self, path, data=None):
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "update-dependency-action",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        body = None
        if data is not None:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(API_URL + path, data=body, headers=headers)
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read().decode("utf-8", errors="replace")

    def get(self, path):
        """Return the decoded JSON, or None if the resource does not exist."""
        try:
            return json.loads(self._request(path))
        except urllib.error.HTTPError as error:
            error.close()
            if error.code in (404, 409, 422):
                return None
            raise

    def get_all(self, path):
        """Return the items of all pages of a list. The list must exist."""
        items = []
        while True:
            page = json.loads(self._request(f"{path}?per_page=100&page={len(items) // 100 + 1}"))
            items += page
            if len(page) < 100:
                return items

    def render(self, markdown, context):
        return self._request("/markdown", {"text": markdown, "mode": "gfm", "context": context})
