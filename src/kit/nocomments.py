"""The comment check (`option no-comments on`): new code comments in changed files fail it.

Only lines this change adds count, so old comments never block a PR; in the working tree, a new file that is not
committed yet counts whole. Python is read with tokenize, so a `#` inside a string is not a comment. Other languages
are read line by line: a comment starts at `#` (shell-like files) or `//` and `/*` (C-like ones) at the start of a line
or after a space, outside quotes, and every line of a `/* ... */` block counts. A Python file tokenize cannot read is
read the shell way. A shebang, a Python coding line and a tool pragma (`# noqa`, `# type: ignore`, `# pragma: no cover`,
`//go:build`, `// eslint-disable...`, `// @ts-expect-error`, `// swiftlint:disable...`) are not comments: they tell a
tool what to do and cannot be said in a name.
"""
import io
import os
import re
import tokenize
from typing import Dict, List, Optional, Set

from kit import gitutil
from kit.settings import Settings

OPTION = "no-comments"
HASH = (".sh", ".bash", ".zsh", ".rb", ".pl")
SLASH = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".swift", ".kt", ".kts", ".java", ".go", ".c", ".h", ".cc", ".cpp",
         ".hpp", ".m", ".mm", ".rs", ".cs", ".scala", ".dart")
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")
CODING = re.compile(r"^#.*coding[:=]")
PRAGMA = re.compile(r"^(?:#\s*(?:noqa\b|type:\s*ignore\b|pragma:|pylint:\s*disable|mypy:|fmt:\s*(?:off|on|skip)\b|shellcheck\s+disable=|"
                    r"rubocop:(?:disable|enable))|//(?:go:|line\s|nolint\b|\s*(?:eslint-|@ts-(?:expect-error|ignore|nocheck)|"
                    r"swiftlint:|prettier-ignore|istanbul\s+ignore|NOLINT))|/\*\s*(?:eslint|istanbul|prettier-ignore|@ts-))")


def is_pragma(comment: str) -> bool:
    return bool(PRAGMA.match(comment.strip()))


def is_on(settings: Settings) -> bool:
    return settings.option(OPTION) == "on"


def is_code(path: str) -> bool:
    return path.endswith(".py") or path.endswith(HASH + SLASH)


def added_lines(root: str, base: str, head: Optional[str]) -> Dict[str, Set[int]]:
    """{path: line numbers this change adds}, from the merge base to head (or to the working tree when head is None)."""
    start_from = gitutil.out(["merge-base", base, head or "HEAD"], cwd=root) or base
    args = ["diff", "-U0", "--no-color", "--no-ext-diff", start_from] + ([head] if head else []) + ["--"]
    found: Dict[str, Set[int]] = {}
    if head is None:
        for new_file in gitutil.out(["ls-files", "--others", "--exclude-standard"], cwd=root).splitlines():
            text = read_file(os.path.join(root, new_file))
            if text is not None:
                found[new_file] = set(range(1, len(text.splitlines()) + 1))
    path = ""
    for line in gitutil.out(args, cwd=root).splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else ""
            continue
        match = HUNK.match(line)
        if match and path:
            start, count = int(match.group("start")), int(match.group("count") or "1")
            found.setdefault(path, set()).update(range(start, start + count))
    return found


def comment_lines(path: str, text: str) -> Dict[int, str]:
    """{line number: comment text} in one file, tool pragmas left out."""
    return {n: t for n, t in _comment_lines(path, text).items() if not is_pragma(t)}


def _comment_lines(path: str, text: str) -> Dict[int, str]:
    found: Dict[int, str] = {}
    if path.endswith(".py"):
        try:
            for token in tokenize.generate_tokens(io.StringIO(text).readline):
                if token.type == tokenize.COMMENT:
                    found[token.start[0]] = token.string
        except (tokenize.TokenError, IndentationError, SyntaxError):
            found = scan_lines(text, ("#",))
        return {n: t for n, t in found.items() if not (n <= 2 and (t.startswith("#!") or CODING.match(t)))}
    if path.endswith(HASH):
        return {n: t for n, t in scan_lines(text, ("#",)).items() if not (n == 1 and t.startswith("#!"))}
    if path.endswith(SLASH):
        return scan_lines(text, ("//", "/*"))
    return found


def scan_lines(text: str, markers: tuple) -> Dict[int, str]:
    """{line number: comment text} for languages without a tokenizer here: a marker at the start of a line or after
    whitespace, outside '...', "..." and `...`; and every line inside a /* ... */ block."""
    found: Dict[int, str] = {}
    in_block = False
    for number, line in enumerate(text.splitlines(), 1):
        if in_block:
            found[number] = line.strip()
            in_block = "*/" not in line
            continue
        start = comment_start(line, markers)
        if start is not None:
            found[number] = line[start:].strip()
            in_block = line.startswith("/*", start) and "*/" not in line[start + 2:]
    return found


def comment_start(line: str, markers: tuple) -> Optional[int]:
    quote = ""
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            if char == "\\":
                index += 1
            elif char == quote:
                quote = ""
        elif char in "'\"`":
            quote = char
        elif (index == 0 or line[index - 1].isspace()) and line.startswith(markers, index):
            return index
        index += 1
    return None


def read_file(path: str) -> Optional[str]:
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8", errors="replace") as handle:
        return handle.read()


def find(root: str, base: str, head: Optional[str] = None) -> List[str]:
    """`path:line: comment` for every comment this change adds to a code file."""
    problems = []
    for path, lines in sorted(added_lines(root, base, head).items()):
        if not is_code(path):
            continue
        if head:
            text = gitutil.show(head, path, cwd=root)
        else:
            text = read_file(os.path.join(root, path))
        if text is None:
            continue
        for number, comment in sorted(comment_lines(path, text).items()):
            if number in lines:
                problems.append("%s:%d: new comment %r; say it in a name, a check message or the PR instead" % (path, number, comment[:80]))
    return problems
