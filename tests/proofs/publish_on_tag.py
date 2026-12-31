"""Feature proof "publish on tag": in a scratch repo with a fake GitHub, the Owner says yes at the release door, the
Gatekeeper creates release-1, and the kit release workflow's script publishes kit.pyz and kit.pyz.sha256 whose sha256
is the one in the approved tag request. The script runs from this repo, not from the tag, as the workflow runs it
from the default branch, so a tag made before the script existed publishes too. A rerun replaces nothing; a hand-made
tag is refused on push, refused from a run anyone else starts by hand, and published from a run the Owner starts by
hand. Writes publish-on-tag.log to KIT_EVIDENCE_DIR (or the folder given as the one
argument)."""
import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile

PROOFS = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.dirname(PROOFS)
ROOT = os.path.dirname(TESTS)
sys.path.insert(0, TESTS)
sys.path.insert(0, PROOFS)

from harness import Sandbox, git
from kit import doors, errors, preflight
from kit.settings import load_text
from release_door import DOOR, Proof, issue_comments, python39_shim, read, scratch_files

SPEC = importlib.util.spec_from_file_location("publish_release", os.path.join(ROOT, "scripts", "publish_release.py"))
publish_release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publish_release)


def fake_gh(folder):
    path = os.path.join(folder, "gh")
    with open(path, "w") as handle:
        handle.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, os.path.join(PROOFS, "fake_gh_releases.py")))
    os.chmod(path, 0o755)
    return path


def data(path):
    with open(path, "rb") as handle:
        return handle.read()


def checkout(sb, tag, folder):
    clone = os.path.join(tempfile.mkdtemp(prefix=tag + "-", dir=folder), "repo")
    subprocess.run(["git", "clone", "-q", sb.base, clone], check=True, capture_output=True)
    subprocess.run(["git", "checkout", "-q", tag], cwd=clone, check=True, capture_output=True)
    return clone


