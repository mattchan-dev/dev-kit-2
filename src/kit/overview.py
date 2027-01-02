"""CODE_OVERVIEW freshness: a change under an area's covered paths flags that area unless it was confirmed.

Each area file in docs/overview/ has `covers:` (paths) and `fingerprint:` (git's own hash of each covered path,
`git rev-parse HEAD:<path>`). `kit overview confirm` writes a per-branch note in docs/overview.d/ with the hashes at
the branch's tree; the Runner folds notes into the `fingerprint:` lines at merge, so open PRs never edit the same line.
An area is confirmed when a note for it matches the hashes at the PR head, or (PRs from before notes) when its own
`fingerprint:` line does. The check looks only at the changed paths and those hashes; it never reads the code.
"""
import difflib
import os
import re
import tempfile
from typing import Dict, List, Optional, Set, Tuple

from kit import errors, generate, gitutil, rules

IGNORED_TOP = {"docs", ".github", "changelog.d", ".kit"}
BULLET = re.compile(r"^- `([^`\s]+)`: \S")
MIGRATE_DIR = "kit-overview-migrate"


def current_prints(root: str, covers: List[str], treeish: Optional[str] = None) -> Dict[str, str]:
    """Hashes of covered paths. Without treeish, from the working tree (index plus files), via a temporary index."""
    if treeish is None:
        return gitutil.path_hashes_now(root, covers)
    return {path: gitutil.path_hash(treeish, path, cwd=root) or "absent" for path in covers}


def _folder_texts(root: str, folder: str, treeish: Optional[str]) -> Dict[str, str]:
    """name -> text of the .md files in folder, from the working tree or from treeish."""
    if treeish is None:
        full = os.path.join(root, folder)
        names = sorted(os.listdir(full)) if os.path.isdir(full) else []
        return {n: open(os.path.join(full, n), encoding="utf-8").read() for n in names
                if n.endswith(".md") and os.path.isfile(os.path.join(full, n))}
    listing = gitutil.run(["ls-tree", "--name-only", "%s:%s" % (treeish, folder)], cwd=root, check=False)
    names = sorted(n for n in listing.stdout.split("\n") if n.endswith(".md")) if listing.returncode == 0 else []
    return {n: gitutil.show(treeish, "%s/%s" % (folder, n), cwd=root) or "" for n in names}


def areas_and_notes(root: str, treeish: Optional[str] = None) -> Tuple[List[Dict[str, object]], List[Dict[str, object]]]:
    areas = [generate.parse_area(n, t) for n, t in _folder_texts(root, generate.OVERVIEW_DIR, treeish).items()]
    notes = [generate.parse_overview_note(n, t) for n, t in _folder_texts(root, generate.OVERVIEW_NOTES_DIR, treeish).items()]
    return areas, notes


