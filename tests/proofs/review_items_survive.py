"""Proof for the feature "review items survive a failed check": a reviewer raises two items on the first push; the next
push breaks the tests, so the Runner's full check fails and no review runs on it. The To fix list shows the failed check
and keeps both reviewer items from the earlier head. Runs on the verify driver; writes
$KIT_EVIDENCE_DIR/review-items-survive.log."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from verify import Drive

from kit import tofix

NAME = "review-items-survive"
SANDBOX = {"reviewer": "FAKE_SESSION='fresh-3'\nFAKE_VERDICT='changes'\nFAKE_NOTE='\\nSHOULD-FIX: name the helper\\nBLOCKER: handle an empty list'\n"}


def ids(text: str, tag: str):
    return [match.group("id") for match in map(tofix.ITEM_LINE.match, text.splitlines()) if match and "**%s**" % tag in match.string]


def scenario(drive: Drive) -> bool:
    drive.trust_reviewer()
    drive.branch("helper", {"app/util.py": "def first(items):\n    return items[0]\n"}, "Add a helper")
    number = drive.open_pr("Add a helper")
    drive.poll()
    first = drive.comment(number, tofix.MARKER)
    drive.show("first push: the reviewer's items", first)
    drive.commit({"app/main.py": "raise SystemExit('broken')\n"}, "Break the app")
    drive.open_pr("Add a helper")
    drive.poll()
    second = drive.comment(number, tofix.MARKER)
    drive.show("second push breaks the tests: the full check fails and no review runs", second)
    kept = ids(first, "should-fix") + ids(first, "blocker")
    return (len(kept) == 2 and ids(second, "check") != [] and ids(second, "should-fix") + ids(second, "blocker") == kept
            and "earlier head" in second and "Open for the agent: 3" in second)


if __name__ == "__main__":
    sys.exit(Drive.main(NAME, scenario, **SANDBOX))
