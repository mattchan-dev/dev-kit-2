#!/usr/bin/env python3
"""Ask the Gatekeeper to tag the target branch's tip as the next release-N. Run only through `kit door release-tag`.

Refuses unless HEAD is the upstream target's tip and the tag is new; runs the tests on Python 3.9 (in parallel, in the
heavy queue); builds kit.pyz twice and refuses if the two builds differ. Then posts a tag request in the "kit: door
requests" issue. The Gatekeeper creates the tag after the Owner's yes (the Agent cannot write tags). Prints the tag, the
commit and kit.pyz's sha256.
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(ROOT, "src"))

from kit import doors, errors, github, gitutil, prcmd, queues
from kit.settings import load_text


def refuse(message: str) -> None:
    raise errors.KitError("release_tag: " + message)


def target_tip(upstream: str, settings) -> str:
    branch = (settings.targets() or ["main"])[0]
    gitutil.run(["fetch", "-q", "--no-tags", upstream, "+refs/heads/%s:refs/remotes/%s/%s" % (branch, upstream, branch)], cwd=ROOT)
    head, tip = gitutil.rev("HEAD", cwd=ROOT), gitutil.rev("refs/remotes/%s/%s" % (upstream, branch), cwd=ROOT)
    if head != tip:
        refuse("HEAD %s is not the tip of %s/%s (%s); check out that tip first" % (head[:12], upstream, branch, (tip or "?")[:12]))
    if gitutil.out(["status", "--porcelain"], cwd=ROOT):
        refuse("the working tree has uncommitted changes")
    return head


def next_tag(upstream: str) -> str:
    listing = gitutil.out(["ls-remote", "--tags", "--refs", upstream, "release-*"], cwd=ROOT)
    tags = [line.split("refs/tags/", 1)[1] for line in listing.splitlines() if "refs/tags/" in line]
    numbers = doors.release_numbers(tags)
    tag = "release-%d" % ((numbers[-1] if numbers else 0) + 1)
    if tag in tags:
        refuse("%s already exists" % tag)
    return tag


def python39() -> str:
    for candidate in ("python3.9", "python3", "/usr/bin/python3"):
        found = shutil.which(candidate)
        if found and subprocess.run([found, "-c", "import sys; sys.exit(sys.version_info[:2] != (3, 9))"]).returncode == 0:
            return found
    refuse("no Python 3.9 found (python3.9, python3, /usr/bin/python3); install it with `uv python install 3.9`")
    return ""


def run_tests(root: str = ROOT) -> None:
    """Every test of the checkout at root, in the heavy queue, so the dashboard shows the run and it takes its turn with
    full checks. Tests run in parallel; a tag from before tests/run_tests.py existed runs them one at a time."""
    folder = os.path.join(root, "tests")
    parallel = os.path.exists(os.path.join(folder, "run_tests.py"))
    command = [python39()] + (["run_tests.py"] if parallel else ["-m", "unittest", "discover", "-s", "."])
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", KIT_CPUS=str(queues.cpus_per_heavy_slot()))
    env.pop("KIT_PICK_FILE", None)
    print("tests: running in the heavy queue", flush=True)
    result = queues.run("heavy", command, check="release tests", cwd=folder, env=env)
    lines = result.output.strip().splitlines()
    if result.code != 0:
        refuse("the tests failed on Python 3.9:\n" + "\n".join(lines[-20:]))
    print("tests: passed on Python 3.9" + (" (%s)" % lines[-1] if parallel and lines else ""))


def build_twice(tag: str) -> str:
    """Both builds use the Python 3.9 the tests ran on, so the published kit.pyz comes from the release interpreter."""
    python = python39()
    sums = []
    with tempfile.TemporaryDirectory(prefix="kit-release-") as folder:
        for name in ("a", "b"):
            out = subprocess.run([python, os.path.join(ROOT, "scripts", "build_pyz.py"), "--version", tag,
                                  "--out", os.path.join(folder, name, "kit.pyz")], capture_output=True, text=True, check=True)
            sums.append(out.stdout.strip())
    if sums[0] != sums[1]:
        refuse("two builds of kit.pyz differ (%s, %s); the build is not reproducible" % tuple(sums))
    return sums[0]


def post_request(settings, tag: str, commit: str, checksum: str) -> int:
    gh = github.for_role("agent")
    repo = prcmd.detect_repo(ROOT, settings)
    authors = [a for a in (settings.role_login("owner"), settings.role_login("agent"), gh.login) if a]
    issue = gh.find_issue(repo, doors.ISSUE_TITLE, authors)
    if issue is None:
        refuse("no \"%s\" issue; run this through `kit door %s`" % (doors.ISSUE_TITLE, doors.RELEASE_DOOR))
    gh.add_comment(repo, issue, doors.tag_request_text(tag, commit, checksum))
    return issue


def main() -> int:
    try:
        prepare = sys.argv[1:] == ["--prepare"]
        if sys.argv[1:] and not prepare:
            refuse("takes no arguments")
        upstream = prcmd.upstream_remote(ROOT)
        with open(os.path.join(ROOT, "kit-settings"), encoding="utf-8") as handle:
            settings = load_text(handle.read())
        commit = target_tip(upstream, settings)
        tag = next_tag(upstream)
        if prepare:
            from kit import certs, rollout
            certs.fetch(ROOT, upstream)
            rollout.certified(ROOT, prcmd.detect_repo(ROOT, settings), commit)
        run_tests()
        checksum = build_twice(tag)
        if prepare:
            target_tip(upstream, settings)
            if tag != next_tag(upstream):
                refuse("the next tag changed while testing")
            print(rollout.request(ROOT, settings, github.for_role("agent"), tag, commit, checksum))
            return 0
        issue = post_request(settings, tag, commit, checksum)
    except (errors.KitError, subprocess.CalledProcessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("tag: %s\ncommit: %s\nkit.pyz: %s" % (tag, commit, checksum))
    print("Tag request posted in issue #%d; the Gatekeeper creates %s on its next poll." % (issue, tag))
    return 0


if __name__ == "__main__":
    sys.exit(main())
