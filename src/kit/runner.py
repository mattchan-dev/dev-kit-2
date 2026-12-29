"""The Gatekeeper side: the runner's poll loop, the supervisor that runs the full check, kit merge and auto-revert.

Who judges: the kit.pyz named by kit.lock on the target branch's newest commit the gate let through (pinchain.py),
checked against its checksum. The
checker, supervisor, signer and kit-settings all come from that pinned kit and the target branch, never from the PR.
"""
import ast
import contextlib
import fcntl
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple

from kit import rollout
from kit import VERSION, automation, certs, hosts, checks, errors, fixproof, generate, github, gitutil, host as hostmod, lessons, lockfile, marks, pinchain, prcmd, preflight, proofs, queues, review, runas, secretguard, doors, tofix
from kit.settings import Settings, load_text

STATUS_MARKER = proofs.STATUS_MARKER
PRIORITY_LABEL = "kit:priority"
STATUS_REF = "refs/kit/status"


def slug(repo: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", repo)


def running_pyz() -> Optional[str]:
    if not sys.argv or not sys.argv[0]:
        return None
    path = os.path.realpath(sys.argv[0])
    return path if (sys.argv[0].endswith(".pyz") or path.endswith(".pyz")) and os.path.isfile(path) else None


class Workspace:
    """The gatekeeper user's own clone of one repo, with a worktree per candidate."""

    def __init__(self, repo: str, gh: github.GitHub, host: hostmod.Host, target: str = "main"):
        self.repo = repo
        self.gh = gh
        self.host = host
        self.target = target
        self.root = os.path.join(host.state_dir(), slug(repo))
        self.git_dir = os.path.join(self.root, "repo")
        self.git_depth = 0
        os.makedirs(self.root, exist_ok=True)
        os.chmod(self.root, 0o700)
        with self.git_lock():
            if not os.path.isdir(os.path.join(self.git_dir, ".git")):
                gitutil.run(["clone", "-q", "--no-checkout", gh.clone_url(repo), self.git_dir], env=gh.git_env())
            gitutil.run(["config", "user.name", "kit-gatekeeper"], cwd=self.git_dir)
            gitutil.run(["config", "user.email", "kit-gatekeeper@localhost"], cwd=self.git_dir)

    @contextlib.contextmanager
    def git_lock(self):
        """One writer at a time in the shared clone (fetch, worktrees, ref updates, pushes): PR checks run side by side
        in separate processes. Re-entrant within one Workspace; one process keeps one Workspace per repo."""
        if self.git_depth:
            self.git_depth += 1
            try:
                yield
            finally:
                self.git_depth -= 1
            return
        with open(self.state_path("git.lock"), "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.git_depth = 1
            try:
                yield
            finally:
                self.git_depth = 0

    def fetch(self) -> None:
        with self.git_lock():
            gitutil.run(["fetch", "-q", "--prune", "--no-tags", "origin", "+refs/heads/*:refs/remotes/origin/*",
                         "+refs/pull/*/head:refs/kit-pull/*"], cwd=self.git_dir, env=self.gh.git_env(), check=False)
            gitutil.run(["fetch", "-q", "--no-tags", "origin", "+refs/heads/*:refs/remotes/origin/*"], cwd=self.git_dir, env=self.gh.git_env())
            certs.fetch(self.git_dir, "origin", env=self.gh.git_env())

    def fetch_published_status(self) -> None:
        """A standby host takes the active host's refs/kit/status from origin, so its dashboard shows live PRs; read only."""
        with self.git_lock():
            gitutil.run(["fetch", "-q", "--no-tags", "origin", "+%s:%s" % (STATUS_REF, STATUS_REF)], cwd=self.git_dir,
                        env=self.gh.git_env(), check=False)

    def tip(self) -> str:
        sha = gitutil.rev("refs/remotes/origin/%s" % self.target, cwd=self.git_dir)
        if not sha:
            raise errors.KitError("%s has no %s branch" % (self.repo, self.target))
        return sha

    def show(self, treeish: str, path: str) -> Optional[str]:
        return gitutil.show(treeish, path, cwd=self.git_dir)

    def settings_at(self, treeish: str) -> Settings:
        text = self.show(treeish, "kit-settings")
        if text is None:
            raise errors.KitError("%s has no kit-settings on %s; install the kit first" % (self.repo, self.target))
        return load_text(text)

    def pin_commit(self) -> str:
        """The commit whose kit.lock this host follows: the newest the gate let through (pinchain.followed_commit).
        Says so when newer commits on the target are not followed."""
        commit, skipped = pinchain.followed_commit(self.git_dir, self.tip(), self.target, self.state_path("pin.json"),
                                                   lambda sha: self.gh.push_actor(self.repo, sha))
        if skipped and not WAS_HANDED_OVER:
            print("%s: %d newer commit(s) on %s have no pass certificate or Owner override (newest %s); following the kit "
                  "pinned at %s" % (self.repo, len(skipped), self.target, skipped[-1][:10], commit[:10]), flush=True)
        return commit

    def host_keys(self, treeish: str) -> Dict[str, str]:
        return lockfile.host_keys(lockfile.parse(self.show(treeish, "kit.lock")))

    def state_path(self, name: str) -> str:
        return os.path.join(self.root, name)

    def load_state(self) -> Dict[str, Any]:
        try:
            with open(self.state_path("state.json")) as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return {"verdicts": {}, "reverted": [], "reported": []}

    def proof_history(self) -> List[Dict[str, Any]]:
        """Proof results of merged full checks (newest last). Kept in this host's state and in refs/kit/status, so a
        new active host starts from the same numbers."""
        history = self.load_state().get("proof_history")
        if history is None:
            raw = gitutil.show(STATUS_REF, "status.json", cwd=self.git_dir)
            try:
                history = json.loads(raw).get("proof_history", []) if raw else []
            except ValueError:
                history = []
        return history

    def record_proofs(self, record: Dict[str, Any]) -> None:
        """Count a merged PR's proofs, or a nightly or release run's (record has no pr then), toward graduation. A
        scheduled run counts once per commit of the target, so a quiet repo does not graduate proofs night after night."""
        def change(state: Dict[str, Any]) -> None:
            history = state.get("proof_history")
            if history is None:
                history = self.proof_history()
            commit = record.get("commit")
            for item in record.get("proofs") or []:
                seen = commit and any(h.get("commit") == commit and h.get("feature") == item["feature"] for h in history)
                if not item.get("skipped") and not seen:
                    history.append({"feature": item["feature"], "ok": item["ok"], "retried": item.get("retried", False),
                                    "pr": record.get("pr"), "at": time.time(), **({"commit": commit} if commit else {})})
            state["proof_history"] = proofs.cap_history(history)
        self.update_state(change)

    def update_state(self, change: Callable[[Dict[str, Any]], Any]) -> Any:
        """The one way to change state.json: under an exclusive lock, re-read it, apply change(state), write it back
        atomically. Callers never write back a copy they loaded earlier, so a slow run (a poll in a full check) cannot
        wipe what another run (sweep, maintenance) recorded meanwhile. change must not call update_state itself."""
        with open(self.state_path("state.json.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self.load_state()
            result = change(state)
            tmp = self.state_path("state.json.%d.%d.tmp" % (os.getpid(), threading.get_ident()))
            with open(tmp, "w") as handle:
                json.dump(state, handle, indent=1, sort_keys=True)
            os.replace(tmp, self.state_path("state.json"))
            return result

    @contextlib.contextmanager
    def worktree(self, name: str, commit: str):
        path = os.path.join(self.root, "wt-" + name)
        with self.git_lock():
            if os.path.exists(path):
                gitutil.run(["worktree", "remove", "--force", path], cwd=self.git_dir, check=False)
                shutil.rmtree(path, ignore_errors=True)
            gitutil.run(["worktree", "prune"], cwd=self.git_dir, check=False)
            gitutil.run(["worktree", "add", "-q", "--detach", path, commit], cwd=self.git_dir)
        try:
            yield path
        finally:
            with self.git_lock():
                gitutil.run(["worktree", "remove", "--force", path], cwd=self.git_dir, check=False)
                shutil.rmtree(path, ignore_errors=True)

    def push(self, refspec: str) -> None:
        with self.git_lock():
            gitutil.run(["push", "-q", "origin", refspec], cwd=self.git_dir, env=self.gh.git_env())


def pr_lock(ws: Workspace, number: int):
    """Stops the same PR running twice on this host."""
    return job_lock(ws, "pr-%d" % number)


@contextlib.contextmanager
def job_lock(ws: Workspace, name: str):
    """Yields False when another run on this host holds the lock."""
    with open(ws.state_path(name + ".lock"), "a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def release_tags(ws: Workspace, settings: Settings, tip: str) -> List[Dict[str, Any]]:
    """Answer tag requests in the doors issue: create release-N at the requested commit once the Owner's yes for the
    release door was spent by its `used` marker (doors.tag_decisions), exactly once per yes. Needs a one-way
    `door release-tag` row on the target."""
    row = doors.door_rows(settings).get(doors.RELEASE_DOOR)
    if row is None or doors.kind_of(row) != "one-way":
        return []
    owner, agent, gh = settings.role_login("owner"), settings.role_login("agent"), ws.gh
    issue = gh.find_issue(ws.repo, doors.ISSUE_TITLE, [a for a in (owner, agent) if a])
    if issue is None:
        return []
    command_line = doors.command_of(row)
    with job_lock(ws, "release-tags") as mine:
        if not mine:
            return []
        comments = doors.mark_tampered(gh, ws.repo, gh.list_comments(ws.repo, issue))
        decisions = doors.tag_decisions(
            [c for c in comments if not c["body"].startswith(rollout.MARKER)], owner, [agent], gh.login,
            lambda commit: doors.request_id(ws.repo, doors.RELEASE_DOOR, command_line, "one-way", commit),
            lambda commit: gitutil.run(["merge-base", "--is-ancestor", commit, tip], cwd=ws.git_dir, check=False).returncode == 0,
            gh.list_tags(ws.repo, "release-"))
        for decision in decisions:
            if decision["ok"]:
                try:
                    gh.create_tag(ws.repo, decision["tag"], decision["commit"])
                except errors.KitError as exc:
                    decision.update(ok=False, why=str(exc))
            gh.add_comment(ws.repo, issue, doors.tag_result_text(decision))
        decisions.extend(rollout.tag_approved(ws, settings, comments, issue, tip))
    return [{"tag": d["tag"], "commit": d["commit"][:12], "created": d["ok"], "why": d["why"]} for d in decisions]


def pinned_kit(git_dir: str, commit: str, state_dir: str, where: str) -> Tuple[Dict[str, str], bytes]:
    """kit.lock at commit (the followed commit, Workspace.pin_commit, never simply the tip) and the kit.pyz it pins (from
    commit, else the host's release cache), checksum-checked; where names the repo and branch in errors."""
    lock = lockfile.parse(gitutil.show(commit, "kit.lock", cwd=git_dir))
    if not lock.get("checksum"):
        raise errors.KitError("%s has no kit.lock with a checksum; nothing can judge it yet" % where)
    data = gitutil.show_bytes(commit, "kit.pyz", cwd=git_dir)
    if data is None:
        cached = os.path.join(state_dir, "releases", lock.get("version", "?"), "kit.pyz")
        if os.path.isfile(cached):
            with open(cached, "rb") as handle:
                data = handle.read()
    if data is None:
        raise errors.KitError("kit.pyz for %s is neither on %s nor in the host's release cache" % (lock.get("version"), where))
    if lockfile.checksum(data) != lock["checksum"]:
        raise errors.KitError("kit.pyz on %s does not match the checksum in kit.lock; refusing to run it" % where)
    return lock, data


def running_checksum() -> Optional[str]:
    mine = running_pyz()
    if not mine:
        return None
    with open(mine, "rb") as handle:
        return lockfile.checksum(handle.read())


HANDED_OVER = "KIT_HANDED_OVER_BY_LAUNCHER"
WAS_HANDED_OVER = os.environ.pop(HANDED_OVER, "") == "1"
"""Read and removed when this module is first imported, before any other code can see the flag or pass it to a child
process; keep it at module level (docs/plans/follow-certified-pin.md)."""
FOLLOWS_ONLY_CERTIFIED_PINS = "follows-only-certified-pins"


def follows_only_certified_pins(data: bytes, required: Optional[str] = None) -> bool:
    """Whether a kit.pyz declares this rule in kit.CAPABILITIES (kit/__init__.py): an older kit's poll and jobs read kit.lock at the tip,
    so handing over to one would hand on to a pin that skipped the gate."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            module = ast.parse(archive.read("kit/__init__.py"))
    except (zipfile.BadZipFile, KeyError, SyntaxError, ValueError):
        return False
    for node in module.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "CAPABILITIES" for t in node.targets):
            try:
                capabilities = ast.literal_eval(node.value)
                return FOLLOWS_ONLY_CERTIFIED_PINS in capabilities and (not required or required in capabilities)
            except (ValueError, TypeError):
                return False
    return False


def judge_path(lock: Dict[str, str], data: bytes, state_dir: str) -> Optional[str]:
    """None when the running kit is the pinned one, when it was itself handed over to (one hand-over at most), or when
    the pinned kit predates following only certified pins (this kit then runs, and says so); else the pinned kit's path
    in the host's judges cache."""
    if running_checksum() == lock["checksum"]:
        return None
    if WAS_HANDED_OVER:
        print("this kit (%s) was handed over to, and would hand over again to %s; the launcher and this kit disagree on "
              "the pin, so this kit runs instead" % (VERSION, lock.get("version", "?")), file=sys.stderr, flush=True)
        return None
    if not follows_only_certified_pins(data):
        print("the kit main pins (%s) predates following only a kit the gate let through, and would follow kit.lock at "
              "main's tip; running with kit %s instead" % (lock.get("version", "?"), VERSION), file=sys.stderr, flush=True)
        return None
    folder = os.path.join(state_dir, "judges")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, lock["checksum"].split(":", 1)[1] + ".pyz")
    if os.path.isfile(path):
        with open(path, "rb") as handle:
            cached_ok = lockfile.checksum(handle.read()) == lock["checksum"]
    else:
        cached_ok = False
    if not cached_ok:
        descriptor, temporary = tempfile.mkstemp(dir=folder, suffix=".tmp")
        with os.fdopen(descriptor, "wb") as out:
            out.write(data)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    return path


def resolve_judge(ws: Workspace) -> Optional[str]:
    """None when this kit is the judge; else the path of the pinned kit.pyz to hand over to."""
    lock, data = pinned_kit(ws.git_dir, ws.pin_commit(), ws.host.state_dir(), "%s %s" % (ws.repo, ws.target))
    return judge_path(lock, data, ws.host.state_dir())


def pinned_for_repo(host: hostmod.Host, row) -> Optional[Tuple[Dict[str, str], bytes]]:
    """kit.lock and the kit it pins on one host repo's target branch, from the state clone the poll keeps fetched (no
    network), at the newest commit the gate let through (an Owner override counts once a job with GitHub access has
    followed it); None before the first poll."""
    target = row.opts.get("target", "main")
    root = os.path.join(host.state_dir(), slug(row.name))
    repo_dir = os.path.join(root, "repo")
    tip = gitutil.rev("refs/remotes/origin/%s" % target, cwd=repo_dir) if os.path.isdir(repo_dir) else None
    if not tip:
        return None
    commit, _ = pinchain.followed_commit(repo_dir, tip, target, os.path.join(root, "pin.json"))
    return pinned_kit(repo_dir, commit, host.state_dir(), "%s %s" % (row.name, target))


def pinned_for_host(host: hostmod.Host) -> Optional[Tuple[Dict[str, str], bytes]]:
    """The pin the host-wide dashboard service follows: the first host repo's that can be run (jobs follow each repo's
    own); when none can, the first repo's error."""
    first_error = None
    for row in host.repos():
        try:
            pinned = pinned_for_repo(host, row)
        except errors.KitError as exc:
            first_error = first_error or exc
            continue
        if pinned:
            return pinned
    if first_error:
        raise first_error
    return None


def run_pinned(ws: Workspace, argv: List[str]) -> Optional[int]:
    """Scheduled jobs run with the kit main pins, as the poll does: None when that is this kit (the pinned kit, run by a
    hand-over, finds its own checksum pinned, so it never hands over again); else the exit code of argv run by the pinned
    kit. A pinned kit.pyz that fails its checksum refuses."""
    lock, data = pinned_kit(ws.git_dir, ws.pin_commit(), ws.host.state_dir(), "%s %s" % (ws.repo, ws.target))
    if argv[:2] == ["runner", "merge-ready"] and not follows_only_certified_pins(data, "runner merge-ready"):
        print("%s: skipping merge-ready, pinned kit %s lacks this job" % (ws.repo, lock.get("version", "?")), flush=True)
        return 0
    judge = judge_path(lock, data, ws.host.state_dir())
    if not judge:
        return None
    print("%s: kit %s hands over to %s, the kit %s pins" % (ws.repo, VERSION, lock.get("version", "?"), ws.target), flush=True)
    return subprocess.run([sys.executable, judge] + argv, env=dict(os.environ, **{HANDED_OVER: "1"})).returncode


class Candidate:
    def __init__(self, base: str, pr_head: str, commit: str, tree: str, generated: List[str]):
        self.base = base
        self.pr_head = pr_head
        self.commit = commit
        self.tree = tree
        self.generated = generated


def build_candidate(ws: Workspace, wt: str, base: str, pr: Dict[str, Any], settings: Settings) -> Candidate:
    """base + PR + generated files, as one merge commit (parents: base, PR head). Nothing is pushed."""
    head = pr["head_sha"]
    merged = gitutil.run(["merge", "-q", "--no-ff", "--no-commit", head], cwd=wt, check=False)
    if merged.returncode != 0:
        raise errors.KitError("PR #%d does not merge cleanly into %s; rebase the branch on %s" % (pr["number"], ws.target, ws.target))
    generated = generate.generate(wt, settings, fold_notes=True)
    gitutil.run(["add", "-A"], cwd=wt)
    tree = gitutil.out(["write-tree"], cwd=wt)
    message = "Merge PR #%d: %s\n\nCertified by the kit (tree %s)." % (pr["number"], pr["title"], tree)
    commit = gitutil.out(["commit-tree", tree, "-p", base, "-p", head, "-m", message], cwd=wt,
                         env={"GIT_AUTHOR_NAME": "kit-gatekeeper", "GIT_AUTHOR_EMAIL": "kit-gatekeeper@localhost",
                              "GIT_COMMITTER_NAME": "kit-gatekeeper", "GIT_COMMITTER_EMAIL": "kit-gatekeeper@localhost"})
    gitutil.run(["merge", "--abort"], cwd=wt, check=False)
    gitutil.run(["reset", "-q", "--hard"], cwd=wt, check=False)
    gitutil.run(["checkout", "-q", "--detach", commit], cwd=wt)
    return Candidate(base, head, commit, tree, generated)


def make_bundle(ws: Workspace, candidate: Candidate) -> Tuple[str, str]:
    """A git bundle of the candidate in a folder the runner user can read (and not write)."""
    folder = runas.shared_dir("kit-drop-")
    path = os.path.join(folder, "candidate.bundle")
    ref = "refs/kit-candidate/%s" % candidate.tree
    with ws.git_lock():
        gitutil.run(["update-ref", ref, candidate.commit], cwd=ws.git_dir)
        gitutil.run(["bundle", "create", "-q", path, ref], cwd=ws.git_dir)
    os.chmod(path, 0o644)
    return folder, path


def run_level_as_runner(ws: Workspace, wt: str, candidate: Candidate, settings: Settings, runner_user: Optional[str], label: str,
                        body: Optional[str], level: str, publish=None, touched: Optional[Dict[str, str]] = None
                        ) -> Tuple[List[Any], List[Dict[str, Any]], Dict[str, Any]]:
    """Run a check level on a candidate as the runner user, in the heavy queue. Returns (results, proof results, evidence);
    publish(evidence folder, proof results) keeps the evidence before the folder goes. touched (a PR's touched features)
    limits the proofs to those; None runs every one (nightly, release run). body is the PR's text, None without a PR: then
    there is no preflight list to check."""
    runner = runas.for_host(runner_user)
    drop, bundle = make_bundle(ws, candidate)
    evidence_drop = os.path.join(drop, "evidence")
    os.mkdir(evidence_drop)
    os.chmod(evidence_drop, 0o1733)
    evidence: Dict[str, Any] = {}
    try:
        source = runner.prepare(bundle, candidate.commit)

        def run_project(row, queue, _cap):
            command = runner.command("cd %s && %s" % (shlex.quote(source), row.opts["run"]))
            return queues.run(queue, command, check=row.name, rerun_safe=row.opts.get("rerun-safe") == "yes", env=runner.env())

        def run_proof(line, proof_label):
            outcome = queues.run("heavy", runner.command("cd %s && %s" % (shlex.quote(source), line)), check=proof_label, env=runner.env())
            return outcome.code, outcome.output

        ctx = checks.Context(wt, settings, base=candidate.base, head=candidate.commit, pr_body=body, role="runner",
                             working=False, all_files=True, preflight_text=ws.show(candidate.base, "PREFLIGHT.md"),
                             fingerprint_treeish=candidate.pr_head, edit_head=candidate.pr_head,
                             proof_runner=run_proof, evidence_root=evidence_drop, history=ws.proof_history(), touched=touched)
        os.environ["KIT_ROLE"] = "supervisor"
        with queues.slot("heavy", label, level):
            results = checks.run_level(level, ctx, run_project)
        proof_results = next((r.data for r in results if r.name == "proofs"), None) or []
        if publish is not None:
            evidence = publish(evidence_drop, proof_results)
    finally:
        runner.cleanup()
        shutil.rmtree(drop, ignore_errors=True)
    return results, proof_results, evidence


FULL_CHECK_SECONDS = 60 * 60


class CheckExpired(BaseException):
    """Interrupt even a row that catches ordinary command errors."""


@contextlib.contextmanager
def full_check_limit():
    """Each PR has its own process. Its rows, retries and proofs share one clock."""
    def expire(signum, frame):
        raise CheckExpired()

    previous = signal.signal(signal.SIGALRM, expire)
    try:
        signal.setitimer(signal.ITIMER_REAL, FULL_CHECK_SECONDS)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def supervise(ws: Workspace, pr: Dict[str, Any], base: str, settings: Settings, runner_user: Optional[str]) -> Dict[str, Any]:
    """Run the full check on PR + base + generated files. Returns a verdict record; signs a certificate on a pass."""
    started = time.time()
    record: Dict[str, Any] = {"pr": pr["number"], "base": base, "pr_head": pr["head_sha"], "kit_version": VERSION, "ok": False}
    with ws.worktree("pr-%d" % pr["number"], base) as wt:
        try:
            candidate = build_candidate(ws, wt, base, pr, settings)
        except errors.KitError as exc:
            record.update(results=[{"name": "merge", "ok": False, "lines": [str(exc)]}], seconds=time.time() - started)
            return record
        label = "full check %s#%d" % (ws.repo, pr["number"])
        try:
            with queues.slot("heavy", label, "full-check"), full_check_limit():
                results, proof_results, evidence = run_level_as_runner(
                    ws, wt, candidate, settings, runner_user, label, pr.get("body") or "",
                    "full-check", lambda drop, found: publish_evidence(ws, pr["number"], drop, found),
                    proofs.touched_features(ws.show(gitutil.out(["merge-base", base, candidate.pr_head], cwd=ws.git_dir), "kit-settings"),
                                            ws.show(candidate.pr_head, "kit-settings"),
                                            gitutil.changed_paths(base, candidate.pr_head, cwd=ws.git_dir)))
                if checks.verdict(results):
                    record["fix_proof"] = run_fix_proof(ws, candidate, settings, runner_user, "fix proof %s#%d" % (ws.repo, pr["number"]))
        except CheckExpired:
            timeout = checks.Result("full-check", False, ["Full check stopped after 60 minutes. No pass certificate was signed."])
            record.update(results=[timeout.to_dict()], seconds=round(time.time() - started, 1))
            return record
        record["proofs"] = proof_results
        record["evidence"] = evidence
        tree_now = gitutil.out(["rev-parse", candidate.commit + "^{tree}"], cwd=ws.git_dir)
        ok = checks.verdict(results) and tree_now == candidate.tree
        changed = set(gitutil.changed_paths(base, candidate.pr_head, cwd=ws.git_dir))
        habits = preflight.habits_from(ws.show(base, "PREFLIGHT.md"))
        todo_new = new_todo_items(ws, base, candidate.commit)
        record.update(ok=ok, tree=candidate.tree, candidate_commit=candidate.commit, generated=candidate.generated,
                      review_skipped=review.review_skip(settings, sorted(changed)),
                      results=[r.to_dict() for r in results], seconds=round(time.time() - started, 1), habits=habits,
                      sign_off=preflight.sign_off_items("", habits, checks.owner_files_changed(changed, review.always_reviewed(settings)),
                                                        todo_new),
                      checked_skips=[text for kind, text in preflight.sign_off_items(pr.get("body") or "", habits, [], [])
                                     if kind in ("skip", "waiver") and not text.split(": ", 2)[-1].startswith(marks.KIT)])
        if ok:
            lock = lockfile.parse(ws.show(base, "kit.lock"))
            data = certs.new(ws.repo, ws.target, base, pr["number"], candidate.pr_head, candidate.commit, candidate.tree,
                             VERSION, lock.get("checksum", ""), [r.name for r in results], host=ws.host.name())
            with ws.git_lock():
                ref = certs.sign_and_store(ws.git_dir, ws.host.signing_key(), data)
                ws.push("+%s:%s" % (ref, ref))
            record["certificate"] = ref
    return record


def run_fix_proof(ws: Workspace, candidate: Candidate, settings: Settings, runner_user: Optional[str], label: str) -> Optional[Dict[str, Any]]:
    """Habit 2's evidence: each changed test file, run on main's code and on the PR (see kit.fixproof)."""
    row = fixproof.row_of(settings)
    if row is None:
        return None
    changed = gitutil.changed_paths(candidate.base, candidate.pr_head, cwd=ws.git_dir)
    files = fixproof.test_files(row, changed, lambda path: ws.show(candidate.pr_head, path) is not None)
    if not files:
        return fixproof.result([], {}, {})
    try:
        overlay = fixproof.overlay_files(row, changed, lambda path: ws.show(candidate.pr_head, path) is not None)
        commit, tree = fixproof.overlay_commit(ws.git_dir, candidate.base, candidate.pr_head, overlay)
        on_main = run_test_files(ws, Candidate(candidate.base, candidate.pr_head, commit, tree, []), row, files, runner_user, label)
        on_pr = run_test_files(ws, candidate, row, files, runner_user, label)
    except (errors.KitError, OSError, ValueError, subprocess.SubprocessError) as exc:
        return fixproof.failed(secretguard.scrub(str(exc)))
    return fixproof.result(files, on_main, on_pr)


def run_test_files(ws: Workspace, candidate: Candidate, row: Any, files: List[str], runner_user: Optional[str], label: str) -> Dict[str, int]:
    runner = runas.for_host(runner_user)
    drop, bundle = make_bundle(ws, candidate)
    codes: Dict[str, int] = {}
    try:
        source = runner.prepare(bundle, candidate.commit)
        with queues.slot("heavy", label, "fix-proof"):
            for path in files:
                line = "cd %s && %s" % (shlex.quote(source), fixproof.command(row, path))
                codes[path] = queues.run("heavy", runner.command(line), check="fix proof " + path, env=runner.env()).code
    finally:
        runner.cleanup()
        shutil.rmtree(drop, ignore_errors=True)
    return codes


EVIDENCE_MARKER = proofs.EVIDENCE_MARKER


def publish_evidence(ws: Workspace, number: int, drop: str, results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The Runner's evidence on refs/kit/evidence/pr-<n> in the project's repo, signed by the Gatekeeper (proofs.publish_evidence)."""
    with ws.git_lock():
        return proofs.publish_evidence(ws.git_dir, number, drop, results, "gatekeeper", ws.push)


def render_evidence(ws: Workspace, record: Dict[str, Any]) -> str:
    evidence = record.get("evidence") or {}
    commit = evidence.get("commit", "")
    text = proofs.render_evidence(record.get("proofs") or [], evidence.get("files") or [],
                                  lambda path: github.blob_url(ws.repo, commit, path),
                                  lambda path: gitutil.show(commit, path, cwd=ws.git_dir) if commit else None,
                                  EVIDENCE_MARKER, "Runner host %s, full check" % ws.host.name())
    if evidence.get("error"):
        text = text.rstrip("\n") + "\n\n" + evidence["error"] + "\n"
    return text


def new_todo_items(ws: Workspace, base: str, candidate: str) -> List[str]:
    from kit.settings import parse_rows
    before = {(r.opts.get("rule"), r.opts.get("file")) for r in parse_rows(ws.show(base, "kit-todo") or "", "kit-todo")
              if r.kind == "todo"}
    items = []
    for row in parse_rows(ws.show(candidate, "kit-todo") or "", "kit-todo"):
        if row.kind == "todo" and (row.opts.get("rule"), row.opts.get("file")) not in before:
            items.append("%s in %s (reason: %s)" % (row.opts.get("rule"), row.opts.get("file"), row.opts.get("reason", "none given")))
    return items


def render_status(record: Dict[str, Any]) -> str:
    lines = [STATUS_MARKER, "### Kit full check: %s" % ("passed, pass certificate signed" if record.get("ok") else "failed"), ""]
    lines.append("Base `%s`, PR head `%s`, kit %s, %ss." % (record["base"][:10], record["pr_head"][:10], record["kit_version"],
                                                           record.get("seconds", "?")))
    if record.get("tree"):
        lines.append("Candidate tree `%s` (generated: %s)." % (record["tree"], ", ".join(record.get("generated") or []) or "nothing"))
    lines.append("")
    for result in record.get("results", []):
        mark = "pass" if result["ok"] else ("note" if result.get("advisory") else "FAIL")
        lines.append("- %s **%s**" % (mark, result["name"]))
        if not result["ok"] or result.get("advisory") or result["name"] == "proofs":
            for line in result.get("lines", [])[:20]:
                lines.append("  - %s" % line.replace("\n", " "))
    return secretguard.scrub("\n".join(lines)) + "\n"


def review_key(pr: Dict[str, Any], base: str) -> str:
    """Reviews are kept per (PR head, target tip): a moved target means a new review."""
    return "%d:%s:%s" % (pr["number"], base, pr["head_sha"])


def reviews_for(ws: Workspace, pr: Dict[str, Any], base: str) -> List[Dict[str, Any]]:
    state = ws.load_state()
    key = review_key(pr, base)
    return state.get("reviews", {}).get(key, state.get("question_reviews", {}).get(key, []))


def save_reviews(state: Dict[str, Any], key: str, results: List[Dict[str, Any]]) -> None:
    """Older versions must reassess evidence-dependent or interrupted reviews themselves."""
    for section in ("reviews", "question_reviews"):
        state.get(section, {}).pop(key, None)
    if results:
        needs_reassessment = any(r.get("questions") or r.get("clarification") or r.get("replacing") for r in results)
        state.setdefault("question_reviews" if needs_reassessment else "reviews", {})[key] = results


def reviewer_setup(host: hostmod.Host, gh: github.GitHub) -> Tuple[review.ToolRunner, bool]:
    """(how to start a reviewer tool, whether its reviews may count). `runner mode=same-user` never counts, except
    against the fake GitHub of the kit's own tests (KIT_GITHUB_FAKE), which can never merge anything real."""
    same_user = host.row("runner").get("mode") == "same-user"
    isolated = not same_user or isinstance(gh, github.FakeGitHub)
    return review.host_runner(None if same_user else host.users().get("reviewer")), isolated


def advisory_failure(tool: str, exc: Exception) -> Dict[str, Any]:
    return {"tool": tool, "ok": False, "version": "", "at": time.time(),
            "problems": ["readiness check could not finish: " + review.clean(str(exc), 300)]}


def advisory_readiness(ws: Workspace, settings: Settings, tip: str) -> List[Dict[str, Any]]:
    rows = [r for r in review.reviewers(settings) if r.opts.get("trusted") == "no" and r.opts.get("version")]
    if not rows:
        return []
    try:
        if ws.pin_commit() != tip:
            return []
        run, isolated = reviewer_setup(ws.host, ws.gh)
        if not isolated:
            return []
        folder = runas.shared_dir("kit-review-test-")
    except (OSError, ValueError, errors.KitError) as exc:
        return [advisory_failure(row.name, exc) for row in rows]
    try:
        results = []
        for row in rows:
            try:
                r = review.check_advisory(row, run, folder, ws.host.state_dir())
                results.append({"tool": row.name, "ok": r["ok"], "version": review.clean(r["version"], 200),
                                "at": r.get("at"), "problems": [review.clean(p, 300) for p in r.get("problems", [])]})
            except (OSError, ValueError, errors.KitError) as exc:
                results.append(advisory_failure(row.name, exc))
        return results
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def rules_text(ws: Workspace, base: str) -> str:
    from kit import rules
    lines = ["# Hard rules (kit-settings on the target)", ""]
    settings = ws.settings_at(base)
    for row in settings.rows:
        if row.kind in rules.RULE_KINDS or row.kind in ("door", "no-skip"):
            lines.append("- %s %s %s" % (row.kind, " ".join(row.args), " ".join("%s=%s" % kv for kv in sorted(row.opts.items()))))
    return "\n".join(lines) + "\n\n# Preflight habits\n\n" + (ws.show(base, "PREFLIGHT.md") or "(none)\n")


def changes_since_review(ws: Workspace, pr: Dict[str, Any], base: str, previous: List[Dict[str, Any]]) -> Optional[str]:
    """None requests a full review. An empty patch means the reviewer can focus on answers."""
    if not previous or any(r.get("base") != base or not r.get("finished") or r.get("verdict") not in ("approve", "changes")
                           or not isinstance(r.get("head"), str) or not re.fullmatch("[0-9a-f]{40}", r["head"])
                           or not isinstance(r.get("decisions", []), list)
                           or not all(isinstance(line, str) for line in r.get("decisions", []))
                           for r in previous):
        return None
    before, head = previous[0]["head"], pr["head_sha"]
    if before == head:
        return ""
    if gitutil.run(["merge-base", "--is-ancestor", before, head], cwd=ws.git_dir, check=False).returncode:
        return None
    try:
        result = gitutil.run(["diff", "--no-ext-diff", "--no-textconv", "--no-color", before, head, "--"],
                             cwd=ws.git_dir, check=False)
    except UnicodeDecodeError:
        return None
    return result.stdout if result.returncode == 0 else None


def review_findings(result: Dict[str, Any]) -> Dict[str, str]:
    if not result.get("findings") and not result.get("questions"):
        return {}
    items = tofix.collect({"pr_head": result["head"], "base": result.get("base")}, [result], [], [], "", "")
    return {item["id"]: "%s: %s" % (item["tag"], item["text"]) for item in items}


def record_decisions(result: Dict[str, Any], prior: Dict[str, Any]) -> None:
    """Carry only explicit, attributable decisions. These notes are never inputs to merge or sign-off."""
    if not result.get("finished"):
        return
    history = list(prior.get("decisions", []))
    independent = set()
    previous = review_findings(prior)
    current = set(review_findings(result).values())
    for line in result.get("text", "").splitlines():
        if line.startswith("CHECKED: "):
            result["coverage"] = tofix.short(line[9:])
        match = re.fullmatch(r"RESOLVED: ([0-9a-f]{8}): (.+)", line)
        if match and match[1] in previous and previous[match[1]] not in current:
            item = match[1]
            if match[2].startswith("[independent] "):
                independent.add(item)
            history.append("%s at %s: %s (%s)" % (item, result["head"][:10], previous.pop(item), tofix.short(match[2])))
    for item in result.get("accepted_answers", []):
        answer = result.get("answered", {}).get(item)
        if item in previous and previous[item] not in current and answer and item not in result.get("rejected_answers", {}):
            history.append("%s at %s: %s (accepted: %s)" % (item, result["head"][:10], previous[item], tofix.short(answer)))
    result["omitted"] = prior.get("omitted", False)
    budget = review.TEXT_LIMIT
    for index in reversed(range(len(history))):
        budget -= len(history[index]) + 1
        if budget < 0:
            history = history[index + 1:]
            result["omitted"] = True
            break
    result["decisions"] = history
    if any(result.get("replies", {}).values()):
        before = prior.get("without_replies", prior)
        findings = list(result.get("findings", []))
        for finding in before.get("findings", []):
            ident = tofix.item_id(finding["tag"], prior["head"] + ":" + prior["tool"], finding["text"])
            if ident not in independent and finding not in findings:
                findings.append(finding)
        decisions = [line for line in history if line in before.get("decisions", []) or line.partition(" ")[0] in independent]
        result["without_replies"] = dict(findings=findings, coverage=before.get("coverage", "unspecified"),
                                         omitted=result["omitted"], decisions=decisions)


def review_history(prior: Dict[str, Any], answers: Dict[str, str], ticks: Optional[Dict[str, bool]] = None) -> str:
    lines = ["Previous review by %s at %s" % (prior["tool"], prior["head"]),
             "Checked: " + prior.get("coverage", "unspecified"), "Settled decisions (context only)"]
    if prior.get("omitted"):
        lines.append("Older settled decisions omitted.")
    lines.extend(prior.get("decisions", []))
    open_lines = ["Open findings and author answers"]
    for item, text in review_findings(prior).items():
        if ticks and ticks.get(item):
            lines.append("Owner cleared %s on the earlier revision: %s" % (item, text))
            continue
        open_lines.append("- %s %s" % (item, text))
        if item in answers:
            open_lines.append("  Author: " + answers[item])
    return "\n".join(lines + open_lines) + "\n"


def waiting_for_answers(done: List[Dict[str, Any]], fix: Dict[str, Any], quiet: float, now: float) -> bool:
    """Give the author a full window from publication, even if the first post was interrupted."""
    asked = max((r.get("asked_at", 0) for r in done if r.get("questions")), default=0)
    if not asked:
        return True
    if now >= asked + tofix.QUESTION_WAIT or any(r.get("retry") for r in done):
        return False
    return any(not item["answer"] for item in fix["items"] if item["tag"] == "question") or now < fix["last_answer"] + quiet


def review_reference(ws: Workspace, base: str) -> str:
    """Keep the approved diagram available even when the PR leaves it untouched."""
    readme = ws.show(base, "README.md") or ""
    diagram = re.search(r"^```mermaid[^\n]*\n.*?^```\s*$", readme, re.M | re.S)
    if not diagram or len(diagram[0]) > review.TEXT_LIMIT:
        return "\nREADME diagram unavailable or too large. Treat its accuracy as unverified.\n"
    return "\nREADME diagram on the target (apply any proposed edits from diff.patch):\n" + diagram[0] + "\n"


def replies_for(request: Dict[str, Any], comments: List[Dict[str, Any]], agent: str) -> Dict[str, Any]:
    replies = tofix.evidence_replies(comments, agent, request["asked_at"])
    return {key: replies.get(key) for key, text in review_findings(request).items() if text.startswith("question: ")}


def stale_evidence(result: Dict[str, Any], comments: List[Dict[str, Any]], agent: str) -> bool:
    request = result.get("request")
    return bool(request and result.get("replies") != replies_for(request, comments, agent))


def verify_replies(results: List[Dict[str, Any]], comments: List[Dict[str, Any]], agent: str) -> List[Dict[str, Any]]:
    """Withdraw a verdict if its supporting comment changed while any reviewer was working."""
    return [dict(r, finished=False, counts=False, verdict="", text="", accepted_skips=[], accepted_answers=[],
                 why="the evidence reply changed during review", **r.get("without_replies", {}))
            if stale_evidence(r, comments, agent) else r
            for r in results]


def decision_context(result: Dict[str, Any]) -> Dict[str, Any]:
    return {key: result[key] for key in ("findings", "coverage", "decisions", "omitted") if key in result}


def peer_review(ws: Workspace, pr: Dict[str, Any], record: Dict[str, Any], settings: Settings,
                tool_runner: review.ToolRunner, isolated: bool = True) -> List[Dict[str, Any]]:
    """Run every reviewer row on a PR that passed its full check (once per PR head and target tip, and again on the
    same head when the agent has since deferred or declined findings, so the reviewer can accept or reject the answers)
    and keep the results in state, saved after each row. One row that hangs or crashes records a problem; the rest
    still run. A trusted row whose tool changed version since its `--test` is tested again first."""
    rows = review.reviewers(settings)
    if not rows or not record.get("ok"):
        return []
    base = record["base"]
    key = review_key(pr, base)
    agent = settings.role_login("agent")
    comments = pr_comments(ws, pr["number"])
    stored = reviews_for(ws, pr, base)
    mark_questions_published(ws, pr, stored, comments)
    done = verify_replies(stored, comments, agent)
    if any(r.get("request", {}).get("retry") and not r.get("finished") for r in done):
        if done != stored:
            ws.update_state(lambda state: save_reviews(state, key, done))
        return done
    for index, result in enumerate(done):
        request = result.get("request")
        if request and not result.get("finished"):
            if request["head"] == result["head"]:
                done[index] = dict(request, retry=True, **decision_context(result))
            else:
                done[index] = dict(result, replacing=True)
    fix = to_fix_state(ws, pr, record, done, settings, comments)
    pending = {r["tool"] for r in done if r.get("questions")}
    replacing = {r["tool"] for r in done if r.get("replacing")}
    complete_batch = len(done) == len(rows)
    if pending and complete_batch:
        if waiting_for_answers(done, fix, tofix.answer_quiet(settings), time.time()):
            return done
    elif done and fix["stopped"] and not replacing:
        return done
    release_pin = rollout.is_pin_pr(ws, settings, pr)
    pairs = tofix.settling_pairs(fix["items"], fix["answers"], done, release_pin=release_pin)
    answers = answers_key(pairs)
    if not pending and not replacing and complete_batch and all(r.get("answers", "") == answers for r in done):
        return done
    if not pending and any(r.get("answers", "") != answers for r in done) and time.time() - fix["last_answer"] < tofix.answer_quiet(settings):
        return done
    if pending:
        results = [r for r in done if r["tool"] not in replacing and (not complete_batch or r["tool"] not in pending)]
    else:
        results = [r for r in done if r["tool"] not in replacing and r.get("answers", "") == answers]
    finished = {r.get("tool") for r in results}
    outstanding = {r["tool"]: dict(r, replacing=True) for r in done if r["tool"] not in finished}
    if outstanding:
        def start_replacements(state: Dict[str, Any]) -> None:
            save_reviews(state, key, results + list(outstanding.values()))
            if not replacing and (pending or answers):
                count_round(state, pr, pr["head_sha"] + "#" + ("questions" if pending else answers))
        ws.update_state(start_replacements)
    guide, guide_problem = review_guide(ws, base)
    diff = gitutil.run(["diff", "%s...%s" % (base, pr["head_sha"])], cwd=ws.git_dir).stdout
    earlier_results = earlier_reviews(ws, pr, base, comments, agent)
    previous = {r["tool"]: r for r in earlier_results + done}
    first_pass = (not release_pin and not earlier_results and fix["round"] == 1 and fix["limit"] > 1
                  and bool(settings.role_login("agent"))
                  and github.same_login(pr.get("author", ""), settings.role_login("agent")))
    evidence = render_evidence(ws, record) if record.get("proofs") else "No feature proofs ran.\n"
    author_evidence = author_evidence_text(ws, pr, settings)
    rules = rules_text(ws, base)
    tested = review.load_tested(ws.host.state_dir())
    for row in rows:
        if row.name in finished:
            continue
        prior = previous.get(row.name, {})
        policy = review.command_hash(row)
        clarification = row.name in pending and prior.get("policy") == policy
        changes = changes_since_review(ws, pr, base, [prior]) if prior.get("policy") == policy else None
        context = prior
        may_ask = False
        if clarification:
            changes = ""
            replies = replies_for(prior, comments, agent)
            evidence_replies = {k: v["text"] if v else "No usable reply before the deadline." for k, v in replies.items()}
            history = review_history(prior, {**fix["answers"], **evidence_replies}, fix["ticks"])
        elif changes is None:
            earlier = next((c["body"] for c in reversed(comments) if c.get("author") == ws.gh.login
                            and github.starts_with_marker(c.get("body"), tofix.MARKER)), "")
            may_ask = first_pass and not earlier and not prior
            history = full_review_history(earlier, fix, review_batches(ws, pr["number"]))
            context = {}
            if prior.get("without_replies") and prior.get("policy") == policy:
                context = dict(prior, **prior["without_replies"])
                history += "\n" + review_history(context, fix["answers"], fix["ticks"])
        else:
            history = review_history(prior, fix["answers"], fix["ticks"])
        if changes is not None:
            for item in fix["items"]:
                if item["tag"] == "owner" and not fix["ticks"].get(item["id"]):
                    history += "Owner request %s: %s\n" % (item["id"], item["text"])
                    if item["answer"]:
                        history += "  Author: %s\n" % item["answer"]
        packet = runas.shared_dir("kit-review-")
        try:
            reference = review_reference(ws, base) if changes is None and not release_pin else ""
            review.write_packet(packet, diff, rules + reference, evidence, pr.get("body") or "", history, guide, author_evidence, changes)
            note = retest_if_new_version(ws, row, tool_runner, packet, tested) if isolated else ""
            if note:
                tested = review.load_tested(ws.host.state_dir())
            request = dict(pr, pin_follow_up=release_pin and changes is not None, may_ask=may_ask,
                           clarification=clarification)
            result = review.safe_review(row, request, packet, tool_runner, tested, isolated, base)
            if result.get("questions"):
                result["question_scope"] = "%s:%s:%s" % (ws.repo, pr["number"], result["at"])
            if clarification:
                if not current_review_target(ws, pr, base):
                    return done
                fields = ("tool", "policy", "head", "base", "at", "questions", "question_scope", "asked_at", "retry")
                result.update(clarification=True, request={k: prior[k] for k in fields if k in prior}, replies=replies)
            elif changes is not None and prior.get("request"):
                result.update(clarification=True, request=prior["request"], replies=prior["replies"])
            elif not result.get("finished") and prior.get("replacing") and prior.get("request"):
                result.update(clarification=True, request=dict(prior["request"], retry=True), replies=prior["replies"])
            if result.get("request") and not result.get("finished"):
                result.update(decision_context(context))
                if "without_replies" in prior:
                    result["without_replies"] = prior["without_replies"]
            result.update(policy=policy, answers=answers, answered=dict(pairs), **({"retest": note} if note else {}))
            record_decisions(result, context)
            if guide_problem:
                result["guide_problem"] = guide_problem
            results.append(result)
            finished.add(row.name)
            outstanding.pop(row.name, None)
            saved = results + list(outstanding.values())
            if len(results) == len(rows) and any(r.get("request") for r in saved):
                results = saved = verify_replies(saved, pr_comments(ws, pr["number"]), agent)
            ws.update_state(lambda state: save_reviews(state, key, saved))
        finally:
            shutil.rmtree(packet, ignore_errors=True)
    return results


def current_review_target(ws: Workspace, pr: Dict[str, Any], base: str,
                          summary: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Recheck the live candidate and host after a potentially long review."""
    current = ws.gh.get_pr(ws.repo, pr["number"])
    if current["state"] != "open" or current["head_sha"] != pr["head_sha"] or current.get("base") != pr.get("base"):
        return None
    if current.get("base_sha") != base:
        if summary is not None:
            summary.setdefault("waiting", []).append({"pr": pr["number"], "why": "%s moved, recheck next poll" % ws.target})
        return None
    if not active_host(ws):
        return None
    return current


def publish_review(ws: Workspace, pr: Dict[str, Any], results: List[Dict[str, Any]]) -> None:
    if tofix.only_notes(results) and not tidy_head(ws, pr):
        ws.update_state(lambda state: state.setdefault("tidy", {}).setdefault(str(pr["number"]), pr["head_sha"]))
    ws.gh.upsert_comment(ws.repo, pr["number"], review.MARKER, review.render(results, pr["head_sha"]))


def review_guide(ws: Workspace, base: str) -> Tuple[Optional[str], str]:
    """(guide text, problem) for `option review-guide <path>`, read from the target tip the review is against and never
    from the PR head, so a PR cannot rewrite the checklist it is reviewed by. (None, "") when no guide is set. When the
    file is missing there the review runs without it and says why: the full check already fails every PR whose tree
    lacks the file, so the PR under review is the one that adds it back."""
    target_settings = ws.settings_at(base)
    if not review.guide_set(target_settings):
        return None, ""
    path = review.guide_path(target_settings)
    bad = review.guide_path_problem(path)
    if bad:
        return None, bad
    entry = gitutil.run(["ls-tree", base, "--", path], cwd=ws.git_dir, check=False).stdout.split()
    text = ws.show(base, path) if entry[:2] in (["100644", "blob"], ["100755", "blob"]) else None
    if text is None:
        return None, review.missing_guide(path, ws.target, base)
    return text, ""


def full_review_history(listing: str, fix: Dict[str, Any], batches: Dict[str, List[Dict[str, Any]]]) -> str:
    """Only known ordinary items can carry answers here. Evidence goes through replies_for exclusively."""
    lines = ["Full review: no comparable local result. Prior discussion is context only."]
    ordinary = review.FINDING_TAGS + ("check", "owner")
    known = {item["id"] for item in fix["items"] if item["tag"] in ordinary}
    for line in listing.splitlines():
        item = tofix.parse_line(line)
        if item and item["tag"] in ordinary:
            lines.append(line.partition(" — ")[0])
            known.add(item["id"])
    if fix["answers"]:
        for batch in batches.values():
            for result in batch:
                known.update(key for key, text in review_findings(result).items() if not text.startswith("question: "))
        lines.extend("- `%s`: %s" % (key, answer) for key, answer in fix["answers"].items() if key in known)
    return "\n".join(lines) + "\n"


def answers_key(pairs: List[Tuple[str, str]]) -> str:
    """A key for the agent's defer and won't-fix answers, from (item id, answer) pairs the Runner works out from the
    items, the agent's `kit answer` comments and the stored reviews (never from the list it rendered), so an Owner tick
    or the Runner's own notes never start another review ("" when there are none)."""
    return hashlib.sha1(json.dumps(sorted(pairs)).encode()).hexdigest()[:12] if pairs else ""


def retest_if_new_version(ws: Workspace, row: Any, run: review.ToolRunner, folder: str, tested: Dict[str, Any]) -> str:
    """When a tested tool's version changed since its passing `--test` (and its row did not), run the test again and
    say so; the Owner's trusted=yes is still what makes it count."""
    if not row.opts.get("version"):
        return ""
    before = review.manual_record(row, tested)
    if not before.get("ok") or before.get("automatic_advisory") or before.get("command") != review.command_hash(row):
        return ""
    try:
        version = review.tool_version(row, run, folder)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if not version or version == before.get("version", ""):
        return ""
    if row.opts.get("trusted") == "no":
        if review.advisory_record(row, tested, version):
            return ""
        try:
            result = review.check_advisory(row, run, folder, ws.host.state_dir())
        except (OSError, ValueError, errors.KitError) as exc:
            return "%s readiness could not finish: %s" % (row.name, review.clean(str(exc), 300))
    else:
        result = review.test_tool(row, run, folder)
        review.save_tested(ws.host.state_dir(), row.name, result, row=row)
    if result["ok"]:
        return "%s changed to version %s; the Runner re-ran `kit peer-review --test %s` and it passed" % (row.name, version, row.name)
    return "%s changed to version %s; the Runner re-ran `kit peer-review --test %s` and it failed (%s), so its reviews are advice only" % (
        row.name, version, row.name, "; ".join(result["problems"]))


def author_evidence_text(ws: Workspace, pr: Dict[str, Any], settings: Settings) -> str:
    """The Agent's author-evidence comment on the PR, or "" when it posted none."""
    agent = settings.role_login("agent")
    comment = ws.gh.find_comment(ws.repo, pr["number"], proofs.AUTHOR_EVIDENCE_MARKER, agent) if agent else None
    return comment["body"] if comment else ""


def judge_new_feature_rows(ws: Workspace, pr: Dict[str, Any], base: str, head: str,
                           settings: Settings) -> Dict[str, Tuple[bool, str]]:
    """The author's posted proof of each feature row new in the PR, judged without running it (proofs.judge_author_proofs):
    read from the Agent's author-evidence comment, fresh only for a test-drive on an ancestor of the checked head."""
    new_rows = proofs.new_feature_rows(ws.show(base, "kit-settings"), ws.show(head, "kit-settings"))
    if not new_rows:
        return {}
    summary = proofs.read_author_summary(author_evidence_text(ws, pr, settings))

    def changed_since(commit: str) -> Optional[List[str]]:
        if gitutil.run(["merge-base", "--is-ancestor", commit, head], cwd=ws.git_dir, check=False).returncode != 0:
            return None
        return gitutil.changed_paths(commit, head, cwd=ws.git_dir)
    return proofs.judge_author_proofs(new_rows, summary, changed_since)


def pr_comments(ws: Workspace, number: int) -> List[Dict[str, Any]]:
    return doors.mark_tampered(ws.gh, ws.repo, ws.gh.list_comments(ws.repo, number))


def with_review_request(ws: Workspace, pr: Dict[str, Any], record: Dict[str, Any], settings: Settings,
                        comments: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The check record as the review gate reads it: a PR that `skip-review` exempts is reviewed as usual once the Owner
    commented `request-review` on it (tofix.review_requested). Returns a copy; the stored record keeps the scope.
    comments are the PR's comments when the caller already fetched them."""
    if not record.get("review_skipped"):
        return record
    if comments is None:
        comments = pr_comments(ws, pr["number"])
    if not tofix.review_requested(comments, settings.role_login("owner")):
        return record
    return dict(record, review_skipped="")


def refresh_marks(ws: Workspace, pr: Dict[str, Any], record: Dict[str, Any], reviews: List[Dict[str, Any]], settings: Settings) -> str:
    """Run `kit marks` on the checked commit and write the kit's lines into the PR body (the agent's judgment lines
    stay). Runs on every poll, so a body the agent edited, a new review or a new yes on the doors issue shows at once.
    Returns the body as it now is."""
    body = pr.get("body") or ""
    if not record.get("tree"):
        return body
    base, head = record["base"], record["pr_head"]
    found = marks.from_git(ws.git_dir, base, head, settings)
    found.proofs = record.get("proofs")
    found.named = preflight.named_features(body)
    found.fix_proof = record.get("fix_proof")
    found.evidence_posted = bool((record.get("evidence") or {}).get("commit"))
    found.author_judged = judge_new_feature_rows(ws, pr, base, head, settings)
    if "review_skipped" in record:
        found.review_skipped = record["review_skipped"]
    found.reviews = review.current(reviews, head, base) if record.get("ok") else None
    found.review_round = review_round(ws, pr) if found.reviews else None
    if found.one_way_rows:
        found.doors = marks.door_requests(ws.gh, ws.repo, settings, ws.git_dir, base, head)
    habits = preflight.habits_from(ws.show(base, "PREFLIGHT.md"))
    new_body = marks.rewrite_body(body, habits, marks.compute(found), marks.hints(found))
    if new_body != body:
        ws.gh.update_pr(ws.repo, pr["number"], body=new_body)
        pr["body"] = new_body
    return new_body


def sign_off_items(record: Dict[str, Any], reviews: List[Dict[str, Any]], body: str, extra: Optional[List[Tuple[str, str, str]]] = None) -> List[Tuple[str, str, str]]:
    """(kind, text, note) for every sign-off line: skipped and waived marks read from the PR body as it is now (so
    the box follows every edit), and the owner-only files and to-do items of the checked commit. Every line stays the
    Owner's to clear; a skip that an approving trusted reviewer agreed with only carries a note saying so."""
    agreed = review.skip_agreement(reviews, record.get("pr_head", ""), record.get("base"))
    habits = record.get("habits") or [name for name, _ in preflight.HABITS]
    fixed = [tuple(i) for i in record.get("sign_off", []) if i[0] not in ("skip", "waiver")]
    items = []
    for kind, text in preflight.sign_off_items(body, habits, [], []) + fixed:
        tools = agreed.get(preflight.norm(text.split(": skipped:", 1)[0])) if kind == "skip" else None
        items.append((kind, text, "reviewer agrees (%s)" % ", ".join(sorted(set(tools))) if tools else ""))
    items += [(kind, text, note) for kind, text, note in extra or []]
    return items + changed_after_check(record, body)


def changed_after_check(record: Dict[str, Any], body: str) -> List[Tuple[str, str, str]]:
    """The box follows the body, so a judgment skip the full check saw stays on it when the line is later edited to
    "applied" or deleted."""
    now = preflight.parse_marks(body)
    items = []
    for text in record.get("checked_skips") or []:
        mark = now.get(preflight.norm(text.split(": ", 1)[0]))
        if not mark or mark[0] not in ("skipped", "waived"):
            items.append(("skip", text, "changed after the full check"))
    return items


def to_fix_state(ws: Workspace, pr: Dict[str, Any], record: Dict[str, Any], reviews: List[Dict[str, Any]], settings: Settings,
                 comments: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The To fix list as it is now: items, the Owner's ticks, the round and whether the loop has stopped. comments are
    the PR's comments when the caller fetched them a moment ago."""
    gh, number = ws.gh, pr["number"]
    owner = settings.role_login("owner")
    if comments is None:
        comments = pr_comments(ws, number)
    round_number = review_round(ws, pr)
    limit = tofix.rounds_limit(settings)
    items = tofix.collect(record, reviews, comments, gh.reviews(ws.repo, number), owner, settings.role_login("agent"),
                          [] if record.get("review_skipped") else earlier_reviews(
                              ws, pr, record.get("base", ""), comments, settings.role_login("agent")),
                          tofix.spare_reason(pr["head_sha"], tidy_head(ws, pr), round_number, limit,
                                             github.same_login(pr.get("author", ""), settings.role_login("agent"))))
    existing = gh.find_comment(ws.repo, number, tofix.MARKER, gh.login)
    ticks = tofix.owner_ticks(gh.comment_revisions(ws.repo, existing["id"]), owner) if existing and existing["author"] == gh.login else {}
    stopped = round_number >= limit and bool(tofix.open_for_agent(items, ticks))
    return {"items": items, "ticks": ticks, "round": round_number, "limit": limit, "stopped": stopped,
            "override": tofix.owner_override(comments, owner, head_seen(ws, pr)),
            "last_answer": tofix.last_answer_at(comments, settings.role_login("agent")),
            "answers": tofix.agent_answers(comments, settings.role_login("agent"))}


def override_line(head: str) -> str:
    return "Override peer review for head %s (also comment `owner-override: <reason>`)" % head[:10]


def review_extra(pr: Dict[str, Any], record: Dict[str, Any], reviews: List[Dict[str, Any]], settings: Settings,
                 fix: Dict[str, Any]) -> List[tuple]:
    """Sign-off lines from peer review that never hold the merge by themselves: a note when no review ran (skip-review), a
    note when the Runner re-tested a reviewer tool, and, while the review gate blocks a passing head, the Owner's override line for that head."""
    items: List[tuple] = []
    if record.get("review_skipped"):
        items.append(("info", review.skipped_sign_off_line(record["review_skipped"]), ""))
    for done in review.current(reviews, pr["head_sha"], record.get("base")):
        if done.get("retest"):
            items.append(("info", done["retest"], ""))
    if record.get("ok"):
        pending = review.unfinished_review(reviews, pr, record, settings)
        if pending:
            items.append(("info", pending, ""))
            return items
        problem = review.merge_problem(reviews, pr["head_sha"], settings, owner_files_in(record), record.get("base"),
                                       tofix.blockers_cleared(fix["items"], fix["ticks"]), bool(record.get("review_skipped")))
        if problem:
            items.append(("override", override_line(pr["head_sha"]), "peer review blocks: %s" % problem))
    return items


def sign_off_ticks(gh: github.GitHub, repo: str, number: int, owner: str) -> Dict[str, bool]:
    comment = gh.find_comment(repo, number, preflight.SIGN_OFF_MARKER, gh.login)
    return preflight.owner_ticks(gh.comment_revisions(repo, comment["id"]), owner) if comment else {}


def review_batches(ws: Workspace, number: int) -> Dict[str, List[Dict[str, Any]]]:
    state = ws.load_state()
    stored = {**state.get("question_reviews", {}), **state.get("reviews", {})}
    return {key: batch for key, batch in stored.items() if key.startswith("%d:" % number) and batch}


def earlier_reviews(ws: Workspace, pr: Dict[str, Any], base: str,
                    comments: Optional[List[Dict[str, Any]]] = None, agent: str = "") -> List[Dict[str, Any]]:
    """The stored reviews of the last other head (or target tip) of this PR the Runner reviewed, skipping heads stored
    with no review, so failed checks in a row still carry the items."""
    current = review_key(pr, base)
    found = [done for key, done in review_batches(ws, pr["number"]).items() if key != current]
    latest = max(reversed(found), key=lambda batch: max(r.get("at", 0) for r in batch), default=[])
    return verify_replies(latest, comments or [], agent)


def tidy_head(ws: Workspace, pr: Dict[str, Any]) -> str:
    """The head of this PR's tidy-up round: the first head whose finished review had only notes ("" before one)."""
    return ws.load_state().get("tidy", {}).get(str(pr["number"]), "")


def review_round(ws: Workspace, pr: Dict[str, Any]) -> int:
    """The round of this head: its last entry in the rounds list (a same-head re-review after answers adds one)."""
    heads = ws.load_state().get("rounds", {}).get(str(pr["number"]), [])
    mine = [i for i, entry in enumerate(heads) if entry.split("#", 1)[0] == pr["head_sha"]]
    return mine[-1] + 1 if mine else max(1, len(heads))


def mark_questions_published(ws: Workspace, pr: Dict[str, Any], reviews: List[Dict[str, Any]],
                             comments: Optional[List[Dict[str, Any]]] = None) -> None:
    """Recover a lost acknowledgment only from the Gatekeeper's original list for this exact batch."""
    unpublished = [r for r in reviews if r.get("questions") and not r.get("asked_at")]
    if not unpublished:
        return
    published = time.time()
    if comments is not None:
        questions = {key for r in unpublished for key, text in review_findings(r).items() if text.startswith("question: ")}
        for comment in comments:
            body = comment.get("body") or ""
            if (comment.get("author") != ws.gh.login or comment.get("edited") or comment.get("tampered")
                    or not body.startswith(tofix.MARKER) or not tofix.is_for_head(body, pr["head_sha"])):
                continue
            if questions == {i["id"] for i in map(tofix.parse_line, body.splitlines()) if i and i["tag"] == "question"}:
                published = comment["created_at"]
                break
        else:
            return
    for result in unpublished:
        result["asked_at"] = published
    key = review_key(pr, unpublished[0]["base"])
    ws.update_state(lambda saved: save_reviews(saved, key, reviews))


def post_to_fix(ws: Workspace, pr: Dict[str, Any], state: Dict[str, Any], reviews: List[Dict[str, Any]]) -> None:
    body = tofix.render(state["items"], state["ticks"], pr["head_sha"], state["round"], state["limit"], state["stopped"])
    ws.gh.upsert_comment(ws.repo, pr["number"], tofix.MARKER, body)
    mark_questions_published(ws, pr, reviews)


def count_round(state: Dict[str, Any], pr: Dict[str, Any], entry: str = "", seen: Optional[float] = None) -> None:
    """A new head is a round; so is a new review of the same head after the agent's answers (entry head#answers).
    For a new head, also keep when the Runner first saw it (`seen`), which an Owner override reason must follow."""
    entry = entry or pr["head_sha"]

    heads = state.setdefault("rounds", {}).setdefault(str(pr["number"]), [])
    if entry not in heads:
        heads.append(entry)
    if seen is not None:
        state.setdefault("head_seen", {}).setdefault(str(pr["number"]), {}).setdefault(pr["head_sha"], seen)


def head_seen(ws: Workspace, pr: Dict[str, Any]) -> float:
    """When the Runner first saw this PR head (0 for a head checked before the time was kept)."""
    return float(ws.load_state().get("head_seen", {}).get(str(pr["number"]), {}).get(pr["head_sha"], 0.0))


def owner_files_in(record: Dict[str, Any]) -> List[str]:
    return [text for kind, text in (tuple(i) for i in record.get("sign_off", [])) if kind == "owner-file"]


def allowed_authors(settings: Settings, gh: github.GitHub) -> List[str]:
    names = [settings.role_login("owner"), settings.role_login("agent"), gh.login]
    return [n for n in names if n]


def owner_approved(gh: github.GitHub, repo: str, pr: Dict[str, Any], owner: str) -> bool:
    latest: Optional[Dict[str, Any]] = None
    for item in gh.reviews(repo, pr["number"]):
        if item["user"] == owner and item["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest = item
    return bool(latest and latest["state"] == "APPROVED" and latest["commit_id"] == pr["head_sha"])


def sign_off_waiting(gh: github.GitHub, repo: str, pr: Dict[str, Any], record: Dict[str, Any], owner: str, approved: bool,
                     reviews: Optional[List[Dict[str, Any]]] = None, extra: Optional[List[tuple]] = None) -> List[str]:
    items = sign_off_items(record, reviews or [], pr.get("body") or "", extra)
    comment = gh.find_comment(repo, pr["number"], preflight.SIGN_OFF_MARKER, gh.login)
    ticks: Dict[str, bool] = {}
    if comment:
        ticks = preflight.owner_ticks(gh.comment_revisions(repo, comment["id"]), owner)
    return preflight.cleared(items, ticks, approved)


def post_comments(gh: github.GitHub, repo: str, pr: Dict[str, Any], record: Dict[str, Any], ws: Optional["Workspace"] = None) -> None:
    stamp = "\n" + proofs.result_stamp(record)
    gh.upsert_comment(repo, pr["number"], STATUS_MARKER, render_status(record) + stamp)
    if ws is not None and record.get("proofs"):
        gh.upsert_comment(repo, pr["number"], EVIDENCE_MARKER, render_evidence(ws, record) + stamp)
    elif not record.get("proofs") and gh.find_comment(repo, pr["number"], EVIDENCE_MARKER, gh.login):
        gh.upsert_comment(repo, pr["number"], EVIDENCE_MARKER, no_evidence(pr["head_sha"]))


def no_evidence(head: str) -> str:
    """The evidence comment once a later full check ran no feature proofs, so proof of an older head never stands."""
    return "%s\n### Feature proof evidence\n\nNo feature proofs ran on head `%s`. Earlier evidence was for an older head.\n" % (EVIDENCE_MARKER, head[:10])


def post_sign_off(gh: github.GitHub, repo: str, pr: Dict[str, Any], record: Dict[str, Any], owner: str,
                  reviews: Optional[List[Dict[str, Any]]] = None, extra: Optional[List[tuple]] = None, *,
                  review_round: Optional[int] = None, results: str = "") -> None:
    """Post or refresh the sign-off box, and start the PR body with a link to it (on the body as it is now, so an edit
    made during the check is kept). Only the Owner's own ticks are kept; any other tick is cleared again."""
    items = sign_off_items(record, reviews or [], pr.get("body") or "", extra)
    comment = gh.find_comment(repo, pr["number"], preflight.SIGN_OFF_MARKER, gh.login)
    keep: Dict[str, bool] = {}
    if comment:
        keep = preflight.owner_ticks(gh.comment_revisions(repo, comment["id"]), owner)
    not_ready = "" if "sign_off" in record else check_failed_early(record)
    box = gh.upsert_comment(repo, pr["number"], preflight.SIGN_OFF_MARKER, preflight.render_sign_off(items, keep, not_ready, review_round))
    latest = gh.get_pr(repo, pr["number"])
    current = latest.get("body") or ""
    body = preflight.with_sign_off_link(current, preflight.sign_off_url(repo, pr["number"], box))
    if results:
        if latest["head_sha"] != record["pr_head"] or latest.get("base_sha") != record["base"]:
            results = "Runner results pending."
        body = proofs.with_runner_results(body, results)
    if body != current:
        gh.update_pr(repo, pr["number"], body=body)
    pr["body"] = body


def needs_update(record: Dict[str, Any]) -> bool:
    """The full check stopped because the PR does not merge onto main: the author must merge main in, nothing else failed."""
    return [r.get("name") for r in record.get("results") or [] if not r.get("ok")] == ["merge"]


def check_failed_early(record: Dict[str, Any]) -> str:
    """Why the full check stopped before it listed owner-only files and to-do items (a merge conflict, say)."""
    for result in record.get("results") or []:
        if not result.get("ok"):
            return "%s: %s" % (result.get("name"), "; ".join(result.get("lines") or []) or "failed")
    return "the full check has not run on this commit"


def auto_merge_status(ws: Workspace, settings: Settings) -> Dict[str, Any]:
    """Only the Owner's, the Agent's and the Gatekeeper's issue and comments count: on a public repo anyone can open a
    `kit: door requests` issue or post a `kit door used` line."""
    owner = settings.role_login("owner")
    authors = allowed_authors(settings, ws.gh)
    issue = ws.gh.find_issue(ws.repo, doors.ISSUE_TITLE, authors)
    slips = automation.door_slips(ws.gh.list_comments(ws.repo, issue), owner, authors) if issue else []
    try:
        with open(os.path.join(ws.host.state_dir(), "audit.json")) as handle:
            audit = json.load(handle)
        audit = audit if ws.repo in audit.get("repos", {}) else None
    except (OSError, ValueError):
        audit = None
    return automation.auto_merge_status(settings, ws.load_state(), audit, slips, automation.todo_count(ws.show(ws.tip(), "kit-todo")))


def merge(ws: Workspace, number: int, settings: Optional[Settings] = None, record: Optional[Dict[str, Any]] = None,
          auto: Optional[Dict[str, Any]] = None) -> str:
    """kit merge: put exactly the certified tree on the target, as a fast-forward push. Raises KitError when it refuses."""
    gh = ws.gh
    ws.fetch()
    pr = gh.get_pr(ws.repo, number)
    base = ws.tip()
    if settings is None:
        settings = ws.settings_at(base)
    owner = settings.role_login("owner")
    if pr["state"] != "open" or pr["base"] != ws.target or pr["author"] not in allowed_authors(settings, gh):
        raise errors.KitError("PR #%d is no longer open from an allowed author on %s" % (number, ws.target))
    if not owner:
        raise errors.KitError("kit-settings has no `role owner github=<login>` row; nobody can approve merges")
    record = record or ws.load_state().get("verdicts", {}).get(review_key(pr, base))
    if record and record["base"] != base:
        raise errors.KitError("%s moved, so the runner rebuilds PR #%d next poll" % (ws.target, number))
    if not record or not record.get("ok") or record["pr_head"] != pr["head_sha"]:
        raise errors.KitError("PR #%d has no passing full check on the current %s (%s) and head; the runner checks it next poll"
                              % (number, ws.target, base[:10]))
    comments = pr_comments(ws, number) if record.get("review_skipped") else None
    record = with_review_request(ws, pr, record, settings, comments)
    approved = owner_approved(gh, ws.repo, pr, owner)
    reviews = reviews_for(ws, pr, base)
    release_pin = not approved and rollout.permits(ws, settings, pr, record, reviews)
    if not approved and not release_pin:
        if not (auto and auto.get("on")):
            raise errors.KitError("PR #%d waits for the Owner's approval on head %s" % (number, pr["head_sha"][:10]))
        if owner_files_in(record):
            raise errors.KitError("PR #%d changes owner-only files; those never auto-merge, so it waits for the Owner" % number)
        if not review.counting(reviews, pr["head_sha"], base):
            raise errors.KitError("PR #%d has neither the Owner's approval nor an approving review from a trusted reviewer; "
                                  "auto-merge never merges an unreviewed change" % number)
    pending = review.unfinished_review(reviews, pr, record, settings)
    if pending:
        raise errors.KitError("PR #%d: %s" % (number, pending))
    fix = to_fix_state(ws, pr, record, reviews, settings, comments)
    overridden = ""
    problem = review.merge_problem(reviews, pr["head_sha"], settings, owner_files_in(record), base,
                                   tofix.blockers_cleared(fix["items"], fix["ticks"]), bool(record.get("review_skipped")))
    if problem:
        ticked = sign_off_ticks(gh, ws.repo, number, owner).get(override_line(pr["head_sha"]))
        if not (ticked and fix["override"]):
            raise errors.KitError("PR #%d: peer review: %s (the Owner can tick the override line in the sign-off box and comment "
                                  "`owner-override: <reason>`)" % (number, problem))
        overridden = fix["override"]
    blocking = tofix.merge_blockers(fix["items"], fix["ticks"])
    if blocking:
        raise errors.KitError("PR #%d: the To fix list still blocks the merge: %s" % (number, "; ".join(blocking)))
    if release_pin and (tofix.open_for_agent(fix["items"], fix["ticks"]) or problem or
                        any(kind in ("todo", "waiver") for kind, _, _ in sign_off_items(record, reviews, pr["body"]))):
        raise errors.KitError("release pin needs separate Owner sign-off")
    waiting = sign_off_waiting(gh, ws.repo, pr, record, owner, approved or release_pin, reviews,
                               tofix.loop_sign_off(fix) + review_extra(pr, record, reviews, settings, fix))
    if waiting:
        raise errors.KitError("PR #%d: the sign-off box still waits on the Owner for: %s" % (number, "; ".join(waiting)))
    tree = record["tree"]
    ok, reason, cert = certs.verify_tree(ws.git_dir, tree, ws.host_keys(base), ws.target)
    if not ok:
        raise errors.KitError("kit merge refuses PR #%d: %s" % (number, reason))
    if cert["base"] != base or cert["pr_head"] != pr["head_sha"]:
        raise errors.KitError("kit merge refuses PR #%d: the certificate is for base %s and head %s; %s moved, so the runner rebuilds"
                              % (number, cert["base"][:10], cert["pr_head"][:10], ws.target))
    commit = cert["candidate_commit"]
    actual_tree = gitutil.out(["rev-parse", commit + "^{tree}"], cwd=ws.git_dir)
    parents = gitutil.out(["rev-list", "--parents", "-n", "1", commit], cwd=ws.git_dir).split()[1:]
    if actual_tree != tree or parents != [base, pr["head_sha"]]:
        raise errors.KitError("kit merge refuses PR #%d: the merge commit does not match the certified tree and parents" % number)
    found = secretguard.scan_range(ws.git_dir, base, commit)
    if found:
        raise errors.KitError("kit merge refuses PR #%d (hard block, not approvable):\n%s" % (number, secretguard.report(found)))
    if release_pin:
        rollout.require(all(r["ok"] for r in advisory_readiness(ws, settings, base)), "reviewer readiness failed")
        from kit import audit
        audit.verify_release(release_pin, settings, ws.host, gh)
        rollout.require(rollout.current_approval(ws, settings, pr) == release_pin, "release authorization changed")
        latest = gh.get_pr(ws.repo, number)
        rollout.require(latest["state"] == "open" and latest["head_sha"] == pr["head_sha"]
                        and latest["base"] == ws.target, "pin changed during verification")
    if any(r.get("request") for r in reviews):
        latest_comments = pr_comments(ws, number)
        if any(stale_evidence(r, latest_comments, settings.role_login("agent")) for r in reviews):
            raise errors.KitError("PR #%d: the evidence behind a review changed. Reassess before merging." % number)
    ws.push("%s:refs/heads/%s" % (commit, ws.target))
    if isinstance(gh, github.FakeGitHub):
        gh.close_pr(ws.repo, number, merged=True)
    ws.update_state(lambda state: automation.record_merge(state, pr, record, auto=not approved))
    learned = lessons.from_merge(fix["items"], number, time.time()) if not github.same_login(pr.get("author", ""), gh.login) else []
    if learned:
        ws.update_state(lambda state: lessons.keep(state, learned))
    if overridden:
        ws.update_state(lambda state: automation.record_event(state, "owner-override", commit))
        gh.add_comment(ws.repo, number, "Merged as %s with the Owner's peer review override (%s). Reason: %s. It counts against "
                       "auto-merge and shows in `kit stats`." % (commit[:10], problem, overridden))
    return commit


def sweep(ws: Workspace, settings: Settings) -> List[str]:
    """Use the same Git-before-state lock order as merge, including when a revert needs a worktree."""
    with ws.git_lock():
        return ws.update_state(lambda state: auto_revert(ws, settings, state))


def auto_revert(ws: Workspace, settings: Settings, state: Dict[str, Any]) -> List[str]:
    """Every commit on the target's first-parent line since the kit landed needs a pass certificate. Returns actions taken."""
    gh = ws.gh
    tip = ws.tip()
    start = pinchain.first_kit_commit(ws.git_dir, tip)
    if not start:
        return []
    keys = ws.host_keys(tip)
    owner = settings.role_login("owner")
    actions = []
    state.setdefault("reverted", [])
    state.setdefault("reported", [])
    commits = gitutil.out(["rev-list", "--first-parent", "--reverse", "%s..%s" % (start, tip)], cwd=ws.git_dir).split()
    for commit in commits:
        if commit in state["reverted"] or commit in state["reported"]:
            continue
        tree = gitutil.out(["rev-parse", commit + "^{tree}"], cwd=ws.git_dir)
        ok, reason, _ = certs.verify_tree(ws.git_dir, tree, keys, ws.target)
        if ok:
            continue
        message = gitutil.out(["log", "-1", "--format=%B", commit], cwd=ws.git_dir)
        if pinchain.OVERRIDE.search(message) and owner and gh.push_actor(ws.repo, commit) == owner:
            gh.open_issue(ws.repo, "owner-override commit on %s: %s" % (ws.target, commit[:10]),
                          "Commit %s was pushed straight to %s by the Owner with an `owner-override:` line. It is reported, not "
                          "reverted, and counts against auto-merge.\n\n%s" % (commit, ws.target, secretguard.scrub(message)))
            state["reported"].append(commit)
            automation.record_event(state, "owner-override", commit)
            actions.append("reported %s" % commit[:10])
            continue
        branch = "kit/revert-%s" % commit[:12]
        if gh.find_pr(ws.repo, branch) is None:
            open_revert_pr(ws, commit, branch, reason)
        state["reverted"].append(commit)
        automation.record_event(state, "revert", commit)
        actions.append("revert PR for %s" % commit[:10])
    return actions


def open_revert_pr(ws: Workspace, commit: str, branch: str, reason: str) -> int:
    with ws.worktree("revert", ws.tip()) as wt:
        parents = gitutil.out(["rev-list", "--parents", "-n", "1", commit], cwd=wt).split()[1:]
        args = ["revert", "--no-edit"] + (["-m", "1"] if len(parents) > 1 else []) + [commit]
        gitutil.run(args, cwd=wt)
        session = prcmd.session_line(generated_in=wt)
        gitutil.run(["push", "-q", "origin", "HEAD:refs/heads/%s" % branch], cwd=wt, env=ws.gh.git_env())
    habits = preflight.habits_from(ws.show(ws.tip(), "PREFLIGHT.md"))
    decided = preflight.kit_made(habits, "automatic revert opened by the Gatekeeper")
    body = ("Commit %s is on %s without a pass certificate (%s). This PR reverts it. The Owner decides whether to merge.\n\n%s\n\n%s\n"
            % (commit, ws.target, reason, session, preflight.template(habits, decided)))
    return prcmd.open_or_update(ws.gh, ws.repo, branch, ws.target, "Revert uncertified commit %s" % commit[:10], body, habits)[0]


def flaky_report(settings: Settings, history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every proof with its runs, retries and whether it is required now or flagged flaky."""
    out = []
    lim = proofs.limits(settings)
    for proof in proofs.all_proofs(settings):
        st = proofs.stats(history, proof.name)
        out.append(dict(st, feature=proof.name, required=proofs.is_required(proof, history, settings),
                        flagged=st["retried"] > 0 and st["retry_rate"] >= lim["max_retry"]))
    return out


def publish_status(ws: Workspace, data: Dict[str, Any]) -> None:
    """Live status goes to refs/kit/status (only the Gatekeeper writes it), never to the target branch."""
    blob = gitutil.run(["hash-object", "-w", "--stdin"], cwd=ws.git_dir, input_text=json.dumps(data, indent=1, sort_keys=True)).stdout.strip()
    tree = gitutil.run(["mktree"], cwd=ws.git_dir, input_text="100644 blob %s\tstatus.json\n" % blob).stdout.strip()
    commit = gitutil.out(["commit-tree", tree, "-m", "kit status"], cwd=ws.git_dir)
    with ws.git_lock():
        gitutil.run(["update-ref", STATUS_REF, commit], cwd=ws.git_dir)
        gitutil.run(["push", "-q", "-f", "origin", "%s:%s" % (STATUS_REF, STATUS_REF)], cwd=ws.git_dir, env=ws.gh.git_env(), check=False)


def kit_argv() -> Tuple[List[str], Dict[str, str]]:
    """How to start this same kit again in a child process: its kit.pyz, else the kit package it was loaded from."""
    pyz = running_pyz()
    if pyz:
        return [sys.executable, pyz], dict(os.environ)
    package_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return [sys.executable, "-m", "kit"], dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in (package_root, os.environ.get("PYTHONPATH")) if p))


def last_json_line(text: str) -> Optional[Dict[str, Any]]:
    for line in reversed(text.splitlines()):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


def poll_argv(repo: str, merge_ready: bool, only_pr: Optional[int] = None) -> List[str]:
    return (["runner", "poll", "--repo", repo, "--judged"] + ([] if only_pr is None else ["--pr", str(only_pr)])
            + ([] if merge_ready else ["--no-merge"]))


def hand_over(judge: str, repo: str, merge_ready: bool, only_pr: Optional[int]) -> Dict[str, Any]:
    """Run this repo's poll with the pinned kit as a child, so `--all` goes on to the next repo afterwards."""
    proc = subprocess.run([sys.executable, judge] + poll_argv(repo, merge_ready, only_pr), stdout=subprocess.PIPE, text=True,
                          env=dict(os.environ, **{HANDED_OVER: "1"}))
    sys.stdout.write("".join(line for line in proc.stdout.splitlines(True) if not line.startswith("{")))
    summary = last_json_line(proc.stdout) or {"repo": repo, "error": "the pinned kit's poll printed no summary"}
    if proc.returncode:
        summary.setdefault("error", "the pinned kit's poll exited with %d" % proc.returncode)
    summary["judge"] = judge
    return summary


def check_prs_at_once(repo: str, numbers: List[int], merge_ready: bool, at_once: int) -> List[Dict[str, Any]]:
    """Check each PR in its own child process (`runner poll --pr N --judged`), at most at_once at a time, in the
    order given. Returns each child's summary in the order of numbers."""
    base_argv, env = kit_argv()
    waiting = list(numbers)
    running: Dict[int, Tuple[subprocess.Popen, Any]] = {}
    results: Dict[int, Dict[str, Any]] = {}
    while waiting or running:
        while waiting and len(running) < at_once:
            number = waiting.pop(0)
            out = tempfile.TemporaryFile(mode="w+")
            running[number] = (subprocess.Popen(base_argv + poll_argv(repo, merge_ready, number), stdout=out, env=env), out)
        for number, (proc, out) in list(running.items()):
            if proc.poll() is None:
                continue
            out.seek(0)
            text = out.read()
            out.close()
            sys.stdout.write("".join(line for line in text.splitlines(True) if not line.startswith("{")))
            found = last_json_line(text)
            del running[number]
            if found is None or proc.returncode:
                found = dict(found or {}, error="the check of PR #%d exited with %d" % (number, proc.returncode))
            results[number] = found
        if running:
            time.sleep(0.2)
    return [results[n] for n in numbers]


PR_LISTS = ("checked", "merged", "waiting", "prs", "left_for_next_host")


def poll(repo: str, host: hostmod.Host, gh: Optional[github.GitHub] = None, judged: bool = False, merge_ready: bool = True,
         only_pr: Optional[int] = None) -> Dict[str, Any]:
    gh = gh or github.for_role("gatekeeper", host.github())
    ws = Workspace(repo, gh, host)
    ws.fetch()
    if not judged:
        judge = resolve_judge(ws)
        if judge:
            sys.stdout.flush()
            return hand_over(judge, repo, merge_ready, only_pr)
    if only_pr is not None:
        return check_pr(ws, host, only_pr, merge_ready)
    tip = ws.tip()
    settings = ws.settings_at(tip)
    me = host.name()
    summary: Dict[str, Any] = {"repo": repo, "kit_version": VERSION, "tip": tip, "host": me, "checked": [], "merged": [], "actions": []}
    with ws.git_lock():
        registry = hosts.register(ws.git_dir, me, sys.platform, env=gh.git_env())
    if not hosts.may_take_jobs(registry, me):
        if registry.get("active") == me and registry.get("state") == "draining":
            with ws.git_lock():
                hosts.finish_drain(ws.git_dir, me, env=gh.git_env())
            summary["actions"].append("handed over to %s" % registry.get("draining_to"))
        summary["standby"] = True
        ws.fetch_published_status()
        return summary
    summary["actions"] = sweep(ws, settings)
    readiness = advisory_readiness(ws, settings, tip)
    if readiness:
        summary["reviewer_readiness"] = readiness
    try:
        summary["release_tags"] = release_tags(ws, settings, tip)
    except errors.KitError as exc:
        summary["release_tags"] = [{"error": str(exc)}]
    plan = None
    if settings.option("release-source"):
        try:
            with job_lock(ws, "release-pin") as mine:
                plan = rollout.published(gh, settings, host, repo) if mine else None
                if plan:
                    summary["release_pin"] = rollout.pin(ws, settings, plan, readiness)
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and plan:
                summary["release_publication"] = "waiting for " + plan.tag
            else:
                summary["release_pin"] = {"error": "GitHub download failed (%d)" % exc.code}
        except (OSError, errors.KitError) as exc:
            summary["release_pin"] = {"error": secretguard.scrub(str(exc))[:250]}
    auto = auto_merge_status(ws, settings)
    summary["auto_merge"] = auto["on"]
    at_once = queues.slots("heavy", host)
    summary["at_once"] = at_once
    numbers = [p["number"] for p in open_prs(ws, settings)]
    for number, child in zip(numbers, check_prs_at_once(repo, numbers, merge_ready, at_once)):
        for name in PR_LISTS:
            if child.get(name):
                summary.setdefault(name, []).extend(child[name])
        if child.get("error"):
            summary.setdefault("errors", []).append(child["error"])
            if plan:
                summary.setdefault("failed_children", []).append(number)
    if plan:
        try:
            rollout.report(ws, plan, settings, summary)
        except (OSError, errors.KitError) as exc:
            summary.setdefault("errors", []).append({"error": secretguard.scrub(str(exc))[:250]})
    with ws.git_lock():
        registry, _ = hosts.load(ws.git_dir, env=gh.git_env())
        drained = registry.get("active") == me and registry.get("state") == "draining" and hosts.finish_drain(ws.git_dir, me, env=gh.git_env())
    if drained:
        summary["actions"].append("handed over to %s" % registry.get("draining_to"))
    publish_status(ws, {"repo": repo, "updated": time.time(), "kit_version": VERSION, "tip": ws.tip(),
                        "last_poll": summary, "proof_history": ws.proof_history(), "flaky": flaky_report(settings, ws.proof_history()),
                        "stats": automation.stats(ws.load_state()), "auto_merge": auto,
                        "todos": automation.todo_count(ws.show(ws.tip(), "kit-todo"))})
    return summary


def open_prs(ws: Workspace, settings: Settings) -> List[Dict[str, Any]]:
    authors = allowed_authors(settings, ws.gh)
    prs = [p for p in ws.gh.list_open_prs(ws.repo) if p["author"] in authors and p.get("base", ws.target) == ws.target]
    prs.sort(key=lambda p: (PRIORITY_LABEL not in p.get("labels", []), str(p.get("created_at"))))
    return prs


def active_host(ws: Workspace) -> bool:
    with ws.git_lock():
        registry, _ = hosts.load(ws.git_dir, env=ws.gh.git_env())
    return hosts.may_take_jobs(registry, ws.host.name())


def try_merge(ws: Workspace, number: int, settings: Settings, record: Dict[str, Any], summary: Dict[str, Any]) -> None:
    """Both jobs hold the PR lock through the merge and proof recording."""
    with ws.git_lock():
        if not active_host(ws):
            summary.setdefault("waiting", []).append({"pr": number, "why": "this Runner is draining or on standby"})
            return
        try:
            merge(ws, number, settings, record, auto_merge_status(ws, settings))
        except errors.KitError as exc:
            summary.setdefault("waiting", []).append({"pr": number, "why": str(exc)})
            return
    ws.record_proofs(record)
    summary["merged"].append(number)


def merge_ready(ws: Workspace) -> Dict[str, Any]:
    summary: Dict[str, Any] = {"repo": ws.repo, "merged": []}
    if not active_host(ws):
        summary["standby"] = True
        return summary
    base = ws.tip()
    settings = ws.settings_at(base)
    for pr in open_prs(ws, settings):
        number = pr["number"]
        with pr_lock(ws, number) as mine:
            if not mine:
                continue
            if ws.tip() != base:
                break
            record = ws.load_state().get("verdicts", {}).get(review_key(pr, base))
            if record and record.get("ok"):
                try_merge(ws, number, settings, record, summary)
                if summary["merged"]:
                    break
    return summary


def check_pr(ws: Workspace, host: hostmod.Host, number: int, merge_ready: bool) -> Dict[str, Any]:
    """One PR's turn in a poll (run in its own process): full check once per head and target tip, peer review, marks,
    To fix list, sign-off box, then merge when it is ready. If another PR merged meanwhile, the target moved, so the
    merge refuses and the next poll checks it again on the new tip."""
    gh, repo = ws.gh, ws.repo
    summary: Dict[str, Any] = {"repo": repo, "pr": number, "checked": [], "merged": []}
    if not active_host(ws):
        summary["left_for_next_host"] = [number]
        return summary
    with pr_lock(ws, number) as mine:
        if not mine:
            return summary
        ws.fetch()
        base = ws.tip()
        settings = ws.settings_at(base)
        pr = next((p for p in open_prs(ws, settings) if p["number"] == number), None)
        if pr is None:
            return summary
        key = review_key(pr, base)
        record = ws.load_state().get("verdicts", {}).get(key)
        if record is None:
            seen = time.time()
            same_user = host.row("runner").get("mode") == "same-user"
            record = supervise(ws, pr, base, settings, None if same_user else host.users().get("runner"))
            def save_initial_check(state: Dict[str, Any]) -> None:
                state.setdefault("verdicts", {})[key] = record
                count_round(state, pr, seen=seen)
            ws.update_state(save_initial_check)
            post_comments(gh, repo, pr, record, ws)
            checked = {"pr": number, "ok": record["ok"]}
            if needs_update(record):
                checked["needs_update"] = True
            summary["checked"].append(checked)
        reviews: List[Dict[str, Any]] = []
        comments = pr_comments(ws, number) if record.get("review_skipped") else None
        record = with_review_request(ws, pr, record, settings, comments)
        if record.get("ok") and review.reviewers(settings) and record.get("review_skipped"):
            gh.upsert_comment(repo, number, review.MARKER, review.render_skipped(record["review_skipped"]))
        elif record.get("ok") and review.reviewers(settings):
            runner_fn, isolated = reviewer_setup(host, gh)
            reviews = peer_review(ws, pr, record, settings, runner_fn, isolated)
        current = current_review_target(ws, pr, base, summary)
        if not current:
            return summary
        if reviews:
            publish_review(ws, pr, reviews)
        pr["body"] = current.get("body") or ""
        if not record.get("review_skipped") or comments is None:
            comments = pr_comments(ws, number)
        refresh_marks(ws, pr, record, reviews, settings)
        fix = to_fix_state(ws, pr, record, reviews, settings, comments)
        post_to_fix(ws, pr, fix, reviews)
        post_sign_off(gh, repo, pr, record, settings.role_login("owner"), reviews,
                      tofix.loop_sign_off(fix) + review_extra(pr, record, reviews, settings, fix),
                      results=proofs.runner_results(repo, gh.login, number, record, comments) or "No Runner results are available for this revision.",
                      review_round=fix["round"] if review.reviewers(settings) and not record.get("review_skipped") else None)
        summary["prs"] = [pr_view(pr, record, reviews)]
        if record.get("ok") and merge_ready:
            try_merge(ws, number, settings, record, summary)
    return summary


def pr_view(pr: Dict[str, Any], record: Dict[str, Any], reviews: List[Dict[str, Any]]) -> Dict[str, Any]:
    """One PR's line in the dashboard's repo view."""
    return {"pr": pr["number"], "title": pr.get("title", ""), "ok": bool(record.get("ok")), "certificate": record.get("certificate", ""),
            "failing": [r["name"] for r in record.get("results", []) if not r.get("ok") and not r.get("advisory")],
            "needs_update": needs_update(record),
            "flaky": [p["feature"] for p in record.get("proofs") or [] if p.get("retried") and p.get("ok")],
            "sign_off": [text + (" (%s)" % note if note else "") for _, text, note in sign_off_items(record, reviews, pr.get("body") or "")],
            "reviews": ["%s: %s" % (r["tool"], r.get("verdict") or "none") for r in review.current(reviews, pr["head_sha"], record.get("base"))]}
