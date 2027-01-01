"""Thin wrappers over the git command line."""
import contextlib
import os
import shutil
import subprocess
import tempfile
import threading
from typing import BinaryIO, Dict, Iterator, List, Optional

from kit import errors

RUN_AS = threading.local()


def run_as() -> List[str]:
    """This thread's stack of users that `as_user` runs git as."""
    if not hasattr(RUN_AS, "users"):
        RUN_AS.users = []
    return RUN_AS.users


@contextlib.contextmanager
def as_user(user: str):
    """Run every git command this thread makes in the block as user (sudo -n -u user -H), so an admin reads another
    user's clone as its owner: git never runs as root on a repo whose config that user controls."""
    run_as().append(user)
    try:
        yield
    finally:
        run_as().pop()


@contextlib.contextmanager
def as_caller():
    """Inside an `as_user` block, run git as the calling user again. Only for git commands that read the caller's own
    scratch files and no repo: the other user cannot open those files, and there is no config of theirs to obey."""
    users = list(run_as())
    run_as().clear()
    try:
        yield
    finally:
        run_as().extend(users)


def git_argv(args: List[str], env: Optional[Dict[str, str]] = None) -> List[str]:
    """Git's --no-replace-objects still honors local grafts. Mask those for original-history reads under either user."""
    users = run_as()
    command = ["git"] + args
    if "--no-replace-objects" in args[:1]:
        command = ["/usr/bin/env", "GIT_GRAFT_FILE=" + os.devnull] + command
    if not users:
        return command
    if env:
        raise errors.KitError("git %s as %s: an environment would go on the sudo command line, where ps shows it; "
                              "run it as this user instead" % (args[0] if args else "", users[-1]))
    return ["sudo", "-n", "-u", users[-1], "-H", "--"] + command


def check_it_started(args: List[str], proc: subprocess.CompletedProcess) -> None:
    """sudo exits 1 when it does not run the command, and always says why; git exits 1 for an answer such as "no match",
    and says nothing. So inside `as_user` an exit of 1 with a message raises, even for a caller that does not check."""
    if run_as() and proc.returncode == 1 and proc.stderr.strip():
        said = proc.stderr if isinstance(proc.stderr, str) else proc.stderr.decode("utf-8", "replace")
        raise errors.KitError("git %s as %s failed: %s" % (args[0] if args else "", run_as()[-1], said.strip()[:300]))


def run(args: List[str], cwd: Optional[str] = None, check: bool = True, env: Optional[Dict[str, str]] = None,
        input_text: Optional[str] = None) -> subprocess.CompletedProcess:
    """Run git and return the finished process, its output as text. Every git call in the kit goes through here or
    the byte and streaming helpers, so `as_user` covers it. Only runas.OtherUser fetches under its own sudo."""
    full_env = None
    if env:
        full_env = dict(os.environ)
        full_env.update(env)
    proc = subprocess.run(git_argv(args, env), cwd=cwd, capture_output=True, text=True, env=full_env, input=input_text)
    check_it_started(args, proc)
    if check and proc.returncode != 0:
        raise errors.KitError("git %s failed: %s" % (" ".join(args[:3]), (proc.stderr or proc.stdout).strip()[:500]))
    return proc


def private_failure(args: List[str], status: int) -> errors.KitError:
    command = next((arg for arg in args if not arg.startswith("-")), "")
    label = "git " + command if command in ("diff", "log", "ls-files", "rev-parse", "symbolic-ref", "hash-object") else "git"
    return errors.KitError("%s failed (exit %d). Output withheld because it may contain a secret." % (label, status))


def run_bytes(args: List[str], cwd: Optional[str] = None, private: bool = False,
              allow_quiet_miss: bool = False) -> subprocess.CompletedProcess:
    """Run git and return the finished process with its output as bytes, for paths and contents that may not be text.
    A private failure raises without quoting either stream. A quiet probe can opt into exit 1 with no output."""
    proc = subprocess.run(git_argv(args), cwd=cwd, capture_output=True)
    if allow_quiet_miss and proc.returncode == 1 and not proc.stdout and not proc.stderr:
        return proc
    if private and proc.returncode != 0:
        raise private_failure(args, proc.returncode)
    check_it_started(args, proc)
    return proc


def nul_records(stream: BinaryIO, max_bytes: int) -> Iterator[str]:
    """Read bounded Git -z records, counting the terminator in the limit."""
    pending = b""
    while chunk := stream.read(max_bytes):
        records = (pending + chunk).split(b"\0")
        pending = records.pop()
        for record in records:
            if len(record) >= max_bytes:
                raise errors.KitError("git output record exceeds the size limit")
            yield record.decode("utf-8", "replace")
        if len(pending) >= max_bytes:
            raise errors.KitError("git output record exceeds the size limit")
    if pending:
        raise errors.KitError("incomplete git output record")


