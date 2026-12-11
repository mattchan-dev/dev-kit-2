"""CODE_OVERVIEW freshness: a change under an area's covered paths flags that area unless its fingerprint is fresh.

Each area file in docs/overview/ has `covers:` (paths) and `fingerprint:` (git's own hash of each covered path,
`git rev-parse HEAD:<path>`). The check looks only at the changed paths and those hashes; it never reads the code.
"""
import os
import re
from typing import Dict, List, Optional, Set

from kit import generate, gitutil, rules

IGNORED_TOP = {"docs", ".github", "changelog.d", ".kit"}


def current_prints(root: str, covers: List[str], treeish: Optional[str] = None) -> Dict[str, str]:
    """Hashes of covered paths. Without treeish, from the working tree (index plus files), via a temporary index."""
    prints = {}
    if treeish is None:
        tree = working_tree_hash(root)
    else:
        tree = treeish
    for path in covers:
        prints[path] = gitutil.path_hash(tree, path, cwd=root) or "absent"
    return prints


def working_tree_hash(root: str) -> str:
    """Tree hash of the working tree as it is now (tracked and untracked, minus ignored), without touching the real index."""
    index = os.path.join(gitutil.out(["rev-parse", "--absolute-git-dir"], cwd=root), "kit-overview-index")
    env = {"GIT_INDEX_FILE": index}
    try:
        gitutil.run(["read-tree", "HEAD"], cwd=root, env=env)
        gitutil.run(["add", "-A", "."], cwd=root, env=env)
        return gitutil.out(["write-tree"], cwd=root, env=env)
    finally:
        if os.path.exists(index):
            os.unlink(index)


def stale_areas(root: str, changed: Set[str], treeish: Optional[str] = None) -> List[str]:
    """Problems as plain sentences: areas whose covered files changed without a fresh fingerprint, and new uncovered folders."""
    problems = []
    areas = generate.overview_areas(root)
    if not areas:
        return problems
    for area in areas:
        covers = area["covers"]
        touched = sorted(p for p in changed if rules.in_any(p, covers))
        if not touched:
            continue
        now = current_prints(root, covers, treeish)
        if now != area["fingerprint"]:
            problems.append("%s covers changed files (%s) but its fingerprint is stale: update the section, then run "
                            "`kit overview confirm %s`, or run `kit overview confirm %s --no-change \"reason\"`"
                            % (area["file"], ", ".join(touched[:3]) + (" ..." if len(touched) > 3 else ""), area["name"], area["name"]))
    covered = [c for area in areas for c in area["covers"]]
    new_folders = set()
    for path in changed:
        top = path.split("/", 1)[0]
        if "/" not in path or top in IGNORED_TOP or top.startswith("."):
            continue
        if not rules.in_any(path, covered) and os.path.exists(os.path.join(root, path)):
            new_folders.add(path.split("/", 1)[0] + "/")
    for folder in sorted(new_folders):
        problems.append("%s is not covered by any docs/overview/ area: add it to an area's `covers:` line" % folder)
    return problems


def confirm(root: str, name: str, no_change_reason: str = "") -> str:
    path = os.path.join(root, generate.OVERVIEW_DIR, name + ".md")
    if not os.path.isfile(path):
        raise FileNotFoundError("no overview area %s; areas are files in docs/overview/" % name)
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    _, fields = generate.ticket_fields(text)
    covers = [c for c in fields.get("covers", "").replace(",", " ").split() if c]
    prints = current_prints(root, covers)
    line = "fingerprint: " + " ".join("%s=%s" % (p, h) for p, h in prints.items())
    if re.search(r"^fingerprint:.*$", text, re.M):
        text = re.sub(r"^fingerprint:.*$", line, text, count=1, flags=re.M)
    else:
        text = re.sub(r"^(covers:.*)$", r"\1\n" + line, text, count=1, flags=re.M)
    if no_change_reason:
        note = "last-confirmed: no overview change (%s)" % no_change_reason.replace("\n", " ")
        if re.search(r"^last-confirmed:.*$", text, re.M):
            text = re.sub(r"^last-confirmed:.*$", lambda _m: note, text, count=1, flags=re.M)
        else:
            text = text.replace(line, line + "\n" + note, 1)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path
