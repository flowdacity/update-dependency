#!/usr/bin/env python3
"""Bump the version of a dependency in a Dockerfile to the newest one upstream.

Looks up the newest version in the GitHub releases or git tags of the upstream
repository. If it is newer than the one in the line `ARG <VERSION_ARG>="..."`,
only that version is replaced. The outputs describe the pull request to open.

Run by action.yml; every input arrives as an environment variable.
"""

import os
import re
import secrets
import subprocess
import sys
import urllib.error

import pr_body
from github_api import Api, quote
from versions import VersionFormat


class ActionError(Exception):
    """A problem the user has to look at. The message must not contain upstream text."""


# --- inputs -----------------------------------------------------------------


def parse_repository(url):
    """OWNER/REPO of https://github.com/OWNER/REPO[.git][/]"""
    match = re.fullmatch(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?", url)
    if not match:
        raise ActionError("'repository' must look like https://github.com/<owner>/<repo>")
    return match[1]


def parse_version_arg(version_arg, name):
    if not version_arg:
        version_arg = re.sub(r"[ -]", "_", name.upper()) + "_VERSION"
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", version_arg):
        raise ActionError(f"'{version_arg}' is not a valid Dockerfile ARG name (set the version-arg input)")
    return version_arg


def parse_version_format(prefix, pattern):
    try:
        return VersionFormat(prefix, pattern)
    except re.error as error:
        raise ActionError(f"'version-pattern' is not a valid regular expression: {error}") from error


# --- upstream ---------------------------------------------------------------


def newest_version(api, repo, source, version_format):
    """The newest upstream version and its URL."""

    def newest(tags):
        return max(filter(None, map(version_format.parse_tag, tags)), default=None)

    latest, urls, unstable = None, {}, set()
    if source != "tags":
        releases = api.get_all(f"/repos/{repo}/releases")
        urls = {release["tag_name"]: release.get("html_url") or "" for release in releases}
        unstable = {release["tag_name"] for release in releases if release["draft"] or release["prerelease"]}
        latest = newest(urls.keys() - unstable)
        if latest is None and source == "auto":
            print(f"No GitHub release of {repo} has a version, falling back to git tags")
    if latest is None and source != "release":
        latest = newest({tag["name"] for tag in api.get_all(f"/repos/{repo}/tags")} - unstable)
    if latest is None:
        raise ActionError(f"No version like {version_format} found in the {source_name(source)} of {repo}")

    url = urls.get(latest.tag, "")
    if not url.startswith("https://github.com/"):
        url = f"https://github.com/{repo}/releases/tag/{quote(latest.tag)}"
    return latest, url


def source_name(source):
    return {"release": "releases", "tags": "tags", "auto": "releases and tags"}[source]


# --- Dockerfile -------------------------------------------------------------


class Dockerfile:
    """The `ARG NAME=value` lines of one build argument. All other bytes of the file stay as they are."""

    def __init__(self, path, version_arg):
        self.path = path
        self.line = re.compile(
            rf"^([ \t]*(?i:ARG)[ \t]+{version_arg}=)([\"']?)([^\"'\s]+)(\2)(?=[ \t\r]*$)", re.MULTILINE
        )
        try:
            with open(path, encoding="utf-8", errors="surrogateescape", newline="") as file:
                self.text = file.read()
        except OSError as error:
            raise ActionError(f"Could not read {path}: {error.strerror}") from error
        values = {match[3] for match in self.line.finditer(self.text)}
        if not values:
            raise ActionError(f"Could not find 'ARG {version_arg}=\"<version>\"' in {path}")
        if len(values) > 1:
            raise ActionError(f"{path} has several 'ARG {version_arg}' lines with different versions")
        self.value = values.pop()

    def update(self, value):
        text = self.line.sub(lambda match: f"{match[1]}{match[2]}{value}{match[4]}", self.text)
        with open(self.path, "w", encoding="utf-8", errors="surrogateescape", newline="") as file:
            file.write(text)


def require_tracked(path):
    """The pull request only gets files of the repository, so an update of another file would be lost."""
    command = ["git", "ls-files", "--error-unmatch", "--", f":(literal){path}"]
    if subprocess.run(command, check=False, capture_output=True).returncode:
        raise ActionError(f"{path} is not a file of the checked out repository")


# --- outputs ----------------------------------------------------------------


def write_outputs(path, outputs):
    with open(path, "a", encoding="utf-8") as file:
        for name, value in outputs.items():
            # A random delimiter, so that upstream text cannot end the value early.
            delimiter = f"EOF_{secrets.token_hex(16)}"
            file.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")


def run(env):
    repo = parse_repository(env["REPOSITORY"])
    name = env["DEP_NAME"]
    source = env["SOURCE"]
    if source not in ("release", "tags", "auto"):
        raise ActionError("'source' must be one of: release, tags, auto")
    version_format = parse_version_format(env["TAG_PREFIX"], env["VERSION_PATTERN"])
    version_arg = parse_version_arg(env["VERSION_ARG"], name)

    require_tracked(env["DOCKERFILE"])
    dockerfile = Dockerfile(env["DOCKERFILE"], version_arg)
    local = version_format.parse_pinned(dockerfile.value)
    if local is None:
        raise ActionError(
            f"The value of 'ARG {version_arg}' in {dockerfile.path} is not a version like {version_format}"
        )

    api = Api(env["GH_TOKEN"])
    try:
        latest, url = newest_version(api, repo, source, version_format)
    except urllib.error.HTTPError as error:
        raise ActionError(f"The GitHub API returned HTTP {error.code} for {repo}") from error
    except OSError as error:
        raise ActionError(f"Could not reach the GitHub API: {error}") from error

    updated = latest > local
    print(f"{name}: {dockerfile.value} in {dockerfile.path}, {latest.tag} upstream")
    if latest < local:
        print(f"::notice::{name} {dockerfile.value} is newer than the newest upstream version, not downgrading")

    # Written like the current version, with or without the prefix.
    target = latest.tag if dockerfile.value == local.tag else latest.number
    bump = f"{name} from {dockerfile.value} to {target}"
    title = f"[{name}] Bump {bump}"
    repo_url = f"https://github.com/{repo}"
    body = ""
    if updated:
        dockerfile.update(target)
        body = pr_body.build(api, repo, name, dockerfile.value, target, local, latest, version_format)
    return {
        "updated": str(updated).lower(),
        "local-version": dockerfile.value,
        "upstream-version": latest.tag,
        "upstream-url": url,
        "title": title,
        "body": body,
        "commit-message": (
            f"{title}\n\n"
            f"Bumps [{name}]({repo_url}) from {dockerfile.value} to {target}.\n"
            f"- [Release notes]({repo_url}/releases)\n"
            f"- [Commits]({repo_url}/compare/{local.tag}...{latest.tag})"
        ),
    }


def main():
    try:
        outputs = run(os.environ)
    except ActionError as error:
        sys.exit(f"::error::{error}")
    write_outputs(os.environ["GITHUB_OUTPUT"], outputs)


if __name__ == "__main__":
    main()
