"""The comment check (`option no-comments on`): new code comments in changed files fail it.

Only lines this change adds count, so old comments never block a PR. Python is read with tokenize, so a `#` inside a
string is not a comment; other languages are read line by line (`#` for shell-like files, `//` and `/*` for C-like
ones). A shebang and a Python coding line are not comments.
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


def is_on(settings: Settings) -> bool:
    return settings.option(OPTION) == "on"


def is_code(path: str) -> bool:
    return path.endswith(".py") or path.endswith(HASH + SLASH)


def added_lines(root: str, base: str, head: Optional[str]) -> Dict[str, Set[int]]:
    """{path: line numbers this change adds}, from the merge base to head (or to the working tree when head is None)."""
    start_from = gitutil.out(["merge-base", base, head or "HEAD"], cwd=root) or base
    args = ["diff", "-U0", "--no-color", "--no-ext-diff", start_from] + ([head] if head else []) + ["--"]
    found: Dict[str, Set[int]] = {}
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
    """{line number: comment text} in one file."""
    found: Dict[int, str] = {}
    if path.endswith(".py"):
        try:
            for token in tokenize.generate_tokens(io.StringIO(text).readline):
                if token.type == tokenize.COMMENT:
                    found[token.start[0]] = token.string
        except (tokenize.TokenError, IndentationError, SyntaxError):
            pass
        return {n: t for n, t in found.items() if not (n <= 2 and (t.startswith("#!") or CODING.match(t)))}
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if path.endswith(HASH) and stripped.startswith("#") and not (number == 1 and stripped.startswith("#!")):
            found[number] = stripped
        elif path.endswith(SLASH) and stripped.startswith(("//", "/*")):
            found[number] = stripped
    return found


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
