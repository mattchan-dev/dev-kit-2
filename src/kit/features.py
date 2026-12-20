"""The optional kit features, in one table, for the tour `kit install` ends with and `kit setup features` repeats.

Each entry says in one sentence what the feature does, guesses from the repo whether it fits, and either names the
kit-settings line that turns it on (added on the install branch, so the Owner approves it in that PR) or, for a
feature that needs a choice only a person can make (a door's command, a proof script), shows how to start. A new option
joins the tour by adding an entry here.
"""
import os
import re
from typing import Callable, List, NamedTuple, Optional, Tuple

from kit.settings import Settings, load_text

CLAUDE_REVIEWER = ('reviewer claude  run="claude -p --output-format json --allowedTools Read,Grep,Glob '
                   '--disallowedTools Bash,Edit,Write,WebFetch,WebSearch"  session=json:session_id  '
                   'version="claude --version"  trusted=no')


class Feature(NamedTuple):
    key: str
    title: str
    what: str
    row: str
    is_on: Callable[[Settings], bool]
    fits: Callable[[str, Settings], Tuple[bool, str]]
    how: str = ""


def has_files(root: str, pattern: str, limit: int = 3000) -> bool:
    regex = re.compile(pattern)
    seen = 0
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "build", "dist")]
        for name in dirs + files:
            seen += 1
            if regex.search(name):
                return True
            if seen > limit:
                return False
    return False


def watch_installed() -> bool:
    return any(os.path.exists(os.path.expanduser(p)) for p in ("~/.config/systemd/user/kit-watch.timer",
                                                                  "~/Library/LaunchAgents/dev.kit.watch.plist"))


def kinds(settings: Settings, kind: str) -> list:
    return [row for row in settings.rows if row.kind == kind]


def option_on(name: str) -> Callable[[Settings], bool]:
    return lambda settings: bool(settings.option(name))


def always(why: str) -> Callable[[str, Settings], Tuple[bool, str]]:
    return lambda root, settings: (True, why)


def never(why: str) -> Callable[[str, Settings], Tuple[bool, str]]:
    return lambda root, settings: (False, why)


def trusted_reviewer(settings: Settings) -> bool:
    return any(row.opts.get("trusted") == "yes" for row in kinds(settings, "reviewer"))


def fits_auto_merge(root: str, settings: Settings) -> Tuple[bool, str]:
    if not trusted_reviewer(settings):
        return False, "it needs a trusted peer reviewer first, so leave it off for now"
    return False, "only after 20 certified PRs with no revert; turn it on when you trust the gate"


def fits_ios(root: str, settings: Settings) -> Tuple[bool, str]:
    if has_files(root, r"\.(xcodeproj|xcworkspace)$"):
        return True, "this repo has an Xcode project"
    return False, "no Xcode project here"


def fits_doors(root: str, settings: Settings) -> Tuple[bool, str]:
    if has_files(root, r"^(fastlane|deploy.*|release.*|publish.*)$"):
        return True, "this repo has deploy or release scripts an agent should not run without your yes"
    return False, "no deploy or release scripts found"


def fits_proofs(root: str, settings: Settings) -> Tuple[bool, str]:
    if kinds(settings, "feature"):
        return True, "already used here"
    return True, "every project with users benefits; start with the one feature you would hate to see break"


