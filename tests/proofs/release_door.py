"""Feature proof "release-door": in a scratch repo with a fake GitHub, the Agent asks for a release through
`kit door release-tag`, the Gatekeeper creates release-N only after the Owner's yes, and a second run on the same yes
makes no second tag. Writes release-door.log to KIT_EVIDENCE_DIR (or the folder given as the one argument)."""
import os
import re
import shutil
import subprocess
import sys
import tempfile

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(TESTS)
sys.path.insert(0, TESTS)

from harness import Sandbox, git
from kit import doors, preflight

DOOR = 'door  release-tag  one-way  run="python3 scripts/release_tag.py"  msg="tags main as the next release-N; kit.pyz is published from it"\n'
SMOKE = "import unittest\n\n\nclass Smoke(unittest.TestCase):\n    def test_runs(self):\n        self.assertTrue(True)\n"


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def scratch_files():
    files = {"tests/test_smoke.py": SMOKE, ".gitignore": read(os.path.join(ROOT, ".gitignore"))}
    for path in ("scripts/release_tag.py", "scripts/build_pyz.py", "tests/run_tests.py"):
        files[path] = read(os.path.join(ROOT, path))
    source = os.path.join(ROOT, "src", "kit")
    for name in sorted(os.listdir(source)):
        if name.endswith(".py") and name != "_version.py":
            files["src/kit/" + name] = read(os.path.join(source, name))
    return files


class Proof:
    def __init__(self, log_path):
        self.log = open(log_path, "w")
        self.failures = []

    def say(self, text):
        self.log.write(text.rstrip() + "\n")
        self.log.flush()

    def expect(self, ok, what):
        self.say(("PASS " if ok else "FAIL ") + what)
        if not ok:
            self.failures.append(what)


def tags(sb):
    return git(["for-each-ref", "--format=%(refname:strip=2) %(objectname)", "refs/tags/"], sb.base).splitlines()


def issue_comments(sb):
    gh = sb.fake("x")
    return gh.list_comments("org/app", gh.find_issue("org/app", doors.ISSUE_TITLE, ["agent", "owner"]))


def python39_shim(folder):
    """release_tag.py runs the tests on Python 3.9; a Runner host may have no 3.9, so the proof brings a python3.9 that
    passes the version probe and runs the scratch repo's smoke test on this interpreter."""
    path = os.path.join(folder, "python3.9")
    with open(path, "w") as handle:
        handle.write('#!/bin/sh\ncase "$2" in *version_info*) exit 0;; esac\nexec "%s" "$@"\n' % sys.executable)
    os.chmod(path, 0o755)
    os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")


def run(evidence):
    os.makedirs(evidence, exist_ok=True)
    proof = Proof(os.path.join(evidence, "release-door.log"))
    shim = tempfile.mkdtemp(prefix="kit-py39-")
    python39_shim(shim)
    proof.say("python3.9 for release_tag.py: a shim that runs %s" % sys.executable)
    sb = Sandbox(extra_settings=DOOR, extra_files=scratch_files())
    try:
        marks = []
        for habit, _ in preflight.HABITS:
            marks += ["--mark", "%s: applied" % habit]
        sb.branch("release")
        tip = sb.main_tip()
        proof.say("scratch repo org/app, main at %s; existing tags: %s" % (tip[:12], tags(sb) or "none"))

        def show(command, proc):
            output = (proc.stdout + proc.stderr).strip().splitlines()[-6:]
            proof.say("\n".join(["$ " + command] + output + ["(exit %d)" % proc.returncode]))
            return proc

        def door():
            return show("kit door release-tag --mark ... (every habit)", sb.kit_run(["door", "release-tag"] + marks, sb.agent, "agent", check=False))

        def script_directly():
            proc = subprocess.run([sys.executable, "scripts/release_tag.py"], cwd=sb.agent, env=sb.env("agent"),
                                  capture_output=True, text=True, timeout=300)
            return show("python3 scripts/release_tag.py   (straight, not through the door)", proc)

        def gatekeeper(step):
            summary = sb.poll()
            proof.say("Gatekeeper poll (%s): %s" % (step, summary.get("release_tags", summary.get("error"))))
            return summary.get("release_tags") or []

        proc = door()
        proof.expect(proc.returncode == 3, "kit door release-tag asks for the Owner's yes and runs nothing (exit 3)")
        rid = re.search(r"Door request `(\w+)`: release-tag", "\n".join(c["body"] for c in issue_comments(sb))).group(1)
        proof.say("door request %s posted in \"%s\"" % (rid, doors.ISSUE_TITLE))

        script_directly()
        answered = gatekeeper("tag request without a yes")
        proof.expect(tags(sb) == [] and answered and not answered[0]["created"],
                     "a tag request without the Owner's yes is refused and no tag exists")

        gh = sb.fake("owner")
        gh.add_comment("org/app", gh.find_issue("org/app", doors.ISSUE_TITLE, ["agent", "owner"]), "kit door yes " + rid)
        proof.say("Owner: kit door yes %s" % rid)
        proc = door()
        proof.expect(proc.returncode == 0 and "tag: release-1" in proc.stdout, "after the yes the door runs release_tag.py: tests, two identical builds, tag request")
        answered = gatekeeper("after the yes")
        proof.expect(tags(sb) == ["release-1 %s" % tip], "the Gatekeeper created release-1 at main's tip")
        proof.expect(len(answered) == 1 and answered[0]["created"], "exactly one tag request was honoured")

        proc = door()
        proof.expect(proc.returncode == 3, "a second kit door release-tag on the same yes waits for a new yes")
        script_directly()
        answered = gatekeeper("second request on the same yes")
        proof.expect(tags(sb) == ["release-1 %s" % tip] and answered and not answered[0]["created"],
                     "a second tag request on the same yes is refused; still only release-1")
        results = [c["body"].splitlines()[1] for c in issue_comments(sb) if "kit:tag-result" in c["body"]]
        proof.say("Gatekeeper comments in the issue:\n  " + "\n  ".join(results))
    finally:
        if not os.environ.get("KIT_KEEP_SANDBOX"):
            sb.cleanup()
        shutil.rmtree(shim, ignore_errors=True)
    proof.say("RESULT: %s" % ("feature works" if not proof.failures else "FAILED: " + "; ".join(proof.failures)))
    proof.log.close()
    return proof.failures


if __name__ == "__main__":
    folder = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("KIT_EVIDENCE_DIR", ".kit/evidence/release-door")
    sys.exit(1 if run(folder) else 0)