def stale_areas(root: str, changed: Set[str], treeish: Optional[str] = None) -> List[str]:
    """Problems as plain sentences: areas whose covered files changed without a matching note or fresh fingerprint,
    notes for areas that do not exist, and new uncovered folders. Areas and notes are read at treeish (the PR head)."""
    problems = []
    areas, notes = areas_and_notes(root, treeish)
    if not areas:
        return problems
    names = {area["name"] for area in areas}
    for note in notes:
        if note["area"] not in names:
            problems.append("%s names area %r, which has no file in docs/overview/; delete the note and run "
                            "`kit overview confirm <area>` for the right area" % (note["file"], note["area"]))
    for area in areas:
        covers = area["covers"]
        touched = sorted(p for p in changed if rules.in_any(p, covers))
        if not touched:
            continue
        now = current_prints(root, covers, treeish)
        if now == area["fingerprint"] or any(n["area"] == area["name"] and n["fingerprint"] == now for n in notes):
            continue
        problems.append("%s covers changed files (%s) but is not confirmed for them: update the section, then run "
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


def layout_problems(path: str, text: str) -> List[str]:
    """Bullets in an area file name one file each, sorted by that name, with a blank line between them, so two PRs that
    describe different files never touch neighbouring lines."""
    problems = []
    lines = text.split("\n")
    previous = ""
    for number, line in enumerate(lines, 1):
        if not line.startswith("- "):
            continue
        match = BULLET.match(line)
        if not match:
            problems.append("%s:%d: start each bullet with one file name in backticks and a colon, like "
                            "- `cli.py`: what it does. Use one bullet per file, sort by file name and leave a blank "
                            "line between bullets." % (path, number))
            continue
        name = match.group(1)
        if previous and name <= previous:
            problems.append("%s:%d: bullet `%s` is out of order or repeated; sort bullets by file name (it comes %s `%s`)"
                            % (path, number, name, "after" if name == previous else "before", previous))
        if number > 1 and lines[number - 2].strip():
            problems.append("%s:%d: put a blank line before bullet `%s`, so edits to neighbouring bullets merge cleanly"
                            % (path, number, name))
        previous = name
    return problems


def note_path(root: str, area: str) -> str:
    branch = gitutil.current_branch(root)
    if branch == "HEAD":
        raise errors.KitError("you are not on a branch; the overview note is named after the branch, so check one out first")
    return os.path.join(generate.OVERVIEW_NOTES_DIR, generate.overview_note_name(area, branch))


def confirm(root: str, name: str, no_change_reason: str = "") -> str:
    """Write this branch's note for the area: the covered paths' hashes at the working tree, and the no-change reason."""
    area_file = os.path.join(root, generate.OVERVIEW_DIR, name + ".md")
    if not os.path.isfile(area_file):
        raise FileNotFoundError("no overview area %s; areas are files in docs/overview/" % name)
    with open(area_file, encoding="utf-8") as handle:
        covers = generate.parse_area(name + ".md", handle.read())["covers"]
    path = note_path(root, name)
    lines = ["# Overview note for %s" % name, "",
             "Written by `kit overview confirm`; the Runner folds it into %s/%s.md at merge and deletes it." % (generate.OVERVIEW_DIR, name),
             "", "area: %s" % name, "fingerprint: %s" % generate.format_prints(current_prints(root, covers))]
    if no_change_reason:
        lines.append("no-change: %s" % no_change_reason.replace("\n", " "))
    full = os.path.join(root, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return path


def _strip_confirmations(text: str, like: Optional[str]) -> str:
    """text with its fingerprint and last-confirmed lines set to like's (removed where like has none)."""
    for key in ("fingerprint", "last-confirmed"):
        found = re.search(r"^%s:.*$" % key, like or "", re.M)
        if found:
            text = generate.set_field(text, key, found.group(0).split(":", 1)[1].strip(), "covers" if key == "fingerprint" else "fingerprint")
        else:
            text = re.sub(r"^%s:.*\n?" % key, "", text, count=1, flags=re.M)
    return text


def _merge_text(ours: str, old: str, theirs: str) -> Tuple[str, bool]:
    with tempfile.TemporaryDirectory(prefix="kit-merge-file-") as scratch:
        paths = []
        for label, text in (("ours", ours), ("old", old), ("theirs", theirs)):
            paths.append(os.path.join(scratch, label))
            with open(paths[-1], "w", encoding="utf-8") as handle:
                handle.write(text)
        with gitutil.as_caller():
            proc = gitutil.run(["merge-file", "-p"] + paths, cwd=scratch, check=False)
    return proc.stdout, proc.returncode == 0


def _no_change_reason(ours: str, old: Optional[str]) -> str:
    found = re.search(r"^last-confirmed: no overview change \((.*)\)$", ours, re.M)
    if not found or (old and found.group(0) in old):
        return ""
    return found.group(1)


def migrate(root: str, base_ref: str) -> List[str]:
    """Move a branch made before overview notes onto them: merge base_ref, take the base's fingerprint and
    last-confirmed lines, fold the branch's own prose edits into the base's text where git can, write the notes and
    commit. Returns what it did and what it could not do, one line each."""
    if gitutil.working_changes(root):
        raise errors.KitError("commit or stash your changes first; `kit overview migrate` commits a merge")
    old_commit = gitutil.out(["merge-base", "HEAD", base_ref], cwd=root)
    branch_changes = set(gitutil.changed_paths(old_commit, "HEAD", cwd=root))
    merged = gitutil.run(["merge", "-q", "--no-ff", "--no-commit", base_ref], cwd=root, check=False)
    conflicts = set(gitutil.out(["diff", "--name-only", "--diff-filter=U"], cwd=root).split())
    if merged.returncode != 0 and not conflicts:
        raise errors.KitError("merging %s failed: %s" % (base_ref, (merged.stderr or merged.stdout).strip()[:300]))
    elsewhere = sorted(p for p in conflicts if not (p.startswith(generate.OVERVIEW_DIR + "/") and p.endswith(".md")))
    if elsewhere:
        gitutil.run(["merge", "--abort"], cwd=root, check=False)
        raise errors.KitError("merging %s into this branch conflicts in %s; merge it by hand first (keep either side of "
                              "docs/overview/), then run `kit overview migrate` again" % (base_ref, ", ".join(elsewhere)))
    report, staged, unfolded = [], [], set()
    head_areas, head_notes = areas_and_notes(root, "HEAD")
    git_dir = gitutil.out(["rev-parse", "--absolute-git-dir"], cwd=root)
    for area_path in sorted(p for p in branch_changes | conflicts if p.startswith(generate.OVERVIEW_DIR + "/") and p.endswith(".md")):
        ours, old, theirs = (gitutil.show(ref, area_path, cwd=root) for ref in ("HEAD", old_commit, base_ref))
        if ours is None or old is None or theirs is None:
            if area_path in conflicts:
                gitutil.run(["merge", "--abort"], cwd=root, check=False)
                raise errors.KitError("%s was deleted on one side and edited on the other; merge %s by hand first, then run "
                                      "`kit overview migrate` again" % (area_path, base_ref))
            report.append("%s: added or deleted on one side; left as the merge made it, check it by hand" % area_path)
            continue
        ours_clean = _strip_confirmations(ours, old)
        text, clean = _merge_text(ours_clean, old, theirs)
        if clean:
            report.append("%s: took %s's fingerprint lines and kept your text edits" % (area_path, base_ref))
        else:
            text = theirs
            unfolded.add(area_path)
            saved = os.path.join(git_dir, MIGRATE_DIR, os.path.basename(area_path) + ".diff")
            os.makedirs(os.path.dirname(saved), exist_ok=True)
            with open(saved, "w", encoding="utf-8") as handle:
                handle.write(_unified(old, ours_clean, area_path))
            report.append("COULD NOT FOLD %s: your text edits overlap %s's new layout, so the file is now %s's. Your edits "
                          "are in %s; add them to the right bullets by hand, then run `kit overview confirm %s`"
                          % (area_path, base_ref, base_ref, saved, os.path.basename(area_path)[:-3]))
        with open(os.path.join(root, area_path), "w", encoding="utf-8") as handle:
            handle.write(text)
        staged.append(area_path)
        report += layout_problems(area_path, text)
    if staged:
        gitutil.run(["add", "--"] + staged, cwd=root)
    for area in head_areas:
        if not any(rules.in_any(p, area["covers"]) for p in branch_changes) or area["file"] in unfolded:
            continue
        at_head = current_prints(root, area["covers"], "HEAD")
        if at_head != area["fingerprint"] and not any(n["area"] == area["name"] and n["fingerprint"] == at_head for n in head_notes):
            report.append("NOT CONFIRMED %s: this branch changed its files without confirming it, so no note was written; "
                          "update the text, then run `kit overview confirm %s`" % (area["file"], area["name"]))
            continue
        ours = gitutil.show("HEAD", area["file"], cwd=root) or ""
        path = confirm(root, area["name"], _no_change_reason(ours, gitutil.show(old_commit, area["file"], cwd=root)))
        gitutil.run(["add", "--", path], cwd=root)
        report.append("wrote %s" % path)
    in_merge = gitutil.run(["rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=root, check=False).returncode == 0
    if in_merge or gitutil.run(["diff", "--cached", "--quiet"], cwd=root, check=False).returncode != 0:
        gitutil.run(["commit", "-q", "-m", "Merge %s and move overview confirmations to note files" % base_ref], cwd=root)
        report.append("committed; run `kit pr` to push it")
    return report


def _unified(old: str, new: str, path: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), "a/" + path, "b/" + path))
