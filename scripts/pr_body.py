"""Write a Dependabot style pull request body for a dependency bump.

The body has the same layout as the ones Dependabot writes:

    Bumps [NAME](https://github.com/OWNER/REPO) from OLD to NEW.
    <details> Release notes </details>   every release from OLD (exclusive) to NEW
    <details> Changelog </details>       the matching part of CHANGELOG.md etc.
    <details> Commits </details>         the newest commits and a compare link

Release notes and changelogs are rendered to HTML with the GitHub Markdown API
in the context of the upstream repository, like Dependabot does.

All upstream text is untrusted. Links to upstream issues and pull requests go
through redirect.github.com (as Dependabot does), so they do not add
cross-references to the upstream issues, and @mentions and bare #123
references are broken up with a zero-width space so that opening the pull
request neither notifies anybody nor links unrelated issues of this repository.

Each section is optional: if the API cannot provide it, a warning is logged and
the section is left out. Only the first line (the "Bumps ..." line) is always
written.
"""

import base64
import html
import re

from github_api import quote

ZWSP = "\u200b"
MAX_BODY = 60000  # GitHub rejects pull request bodies above 65536 characters, and the changed lines are appended
MAX_BODY_BYTES = 120000  # the body is passed on in an environment variable, limited to 128 KiB
MAX_RELEASES = 10  # releases shown in the release notes section
MAX_COMMITS = 10  # commits shown in the commits section, as Dependabot does
RELEASE_NOTES_BUDGET = 30000  # characters of rendered HTML per section
CHANGELOG_BUDGET = 15000
CHANGELOG_NAMES = re.compile(
    r"^(changelog|changes|history|news|release[-_ ]?notes)(\.(md|markdown|txt|rst))?$",
    re.IGNORECASE,
)


# --- sanitising -------------------------------------------------------------

TAG = re.compile(r"(<[^>]*>)")
NOISY_ATTRIBUTES = re.compile(r'\s(?:data-[\w-]+|class|id|aria-[\w-]+|title|tabindex|dir)="[^"]*"')
HEADING_ANCHOR = re.compile(r'<a[^>]*href="#[^"]*"[^>]*>\s*<svg.*?</svg>\s*</a>', re.DOTALL)
HEADING_WRAPPER = re.compile(r'<div class="markdown-heading"[^>]*>(.*?)</div>', re.DOTALL)
SVG = re.compile(r"<svg.*?</svg>", re.DOTALL)
ISSUE_LINK = re.compile(r'href="https://github\.com/([^/"]+/[^/"]+/(?:issues|pull|discussions)/\d+[^"]*)"')
ISSUE_URL = re.compile(r"\bgithub\.com/([\w.-]+/[\w.-]+/(?:issues|pull|discussions)/\d)", re.IGNORECASE)
BARE_ISSUE = re.compile(r"(?<!&)#(\d)")  # not in an entity such as &#39;
GH_ISSUE = re.compile(r"\b(GH)-(\d)", re.IGNORECASE)


def defuse_text(text):
    """Break @mentions, #123 and GH-123 references and links to issues in plain text (not in tags)."""
    text = ISSUE_URL.sub(r"redirect.github.com/\1", text.replace("@", "@" + ZWSP))
    text = BARE_ISSUE.sub("#" + ZWSP + r"\1", text)
    return GH_ISSUE.sub(r"\1-" + ZWSP + r"\2", text)


def defuse_html(fragment):
    parts = TAG.split(fragment)
    for index in range(0, len(parts), 2):  # even indices are text, odd ones tags
        parts[index] = defuse_text(parts[index])
    return "".join(parts)


def sanitize_html(fragment):
    """Make HTML from the Markdown API safe and tidy for a pull request body."""
    fragment = HEADING_ANCHOR.sub("", fragment)
    fragment = HEADING_WRAPPER.sub(r"\1", fragment)
    fragment = SVG.sub("", fragment)
    fragment = NOISY_ATTRIBUTES.sub("", fragment)
    fragment = ISSUE_LINK.sub(r'href="https://redirect.github.com/\1"', fragment)
    return defuse_html(fragment).strip()


