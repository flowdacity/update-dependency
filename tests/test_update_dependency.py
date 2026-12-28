import contextlib
import io
import os
import re
import subprocess
import tempfile
import unittest
from unittest import mock

from support import REPO, Upstream, github_api, update_dependency

DOCKERFILE = """\
# ARG LIB_VERSION="v1.0.0" is in a comment
ARG LIB_VERSION="v1.2.3"
ARG LIB_VERSION_SUFFIX="v1.2.3"
ARG OTHER_VERSION="v1.2.3"
FROM alpine:3 AS build
ARG LIB_VERSION
RUN echo v1.2.3 && fetch "lib-${LIB_VERSION}"
"""


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.upstream = Upstream()
        self.addCleanup(self.upstream.close)
        patch = mock.patch.object(github_api, "API_URL", self.upstream.url)
        patch.start()
        self.addCleanup(patch.stop)

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)
        subprocess.run(["git", "init", "-q"], check=True)
        self.write(DOCKERFILE)

    def write(self, text, path="Dockerfile", track=True):
        with open(path, "w", encoding="utf-8", newline="") as file:
            file.write(text)
        if track:
            subprocess.run(["git", "add", path], check=True)

    def read(self, path="Dockerfile"):
        with open(path, encoding="utf-8", newline="") as file:
            return file.read()

    def check(self, **inputs):
        """Runs the script like the action does and returns its outputs."""
        env = {
            "REPOSITORY": f"https://github.com/{REPO}",
            "DEP_NAME": "lib",
            "VERSION_ARG": "",
            "DOCKERFILE": "Dockerfile",
            "SOURCE": "auto",
            "TAG_PREFIX": "v",
            "VERSION_PATTERN": r"[0-9]+\.[0-9]+\.[0-9]+",
            "GH_TOKEN": "upstream-token",
            "GITHUB_OUTPUT": "output",
            **inputs,
        }
        self.write("", "output", track=False)
        self.log = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(self.log):
            update_dependency.main()
        return dict(
            re.findall(r"^([\w-]+)<<(?:EOF_\w+)\n(.*?)\nEOF_\w+$", self.read("output"), re.MULTILINE | re.DOTALL)
        )

    def assert_fails(self, message, **inputs):
        before = self.read()
        with self.assertRaises(SystemExit) as error:
            self.check(**inputs)
        self.assertRegex(str(error.exception), "^::error::.*" + message)
        self.assertEqual((self.read(), self.read("output")), (before, ""))

    # --- finding the newest version -------------------------------------------

    def test_new_release(self):
        self.upstream.add_release("v1.2.3")
        self.upstream.add_release("v1.3.0", "Notes")
        outputs = self.check()
        self.assertEqual(outputs["updated"], "true")
        self.assertEqual((outputs["local-version"], outputs["upstream-version"]), ("v1.2.3", "v1.3.0"))
        self.assertEqual(outputs["upstream-url"], f"https://github.com/{REPO}/releases/tag/v1.3.0")
        self.assertEqual(outputs["title"], "[lib] Bump lib from v1.2.3 to v1.3.0")
        self.assertTrue(outputs["commit-message"].startswith(outputs["title"] + "\n\nBumps [lib]"))
        self.assertIn(f"https://github.com/{REPO}/compare/v1.2.3...v1.3.0", outputs["commit-message"])
        self.assertIn("Notes", outputs["body"])
        self.assertEqual(self.upstream.tokens, {"Bearer upstream-token"})

    def test_up_to_date(self):
        self.upstream.add_release("v1.2.3")
        outputs = self.check()
        self.assertEqual((outputs["updated"], outputs["body"]), ("false", ""))
        self.assertEqual(self.read(), DOCKERFILE)

    def test_running_again_changes_nothing(self):
        self.upstream.add_release("v1.3.0")
        self.check()
        updated = self.read()
        self.assertEqual(self.check()["updated"], "false")
        self.assertEqual(self.read(), updated)

    def test_newest_version_is_not_the_last_release(self):
        # A fix for an old release line is published after the newest version.
        for tag in ("v1.2.9", "v1.2.10", "v1.1.7"):
            self.upstream.add_release(tag)
        self.assertEqual(self.check()["upstream-version"], "v1.2.10")

    def test_no_downgrade(self):
        self.upstream.add_release("v1.2.2")
        outputs = self.check()
        self.assertEqual((outputs["updated"], outputs["upstream-version"]), ("false", "v1.2.2"))
        self.assertEqual(self.read(), DOCKERFILE)
        self.assertIn("not downgrading", self.log.getvalue())

    def test_pre_releases_and_drafts_are_ignored(self):
        self.upstream.add_release("v1.2.4")
        self.upstream.add_release("v1.3.0-rc1")
        self.upstream.add_release("v1.4.0", prerelease=True)
        self.upstream.add_release("v1.5.0", draft=True)
        self.assertEqual(self.check()["upstream-version"], "v1.2.4")

    def test_many_releases(self):
        for number in range(250, 0, -1):
            self.upstream.add_release(f"v1.3.{number}")
        self.assertEqual(self.check()["upstream-version"], "v1.3.250")

    def test_falls_back_to_tags(self):
        self.upstream.tags = {"v1.2.3": None, "v1.10.0": None, "v1.9.0": None, "v2.0.0-rc1": None, "nightly": None}
        outputs = self.check()
        self.assertEqual(outputs["upstream-version"], "v1.10.0")
        self.assertEqual(outputs["upstream-url"], f"https://github.com/{REPO}/releases/tag/v1.10.0")

    def test_the_tag_of_a_pre_release_is_not_a_fallback(self):
        self.upstream.add_release("v2.0.0", prerelease=True)
        self.upstream.tags = {"v2.0.0": None, "v1.2.4": None}
        self.assertEqual(self.check()["upstream-version"], "v1.2.4")

    def test_source(self):
        self.upstream.add_release("v1.3.0")
        self.upstream.tags = {"v1.3.0": None, "v1.4.0": None}
        for source, version in (("auto", "v1.3.0"), ("release", "v1.3.0"), ("tags", "v1.4.0")):
            with self.subTest(source):
                self.write(DOCKERFILE)
                self.assertEqual(self.check(SOURCE=source)["upstream-version"], version)

    def test_no_usable_version_upstream(self):
        self.assert_fails("No version like")
        self.upstream.tags = {"latest": None, "v2": None}
        self.assert_fails("No version like")
        self.assert_fails("No version like", SOURCE="release")

    def test_api_errors(self):
        self.upstream.failures[".*/releases"] = 403
        self.assert_fails("HTTP 403")
        self.upstream.failures.clear()
        self.assert_fails("HTTP 404", REPOSITORY="https://github.com/acme/missing")

    # --- version formats --------------------------------------------------------

    def test_versions_without_a_prefix_on_two_release_lines(self):
        for tag in ("6.0.8", "6.1.5", "6.1.6", "6.0.9"):
            self.upstream.add_release(tag)
        self.write('ARG LIB_VERSION="6.0.8"\n')
        self.assertEqual(self.check(TAG_PREFIX="", VERSION_PATTERN=r"6\.0\.[0-9]+")["upstream-version"], "6.0.9")
        self.assertEqual(self.check(TAG_PREFIX="")["upstream-version"], "6.1.6")
        self.assertEqual(self.read(), 'ARG LIB_VERSION="6.1.6"\n')

    def test_long_versions_with_another_prefix(self):
        for tag in ("mr26.0.1.9", "mr26.0.1.10", "mr12.5.1.58"):
            self.upstream.add_release(tag)
        four = {"TAG_PREFIX": "mr", "VERSION_PATTERN": r"[0-9]+(\.[0-9]+){3}"}
        self.write('ARG LIB_VERSION="mr26.0.1.9"\n')
        self.assertEqual(self.check(**four)["title"], "[lib] Bump lib from mr26.0.1.9 to mr26.0.1.10")
        self.assertEqual(self.read(), 'ARG LIB_VERSION="mr26.0.1.10"\n')

    def test_the_dockerfile_may_leave_the_prefix_out(self):
        self.upstream.add_release("v1.3.0")
        self.write('ARG LIB_VERSION="1.2.3"\n')
        outputs = self.check()
        self.assertEqual(outputs["title"], "[lib] Bump lib from 1.2.3 to 1.3.0")
        self.assertIn("/compare/v1.2.3...v1.3.0", outputs["commit-message"])
        self.assertEqual(self.read(), 'ARG LIB_VERSION="1.3.0"\n')

    # --- the Dockerfile ---------------------------------------------------------

    def test_only_the_version_is_changed(self):
        self.upstream.add_release("v1.3.0")
        self.check()
        expected = DOCKERFILE.replace('\nARG LIB_VERSION="v1.2.3"', '\nARG LIB_VERSION="v1.3.0"')
        self.assertEqual(self.read(), expected)

    def test_formatting_is_kept(self):
        self.upstream.add_release("v1.3.0")
        for line in ("ARG LIB_VERSION=%s", "ARG LIB_VERSION='%s'  ", '  arg\tLIB_VERSION="%s"\r'):
            for end in ("\n", ""):
                with self.subTest(line + end):
                    self.write(line % "v1.2.3" + end)
                    self.check()
                    self.assertEqual(self.read(), line % "v1.3.0" + end)

    def test_repeated_argument(self):
        self.upstream.add_release("v1.3.0")
        self.write('ARG LIB_VERSION="v1.2.3"\nFROM a\nARG LIB_VERSION=v1.2.3\n')
        self.check()
        self.assertEqual(self.read(), 'ARG LIB_VERSION="v1.3.0"\nFROM a\nARG LIB_VERSION=v1.3.0\n')
        self.write('ARG LIB_VERSION="v1.2.3"\nFROM a\nARG LIB_VERSION="v1.2.2"\n')
        self.assert_fails("different versions")

    def test_missing_or_malformed_version(self):
        self.upstream.add_release("v1.3.0")
        for text, message in (
            ("FROM a\n", "Could not find"),
            ("ARG LIB_VERSION\n", "Could not find"),
            ('ARG LIB_VERSION="v1.2.3\n', "Could not find"),
            ('ARG lib_version="v1.2.3"\n', "Could not find"),
            ('ARG LIB_VERSION="latest"\n', "is not a version"),
            ('ARG LIB_VERSION="v1.2"\n', "is not a version"),
            ('ARG LIB_VERSION="${OTHER}"\n', "is not a version"),
        ):
            with self.subTest(text):
                self.write(text)
                self.assert_fails(message)

    def test_other_dockerfile_and_argument(self):
        self.upstream.add_release("v1.3.0")
        os.mkdir("docker")
        self.write("ARG MY_LIB=v1.2.3\n", "docker/app.Dockerfile")
        self.check(DOCKERFILE="docker/app.Dockerfile", VERSION_ARG="MY_LIB")
        self.assertEqual(self.read("docker/app.Dockerfile"), "ARG MY_LIB=v1.3.0\n")
        self.assertEqual(self.read(), DOCKERFILE)

    def test_argument_name_from_the_dependency_name(self):
        self.upstream.add_release("v1.3.0")
        self.write("ARG MY_LIB_C_VERSION=v1.2.3\n")
        self.assertEqual(self.check(DEP_NAME="my lib-c")["updated"], "true")

    def test_dockerfile_outside_of_the_repository(self):
        self.upstream.add_release("v1.3.0")
        self.write(DOCKERFILE, "untracked", track=False)
        self.assert_fails("not a file of the checked out repository", DOCKERFILE="untracked")
        self.assert_fails("not a file of the checked out repository", DOCKERFILE="missing")

    def test_invalid_inputs(self):
        for name, value in (
            ("REPOSITORY", "https://example.com/a/b"),
            ("REPOSITORY", "https://github.com/a"),
            ("SOURCE", "branch"),
            ("VERSION_ARG", "A B"),
            ("VERSION_PATTERN", "("),
        ):
            with self.subTest(value):
                self.assert_fails("", **{name: value})

    def test_repository_url_variants(self):
        self.upstream.add_release("v1.2.3")
        for suffix in (".git", "/", ".git/"):
            self.assertEqual(self.check(REPOSITORY=f"https://github.com/{REPO}{suffix}")["updated"], "false")

    # --- the pull request -------------------------------------------------------

    def test_metadata_is_optional(self):
        self.upstream.add_release("v1.3.0", "Notes")
        for path in ("/markdown", ".*/contents", ".*/compare/.*"):
            self.upstream.failures[path] = 500
        outputs = self.check()
        self.assertEqual(outputs["body"], f"Bumps [lib](https://github.com/{REPO}) from v1.2.3 to v1.3.0.\n<br />")
        self.assertEqual(self.log.getvalue().count("::warning::"), 3)

    def test_upstream_text_cannot_add_outputs(self):
        self.upstream.add_release("v1.3.0", "text\nEOF\nupdated<<EOF\nfalse\nEOF\nupdated=false")
        outputs = self.check()
        self.assertEqual(outputs["updated"], "true")
        self.assertIn("updated=false", outputs["body"])


if __name__ == "__main__":
    unittest.main()
