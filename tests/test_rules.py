"""no-skip markers count only on their own, not inside longer names."""
import unittest

import harness  # puts src/ on the import path

from kit import rules


class NoSkipMarkerTest(unittest.TestCase):
    def test_marker_inside_a_longer_name_is_not_a_skip(self):
        self.assertFalse(rules.starts_a_word("sys.exit(main())", "xit("))
        self.assertFalse(rules.starts_a_word("os._exit(1)", "xit("))

    def test_marker_on_its_own_is_a_skip(self):
        self.assertTrue(rules.starts_a_word("xit('does a thing', () => {})", "xit("))
        self.assertTrue(rules.starts_a_word("    x = 1  # noqa", "noqa"))
        self.assertTrue(rules.starts_a_word("@unittest.skip('later')", "unittest.skip"))


if __name__ == "__main__":
    unittest.main()
