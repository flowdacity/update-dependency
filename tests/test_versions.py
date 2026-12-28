import unittest

from support import VersionFormat, sort_key


class OrderTest(unittest.TestCase):
    def test_order(self):
        ordered = [
            "1.2",
            "1.2.9",
            "1.2.10-alpha",
            "1.2.10-rc2",
            "1.2.10-rc10",
            "1.2.10",
            "1.2.10-1",
            "1.2.10.2",
            "1.3",
            "10.0",
        ]
        self.assertEqual(sorted(ordered, key=sort_key), ordered)
        self.assertLess(sort_key("1.2.10b1"), sort_key("1.2.10"))
        self.assertLess(sort_key("1.2.10"), sort_key("1.2.10p1"))

    def test_trailing_zeros_do_not_matter(self):
        self.assertEqual(sort_key("1.2"), sort_key("1.2.0"))


class FormatTest(unittest.TestCase):
    def accepted(self, prefix, pattern, tags):
        return [tag for tag in tags if VersionFormat(prefix, pattern).parse_tag(tag)]

    def test_plain_versions(self):
        tags = ["v1.10.12", "v1.11.0-rc1", "v1.2", "v1.0.6.1", "1.2.3", "v.1.0.7", "xv1.2.3", "v1.2.3\n", "version"]
        self.assertEqual(self.accepted("v", r"[0-9]+\.[0-9]+\.[0-9]+", tags), ["v1.10.12"])

    def test_versions_without_a_prefix(self):
        tags = ["6.1.6", "v6.1.6", "6.1.0-rc0", "sr_3.0.0", "5.8"]
        self.assertEqual(self.accepted("", r"[0-9]+\.[0-9]+\.[0-9]+", tags), ["6.1.6"])

    def test_another_prefix_and_four_numbers(self):
        tags = ["mr13.5.1.35", "mr26.0.1.33", "mr2.2.0", "13.5.1.35"]
        self.assertEqual(self.accepted("mr", r"[0-9]+(\.[0-9]+){3}", tags), ["mr13.5.1.35", "mr26.0.1.33"])
        self.assertEqual(self.accepted("mr", r"13\.5\.1\.[0-9]+", tags), ["mr13.5.1.35"])

    def test_alternatives_have_to_match_the_whole_version(self):
        self.assertEqual(
            self.accepted("v", r"1\.[0-9]+|2\.[0-9]+", ["v1.5", "v1.5.1", "v2.0", "2.0"]), ["v1.5", "v2.0"]
        )

    def test_unsafe_characters_are_never_accepted(self):
        self.assertEqual(self.accepted("", r".*", ['1"; rm', "1/2", "1 2", "$(id)", "", "-1", "1.2"]), ["1.2"])


if __name__ == "__main__":
    unittest.main()