def private_lines(args: List[str], cwd: str, max_nul_record_bytes: Optional[int] = None) -> Iterator[str]:
    """Stream Git output. Reject incomplete and overlong records without quoting either stream."""
    with subprocess.Popen(git_argv(args), cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            if max_nul_record_bytes is not None:
                yield from nul_records(proc.stdout, max_nul_record_bytes)
            else:
                for raw in proc.stdout:
                    yield raw.rstrip(b"\n").decode("utf-8", "replace")
            status = proc.wait()
            if status:
                raise private_failure(args, status)
        finally:
            if proc.poll() is None:
                proc.kill()


def out(args: List[str], cwd: Optional[str] = None, env: Optional[Dict[str, str]] = None) -> str:
    return run(args, cwd=cwd, env=env).stdout.strip()


def toplevel(cwd: Optional[str] = None) -> str:
    proc = run(["rev-parse", "--show-toplevel"], cwd=cwd, check=False)
    if proc.returncode != 0:
        raise errors.KitError("this folder is not inside a git repository. `cd` into your project folder (the one with kit-settings), then run the same command again")
    return proc.stdout.strip()


def rev(ref: str, cwd: Optional[str] = None, private: bool = False) -> Optional[str]:
    args = ["rev-parse", "--verify", "--quiet", ref + "^{object}"]
    if private:
        proc = run_bytes(args, cwd=cwd, private=True, allow_quiet_miss=True)
        return proc.stdout.decode("ascii").strip() or None
    proc = run(args, cwd=cwd, check=False)
    return proc.stdout.strip() or None


def path_hash(treeish: str, path: str, cwd: Optional[str] = None) -> Optional[str]:
    """git's own hash for a folder (tree) or file (blob) at treeish; None when the path is absent."""
    proc = run(["rev-parse", "--verify", "--quiet", "%s:%s" % (treeish, path.rstrip("/"))], cwd=cwd, check=False)
    return proc.stdout.strip() or None


def show(treeish: str, path: str, cwd: Optional[str] = None) -> Optional[str]:
    proc = run(["show", "%s:%s" % (treeish, path)], cwd=cwd, check=False)
    return proc.stdout if proc.returncode == 0 else None


def show_bytes(treeish: str, path: str, cwd: Optional[str] = None) -> Optional[bytes]:
    proc = run_bytes(["show", "%s:%s" % (treeish, path)], cwd=cwd)
    return proc.stdout if proc.returncode == 0 else None


def changed_paths(base: str, head: str = "HEAD", cwd: Optional[str] = None) -> List[str]:
    """Every path added, removed, edited or renamed (both names) between the merge base and head."""
    text = out(["diff", "--name-status", "-M", "%s...%s" % (base, head)], cwd=cwd)
    paths = []
    for line in text.splitlines():
        parts = line.split("\t")
        paths.extend(parts[1:])
    return sorted(set(paths))


def working_base(cwd: Optional[str] = None) -> str:
    """Only an unborn branch needs the empty tree. A missing object still has a ref and must fail the diff."""
    head = run_bytes(["rev-parse", "--verify", "--quiet", "HEAD"], cwd=cwd, private=True, allow_quiet_miss=True)
    if head.returncode == 0:
        return head.stdout.decode("ascii").strip()
    branch = run_bytes(["symbolic-ref", "HEAD"], cwd=cwd, private=True)
    if not branch.stdout.startswith(b"refs/heads/"):
        raise errors.KitError("cannot determine the current branch")
    empty = run_bytes(["hash-object", "-t", "tree", os.devnull], cwd=cwd, private=True)
    return empty.stdout.decode("ascii").strip()


def working_changes(cwd: Optional[str] = None) -> List[str]:
    """Paths changed in the working tree and index against HEAD, plus untracked files."""
    tracked = out(["diff", "--name-only", working_base(cwd), "--"], cwd=cwd).splitlines()
    untracked = out(["ls-files", "--others", "--exclude-standard"], cwd=cwd).splitlines()
    return sorted(set(p for p in tracked + untracked if p))


def tracked_files(cwd: Optional[str] = None) -> List[str]:
    return [p for p in run(["ls-files", "-z"], cwd=cwd).stdout.split("\0") if p]


def is_linked_worktree(cwd: Optional[str] = None) -> bool:
    git_dir = os.path.realpath(os.path.join(cwd or ".", out(["rev-parse", "--git-dir"], cwd=cwd)))
    common = os.path.realpath(os.path.join(cwd or ".", out(["rev-parse", "--git-common-dir"], cwd=cwd)))
    return git_dir != common


def worktree_count(cwd: Optional[str] = None) -> int:
    return sum(1 for line in out(["worktree", "list", "--porcelain"], cwd=cwd).splitlines() if line.startswith("worktree "))


def current_branch(cwd: Optional[str] = None) -> str:
    return out(["rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd)


def working_tree_hash(root: str) -> str:
    """Tree hash of the working tree as it is now (tracked and untracked, minus ignored), via a private temporary index
    so the real index is never touched and parallel runs in one repo cannot collide."""
    folder = tempfile.mkdtemp(prefix="kit-index-", dir=out(["rev-parse", "--absolute-git-dir"], cwd=root))
    env = {"GIT_INDEX_FILE": os.path.join(folder, "index")}
    try:
        if rev("HEAD", cwd=root):
            run(["read-tree", "HEAD"], cwd=root, env=env)
        run(["add", "-A", "."], cwd=root, env=env)
        return out(["write-tree"], cwd=root, env=env)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def path_hashes_now(root: str, paths: List[str]) -> Dict[str, str]:
    """git's hash of each path as the folder is now (tracked and untracked, minus ignored; "absent" when missing),
    without touching the real index. A folder outside any git repository (a scratch copy) is hashed in a throwaway
    object store."""
    inside = run(["rev-parse", "--show-toplevel"], cwd=root, check=False)
    if inside.returncode == 0 and os.path.realpath(inside.stdout.strip()) == os.path.realpath(root):
        tree = working_tree_hash(root)
        return {path: path_hash(tree, path, cwd=root) or "absent" for path in paths}
    scratch = tempfile.mkdtemp(prefix="kit-tree-hash-")
    try:
        env = {"GIT_DIR": scratch, "GIT_WORK_TREE": root}
        run(["init", "-q", "--bare", scratch], cwd=root)
        run(["add", "-A", "."], cwd=root, env=env)
        tree = out(["write-tree"], cwd=root, env=env)
        return {path: (run(["rev-parse", "--verify", "--quiet", "%s:%s" % (tree, path.rstrip("/"))], cwd=root, env=env,
                           check=False).stdout.strip() or "absent") for path in paths}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
