"""The Gatekeeper side: the runner's poll loop, the supervisor that runs the full check, kit merge and auto-revert.

Who judges: the kit.pyz named by kit.lock on the target branch's current tip, checked against its checksum. The
checker, supervisor, signer and kit-settings all come from that pinned kit and the target branch, never from the PR.
"""
import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from kit import VERSION, automation, certs, hosts, checks, errors, generate, github, gitutil, host as hostmod, lockfile, preflight, proofs, queues, review, runas, secretguard, doors
from kit.settings import Settings, load_text

STATUS_MARKER = "<!-- kit:status -->"
OVERRIDE = re.compile(r"^owner-override:\s*\S", re.M)
PRIORITY_LABEL = "kit:priority"
STATUS_REF = "refs/kit/status"


def slug(repo: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", repo)


def running_pyz() -> Optional[str]:
    path = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    return path if path.endswith(".pyz") and os.path.isfile(path) else None


class Workspace:
    """The gatekeeper user's own clone of one repo, with a worktree per candidate."""

    def __init__(self, repo: str, gh: github.GitHub, host: hostmod.Host, target: str = "main"):
        self.repo = repo
        self.gh = gh
        self.host = host
        self.target = target
        self.root = os.path.join(host.state_dir(), slug(repo))
        self.git_dir = os.path.join(self.root, "repo")
        os.makedirs(self.root, exist_ok=True)
        os.chmod(self.root, 0o700)
        if not os.path.isdir(os.path.join(self.git_dir, ".git")):
            gitutil.run(["clone", "-q", "--no-checkout", gh.clone_url(repo), self.git_dir], env=gh.git_env())
        gitutil.run(["config", "user.name", "kit-gatekeeper"], cwd=self.git_dir)
        gitutil.run(["config", "user.email", "kit-gatekeeper@localhost"], cwd=self.git_dir)

    def fetch(self) -> None:
        gitutil.run(["fetch", "-q", "--prune", "--no-tags", "origin", "+refs/heads/*:refs/remotes/origin/*",
                     "+refs/pull/*/head:refs/kit-pull/*"], cwd=self.git_dir, env=self.gh.git_env(), check=False)
        gitutil.run(["fetch", "-q", "--no-tags", "origin", "+refs/heads/*:refs/remotes/origin/*"], cwd=self.git_dir, env=self.gh.git_env())
        certs.fetch(self.git_dir, "origin", env=self.gh.git_env())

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
        if os.path.exists(path):
            gitutil.run(["worktree", "remove", "--force", path], cwd=self.git_dir, check=False)
            shutil.rmtree(path, ignore_errors=True)
        gitutil.run(["worktree", "prune"], cwd=self.git_dir, check=False)
        gitutil.run(["worktree", "add", "-q", "--detach", path, commit], cwd=self.git_dir)
        try:
            yield path
        finally:
            gitutil.run(["worktree", "remove", "--force", path], cwd=self.git_dir, check=False)
            shutil.rmtree(path, ignore_errors=True)

    def push(self, refspec: str) -> None:
        gitutil.run(["push", "-q", "origin", refspec], cwd=self.git_dir, env=self.gh.git_env())


@contextlib.contextmanager
def pr_lock(ws: Workspace, number: int):
    """Stops the same PR running twice on this host."""
    with open(ws.state_path("pr-%d.lock" % number), "a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def pinned_kit(git_dir: str, tip: str, state_dir: str, where: str) -> Tuple[Dict[str, str], bytes]:
    """kit.lock on tip and the kit.pyz it pins (from tip, else the host's release cache), checksum-checked; where names
    the repo and branch in errors."""
    lock = lockfile.parse(gitutil.show(tip, "kit.lock", cwd=git_dir))
    if not lock.get("checksum"):
        raise errors.KitError("%s has no kit.lock with a checksum; nothing can judge it yet" % where)
    data = gitutil.show_bytes(tip, "kit.pyz", cwd=git_dir)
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


def judge_path(lock: Dict[str, str], data: bytes, state_dir: str) -> Optional[str]:
    """None when the running kit is the pinned one; else the pinned kit's path in the host's judges cache."""
    if running_checksum() == lock["checksum"]:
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
        handle, temporary = tempfile.mkstemp(dir=folder, suffix=".tmp")
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    return path


def resolve_judge(ws: Workspace) -> Optional[str]:
    """None when this kit is the judge; else the path of the pinned kit.pyz to hand over to."""
    lock, data = pinned_kit(ws.git_dir, ws.tip(), ws.host.state_dir(), "%s %s" % (ws.repo, ws.target))
    return judge_path(lock, data, ws.host.state_dir())


def pinned_for_repo(host: hostmod.Host, row) -> Optional[Tuple[Dict[str, str], bytes]]:
    """kit.lock and the kit it pins on one host repo's target branch, from the state clone the poll keeps fetched (no
    network); None before the first poll."""
    target = row.opts.get("target", "main")
    repo_dir = os.path.join(host.state_dir(), slug(row.name), "repo")
    tip = gitutil.rev("refs/remotes/origin/%s" % target, cwd=repo_dir) if os.path.isdir(repo_dir) else None
    return pinned_kit(repo_dir, tip, host.state_dir(), "%s %s" % (row.name, target)) if tip else None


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


SHA256_CHECK = "python3 -c 'import hashlib,sys; sys.exit(hashlib.sha256(open(sys.argv[1],\"rb\").read()).hexdigest() != sys.argv[2])'"


def install_command(lock: Dict[str, str], installed: str) -> str:
    """What an admin runs to put the pinned kit at the launcher's path: download into a fresh private folder (mktemp -d,
    so no other user can swap the file between the check and the install), check the checksum, install, check again."""
    version = shlex.quote(lock.get("version", "?"))
    source = lock.get("source", "").rstrip("/")
    sha = shlex.quote(lock["checksum"].split(":", 1)[1])
    github_release = re.match(r"https://github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/releases/download$", source)
    if github_release:
        fetch = "gh release download %s -R %s -p kit.pyz -D \"$d\"" % (version, shlex.quote(github_release.group(1)))
    elif re.match(r"https?://", source):
        fetch = "curl -fsSL %s -o \"$d/kit.pyz\"" % shlex.quote("%s/%s/kit.pyz" % (source, lock.get("version", "?")))
    else:
        fetch = "cp %s \"$d/kit.pyz\"" % shlex.quote(os.path.join(source or "<release folder>", lock.get("version", "?"), "kit.pyz"))
    target = shlex.quote(installed)
    steps = ["d=$(mktemp -d)", "trap 'rm -rf \"$d\"' EXIT", fetch, "%s \"$d/kit.pyz\" %s" % (SHA256_CHECK, sha),
             "sudo install -m 755 \"$d/kit.pyz\" %s" % target, "%s %s %s" % (SHA256_CHECK, target, sha), "echo installed"]
    return "(%s)" % " && ".join(steps)


def launcher_warnings(host: hostmod.Host, installed: str) -> List[str]:
    """The installed launcher only starts jobs, which hand over to each repo's pinned kit, so an old one is a warning.
    Jobs never replace it: it is root-owned, and a job that could write it could get root."""
    if not os.path.isfile(installed):
        return []
    try:
        with open(installed, "rb") as handle:
            mine = lockfile.checksum(handle.read())
    except OSError:
        return []
    out = []
    for row in host.repos():
        repo_dir = os.path.join(host.state_dir(), slug(row.name), "repo")
        if os.path.isdir(repo_dir) and not os.access(repo_dir, os.R_OK | os.X_OK):
            out.append("cannot read %s's state clone (%s) as this user; run `kit host check` as the gatekeeper user to compare "
                       "the launcher with its pinned kit" % (row.name, repo_dir))
            continue
        try:
            pinned = pinned_for_repo(host, row)
        except errors.KitError as exc:
            out.append("the kit %s pins cannot be run: %s" % (row.name, exc))
            continue
        except OSError:
            continue
        if pinned and pinned[0]["checksum"] != mine:
            out.append("%s is not %s, the kit %s pins. Jobs and the dashboard hand over to the pinned kit, so nothing is stale; "
                       "to update the launcher too, an admin runs:\n  %s"
                       % (installed, pinned[0].get("version", "?"), row.name, install_command(pinned[0], installed)))
    return out


def run_pinned(ws: Workspace, argv: List[str]) -> Optional[int]:
    """Scheduled jobs run with the kit main pins, as the poll does: None when that is this kit (the pinned kit, run by a
    hand-over, finds its own checksum pinned, so it never hands over again); else the exit code of argv run by the pinned
    kit. A pinned kit.pyz that fails its checksum refuses."""
    lock, data = pinned_kit(ws.git_dir, ws.tip(), ws.host.state_dir(), "%s %s" % (ws.repo, ws.target))
    judge = judge_path(lock, data, ws.host.state_dir())
    if not judge:
        return None
    print("%s: kit %s hands over to %s, the kit %s pins" % (ws.repo, VERSION, lock.get("version", "?"), ws.target), flush=True)
    return subprocess.run([sys.executable, judge] + argv).returncode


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
    gitutil.run(["update-ref", ref, candidate.commit], cwd=ws.git_dir)
    gitutil.run(["bundle", "create", "-q", path, ref], cwd=ws.git_dir)
    os.chmod(path, 0o644)
    return folder, path


def run_level_as_runner(ws: Workspace, wt: str, candidate: Candidate, settings: Settings, runner_user: Optional[str], label: str,
                        body: str, level: str, publish=None, touched: Optional[Dict[str, str]] = None
                        ) -> Tuple[List[Any], List[Dict[str, Any]], Dict[str, Any]]:
    """Run a check level on a candidate as the runner user, in the heavy queue. Returns (results, proof results, evidence);
    publish(evidence folder, proof results) keeps the evidence before the folder goes. touched (a PR's touched features)
    limits the proofs to those; None runs every one (nightly, release run)."""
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
        results, proof_results, evidence = run_level_as_runner(
            ws, wt, candidate, settings, runner_user, "full check %s#%d" % (ws.repo, pr["number"]), pr.get("body") or "",
            "full-check", lambda drop, found: publish_evidence(ws, pr["number"], drop, found),
            proofs.touched_features(ws.show(gitutil.out(["merge-base", base, candidate.pr_head], cwd=ws.git_dir), "kit-settings"),
                                    ws.show(candidate.pr_head, "kit-settings"),
                                    gitutil.changed_paths(base, candidate.pr_head, cwd=ws.git_dir)))
        record["proofs"] = proof_results
        record["evidence"] = evidence
        tree_now = gitutil.out(["rev-parse", candidate.commit + "^{tree}"], cwd=ws.git_dir)
        ok = checks.verdict(results) and tree_now == candidate.tree
        changed = set(gitutil.changed_paths(base, candidate.pr_head, cwd=ws.git_dir))
        habits = preflight.habits_from(ws.show(base, "PREFLIGHT.md"))
        todo_new = new_todo_items(ws, base, candidate.commit)
        record.update(ok=ok, tree=candidate.tree, candidate_commit=candidate.commit, generated=candidate.generated,
                      results=[r.to_dict() for r in results], seconds=round(time.time() - started, 1),
                      sign_off=preflight.sign_off_items(pr.get("body") or "", habits, checks.owner_files_changed(changed), todo_new))
        if ok:
            lock = lockfile.parse(ws.show(base, "kit.lock"))
            data = certs.new(ws.repo, ws.target, base, pr["number"], candidate.pr_head, candidate.commit, candidate.tree,
                             VERSION, lock.get("checksum", ""), [r.name for r in results], host=ws.host.name())
            ref = certs.sign_and_store(ws.git_dir, ws.host.signing_key(), data)
            ws.push("+%s:%s" % (ref, ref))
            record["certificate"] = ref
    return record


EVIDENCE_MARKER = "<!-- kit:evidence -->"


def publish_evidence(ws: Workspace, number: int, drop: str, results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Copy the proofs' evidence (scrubbed, capped) into a commit on refs/kit/evidence/pr-<n> and push it, so the PR
    comment can show pictures by URL. Returns {commit, files}; nothing when there is no proof. A failed copy or push
    returns {error} instead of raising: the verdict still stands, the comment says the evidence was not published."""
    if not results:
        return {}
    dest = tempfile.mkdtemp(prefix="kit-evidence-")
    try:
        files = proofs.collect(drop, dest)
        with open(os.path.join(dest, "summary.json"), "w", encoding="utf-8") as handle:
            json.dump({"pr": number, "results": results}, handle, indent=1)
        index = os.path.join(dest + ".index")
        env = {"GIT_INDEX_FILE": index}
        gitutil.run(["--work-tree", dest, "add", "-A", "."], cwd=ws.git_dir, env=env)
        tree = gitutil.out(["write-tree"], cwd=ws.git_dir, env=env)
        commit = gitutil.out(["commit-tree", tree, "-m", "evidence for PR #%d" % number], cwd=ws.git_dir,
                             env={"GIT_AUTHOR_NAME": "kit-gatekeeper", "GIT_AUTHOR_EMAIL": "kit-gatekeeper@localhost",
                                  "GIT_COMMITTER_NAME": "kit-gatekeeper", "GIT_COMMITTER_EMAIL": "kit-gatekeeper@localhost"})
        ref = "refs/kit/evidence/pr-%d" % number
        gitutil.run(["update-ref", ref, commit], cwd=ws.git_dir)
        ws.push("+%s:%s" % (ref, ref))
        return {"commit": commit, "ref": ref, "files": files}
    except (errors.KitError, OSError) as exc:
        return {"error": "evidence not published: %s" % secretguard.scrub(str(exc))[:300]}
    finally:
        shutil.rmtree(dest, ignore_errors=True)
        if os.path.exists(dest + ".index"):
            os.unlink(dest + ".index")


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
    return ws.load_state().get("reviews", {}).get(review_key(pr, base), [])


def reviewer_setup(host: hostmod.Host, gh: github.GitHub) -> Tuple[review.ToolRunner, bool]:
    """(how to start a reviewer tool, whether its reviews may count). `runner mode=same-user` never counts, except
    against the fake GitHub of the kit's own tests (KIT_GITHUB_FAKE), which can never merge anything real."""
    same_user = host.row("runner").get("mode") == "same-user"
    isolated = not same_user or isinstance(gh, github.FakeGitHub)
    return review.host_runner(None if same_user else host.users().get("reviewer")), isolated


def rules_text(ws: Workspace, base: str) -> str:
    from kit import rules
    lines = ["# Hard rules (kit-settings on the target)", ""]
    settings = ws.settings_at(base)
    for row in settings.rows:
        if row.kind in rules.RULE_KINDS or row.kind in ("door", "no-skip"):
            lines.append("- %s %s %s" % (row.kind, " ".join(row.args), " ".join("%s=%s" % kv for kv in sorted(row.opts.items()))))
    return "\n".join(lines) + "\n\n# Preflight habits\n\n" + (ws.show(base, "PREFLIGHT.md") or "(none)\n")


def peer_review(ws: Workspace, pr: Dict[str, Any], record: Dict[str, Any], settings: Settings,
                tool_runner: review.ToolRunner, isolated: bool = True) -> List[Dict[str, Any]]:
    """Run every reviewer row on a PR that passed its full check (once per PR head and target tip) and keep the
    results in state, saved after each row. One row that hangs or crashes records a problem; the rest still run."""
    rows = review.reviewers(settings)
    if not rows or not record.get("ok"):
        return []
    base = record["base"]
    key = review_key(pr, base)
    done = reviews_for(ws, pr, base)
    if done and len(done) >= len(rows):
        return done
    results = list(done)
    finished = {r.get("tool") for r in results}
    packet = runas.shared_dir("kit-review-")
    try:
        diff = gitutil.run(["diff", "%s...%s" % (base, pr["head_sha"])], cwd=ws.git_dir).stdout
        evidence = render_evidence(ws, record) if record.get("proofs") else "No feature proofs ran.\n"
        review.write_packet(packet, diff, rules_text(ws, base), evidence, pr.get("body") or "")
        tested = review.load_tested(ws.host.state_dir())
        for row in rows:
            if row.name in finished:
                continue
            results.append(review.safe_review(row, pr, packet, tool_runner, tested, isolated, base))
            ws.update_state(lambda state: state.setdefault("reviews", {}).__setitem__(key, list(results)))
    finally:
        shutil.rmtree(packet, ignore_errors=True)
    ws.gh.upsert_comment(ws.repo, pr["number"], review.MARKER, review.render(results, pr["head_sha"]))
    return results


def sign_off_items(record: Dict[str, Any], reviews: List[Dict[str, Any]]) -> List[Tuple[str, str, str]]:
    """(kind, text, note) for every sign-off line. Every line stays the Owner's to clear; a skip that an approving
    trusted reviewer agreed with only carries a note saying so."""
    agreed = review.skip_agreement(reviews, record.get("pr_head", ""), record.get("base"))
    items = []
    for kind, text in (tuple(i) for i in record.get("sign_off", [])):
        tools = agreed.get(preflight.norm(text.split(": skipped:", 1)[0])) if kind == "skip" else None
        items.append((kind, text, "reviewer agrees (%s)" % ", ".join(sorted(set(tools))) if tools else ""))
    return items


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
                     reviews: Optional[List[Dict[str, Any]]] = None) -> List[str]:
    items = sign_off_items(record, reviews or [])
    comment = gh.find_comment(repo, pr["number"], preflight.SIGN_OFF_MARKER, gh.login)
    ticks: Dict[str, bool] = {}
    if comment:
        ticks = preflight.owner_ticks(gh.comment_revisions(repo, comment["id"]), owner)
    return preflight.cleared(items, ticks, approved)


def post_comments(gh: github.GitHub, repo: str, pr: Dict[str, Any], record: Dict[str, Any], owner: str,
                  ws: Optional["Workspace"] = None) -> None:
    gh.upsert_comment(repo, pr["number"], STATUS_MARKER, render_status(record))
    if ws is not None and record.get("proofs"):
        gh.upsert_comment(repo, pr["number"], EVIDENCE_MARKER, render_evidence(ws, record))
    post_sign_off(gh, repo, pr, record, owner)


def post_sign_off(gh: github.GitHub, repo: str, pr: Dict[str, Any], record: Dict[str, Any], owner: str,
                  reviews: Optional[List[Dict[str, Any]]] = None) -> None:
    """Post or refresh the sign-off box. Only the Owner's own ticks are kept; any other tick is cleared again."""
    items = sign_off_items(record, reviews or [])
    comment = gh.find_comment(repo, pr["number"], preflight.SIGN_OFF_MARKER, gh.login)
    keep: Dict[str, bool] = {}
    if comment:
        keep = preflight.owner_ticks(gh.comment_revisions(repo, comment["id"]), owner)
    gh.upsert_comment(repo, pr["number"], preflight.SIGN_OFF_MARKER, preflight.render_sign_off(items, keep))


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


def merge(ws: Workspace, number: int, settings: Settings, record: Optional[Dict[str, Any]] = None,
          auto: Optional[Dict[str, Any]] = None) -> str:
    """kit merge: put exactly the certified tree on the target, as a fast-forward push. Raises KitError when it refuses."""
    gh = ws.gh
    ws.fetch()
    pr = gh.get_pr(ws.repo, number)
    base = ws.tip()
    owner = settings.role_login("owner")
    if not owner:
        raise errors.KitError("kit-settings has no `role owner github=<login>` row; nobody can approve merges")
    record = record or ws.load_state().get("verdicts", {}).get("%d:%s:%s" % (number, base, pr["head_sha"]))
    if not record or not record.get("ok"):
        raise errors.KitError("PR #%d has no passing full check on the current %s (%s) and head; the runner checks it next poll"
                              % (number, ws.target, base[:10]))
    approved = owner_approved(gh, ws.repo, pr, owner)
    reviews = reviews_for(ws, pr, base)
    if not approved:
        if not (auto and auto.get("on")):
            raise errors.KitError("PR #%d waits for the Owner's approval on head %s" % (number, pr["head_sha"][:10]))
        if owner_files_in(record):
            raise errors.KitError("PR #%d changes owner-only files; those never auto-merge, so it waits for the Owner" % number)
        if not review.counting(reviews, pr["head_sha"], base):
            raise errors.KitError("PR #%d has neither the Owner's approval nor an approving review from a trusted reviewer; "
                                  "auto-merge never merges an unreviewed change" % number)
    problem = review.merge_problem(reviews, pr["head_sha"], settings, owner_files_in(record), base)
    if problem:
        raise errors.KitError("PR #%d: peer review: %s" % (number, problem))
    waiting = sign_off_waiting(gh, ws.repo, pr, record, owner, approved, reviews)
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
    ws.push("%s:refs/heads/%s" % (commit, ws.target))
    if isinstance(gh, github.FakeGitHub):
        gh.close_pr(ws.repo, number, merged=True)
    ws.update_state(lambda state: automation.record_merge(state, pr, record, auto=not approved))
    return commit


def baseline(ws: Workspace, tip: str) -> Optional[str]:
    """The commit where kit.lock first landed on the target's first-parent line; history before it predates the kit."""
    found = gitutil.out(["log", "--first-parent", "--format=%H", "--diff-filter=A", tip, "--", "kit.lock"], cwd=ws.git_dir).split()
    return found[-1] if found else None


def auto_revert(ws: Workspace, settings: Settings, state: Dict[str, Any]) -> List[str]:
    """Every commit on the target's first-parent line since the kit landed needs a pass certificate. Returns actions taken."""
    gh = ws.gh
    tip = ws.tip()
    start = baseline(ws, tip)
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
        if OVERRIDE.search(message) and owner and gh.push_actor(ws.repo, commit) == owner:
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
        gitutil.run(["push", "-q", "origin", "HEAD:refs/heads/%s" % branch], cwd=wt, env=ws.gh.git_env())
    habits = preflight.habits_from(ws.show(ws.tip(), "PREFLIGHT.md"))
    decided = {preflight.norm(h): ("skipped", "automatic revert opened by the Gatekeeper") for h in habits}
    decided[preflight.norm("Script the chore")] = ("applied", "")
    body = ("Commit %s is on %s without a pass certificate (%s). This PR reverts it. The Owner decides whether to merge.\n\n%s\n"
            % (commit, ws.target, reason, preflight.template(habits, decided)))
    return ws.gh.create_pr(ws.repo, branch, ws.target, "Revert uncertified commit %s" % commit[:10], body)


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
    gitutil.run(["update-ref", STATUS_REF, commit], cwd=ws.git_dir)
    gitutil.run(["push", "-q", "-f", "origin", "%s:%s" % (STATUS_REF, STATUS_REF)], cwd=ws.git_dir, env=ws.gh.git_env(), check=False)


def poll(repo: str, host: hostmod.Host, gh: Optional[github.GitHub] = None, judged: bool = False, merge_ready: bool = True,
         tool_runner: Optional[review.ToolRunner] = None) -> Dict[str, Any]:
    gh = gh or github.for_role("gatekeeper", host.github())
    ws = Workspace(repo, gh, host)
    ws.fetch()
    if not judged:
        judge = resolve_judge(ws)
        if judge:
            argv = [sys.executable, judge, "runner", "poll", "--repo", repo, "--judged"] + ([] if merge_ready else ["--no-merge"])
            sys.stdout.flush()
            os.execv(sys.executable, argv)
    tip = ws.tip()
    settings = ws.settings_at(tip)
    owner = settings.role_login("owner")
    me = host.name()
    summary: Dict[str, Any] = {"repo": repo, "kit_version": VERSION, "tip": tip, "host": me, "checked": [], "merged": [], "actions": []}
    registry = hosts.register(ws.git_dir, me, sys.platform, env=gh.git_env())
    if not hosts.may_take_jobs(registry, me):
        if registry.get("active") == me and registry.get("state") == "draining":
            hosts.finish_drain(ws.git_dir, me, env=gh.git_env())
            summary["actions"].append("handed over to %s" % registry.get("draining_to"))
        summary["standby"] = True
        return summary
    summary["actions"] = ws.update_state(lambda state: auto_revert(ws, settings, state))
    auto = auto_merge_status(ws, settings)
    summary["auto_merge"] = auto["on"]
    authors = allowed_authors(settings, gh)
    prs = [p for p in gh.list_open_prs(repo) if p["author"] in authors and p.get("base", ws.target) == ws.target]
    prs.sort(key=lambda p: (PRIORITY_LABEL not in p.get("labels", []), str(p.get("created_at"))))
    for pr in prs:
        registry, _ = hosts.load(ws.git_dir, env=gh.git_env())
        if not hosts.may_take_jobs(registry, me):
            summary.setdefault("left_for_next_host", []).append(pr["number"])
            continue
        with pr_lock(ws, pr["number"]) as mine:
            if not mine:
                continue
            ws.fetch()
            base = ws.tip()
            key = "%d:%s:%s" % (pr["number"], base, pr["head_sha"])
            record = ws.load_state().get("verdicts", {}).get(key)
            if record is None:
                same_user = host.row("runner").get("mode") == "same-user"
                record = supervise(ws, pr, base, settings, None if same_user else host.users().get("runner"))
                fresh = record  # supervise() takes minutes: patch only this verdict into the state as it is now
                ws.update_state(lambda state: state.setdefault("verdicts", {}).__setitem__(key, fresh))
                post_comments(gh, repo, pr, record, owner, ws)
                summary["checked"].append({"pr": pr["number"], "ok": record["ok"]})
            reviews: List[Dict[str, Any]] = []
            if record.get("ok") and review.reviewers(settings):
                runner_fn, isolated = reviewer_setup(host, gh)
                reviews = peer_review(ws, pr, record, settings, tool_runner or runner_fn, isolated)
            post_sign_off(gh, repo, pr, record, owner, reviews)
            summary.setdefault("prs", []).append(pr_view(pr, record, reviews))
            if record.get("ok") and merge_ready:
                try:
                    merge(ws, pr["number"], settings, record, auto)
                    ws.record_proofs(record)
                    summary["merged"].append(pr["number"])
                except errors.KitError as exc:
                    summary.setdefault("waiting", []).append({"pr": pr["number"], "why": str(exc)})
    registry, _ = hosts.load(ws.git_dir, env=gh.git_env())
    if registry.get("active") == me and registry.get("state") == "draining":
        if hosts.finish_drain(ws.git_dir, me, env=gh.git_env()):
            summary["actions"].append("handed over to %s" % registry.get("draining_to"))
    publish_status(ws, {"repo": repo, "updated": time.time(), "kit_version": VERSION, "tip": ws.tip(),
                        "last_poll": summary, "proof_history": ws.proof_history(), "flaky": flaky_report(settings, ws.proof_history()),
                        "stats": automation.stats(ws.load_state()), "auto_merge": auto,
                        "todos": automation.todo_count(ws.show(ws.tip(), "kit-todo"))})
    return summary


def pr_view(pr: Dict[str, Any], record: Dict[str, Any], reviews: List[Dict[str, Any]]) -> Dict[str, Any]:
    """One PR's line in the dashboard's repo view."""
    return {"pr": pr["number"], "title": pr.get("title", ""), "ok": bool(record.get("ok")), "certificate": record.get("certificate", ""),
            "failing": [r["name"] for r in record.get("results", []) if not r.get("ok") and not r.get("advisory")],
            "flaky": [p["feature"] for p in record.get("proofs") or [] if p.get("retried") and p.get("ok")],
            "sign_off": [text + (" (%s)" % note if note else "") for _, text, note in sign_off_items(record, reviews)],
            "reviews": ["%s: %s" % (r["tool"], r.get("verdict") or "none") for r in review.current(reviews, pr["head_sha"], record.get("base"))]}