def run(evidence):
    os.makedirs(evidence, exist_ok=True)
    proof = Proof(os.path.join(evidence, "publish-on-tag.log"))
    work = tempfile.mkdtemp(prefix="kit-publish-proof-")
    python39_shim(work)
    store = os.path.join(work, "releases")
    os.makedirs(store)
    os.environ["FAKE_GH_RELEASES"] = store
    releases = publish_release.GhReleases(fake_gh(work))
    files = scratch_files()
    sb = Sandbox(extra_settings=DOOR, extra_files=files)
    try:
        marks = []
        for habit, _ in preflight.HABITS:
            marks += ["--mark", "%s: applied" % habit]
        sb.branch("release")
        tip = sb.main_tip()
        proof.say("scratch repo org/app, main at %s" % tip[:12])
        sb.kit_run(["door", "release-tag"] + marks, sb.agent, "agent", check=False)
        rid = re.search(r"Door request `(\w+)`: release-tag", "\n".join(c["body"] for c in issue_comments(sb))).group(1)
        owner = sb.fake("owner")
        owner.add_comment("org/app", owner.find_issue("org/app", doors.ISSUE_TITLE, ["agent", "owner"]), "kit door yes " + rid)
        proof.say("Owner: kit door yes %s" % rid)
        door = sb.kit_run(["door", "release-tag"] + marks, sb.agent, "agent", check=False)
        approved = re.search(r"kit\.pyz: (sha256:[0-9a-f]{64})", door.stdout)
        proof.expect(door.returncode == 0 and approved, "the door ran release_tag.py and posted a tag request")
        proof.say("tag request sha256 the Owner said yes to: %s" % (approved.group(1) if approved else "?"))
        summary = sb.poll()
        proof.say("Gatekeeper poll: %s" % summary.get("release_tags"))

        settings = load_text(read(os.path.join(checkout(sb, "main", work), "kit-settings")))
        proof.expect(not os.path.exists(os.path.join(checkout(sb, "main", work), "scripts", "publish_release.py")),
                     "the scratch repo has no publish_release.py: the workflow runs it from the default branch's checkout")

        def publish(tag, manual, started_by="owner"):
            clone = checkout(sb, tag, work)
            said = []
            try:
                dist = os.path.join(clone, "dist")
                publish_release.build(clone, tag, manual, started_by, settings, dist, lambda root: None,
                                      lambda: sys.executable, said.append)
                built = publish_release.publish(clone, tag, manual, started_by, settings, sb.fake("github-actions[bot]"),
                                                "org/app", releases, dist, said.append)
                outcome = (True, built)
            except errors.KitError as exc:
                said.append(str(exc))
                outcome = (False, str(exc))
            how = " --manual --started-by %s" % started_by if manual else ""
            proof.say("$ python3 kit-tools/scripts/publish_release.py build --tag %s --tag-checkout release --out dist%s\n"
                      "$ python3 kit-tools/scripts/publish_release.py publish --tag %s --tag-checkout release --built dist%s\n  %s"
                      % (tag, how, tag, how, "\n  ".join(said)))
            return outcome

        ok, built = publish("release-1", False)
        published = os.path.join(store, "release-1")
        proof.expect(ok and approved and built == approved.group(1), "the workflow's build of release-1 matches the approved sha256")
        names = sorted(os.listdir(published)) if os.path.isdir(published) else []
        proof.expect(names == ["install.sh", "kit.pyz", "kit.pyz.sha256"], "release-1 has install.sh, kit.pyz and kit.pyz.sha256: %s" % names)
        if names:
            digest = hashlib.sha256(data(os.path.join(published, "kit.pyz"))).hexdigest()
            line = read(os.path.join(published, "kit.pyz.sha256")).strip()
            proof.expect(line == "%s  kit.pyz" % digest, "kit.pyz.sha256 reads `%s`, the published file's sha256" % line)
        before = data(os.path.join(published, "kit.pyz")) if names else b""
        ok, _ = publish("release-1", False)
        proof.expect(ok and data(os.path.join(published, "kit.pyz")) == before, "a rerun finds the same kit.pyz and replaces nothing")
        checksum_path = os.path.join(published, "kit.pyz.sha256")
        wrong = b"0" * 64 + b"  kit.pyz\n"
        with open(checksum_path, "wb") as handle:
            handle.write(wrong)
        ok, why = publish("release-1", False)
        proof.expect(not ok and "published kit.pyz.sha256" in why and data(checksum_path) == wrong
                     and data(os.path.join(published, "kit.pyz")) == before,
                     "a rerun refuses a wrong published checksum and leaves both files untouched")

        git(["tag", "release-2", tip], sb.base)
        proof.say("someone tags release-2 by hand, outside the door")
        ok, why = publish("release-2", False)
        proof.expect(not ok and not os.path.isdir(os.path.join(store, "release-2")), "on a tag push, release-2 is refused: no door record")
        ok, _ = publish("release-2", True, started_by="agent")
        proof.expect(not ok and not os.path.isdir(os.path.join(store, "release-2")), "a run the agent starts by hand is refused")
        ok, _ = publish("release-2", True)
        proof.expect(ok and os.path.isdir(os.path.join(store, "release-2")), "the Owner's manual run publishes release-2")
        proof.say("gh calls:\n  " + read(os.path.join(store, "calls.log")).strip().replace("\n", "\n  "))
        proof.expect("--clobber" not in read(os.path.join(store, "calls.log")), "no gh call ever replaces a published file")
    finally:
        if not os.environ.get("KIT_KEEP_SANDBOX"):
            sb.cleanup()
        shutil.rmtree(work, ignore_errors=True)
    proof.say("RESULT: %s" % ("feature works" if not proof.failures else "FAILED: " + "; ".join(proof.failures)))
    proof.log.close()
    return proof.failures


if __name__ == "__main__":
    folder = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("KIT_EVIDENCE_DIR", ".kit/evidence/publish-on-tag")
    sys.exit(1 if run(folder) else 0)
