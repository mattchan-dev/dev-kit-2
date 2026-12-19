"""Property row "settings rows": kit-settings rows written with any words (spaces, quotes, `#`, `=`, backslashes,
unicode) read back as the same kind, words and key=value options, with comments and blank lines around them; and any
line at all either reads or fails as a plain kit error that names the line, never a crash."""
import random
import sys
from typing import Dict, List, Tuple

from prop import PLAIN, TRICKY, run, words

from kit import errors
from kit.settings import KEY, KNOWN_KINDS, load_text, parse_rows

Row = Tuple[str, List[str], Dict[str, str]]
SAFE = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_./,:@+")


def quote(word: str, may_be_option: bool) -> str:
    if word and all(c in SAFE for c in word) and not (may_be_option and "=" in word):
        return word
    return '"%s"' % word.replace("\\", "\\\\").replace('"', '\\"')


def write_row(row: Row) -> str:
    kind, args, opts = row
    parts = [kind] + [quote(a, True) for a in args] + ["%s=%s" % (k, quote(v, False)) for k, v in opts.items()]
    return " ".join(parts)


def some_word(rng: random.Random) -> str:
    return rng.choice([rng.choice(PLAIN), words(rng, 1, 3), rng.choice(TRICKY), "", "a=b", "#not-a-comment", "it's", 'say "hi"'])


def some_row(rng: random.Random) -> Row:
    kind = rng.choice(sorted(KNOWN_KINDS))
    args = [some_word(rng) for _ in range(rng.randint(0, 3))]
    opts = {}
    for _ in range(rng.randint(0, 3)):
        key = rng.choice(["run", "in", "msg", "except", "required", "x-y", "a1"])
        assert KEY.match(key)
        opts[key] = some_word(rng)
    return kind, args, opts


def garbage(rng: random.Random) -> str:
    pool = list("abc =#\"'\\\t-_x") + ["\u00e9", "\U0001f600", "key=", "=v", '"', "'"]
    noise = "".join(rng.choice(pool) for _ in range(rng.randint(0, 30)))
    return (rng.choice(sorted(KNOWN_KINDS)) + " " + noise) if rng.random() < 0.6 else noise


def check(rng: random.Random) -> None:
    rows = [some_row(rng) for _ in range(rng.randint(1, 8))]
    lines = []
    for row in rows:
        if rng.random() < 0.3:
            lines.append(rng.choice(["", "# a comment", "   ", "\t# indented comment"]))
        lines.append(write_row(row) + (rng.choice(["", "  # trailing comment"]) if rng.random() < 0.5 else ""))
    read = parse_rows("\n".join(lines))
    assert [(r.kind, r.args, r.opts) for r in read] == rows, "wrote %r, read %r" % (rows, [(r.kind, r.args, r.opts) for r in read])
    text = garbage(rng)
    for reader in (parse_rows, load_text):
        if reader is load_text and rng.random() < 0.5:
            text = write_row(some_row(rng))
        try:
            reader(text)
        except errors.KitError as exc:
            assert "kit-settings:1" in str(exc), "the error does not name the line: %s" % exc


if __name__ == "__main__":
    sys.exit(run("settings rows", "tests/props/settings_rows.py", check))
