"""Which commit's kit.lock a Runner host follows: the newest commit on the target's first-parent line that the gate let
through, never one that skipped it.

Starting at the commit where kit.lock landed, each later commit becomes the followed commit when it is either
- certified: it is the merge commit a pass certificate names (signed by a host key in the followed commit's kit.lock;
  a certificate is keyed by tree, and another commit with the same tree, such as the commit a certified revert PR
  undoes back to, does not count), and its pin
  (every kit.lock field, host keys included, and kit.pyz) is the followed commit's pin, or each field that differs from
  the followed commit's also differs from the base the certificate names, so the merge's own diff, which the check
  reviewed, changed it. So a certified merge on top of an uncertified commit never adopts anything that commit put in
  the pin: not its kit.pyz behind a host-key change, nor its kit.pyz behind a new checksum line; or
- an Owner override: an `owner-override:` commit the Owner pushed, by GitHub's push record, with the Owner named in
  the followed commit's kit-settings (not the sweep's list of reported overrides, which names the Owner from the tip),
  under the same field rule, with its parent as the base: an override pushed on top of a sneaked pair does not adopt it.
Keys and the Owner always come from the followed commit, so an uncertified commit cannot add a key or an Owner that
would then vouch for the next one. The result, and the commits after it already found not followed, are cached, so
later runs check only new commits; an override whose pusher GitHub cannot say is left out of the cache and checked
again.
"""
import json
import os
import re
from typing import Callable, Dict, List, Optional, Tuple

from kit import certs, errors, gitutil, lockfile
from kit.settings import load_text

OVERRIDE = re.compile(r"^owner-override:\s*\S", re.M)
_FIRST_WALKS: Dict[Tuple[str, str], Tuple[str, Tuple[str, List[str]]]] = {}


def first_kit_commit(git_dir: str, tip: str) -> Optional[str]:
    """The commit where kit.lock first landed on tip's first-parent line; history before it predates the kit."""
    found = gitutil.out(["log", "--first-parent", "--format=%H", "--diff-filter=A", tip, "--", "kit.lock"], cwd=git_dir).split()
    return found[-1] if found else None


def pin_of(git_dir: str, commit: str) -> Dict[str, Optional[str]]:
    """What the host runs, field by field: every kit.lock value (checksum, version, source, each host key) and the blob
    id of kit.pyz."""
    fields: Dict[str, Optional[str]] = dict(lockfile.parse(gitutil.show(commit, "kit.lock", cwd=git_dir)))
    fields["kit.pyz"] = gitutil.path_hash(commit, "kit.pyz", cwd=git_dir)
    return fields


def changed_fields(before: Dict[str, Optional[str]], after: Dict[str, Optional[str]]) -> List[str]:
    return sorted(field for field in set(before) | set(after) if before.get(field) != after.get(field))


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
    if not isinstance(data, dict) or data.get("target") != target or not isinstance(data.get("commit"), str):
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
    `kit host check`) the cache is read, not written: an Owner override counts for them once a job has followed it, and
    a walk from the start, before any job ran, is kept in memory per tip. A cached commit that is no longer on the target
    (a rewritten history) keeps this host on its kit until the Owner deletes the cache: the start of a rewritten history
    is not trusted."""
    followed, skipped = _cached(cache_path, target)
    if followed and not _is_ancestor(git_dir, followed, tip):
        if not gitutil.rev(followed, cwd=git_dir):
            raise errors.KitError("%s was rewritten and the followed commit %s is gone, so no kit is trusted; the Owner checks "
                                  "the history, then deletes %s to start over" % (target, followed[:10], cache_path))
        print("%s was rewritten: the followed commit %s is no longer on it, so this host stays on its kit; the Owner checks "
              "the history, then deletes %s to start over" % (target, followed[:10], cache_path), flush=True)
        return followed, []
    if followed and skipped and not _is_ancestor(git_dir, skipped[-1], tip):
        skipped = []
    if not followed:
        remembered = _FIRST_WALKS.get((git_dir, target))
        if push_actor is None and remembered and remembered[0] == tip:
            return remembered[1]
        followed, skipped = first_kit_commit(git_dir, tip), []
    if not followed:
        return tip, []
    commits = gitutil.out(["rev-list", "--first-parent", "--reverse", "%s..%s" % ((skipped or [followed])[-1], tip)],
                          cwd=git_dir).split()
    settled = None
    for commit in commits:
        vouched = _vouched(git_dir, commit, followed, target, push_actor)
        if vouched is None and settled is None:
            settled = (followed, list(skipped))
            print("%s: GitHub has no push record for the Owner override %s; it is checked again next run" % (target, commit[:10]),
                  flush=True)
        if vouched:
            followed, skipped = commit, []
        else:
            skipped.append(commit)
    if push_actor is not None:
        _save(cache_path, target, *(settled or (followed, skipped)))
    elif not _cached(cache_path, target)[0]:
        _FIRST_WALKS[(git_dir, target)] = (tip, (followed, list(skipped)))
    return followed, skipped


def _vouched(git_dir: str, commit: str, followed: str, target: str,
             push_actor: Optional[Callable[[str], Optional[str]]]) -> Optional[bool]:
    """True or False; None for an Owner override whose pusher GitHub cannot say (not cached, so checked again)."""
    message = gitutil.out(["log", "-1", "--format=%B", commit], cwd=git_dir)
    unknown = False
    if OVERRIDE.search(message):
        owner = owner_at(git_dir, followed)
        if not owner:
            print("%s: kit-settings at the followed commit %s names no Owner (or does not parse), so the Owner override %s is "
                  "not followed" % (target, followed[:10], commit[:10]), flush=True)
        actor = push_actor(commit) if owner and push_actor is not None else ""
        if actor == owner and owner:
            return _made_by_its_own_diff(git_dir, commit, followed, commit + "^")
        unknown = actor is None
    keys = lockfile.host_keys(lockfile.parse(gitutil.show(followed, "kit.lock", cwd=git_dir)))
    tree = gitutil.out(["rev-parse", commit + "^{tree}"], cwd=git_dir)
    ok, _, cert = certs.verify_tree(git_dir, tree, keys, target)
    if not ok or (cert or {}).get("candidate_commit") != commit:
        return None if unknown else False
    if _made_by_its_own_diff(git_dir, commit, followed, str((cert or {}).get("base") or "")):
        return True
    return None if unknown else False


def _made_by_its_own_diff(git_dir: str, commit: str, followed: str, base: str) -> bool:
    """Whether commit's pin is the followed commit's, or each field that differs from it was changed by commit's own diff
    from base (the certificate's base, or the parent for an Owner override): what an uncertified commit before it put
    in the pin is never adopted."""
    pin = pin_of(git_dir, commit)
    changed = changed_fields(pin_of(git_dir, followed), pin)
    if not changed:
        return True
    return bool(base and gitutil.rev(base, cwd=git_dir)) and set(changed) <= set(changed_fields(pin_of(git_dir, base), pin))
