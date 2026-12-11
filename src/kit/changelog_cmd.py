"""`kit changelog add` and `kit backlog add`: write one small file per PR or ticket, never the shared index."""
import datetime
import os
import re

from kit import generate, gitutil


def today() -> str:
    return os.environ.get("KIT_TODAY") or datetime.date.today().isoformat()


def unique_path(folder: str, name: str) -> str:
    stem, ext = os.path.splitext(name)
    path, number = os.path.join(folder, name), 2
    while os.path.exists(path):
        path, number = os.path.join(folder, "%s-%d%s" % (stem, number, ext)), number + 1
    return path


def changelog_add(root: str, summary: str) -> str:
    summary = summary.strip()
    if not summary:
        raise ValueError("give a one-line summary of what changed for users")
    folder = os.path.join(root, generate.CHANGELOG_DIR)
    os.makedirs(folder, exist_ok=True)
    path = unique_path(folder, "%s-%s.md" % (today(), generate.slug(summary, 40)))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(summary + "\n")
    return os.path.relpath(path, root)


def branch_has_changelog(root: str, base: str) -> bool:
    paths = set(gitutil.changed_paths(base, "HEAD", cwd=root)) | set(gitutil.working_changes(root))
    return any(p.startswith(generate.CHANGELOG_DIR + "/") and os.path.exists(os.path.join(root, p)) for p in paths)


def backlog_add(root: str, title: str, details: str = "", problem: bool = False, guard: str = "") -> str:
    title = re.sub(r"\s+", " ", title).strip()
    if not title:
        raise ValueError("give the ticket a short title")
    folder = os.path.join(root, generate.BACKLOG_DIR)
    os.makedirs(folder, exist_ok=True)
    path = unique_path(folder, "new-%s.md" % generate.slug(title))
    lines = ["# " + title, "", "status: open", "added: " + today()]
    if problem:
        lines += ["kind: problem", "guard: " + (guard or "none yet")]
    lines += ["", details.strip() or "What and why, in a few lines."]
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return os.path.relpath(path, root)