FEATURES: List[Feature] = [
    Feature("peer-review", "Peer review by a second AI",
            "After the full check passes, a fresh AI session (run as the reviewer user, read-only) reviews the PR and "
            "posts its findings; advice until you mark the row trusted=yes.",
            CLAUDE_REVIEWER, lambda s: bool(kinds(s, "reviewer")),
            never("it catches what tests miss, but turn it on only after `sudo kit reviewer setup` on the Runner host, or every "
                  "review fails until then"),
            "On the Runner host, once: sudo kit reviewer setup claude --repo <org>/<repo>"),
    Feature("review-rounds", "Review loop limit",
            "The agent fixes To fix items on its own; after this many rounds the kit stops waking it and hands the PR to "
            "you.", "option   review-rounds  3", option_on("review-rounds"),
            always("without it the loop has no stop")),
    Feature("agent-wake", "Wake the agent on To fix",
            "A small timer on the agent's machine starts an agent session when the Runner posts new To fix items on a PR.",
            "", lambda s: watch_installed(), always("nobody has to tell the agent a PR needs work"),
            "As the agent user, in its clone: kit watch install --agent claude"),
    Feature("no-comments", "No code comments",
            "Fails the check when a change adds code comments; names and docstrings carry the meaning instead.",
            "option   no-comments  on", option_on("no-comments"),
            never("a style choice; say yes only if you want it")),
    Feature("feature-proofs", "Feature proofs",
            "A feature row runs a script that uses the feature like a person would and saves screenshots or logs; the "
            "Runner posts them on each PR that touches it.", "", lambda s: bool(kinds(s, "feature")), fits_proofs,
            "Add a row such as: feature  \"sign in\"  proof=\"python3 tests/proofs/sign_in.py\" ; then kit test-drive"),
    Feature("doors", "Doors for risky commands",
            "Commands that publish, deploy or spend money run only through `kit door <name>`, after your yes in the "
            "\"kit: door requests\" issue.", "", lambda s: bool(kinds(s, "door")), fits_doors,
            "Add a row such as: door  app-store-release  one-way  run=\"./scripts/release.sh\""),
    Feature("ios", "iOS helpers",
            "Simulator, xcodebuild and screenshot helpers, and queue rules so two simulator jobs never run at once.",
            "", lambda s: False, fits_ios, "See kit ios --help; the Mac Runner host runs these"),
    Feature("maintenance", "Maintenance bots",
            "Scheduled scripts (refresh data, bump dependencies) whose changes arrive as normal PRs through the gate.",
            "", lambda s: bool(kinds(s, "maintenance")), never("only if you have a chore to schedule"),
            "Add a row such as: maintenance  refresh-data  run=\"python3 scripts/refresh.py\"  every=daily"),
    Feature("auto-merge", "Auto-merge",
            "PRs that pass every check and a trusted review merge without your approval, while five safety conditions "
            "hold; never for owner-only files.", "option   auto-merge  on", option_on("auto-merge"), fits_auto_merge),
]


def off(settings: Settings) -> List[Feature]:
    return [f for f in FEATURES if not f.is_on(settings)]


def add_row(text: str, row: str) -> str:
    """kit-settings with row appended (once); the rest of the file is kept as it is."""
    if row in text.splitlines():
        return text
    return text + ("" if text.endswith("\n") or not text else "\n") + row + "\n"


def tour(root: str, ask: Callable[[str, bool], bool], say: Callable[[str], None] = print,
         settings_path: Optional[str] = None) -> Tuple[List[str], List[str]]:
    """Walk the features that are off: say what each does and whether it fits, ask, and add the yes rows to kit-settings.
    Returns (turned on, left off) by key."""
    path = settings_path or os.path.join(root, "kit-settings")
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    settings = load_text(text)
    before = text
    turned_on, left_off = [], []
    for feature in off(settings):
        fit, why = feature.fits(root, settings)
        say("")
        say("%s: %s" % (feature.title, feature.what))
        say("  %s: %s" % ("fits" if fit else "probably not now", why))
        if not feature.row:
            say("  to start: %s" % feature.how)
            left_off.append(feature.key)
            continue
        if ask("  turn it on? (adds `%s` to kit-settings)" % feature.row.split("  run=")[0], fit):
            text = add_row(text, feature.row)
            turned_on.append(feature.key)
            if feature.how:
                say("  then: %s" % feature.how)
        else:
            left_off.append(feature.key)
    if text != before:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    return turned_on, left_off
