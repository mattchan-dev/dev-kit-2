"""Shared by the property rows. The seed and the number of cases come from KIT_SEED and KIT_RUNS (`kit test-drive` and
the Runner set them; run by hand, the seed is random). The reproduce line is printed first, and a failing case prints
its number and what went wrong."""
import os
import random
import sys
import traceback
from typing import Callable

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(TESTS), "src"))
sys.path.insert(0, TESTS)

TRICKY = ["kit:", "pending:", "applied", "skipped", "not used", "waived", ":", " - ", "\u2014", "`", "**", "_", "[x]", "[ ]",
          "(", ")", "#", "<!-- kit:sign-off -->", "<!--", "-->", "\u2705", "\u2b1c", "\u2796", "\u00e9t\u00e9", "\U0001f600",
          "'", '"', "\\", "=", "x=y", "\t", "  "]
PLAIN = ["alpha", "beta", "list", "empty", "case", "fix", "Owner", "agent", "row", "body", "test", "parser", "x", "42"]


def words(rng: random.Random, low: int = 1, high: int = 8, tricky: bool = True) -> str:
    pool = PLAIN + (TRICKY if tricky else [])
    return " ".join(rng.choice(pool) for _ in range(rng.randint(low, high)))


def reason(rng: random.Random) -> str:
    """A reason as an agent might write one: starts with a plain word (the list's own separators lead nowhere else)."""
    return rng.choice(PLAIN) + (" " + words(rng, 0, 6) if rng.random() < 0.8 else "")


def run(feature: str, script: str, check: Callable[[random.Random], None], default_runs: int = 100) -> int:
    seed = int(os.environ.get("KIT_SEED") or random.SystemRandom().randrange(1, 2 ** 31))
    runs = int(os.environ.get("KIT_RUNS") or default_runs)
    print("%s: seed %d, %d cases. Reproduce: kit test-drive --feature \"%s\" --seed %d  (or KIT_SEED=%d KIT_RUNS=%d python3 %s)"
          % (feature, seed, runs, feature, seed, seed, runs, script))
    master = random.Random(seed)
    for case in range(runs):
        case_seed = master.randrange(2 ** 31)
        try:
            check(random.Random(case_seed))
        except Exception as exc:
            print("FAILED: case %d of %d (case seed %d): %s: %s" % (case + 1, runs, case_seed, type(exc).__name__, exc))
            print("".join(traceback.format_exc().splitlines(True)[-6:]))
            return 1
    print("%s: all %d cases hold" % (feature, runs))
    return 0

