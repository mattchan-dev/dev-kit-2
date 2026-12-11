"""Thin wrappers over the git command line."""
import os
import subprocess
from typing import Dict, List, Optional

from kit import errors


def run(args: List[str], cwd: Optional[str] = None, check: bool = True, env: Optional[Dict[str, str]] = None,
        input_text: Optional[str] = None) -> subprocess.CompletedProcess:
    full_env = None
    if env:
        full_env = dict(os.environ)
        full_env.update(env)
    proc = subprocess.run(["git"] + args, cwd=cwd, capture_output=True, text=True, env=full_env, input=input_text)
    if check and proc.returncode != 0:
        raise errors.KitError("git %s failed: %s" % (" ".join(args[:3]), (proc.stderr or proc.stdout).strip()[:500]))
    return proc


def out(args: List[str], cwd: Optional[str] = None, env: Optional[Dict[str, str]] = None) -> str:
    return run(args, cwd=cwd, env=env).stdout.strip()


def toplevel(cwd: Optional[str] = None) -> str:
    proc = run(["rev-parse", "--show-toplevel"], cwd=cwd, check=False)
    if proc.returncode != 0:
        raise errors.KitError("this folder is not inside a git repository. `cd` into your project folder (the one with kit-settings), then run the same command again")
    return proc.stdout.strip()


def rev(ref: str, cwd: Optional[str] = None) -> Optional[str]:
    proc = run(["rev-parse", "--verify", "--quiet", ref + "^{object}"], cwd=cwd, check=False)
    return proc.stdout.strip() or None


def path_hash(treeish: str, path: str, cwd: Optional[str] = None) -> Optional[str]:
    """git's own hash for a folder (tree) or file (blob) at treeish; None when the path is absent."""
    proc = run(["rev-parse", "--verify", "--quiet", "%s:%s" % (treeish, path.rstrip("/"))], cwd=cwd, check=False)
    return proc.stdout.strip() or None


def show(treeish: str, path: str, cwd: Optional[str] = None) -> Optional[str]:
    proc = run(["show", "%s:%s" % (treeish, path)], cwd=cwd, check=False)
    return proc.stdout if proc.returncode == 0 else None


def show_bytes(treeish: str, path: str, cwd: Optional[str] = None) -> Optional[bytes]:
    proc = subprocess.run(["git", "show", "%s:%s" % (treeish, path)], cwd=cwd, capture_output=True)
    return proc.stdout if proc.returncode == 0 else None


def changed_paths(base: str, head: str = "HEAD", cwd: Optional[str] = None) -> List[str]:
    """Every path added, removed, edited or renamed (both names) between the merge base and head."""
    text = out(["diff", "--name-status", "-M", "%s...%s" % (base, head)], cwd=cwd)
    paths = []
    for line in text.splitlines():
        parts = line.split("\t")
        paths.extend(parts[1:])
    return sorted(set(paths))


def working_changes(cwd: Optional[str] = None) -> List[str]:
    """Paths changed in the working tree and index against HEAD, plus untracked files."""
    tracked = out(["diff", "--name-only", "HEAD"], cwd=cwd).splitlines()
    untracked = out(["ls-files", "--others", "--exclude-standard"], cwd=cwd).splitlines()
    return sorted(set(p for p in tracked + untracked if p))


def tracked_files(cwd: Optional[str] = None) -> List[str]:
    return [p for p in out(["ls-files"], cwd=cwd).splitlines() if p]


def is_linked_worktree(cwd: Optional[str] = None) -> bool:
    git_dir = os.path.realpath(os.path.join(cwd or ".", out(["rev-parse", "--git-dir"], cwd=cwd)))
    common = os.path.realpath(os.path.join(cwd or ".", out(["rev-parse", "--git-common-dir"], cwd=cwd)))
    return git_dir != common


def worktree_count(cwd: Optional[str] = None) -> int:
    return sum(1 for line in out(["worktree", "list", "--porcelain"], cwd=cwd).splitlines() if line.startswith("worktree "))


def current_branch(cwd: Optional[str] = None) -> str:
    return out(["rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd)
