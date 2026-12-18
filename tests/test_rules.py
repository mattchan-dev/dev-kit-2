"""no-skip markers count only on their own, not inside longer names."""
import unittest

import harness  # puts src/ on the import path

from kit import nocomments, rules


class NoSkipMarkerTest(unittest.TestCase):
    def test_marker_inside_a_longer_name_is_not_a_skip(self):
        self.assertFalse(rules.starts_a_word("sys.exit(main())", "xit("))
        self.assertFalse(rules.starts_a_word("os._exit(1)", "xit("))

    def test_marker_on_its_own_is_a_skip(self):
        self.assertTrue(rules.starts_a_word("xit('does a thing', () => {})", "xit("))
        self.assertTrue(rules.starts_a_word("    x = 1  # noqa", "noqa"))
        self.assertTrue(rules.starts_a_word("@unittest.skip('later')", "unittest.skip"))



class ToolPragmaTest(unittest.TestCase):
    def test_tool_pragmas_are_not_comments(self):
        text = "import x  # noqa: F401\ny = x.z  # type: ignore[attr-defined]\nz = 1  # why\n"
        self.assertEqual(sorted(nocomments.comment_lines("a.py", text)), [3])
        text = "//go:build linux\n// eslint-disable-next-line no-console\n// @ts-expect-error\n// why\n"
        self.assertEqual(sorted(nocomments.comment_lines("a.ts", text)), [4])


if __name__ == "__main__":
    unittest.main()
