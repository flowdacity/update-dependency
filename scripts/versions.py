"""Version tags: which tags are versions, and which version is newer."""

import re
from dataclasses import dataclass, field

# Versions end up in titles, links and the Dockerfile, so only boring characters are accepted.
SAFE_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
PRE_RELEASE = re.compile(r"[._-]?(a|alpha|b|beta|c|rc|pre|preview|dev|snapshot|nightly)(?![a-z])", re.IGNORECASE)


def sort_key(number):
    """1.2.9 < 1.2.10-rc1 < 1.2.10-rc2 < 1.2.10 < 1.2.10-1"""
    release = re.match(r"(?:\d+(?:[._-]\d+)*)?", number)[0]
    suffix = number[len(release) :]
    numbers = [int(part) for part in re.findall(r"\d+", release)]
    while numbers and numbers[-1] == 0:  # 1.2 and 1.2.0 are the same version
        numbers.pop()
    stage = 0
    if suffix:
        stage = -1 if PRE_RELEASE.match(suffix) else 1
    parts = [(0, int(part), "") if part.isdigit() else (1, 0, part.lower()) for part in re.findall(r"\d+|\D+", suffix)]
    return numbers, stage, parts


@dataclass(order=True, frozen=True)
class Version:
    key: tuple
    tag: str = field(compare=False)  # upstream tag, such as v1.2.3
    number: str = field(compare=False)  # the tag without the prefix


class VersionFormat:
    """A version is a tag prefix, such as "v" or "mr", followed by a number that matches a regular expression."""

    def __init__(self, prefix, pattern):
        self.prefix = prefix
        self.pattern = re.compile(pattern)

    def __str__(self):
        return f"{self.prefix}<{self.pattern.pattern}>"

    def parse_tag(self, tag):
        """The version of an upstream tag, or None if the tag is not a version."""
        if not tag.startswith(self.prefix) or not SAFE_TAG.fullmatch(tag):
            return None
        number = tag[len(self.prefix) :]
        return Version(sort_key(number), tag, number) if self.pattern.fullmatch(number) else None

    def parse_pinned(self, value):
        """The version of a Dockerfile, where the prefix may be missing."""
        return self.parse_tag(value) or self.parse_tag(self.prefix + value)
