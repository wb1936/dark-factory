"""The version text and order of each ecosystem."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from exposure.versions import order_key  # noqa: E402

OLDEST_FIRST = {
    "plain": ["0.0.0", "1.9.0", "1.10.0", "999999999.0.0"],
    "wren": ["1.4.0-A", "1.4.0-a", "1.4.0-a.a", "1.4.0-a.1", "1.4.0-rc.2", "1.4.0-rc.10",
             "1.4.0-0", "1.4.0-0.a", "1.4.0-0.1", "1.4.0-1", "1.4.0", "1.4.1-a", "1.4.1"],
    "heron": ["2.0.dev0", "2.0.dev3", "2.0a1", "2.0b0", "2.0rc1", "2.0rc10", "2.0", "2.0.post0",
              "2.0.post3", "2.0.0.0.1", "2.1", "1!0.3"],
    "crane": ["1.2~~", "1.2~~a", "1.2~", "1.2~rc1-1", "1.2", "1.2A", "1.2a", "1.2a1", "1.2.",
              "1.2.0a", "1.2.1", "1.2+", "1.2+dfsg", "1.10", "1:0.1-0~1", "1:0.1", "1:0.1-0a",
              "1:0.1-0.1", "1:0.1-1", "1:0.1-a", "1:0.1-.", "1:0.1-+"],
}
THE_SAME = {
    "wren": [["1.4.0", "1.4.0+exp.7", "1.4.0+007"], ["1.4.0-rc.2", "1.4.0-rc.2+-"]],
    "heron": [["2", "2.0", "2.0.0.0.0", "0!2.0"], ["2rc1", "2.0rc1"]],
    "crane": [["1.2", "1.2-0", "0:01.02-00"], ["1a", "1a0"], ["1.", "1.0"]],
}
NO_VERSION = {
    "plain": ["", "1.0", "1.0.0.0", "01.0.0", "1.0.0-1", "1.0.0\n", "1234567890.0.0", "\u0661.0.0"],
    "wren": ["1.4", "1.4.0-", "1.4.0+", "1.4.0-01", "1.4.0-a..b", "1.4.0+a+b", "1.4.0-1234567890",
             "1.0.0-" + "a" * 59],
    "heron": ["2.0.0.0.0.0", "2.0rc", "2.0RC1", "2.0rc01", "2.0rc1.post1", "2.0post1", "2.0.a1",
              "2.0-1", "!2", "02.0", "2.0 "],
    "crane": ["", "a1", "1.2-", "1.2-1-1", "1234567890", "1.2-1234567890", "1.2_3", "01:1", "1:"],
}


class Versions(unittest.TestCase):
    def test_order(self):
        for ecosystem, versions in OLDEST_FIRST.items():
            keys = [order_key(ecosystem, version) for version in versions]
            for i, older in enumerate(keys):
                for j, newer in enumerate(keys):
                    with self.subTest(ecosystem, left=versions[i], right=versions[j]):
                        self.assertEqual((older < newer, older == newer), (i < j, i == j))

    def test_the_same_version_can_be_written_differently(self):
        for ecosystem, groups in THE_SAME.items():
            for group in groups:
                with self.subTest(ecosystem, group=group):
                    self.assertEqual(len({order_key(ecosystem, version) for version in group}), 1)

    def test_text_that_is_no_version(self):
        for ecosystem, texts in NO_VERSION.items():
            for text in texts:
                with self.subTest(ecosystem, text=text):
                    self.assertIsNone(order_key(ecosystem, text))
        self.assertIsNotNone(order_key("wren", "1.0.0-" + "a" * 58))  # 64 characters


if __name__ == "__main__":
    unittest.main()