def inline_html(text, repo):
    """Render a commit subject the way Dependabot does: escaped, code spans and issue links."""
    text = html.escape(text, quote=False)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = defuse_text(text)
    return re.sub(
        r"(?<![\w/])#" + ZWSP + r"(\d+)",  # not in owner/repo#123, an issue of another repository
        lambda m: f'<a href="https://redirect.github.com/{repo}/issues/{m.group(1)}">#{m.group(1)}</a>',
        text,
    )


def truncate_markdown(markdown, limit):
    """Cut markdown at a line break and close an open code fence."""
    if len(markdown) <= limit:
        return markdown, False
    cut = markdown[:limit]
    if "\n" in cut:
        cut = cut[: cut.rindex("\n")]
    if len(re.findall(r"^\s*(```|~~~)", cut, re.MULTILINE)) % 2:
        cut += "\n```"
    return cut, True


def render_limited(api, markdown, repo, budget):
    """Render markdown so that the HTML stays within budget characters."""
    limit = budget
    while limit > 200:
        source, truncated = truncate_markdown(markdown, limit)
        rendered = sanitize_html(api.render(source, repo))
        if len(rendered) <= budget:
            return rendered, truncated
        limit //= 2
    return "", True


# --- sections ---------------------------------------------------------------


def details(summary, source_url, source_text, content, truncated):
    lines = [
        "<details>",
        f"<summary>{summary}</summary>",
        f'<p><em>Sourced from <a href="{source_url}">{html.escape(source_text)}</a>.</em></p>',
        "<blockquote>",
        content,
        "</blockquote>",
    ]
    if truncated:
        lines.append("<p>... (truncated)</p>")
    lines.append("</details>")
    return "\n".join(lines)


def between(items, name_of, old, new, version_format):
    """The items whose tag is a version newer than old, up to and including new, newest first."""
    versions = [(version_format.parse_tag(name_of(item)), item) for item in items]
    versions = [(version, item) for version, item in versions if version and old < version <= new]
    return [item for _, item in sorted(versions, key=lambda pair: pair[0], reverse=True)]


def tag_message(api, repo, tag):
    """The message of an annotated tag, without its signature."""
    ref = api.get(f"/repos/{repo}/git/ref/tags/{quote(tag)}")
    if not ref or ref.get("object", {}).get("type") != "tag":
        return ""
    tag_object = api.get(f"/repos/{repo}/git/tags/{ref['object']['sha']}") or {}
    message = tag_object.get("message") or ""
    return re.split(r"-----BEGIN [A-Z ]*SIGNATURE-----", message)[0].strip()


def tag_messages(api, repo, tags):
    """The messages of the annotated tags, in the form of releases."""
    messages = [(tag, tag_message(api, repo, tag)) for tag in tags]
    return [{"name": tag, "tag_name": tag, "body": text} for tag, text in messages if text and text != tag]


def release_notes_section(api, repo, name, old, new, version_format):
    releases = [r for r in api.get_all(f"/repos/{repo}/releases") if not r["draft"] and not r["prerelease"]]
    releases = between(releases, lambda release: release["tag_name"], old, new, version_format)
    source_url = f"https://github.com/{repo}/releases"
    source_text = f"{name}'s releases"
    if new.tag not in [release["tag_name"] for release in releases]:
        # No GitHub release: use the messages of annotated tags instead.
        tags = [tag["name"] for tag in api.get_all(f"/repos/{repo}/tags")]
        tags = between(tags, str, old, new, version_format)
        releases = tag_messages(api, repo, tags[:MAX_RELEASES])
        source_url = f"https://github.com/{repo}/tags"
        source_text = f"{name}'s tags"
    if not releases:
        return None

    shown = releases[:MAX_RELEASES]
    parts, budget, truncated = [], RELEASE_NOTES_BUDGET, len(releases) > len(shown)
    for index, release in enumerate(shown):
        title = (release.get("name") or "").strip() or release.get("tag_name") or ""
        heading = f"<h2>{defuse_text(html.escape(' '.join(title.split())))}</h2>"
        body = (release.get("body") or "").strip()
        budget -= len(heading)
        rendered, cut = render_limited(api, body, repo, budget) if body else ("", False)
        parts.append(heading)
        if rendered:
            parts.append(rendered)
        budget -= len(rendered)
        if cut or (budget < 500 and index < len(shown) - 1):
            truncated = True
            break
    return details("Release notes", source_url, source_text, "\n".join(parts), truncated)


