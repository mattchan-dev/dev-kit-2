"""Runner hosts follow only a kit the gate let through: the kit.lock of the newest commit on main that has a pass
certificate (or is an Owner override), never one from a commit that skipped the gate, even with a matching kit.pyz."""
import os
import shutil
import subprocess
import tempfile
import unittest

from harness import Sandbox, SandboxTest, git, pyz

from test_pinned_kit import job

from kit import certs, pinchain, preflight


def push_pin(sb: Sandbox, version: str, pusher: str, message: str) -> str:
    """Someone with write access pushes a matching kit.pyz + kit.lock pair straight to main, past the gate."""
    git(["pull", "-q", "origin", "main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
    shutil.copy(pyz(version), os.path.join(sb.owner, "kit.pyz"))
    sb.write(sb.owner, "kit.lock", sb.lock_text(version, pyz(version)))
    git(["add", "kit.pyz", "kit.lock"], sb.owner)
    git(["commit", "-qm", message], sb.owner)
    git(["push", "-q", "origin", "HEAD:main"], sb.owner, env={"KIT_FAKE_PUSHER": pusher})
    return git(["rev-parse", "HEAD"], sb.owner).strip()


def certified_pr(sb: Sandbox, name: str, files: dict, kit_version: str = "") -> int:
    """An agent's PR (moving the pin when kit_version is given); the Runner certifies it and merges it once the Owner
    approves."""
    sb.branch(name.lower().replace(" ", "-"))
    if kit_version:
        shutil.copy(pyz(kit_version), os.path.join(sb.agent, "kit.pyz"))
        files = dict(files, **{"kit.lock": sb.lock_text(kit_version, pyz(kit_version))})
    sb.commit(files, name)
    marks = ["%s: skipped (kit upgrade)" % h if h == preflight.FEATURE_PROOF else "%s: applied" % h
             for h, _ in preflight.HABITS if not h.startswith("Peer review")]
    number = sb.open_pr(name, marks=marks)
    sb.poll()
    sb.approve(number)
    result = sb.poll()
    assert number in result["merged"], result
    return number


class FollowCertifiedPinTest(SandboxTest):
    def test_an_uncertified_commit_with_a_matching_pair_is_not_followed(self):
        sb = self.sb
        for version, pusher, message in (("release-2", "kit-gatekeeper[bot]", "Pin release-2"),
                                         ("release-3", "owner", "Pin release-3 without an override line"),
                                         ("release-4", "kit-gatekeeper[bot]", "owner-override: pin release-4 (not pushed by the Owner)")):
            commit = push_pin(sb, version, pusher, message)
            for args in (["runner", "maintenance"], ["runner", "nightly"]):
                out = job(sb, args, check=False).stdout
                self.assertNotIn("hands over to", out, (pusher, message, args))
                self.assertIn("have no pass certificate or Owner override (newest %s); following the kit pinned at" % commit[:10], out)
                self.assertIn("org/app: kit release-1\n", out)
            self.assertNotIn("hands over", sb.kit_run(["runner", "poll", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]",
                                                      check=False).stdout)

    def test_a_certified_pin_change_is_followed(self):
        sb = self.sb
        certified_pr(sb, "Pin release-2", {}, "release-2")
        out = job(sb, ["runner", "maintenance"]).stdout
        self.assertIn("org/app: kit release-1 hands over to release-2, the kit main pins", out)
        self.assertNotIn("no pass certificate", out)

    def test_an_owner_override_pin_is_followed(self):
        sb = self.sb
        push_pin(sb, "release-2", "owner", "owner-override: pin release-2")
        self.assertIn("hands over to release-2", job(sb, ["runner", "maintenance"]).stdout)

    def test_a_certified_merge_on_top_of_an_uncertified_pin_does_not_adopt_it(self):
        sb = self.sb
        sneaked = push_pin(sb, "release-2", "kit-gatekeeper[bot]", "Pin release-2")
        certified_pr(sb, "Add a note", {"app/note.py": "NOTE = 1\n"})
        out = job(sb, ["runner", "maintenance"], check=False).stdout
        self.assertNotIn("hands over to release-2", out)
        self.assertIn("following the kit pinned at", out)
        repo_dir = os.path.join(sb.dir, "hosts", "wsl-a", "state", "org_app", "repo")
        self.assertEqual(pinchain.pin_of(repo_dir, sb.main_tip()), pinchain.pin_of(repo_dir, sneaked))
        self.assertNotEqual(pinchain.pin_of(repo_dir, sneaked), pinchain.pin_of(repo_dir, sneaked + "^"))
        self.assertNotIn(None, pinchain.pin_of(repo_dir, sneaked))

    def test_the_dashboard_and_host_check_follow_the_same_commit(self):
        from unittest import mock
        from kit import host as hostmod, runner
        sb = self.sb
        sb.poll()
        push_pin(sb, "release-2", "kit-gatekeeper[bot]", "Pin release-2")
        sb.poll(check=False)
        with mock.patch.dict(os.environ, {"KIT_HOST_CONFIG": sb.hosts["wsl-a"]}):
            lock, _ = runner.pinned_for_host(hostmod.load())
        self.assertEqual(lock["version"], "release-1")


class KeyChainTest(unittest.TestCase):
    """Keys come from the followed commit: an uncertified commit that swaps a host key cannot vouch for the next one."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.repo = os.path.join(self.dir, "repo")
        git(["init", "-q", "-b", "main", self.repo], self.dir)
        self.keys = {}
        for name in ("runner", "attacker"):
            path = os.path.join(self.dir, name)
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", path], check=True)
            with open(path + ".pub") as handle:
                self.keys[name] = (path, " ".join(handle.read().split()[:2]))

    def commit(self, files, message):
        for path, text in files.items():
            with open(os.path.join(self.repo, path), "w") as handle:
                handle.write(text)
        git(["add", "-A"], self.repo)
        git(["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message], self.repo)
        return git(["rev-parse", "HEAD"], self.repo).strip()

    def lock(self, signer):
        return "version=release-1\nchecksum=sha256:%s\nhost-key.h=%s\n" % ("1" * 64, self.keys[signer][1])

    def certify(self, commit, signer):
        tree = git(["rev-parse", commit + "^{tree}"], self.repo).strip()
        parent = git(["rev-parse", commit + "^"], self.repo).strip()
        data = certs.new("org/app", "main", parent, 1, parent, commit, tree, "release-1", "sha256:x", [], host="h")
        certs.sign_and_store(self.repo, self.keys[signer][0], data)

    def test_a_swapped_key_cannot_vouch_and_the_real_key_still_can(self):
        start = self.commit({"kit.lock": self.lock("runner"), "kit.pyz": "kit"}, "install the kit")
        good = self.commit({"app.py": "A = 1\n"}, "certified change")
        self.certify(good, "runner")
        swap = self.commit({"kit.lock": self.lock("attacker"), "kit.pyz": "evil kit"}, "swap the key")
        forged = self.commit({"app.py": "A = 2\n"}, "forged certificate")
        self.certify(forged, "attacker")
        cache = os.path.join(self.dir, "pin.json")
        self.assertEqual(pinchain.followed_commit(self.repo, forged, "main", cache), (good, [swap, forged]))
        self.assertNotEqual(start, good)


class ChainTest(SandboxTest):
    def test_the_followed_commit_is_cached_and_later_runs_start_from_it(self):
        sb = self.sb
        sb.poll()
        repo_dir = os.path.join(sb.dir, "hosts", "wsl-a", "state", "org_app", "repo")
        cache = os.path.join(sb.dir, "pin.json")
        tip = git(["rev-parse", "refs/remotes/origin/main"], repo_dir).strip()
        self.assertEqual(pinchain.followed_commit(repo_dir, tip, "main", cache), (tip, []))
        with open(cache) as handle:
            self.assertIn(tip, handle.read())
        self.assertEqual(pinchain.followed_commit(repo_dir, tip, "main", cache), (tip, []))
        with open(cache, "w") as handle:
            handle.write('{"target": "main", "commit": "0000000000000000000000000000000000000000"}')
        self.assertEqual(pinchain.followed_commit(repo_dir, tip, "main", cache), (tip, []), "a bad cache starts over")


if __name__ == "__main__":
    unittest.main()
