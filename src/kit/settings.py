"""kit-settings: one row per item, `kind name key=value ...`; `#` starts a comment.

The same row syntax is used by the migration to-do list (`kit-todo`) and the host config.
"""
import re
from typing import Dict, List, Optional, Set, Tuple

from kit import errors

KNOWN_KINDS = {
    "target", "role", "level", "check", "suite", "feature", "forbid", "restrict",
    "also-update", "no-skip", "reviewer", "option", "door", "maintenance", "property", "model", "verify", "fix-proof",
    "skip-review",
}
SAFETY_KINDS_NOT_APPLIED: Dict[str, str] = {}
IGNORED_KINDS_THIS_RELEASE: Set[str] = set()


class Row:
    def __init__(self, kind: str, args: List[str], opts: Dict[str, str], line: int, source: str):
        self.kind = kind
        self.args = args
        self.opts = opts
        self.line = line
        self.source = source

    @property
    def name(self) -> str:
        return self.args[0] if self.args else ""

    def where(self) -> str:
        return "%s:%d" % (self.source, self.line)

    def list_opt(self, key: str) -> List[str]:
        raw = self.opts.get(key, "")
        return [part for part in raw.split(",") if part]

    def __repr__(self) -> str:
        return "Row(%s %r %r)" % (self.kind, self.args, self.opts)


KEY = re.compile(r"^[a-z][a-z0-9-]*$")


def split_words(line: str) -> List[Tuple[str, bool]]:
    """Words of one row as (text, quoted_whole). A quoted word is always a value, never `key=value`."""
    words, current, quoted_whole, in_word, index = [], [], False, False, 0
    while index < len(line):
        char = line[index]
        if char in " \t" :
            if in_word:
                words.append(("".join(current), quoted_whole))
                current, quoted_whole, in_word = [], False, False
            index += 1
            continue
        if char == "#" and not in_word:
            break
        if char in "\"'":
            end = index + 1
            buffer = []
            while end < len(line) and line[end] != char:
                if char == '"' and line[end] == "\\" and end + 1 < len(line):
                    end += 1
                buffer.append(line[end])
                end += 1
            if end >= len(line):
                raise ValueError("unclosed quote")
            if not in_word:
                quoted_whole = True
            current.extend(buffer)
            in_word = True
            index = end + 1
            continue
        if not in_word:
            quoted_whole = False
        current.append(char)
        in_word = True
        index += 1
    if in_word:
        words.append(("".join(current), quoted_whole))
    return words


def parse_rows(text: str, source: str = "kit-settings") -> List[Row]:
    rows = []
    for number, raw in enumerate(text.splitlines(), 1):
        try:
            words = split_words(raw)
        except ValueError as exc:
            raise errors.KitError("%s:%d: %s; check the quotes on this line" % (source, number, exc))
        if not words:
            continue
        args, opts = [], {}
        for word, quoted in words[1:]:
            key, sep, value = word.partition("=")
            if sep and not quoted and KEY.match(key):
                opts[key] = value
            else:
                args.append(word)
        rows.append(Row(words[0][0], args, opts, number, source))
    return rows


class Settings:
    def __init__(self, rows: List[Row], warnings: List[str]):
        self.rows = rows
        self.warnings = warnings

    def of(self, kind: str) -> List[Row]:
        return [row for row in self.rows if row.kind == kind]

    def first(self, kind: str, name: str) -> Optional[Row]:
        for row in self.of(kind):
            if row.name == name:
                return row
        return None

    def option(self, name: str, default: str = "") -> str:
        row = self.first("option", name)
        if row is None or len(row.args) < 2:
            return default
        return row.args[1]

    def role_login(self, role: str, key: str = "github") -> str:
        row = self.first("role", role)
        return row.opts.get(key, "") if row else ""

    def targets(self) -> List[str]:
        names = [row.name for row in self.of("target")]
        return names or ["main"]


def load_text(text: str, source: str = "kit-settings") -> Settings:
    rows = parse_rows(text, source)
    warnings, kept = [], []
    for row in rows:
        if row.kind in SAFETY_KINDS_NOT_APPLIED:
            raise errors.KitError(
                "%s: this kit cannot enforce `%s` rows (%s). Upgrade the kit or have the Owner remove the row; "
                "the kit refuses rather than silently dropping a safety rule." % (row.where(), row.kind, SAFETY_KINDS_NOT_APPLIED[row.kind]))
        if row.kind not in KNOWN_KINDS:
            warnings.append("%s: unknown row kind `%s`, ignored (written for a newer kit?)" % (row.where(), row.kind))
            continue
        if row.kind in IGNORED_KINDS_THIS_RELEASE:
            warnings.append("%s: `%s` rows are read by a later kit release; ignored" % (row.where(), row.kind))
            continue
        kept.append(row)
    settings = Settings(kept, warnings)
    from kit import rules
    for row in settings.rows:
        if row.kind in rules.RULE_KINDS:
            rules.validate_row(row)
    return settings


def load(path: str) -> Settings:
    try:
        with open(path, encoding="utf-8") as handle:
            return load_text(handle.read(), source=path.rsplit("/", 1)[-1])
    except FileNotFoundError:
        raise errors.KitError("no kit-settings here; run `kit install` first")