def version_line(number):
    """Matches a changelog line that starts the entry of the given version.

    That is a Markdown heading naming the version ("## [1.2.3] - 2024-01-01",
    "# sofia-sip v1.2.3") or a line starting with it ("1.2.3 (2024-01-01)",
    "Version 1.2.3", "v1.2.3:").
    """
    tail = r"\[?[a-z]{0,2}" + re.escape(number) + r"(?![\w.+-])"  # with a prefix such as v or mr
    return re.compile(
        r"^\s{0,3}(?:#{1,6}\s+(?:.*?[\s(])?|(?:release|version)\s+)?" + tail,
        re.IGNORECASE,
    )


def changelog_section(api, repo, name, old, new):
    """The entries of the changelog in the repository root for the versions after old."""
    listing = api.get(f"/repos/{repo}/contents?ref={quote(new.tag)}") or []
    files = [f for f in listing if f.get("type") == "file" and CHANGELOG_NAMES.match(f.get("name", ""))]
    if not files:
        return None
    entry = min(files, key=lambda f: (not f["name"].lower().startswith("changelog"), f["name"]))
    blob = api.get(f"/repos/{repo}/contents/{quote(entry['name'])}?ref={quote(new.tag)}")
    if not blob or blob.get("encoding") != "base64":
        return None
    lines = base64.b64decode(blob["content"]).decode("utf-8", errors="replace").splitlines()

    new_line, old_line = version_line(new.number), version_line(old.number)
    start = next((i for i, line in enumerate(lines) if new_line.match(line)), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if old_line.match(lines[i])), len(lines))
    excerpt = "\n".join(lines[start:end]).strip()
    if not entry["name"].lower().endswith((".md", ".markdown")):
        excerpt = "```\n" + excerpt.replace("```", "'''") + "\n```"
    rendered, truncated = render_limited(api, excerpt, repo, CHANGELOG_BUDGET)
    if not rendered:
        return None
    source_url = f"https://github.com/{repo}/blob/{quote(new.tag)}/{quote(entry['name'])}"
    return details("Changelog", source_url, f"{name}'s changelog", rendered, truncated or end == len(lines))


def commits_section(api, repo, old, new):
    comparison = api.get(f"/repos/{repo}/compare/{quote(old.tag)}...{quote(new.tag)}")
    if not comparison:
        return None
    commits = list(reversed(comparison.get("commits") or []))  # newest first
    compare_url = f"https://github.com/{repo}/compare/{quote(old.tag)}...{quote(new.tag)}"
    lines = ["<details>", "<summary>Commits</summary>", "<ul>"]
    for commit in commits[:MAX_COMMITS]:
        sha = commit["sha"]
        subject = (commit.get("commit", {}).get("message") or "").split("\n", 1)[0]
        lines.append(
            f'<li><a href="https://github.com/{repo}/commit/{sha}"><code>{sha[:7]}</code></a> '
            f"{inline_html(subject, repo)}</li>"
        )
    if comparison.get("total_commits", len(commits)) > MAX_COMMITS:
        lines.append(f'<li>Additional commits viewable in <a href="{compare_url}">compare view</a></li>')
    else:
        lines.append(f'<li>See full diff in <a href="{compare_url}">compare view</a></li>')
    lines += ["</ul>", "</details>"]
    return "\n".join(lines)


def build(api, repo, name, old_text, new_text, old, new, version_format):
    """The body for the update from old to new, which the Dockerfile calls old_text and new_text."""
    header = f"Bumps [{name}](https://github.com/{repo}) from {old_text} to {new_text}."
    sections = []
    for title, section_builder in (
        ("release notes", lambda: release_notes_section(api, repo, name, old, new, version_format)),
        ("changelog", lambda: changelog_section(api, repo, name, old, new)),
        ("commits", lambda: commits_section(api, repo, old, new)),
    ):
        try:
            section = section_builder()
        except Exception as error:  # noqa: BLE001 - a missing section must not fail the update
            # Without the message, which could contain upstream text.
            status = getattr(error, "code", "")
            print(f"::warning::Could not add the {title} to the pull request: {type(error).__name__} {status}")
            continue
        if section:
            sections.append(section)

    def body():
        return "\n".join([header, *sections, "<br />"])

    # Drop sections from the largest down until the body fits.
    while sections and (len(body()) > MAX_BODY or len(body().encode("utf-8")) > MAX_BODY_BYTES):
        sections.remove(max(sections, key=len))
    return body()
