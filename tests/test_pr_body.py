import re
import unittest
from unittest import mock

from support import REPO, ZWSP, Upstream, VersionFormat, github_api, pr_body


class SanitizeTest(unittest.TestCase):
    def test_issue_links_use_redirect(self):
        html = pr_body.sanitize_html(
            '<a class="issue-link" data-url="https://github.com/a/b/issues/1" '
            'href="https://github.com/a/b/pull/12">#12</a>'
        )
        self.assertEqual(html, f'<a href="https://redirect.github.com/a/b/pull/12">#{ZWSP}12</a>')

    def test_mentions_and_bare_refs_are_defused(self):
        html = pr_body.sanitize_html("<p>@alice fixed #7 &#39;x&#39;</p>")
        self.assertEqual(html, f"<p>@{ZWSP}alice fixed #{ZWSP}7 &#39;x&#39;</p>")

    def test_heading_anchors_are_removed(self):
        html = pr_body.sanitize_html(
            '<div class="markdown-heading" dir="auto"><h2 class="heading-element" dir="auto">Hi</h2>'
            '<a id="user-content-hi" class="anchor" href="#hi"><svg><path d="x"></path></svg></a></div>'
        )
        self.assertEqual(html, "<h2>Hi</h2>")

    def test_commit_subject(self):
        self.assertEqual(
            pr_body.inline_html("Fix `a<b` (#42) by @bob", "o/r"),
            f'Fix <code>a&lt;b</code> (<a href="https://redirect.github.com/o/r/issues/42">#42</a>) by @{ZWSP}bob',
        )


class MarkdownTest(unittest.TestCase):
    def test_truncate_closes_fence(self):
        self.assertEqual(pr_body.truncate_markdown("a\n```\ncode\nmore\n```\nz", 14), ("a\n```\ncode\n```", True))

    def test_short_text_is_kept(self):
        self.assertEqual(pr_body.truncate_markdown("abc", 10), ("abc", False))


class ChangelogTest(unittest.TestCase):
    def test_version_lines(self):
        line = pr_body.version_line("1.13.20")
        for text in [
            "## [1.13.20] - 2024",
            "# sofia-sip v1.13.20",
            "v1.13.20:",
            "Version 1.13.20",
            "1.13.20 (2024)",
            "## mr1.13.20",
        ]:
            self.assertTrue(line.match(text), text)
        for text in ["## 1.13.200", "## 1.13.20-rc1", "- fixed a bug in 1.13.20", "## 11.13.20"]:
            self.assertFalse(line.match(text), text)


class BodyTest(unittest.TestCase):
    def setUp(self):
        self.upstream = Upstream()
        self.addCleanup(self.upstream.close)
        patch = mock.patch.object(github_api, "API_URL", self.upstream.url)
        patch.start()
        self.addCleanup(patch.stop)

    def build(self, old, new, prefix="v", pattern=r"[0-9]+\.[0-9]+\.[0-9]+"):
        version_format = VersionFormat(prefix, pattern)
        versions = version_format.parse_tag(old), version_format.parse_tag(new)
        return pr_body.build(github_api.Api(""), REPO, "lib", old, new, *versions, version_format)

    def headings(self, body):
        return re.findall(r"<h2>(.*?)</h2>", body)

    def test_release_notes_of_the_versions_in_between(self):
        for tag in ("v1.0.0", "v1.1.0", "v1.2.0", "v1.0.1", "v1.3.0"):
            self.upstream.add_release(tag, f"Notes of {tag}", name=f"Lib {tag}")
        self.upstream.add_release("v1.2.5", prerelease=True)
        body = self.build("v1.0.1", "v1.2.0")
        self.assertEqual(self.headings(body), ["Lib v1.2.0", "Lib v1.1.0"])
        self.assertIn("<p>Notes of v1.1.0</p>", body)

    def test_other_release_lines_are_left_out(self):
        for tag in ("6.0.8", "6.1.5", "6.0.9", "6.1.6"):
            self.upstream.add_release(tag)
        self.assertEqual(self.headings(self.build("6.0.8", "6.0.9", "", r"6\.0\.\d+")), ["6.0.9"])

    def test_at_most_ten_releases(self):
        for number in range(1, 16):
            self.upstream.add_release(f"v1.0.{number}")
        body = self.build("v1.0.1", "v1.0.15")
        self.assertEqual(self.headings(body), [f"v1.0.{number}" for number in range(15, 5, -1)])
        self.assertIn("(truncated)", body)

    def test_messages_of_annotated_tags(self):
        signature = "\n-----BEGIN PGP SIGNATURE-----\nabc\n-----END PGP SIGNATURE-----"
        self.upstream.tags = {"v1.3.0": "Third" + signature, "v1.2.0": "Second", "v1.1.0": None, "v1.0.0": "First"}
        body = self.build("v1.0.0", "v1.3.0")
        self.assertEqual(self.headings(body), ["v1.3.0", "v1.2.0"])
        self.assertIn("<p>Third</p>", body)
        self.assertNotIn("SIGNATURE", body)

    def test_changelog_entries(self):
        self.upstream.files = {
            "README.md": "",
            "CHANGELOG.md": "# Changes\n## 1.2.0\nnew\n## [1.1.0]\nmiddle\n## 1.0.0\nold\n",
        }
        body = self.build("v1.0.0", "v1.2.0")
        self.assertIn("<summary>Changelog</summary>", body)
        self.assertIn("## 1.2.0\nnew\n## [1.1.0]\nmiddle</p>", body)
        self.assertNotIn("old", body)

    def test_commits(self):
        self.upstream.commits = [f"Commit {number}\n\nDetails" for number in range(12)]
        body = self.build("v1.0.0", "v1.2.0")
        self.assertEqual(re.findall(r"</a> (Commit \d+)</li>", body), [f"Commit {n}" for n in range(11, 1, -1)])
        self.assertIn(
            f'Additional commits viewable in <a href="https://github.com/{REPO}/compare/v1.0.0...v1.2.0">', body
        )

    def test_nobody_is_notified(self):
        text = "Thanks @alice, fixes #1, GH-2, other/repo#3 and https://github.com/acme/lib/issues/4"
        self.upstream.add_release("v1.1.0", text, name="By @bob")
        self.upstream.files = {"CHANGES": f"1.1.0\n{text}\n"}
        self.upstream.commits = [text]
        body = self.build("v1.0.0", "v1.1.0")
        self.assertEqual(body.count("<summary>"), 3)
        # What is left without the links must not have anything GitHub links by itself.
        visible = re.sub(r"<[^>]*>", "", body)
        self.assertNotRegex(visible, r"@\w|\bGH-\d|(?<!redirect\.)\bgithub\.com/[\w.-]+/[\w.-]+/issues")
        self.assertNotRegex(re.sub(r"<a .*?</a>", "", body), r"#\d")

    def test_size_limit(self):
        for number in range(1, 10):
            self.upstream.add_release(f"v1.1.{number}", "é<&>\n" * 5000)
        self.upstream.files = {"CHANGELOG.md": "## 1.1.9\n" + "ü&" * 30000}
        self.upstream.commits = ["x&" * 20000] * 10
        body = self.build("v1.0.0", "v1.1.9")
        self.assertLessEqual(len(body), 60000)
        self.assertLess(len(body.encode()), 120001)
        self.assertTrue(body.startswith("Bumps [lib]"))
        self.assertEqual(body.count("<details>"), body.count("</details>"))


if __name__ == "__main__":
    unittest.main()
