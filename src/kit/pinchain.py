"""Which commit's kit.lock a Runner host follows: the newest commit on the target's first-parent line that the gate let
through, never one that skipped it.

Starting at the commit where kit.lock landed, each later commit becomes the followed commit when it is either
- certified: it is the merge commit a pass certificate names (signed by a host key in the followed commit's kit.lock;
  a certificate is keyed by tree, and another commit with the same tree, such as the commit a certified revert PR
  undoes back to, does not count), and its pin
  (kit.lock and kit.pyz) is the followed commit's pin, or a pin its PR itself changed (the PR head's pin differs from
  the base it merged into). So a certified merge on top of an uncertified commit, or of a branch cut from one, never
  adopts that commit's pin; or
- an Owner override: an `owner-override:` commit the Owner pushed, by GitHub's push record, with the Owner named in
  the followed commit's kit-settings (not the sweep's list of reported overrides, which names the Owner from the tip).
Keys and the Owner always come from the followed commit, so an uncertified commit cannot add a key or an Owner that
would then vouch for the next one. The result, and the commits after it already found not followed, are cached, so
later runs check only new commits.
"""
import json
import os
import re
from typing import Callable, List, Optional, Tuple

from kit import certs, errors, gitutil, lockfile
from kit.settings import load_text

OVERRIDE = re.compile(r"^owner-override:\s*\S", re.M)


def first_kit_commit(git_dir: str, tip: str) -> Optional[str]:
    """The commit where kit.lock first landed on tip's first-parent line; history before it predates the kit."""
    found = gitutil.out(["log", "--first-parent", "--format=%H", "--diff-filter=A", tip, "--", "kit.lock"], cwd=git_dir).split()
    return found[-1] if found else None


def pin_of(git_dir: str, commit: str) -> Tuple[Optional[str], Optional[str]]:
    """The blob ids of kit.lock and kit.pyz at commit."""
    return gitutil.path_hash(commit, "kit.lock", cwd=git_dir), gitutil.path_hash(commit, "kit.pyz", cwd=git_dir)


def owner_at(git_dir: str, commit: str) -> str:
    text = gitutil.show(commit, "kit-settings", cwd=git_dir)
    try:
        return load_text(text).role_login("owner") if text else ""
    except errors.KitError:
        return ""


def _cached(cache_path: str, target: str) -> Tuple[Optional[str], List[str]]:
    """(followed commit, the commits after it already found not followed) from the cache, or (None, [])."""
    try:
        with open(cache_path) as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None, []
    if data.get("target") != target or not isinstance(data.get("commit"), str):
        return None, []
    return data["commit"], [c for c in data.get("skipped") or [] if isinstance(c, str)]


def _save(cache_path: str, target: str, commit: str, skipped: List[str]) -> None:
    try:
        tmp = "%s.%d.tmp" % (cache_path, os.getpid())
        with open(tmp, "w") as handle:
            json.dump({"target": target, "commit": commit, "skipped": skipped}, handle)
        os.replace(tmp, cache_path)
    except OSError:
        pass


def _is_ancestor(git_dir: str, commit: str, tip: str) -> bool:
    return gitutil.run(["merge-base", "--is-ancestor", commit, tip], cwd=git_dir, check=False).returncode == 0


def followed_commit(git_dir: str, tip: str, target: str, cache_path: str,
                    push_actor: Optional[Callable[[str], Optional[str]]] = None) -> Tuple[str, List[str]]:
    """(the followed commit, the commits after it on the first-parent line that were not followed, oldest first).
    With push_actor (a job, which has GitHub access) the result is cached for every reader. Without it (the dashboard,
    `kit host check`) the cache is read, not written: an Owner override counts for them once a job has followed it."""
    followed, skipped = _cached(cache_path, target)
    if not followed or not _is_ancestor(git_dir, (skipped or [followed])[-1], tip):
        followed, skipped = first_kit_commit(git_dir, tip), []
    if not followed:
        return tip, []
    commits = gitutil.out(["rev-list", "--first-parent", "--reverse", "%s..%s" % ((skipped or [followed])[-1], tip)],
                          cwd=git_dir).split()
    for commit in commits:
        if _vouched(git_dir, commit, followed, target, push_actor):
            followed, skipped = commit, []
        else:
            skipped.append(commit)
    if push_actor is not None:
        _save(cache_path, target, followed, skipped)
    return followed, skipped


def _vouched(git_dir: str, commit: str, followed: str, target: str,
             push_actor: Optional[Callable[[str], Optional[str]]]) -> bool:
    message = gitutil.out(["log", "-1", "--format=%B", commit], cwd=git_dir)
    if OVERRIDE.search(message):
        owner = owner_at(git_dir, followed)
        if owner and push_actor is not None and push_actor(commit) == owner:
            return True
    keys = lockfile.host_keys(lockfile.parse(gitutil.show(followed, "kit.lock", cwd=git_dir)))
    tree = gitutil.out(["rev-parse", commit + "^{tree}"], cwd=git_dir)
    ok, _, cert = certs.verify_tree(git_dir, tree, keys, target)
    if not ok or (cert or {}).get("candidate_commit") != commit:
        return False
    pin = pin_of(git_dir, commit)
    if pin == pin_of(git_dir, followed):
        return True
    pr_head, base = str((cert or {}).get("pr_head") or ""), str((cert or {}).get("base") or "")
    if not (pr_head and base and gitutil.rev(pr_head, cwd=git_dir) and gitutil.rev(base, cwd=git_dir)):
        return False
    return pin == pin_of(git_dir, pr_head) and pin != pin_of(git_dir, base)
