"""Runner hosts follow only a kit the gate let through: the kit.lock of the newest commit on main that has a pass
certificate (or is an Owner override), never one from a commit that skipped the gate, even with a matching kit.pyz."""
import os
import random
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from harness import Sandbox, SandboxTest, git, pyz

from test_pinned_kit import job

from kit import certs, errors, pinchain, preflight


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

    def test_an_override_pushed_by_an_owner_that_a_commit_past_the_gate_named_is_not_followed(self):
        sb = self.sb
        git(["pull", "-q", "origin", "main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
        settings = os.path.join(sb.owner, "kit-settings")
        with open(settings) as handle:
            text = handle.read()
        sb.write(sb.owner, "kit-settings", text.replace("github=owner", "github=kit-gatekeeper[bot]", 1))
        git(["commit", "-qam", "Make the App the Owner"], sb.owner)
        git(["push", "-q", "origin", "HEAD:main"], sb.owner, env={"KIT_FAKE_PUSHER": "kit-gatekeeper[bot]"})
        push_pin(sb, "release-2", "kit-gatekeeper[bot]", "owner-override: pin release-2")
        job(sb, ["runner", "sweep"], check=False)
        sb.kit_run(["runner", "poll", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]", check=False)
        out = job(sb, ["runner", "maintenance"], check=False).stdout
        self.assertNotIn("hands over to release-2", out)
        self.assertIn("org/app: 2 newer commit(s) on main have no pass certificate or Owner override", out)

    def test_a_certified_revert_does_not_vouch_for_the_commit_whose_tree_it_restores(self):
        sb = self.sb
        git(["pull", "-q", "origin", "main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
        sb.write(sb.owner, "later.txt", "later\n")
        git(["add", "later.txt"], sb.owner)
        git(["commit", "-qm", "A change past the gate that keeps the pin"], sb.owner)
        git(["push", "-q", "origin", "HEAD:main"], sb.owner, env={"KIT_FAKE_PUSHER": "kit-gatekeeper[bot]"})
        first = git(["rev-parse", "HEAD"], sb.owner).strip()
        push_pin(sb, "release-2", "kit-gatekeeper[bot]", "Pin release-2")
        job(sb, ["runner", "sweep"], check=False)
        result = sb.poll(check=False)
        repo_dir = os.path.join(sb.dir, "hosts", "wsl-a", "state", "org_app", "repo")
        tree = git(["rev-parse", first + "^{tree}"], repo_dir).strip()
        self.assertIsNotNone(certs.load(repo_dir, tree), ("the revert PR of the second push is certified, with the first's tree", result))
        out = job(sb, ["runner", "maintenance"], check=False).stdout
        self.assertNotIn("hands over", out)
        self.assertIn("org/app: 2 newer commit(s) on main have no pass certificate or Owner override", out)
        tip = git(["rev-parse", "refs/remotes/origin/main"], repo_dir).strip()
        followed, skipped = pinchain.followed_commit(repo_dir, tip, "main", os.path.join(sb.dir, "fresh-pin.json"))
        self.assertEqual(skipped, [first, tip], "checked afresh, with the revert's certificate already there")

    def test_the_poll_never_reaches_an_uncertified_pin_through_an_older_pinned_kit(self):
        from test_pinned_kit import kit_without_the_certified_pin_rule, pin
        sb = self.sb
        pin(sb, "release-5", kit_path=kit_without_the_certified_pin_rule())
        commit = push_pin(sb, "release-2", "kit-gatekeeper[bot]", "Pin release-2")
        proc = sb.kit_run(["runner", "poll", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]", check=False)
        self.assertNotIn("hands over", proc.stdout + proc.stderr)
        self.assertIn("1 newer commit(s) on main have no pass certificate or Owner override (newest %s)" % commit[:10], proc.stdout)
        self.assertIn("the kit main pins (release-5) predates following only a kit the gate let through", proc.stderr)

    def test_an_override_github_has_no_push_record_for_is_checked_again_not_cached(self):
        sb = self.sb
        sb.poll()
        commit = push_pin(sb, "release-2", "owner", "owner-override: pin release-2")
        repo_dir = os.path.join(sb.dir, "hosts", "wsl-a", "state", "org_app", "repo")
        git(["fetch", "-q", "origin"], repo_dir, env={"KIT_FAKE_PUSHER": "owner"})
        cache = os.path.join(sb.dir, "pin.json")
        parent = git(["rev-parse", commit + "^"], repo_dir).strip()
        self.assertEqual(pinchain.followed_commit(repo_dir, commit, "main", cache, lambda sha: None), (parent, [commit]))
        self.assertEqual(pinchain.followed_commit(repo_dir, commit, "main", cache, lambda sha: "someone"), (parent, [commit]))
        self.assertEqual(pinchain.followed_commit(repo_dir, commit, "main", cache, lambda sha: "owner"), (parent, [commit]),
                         "a pusher GitHub named is settled and cached")
        os.remove(cache)
        pinchain.followed_commit(repo_dir, commit, "main", cache, lambda sha: None)
        self.assertEqual(pinchain.followed_commit(repo_dir, commit, "main", cache, lambda sha: "owner"), (commit, []),
                         "an unknown pusher is checked again once GitHub has the record")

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
        self.assertEqual(pinchain.changed_fields(pinchain.pin_of(repo_dir, sneaked + "^"), pinchain.pin_of(repo_dir, sneaked)),
                         ["checksum", "kit.pyz", "version"])

    def test_the_dashboard_and_host_check_read_the_commit_a_job_followed(self):
        from unittest import mock
        from kit import host as hostmod, launcher, runner
        sb = self.sb
        sb.poll()
        push_pin(sb, "release-2", "owner", "owner-override: pin release-2")
        git(["fetch", "-q", "origin"], os.path.join(sb.dir, "hosts", "wsl-a", "state", "org_app", "repo"), env={"KIT_FAKE_PUSHER": "owner"})
        with mock.patch.dict(os.environ, {"KIT_HOST_CONFIG": sb.hosts["wsl-a"]}):
            host = hostmod.load()
            self.assertEqual(runner.pinned_for_host(host)[0]["version"], "release-1", "no GitHub access: the override is not known yet")
            self.assertEqual(launcher.warnings(host, pyz("release-1")), [])
            self.assertIn("hands over to release-2", job(sb, ["runner", "maintenance"]).stdout)
            self.assertEqual(runner.pinned_for_host(host)[0]["version"], "release-2", "the dashboard reads the job's pin.json")
            self.assertIn("is not release-2 (org/app pins release-2)", launcher.warnings(host, pyz("release-1"))[0], "so does host check")


class PlainRepoTest(unittest.TestCase):
    """A plain git repo with real ssh host keys, for histories built commit by commit."""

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

    def lock(self, signer, checksum="1" * 64, extra=""):
        return "version=release-1\nchecksum=sha256:%s\nhost-key.h=%s\n%s" % (checksum, self.keys[signer][1], extra)

    def certify(self, commit, signer):
        tree = git(["rev-parse", commit + "^{tree}"], self.repo).strip()
        parent = git(["rev-parse", commit + "^"], self.repo).strip()
        data = certs.new("org/app", "main", parent, 1, parent, commit, tree, "release-1", "sha256:x", [], host="h")
        certs.sign_and_store(self.repo, self.keys[signer][0], data)


class CacheShapeTest(unittest.TestCase):
    def test_a_pin_cache_that_is_not_a_json_object_starts_over(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "pin.json")
            for text in ("[]", '"x"', "3", "null"):
                with open(path, "w") as handle:
                    handle.write(text)
                self.assertEqual(pinchain._cached(path, "main"), (None, []), text)


class KeyChainTest(PlainRepoTest):
    """Keys come from the followed commit: an uncertified commit that swaps a host key cannot vouch for the next one."""

    def test_a_swapped_key_cannot_vouch_and_the_real_key_still_can(self):
        start = self.commit({"kit.lock": self.lock("runner"), "kit.pyz": "kit"}, "install the kit")
        good = self.commit({"app.py": "A = 1\n"}, "certified change")
        self.certify(good, "runner")
        swap = self.commit({"kit.lock": self.lock("attacker"), "kit.pyz": "evil kit"}, "swap the key")
        forged = self.commit({"app.py": "A = 2\n"}, "forged certificate")
        self.certify(forged, "attacker")
        cache = os.path.join(self.dir, "pin.json")
        self.assertEqual(pinchain.followed_commit(self.repo, forged, "main", cache, lambda sha: None), (good, [swap, forged]))
        self.assertEqual(pinchain.followed_commit(self.repo, start, "main", os.path.join(self.dir, "fresh.json")), (start, []))


class SneakedPinTest(PlainRepoTest):
    """A certified merge on an uncertified pin must not adopt it behind a smaller kit.lock change of its own."""

    def setUp(self):
        super().setUp()
        self.start = self.commit({"kit.lock": self.lock("runner"), "kit.pyz": "kit", "kit-settings": "role owner github=owner\n"},
                                 "install the kit")
        self.cache = os.path.join(self.dir, "pin.json")

    def walk(self, tip, pushers=None):
        descriptor, cache = tempfile.mkstemp(dir=self.dir, suffix=".json")
        os.close(descriptor)
        os.remove(cache)
        return pinchain.followed_commit(self.repo, tip, "main", cache, lambda sha: (pushers or {}).get(sha, "kit-gatekeeper[bot]"))

    def test_an_owner_override_pushed_on_a_sneaked_pair_does_not_adopt_it(self):
        sneaked = self.commit({"kit.lock": self.lock("runner", "2" * 64), "kit.pyz": "evil kit"}, "sneaked pair")
        override = self.commit({"app.py": "A = 1\n"}, "owner-override: fix a typo")
        self.assertEqual(self.walk(override, {override: "owner"}), (self.start, [sneaked, override]))

    def test_an_owner_override_that_changes_the_pin_itself_is_adopted(self):
        override = self.commit({"kit.lock": self.lock("runner", "5" * 64), "kit.pyz": "kit 5"}, "owner-override: pin kit 5")
        self.assertEqual(self.walk(override, {override: "owner"}), (override, []))
        self.assertEqual(self.walk(override, {override: "someone"}), (self.start, [override]))

    def test_a_host_key_change_on_a_sneaked_pair_does_not_adopt_it(self):
        sneaked = self.commit({"kit.lock": self.lock("runner", "2" * 64), "kit.pyz": "evil kit"}, "sneaked pair")
        merge = self.commit({"kit.lock": self.lock("runner", "2" * 64, "host-key.h2=%s\n" % self.keys["runner"][1])}, "add a host key")
        self.certify(merge, "runner")
        self.assertEqual(self.walk(merge), (self.start, [sneaked, merge]))

    def test_a_checksum_line_matching_a_sneaked_kit_does_not_adopt_it(self):
        sneaked = self.commit({"kit.pyz": "evil kit"}, "sneaked kit.pyz only")
        merge = self.commit({"kit.lock": self.lock("runner", "3" * 64)}, "update the checksum")
        self.certify(merge, "runner")
        self.assertEqual(self.walk(merge), (self.start, [sneaked, merge]))

    def test_a_sneaked_host_key_does_not_ride_in_on_an_unrelated_certified_merge(self):
        sneaked = self.commit({"kit.lock": self.lock("runner", extra="host-key.x=%s\n" % self.keys["attacker"][1])}, "sneaked key")
        merge = self.commit({"app.py": "A = 1\n"}, "unrelated certified change")
        self.certify(merge, "runner")
        self.assertEqual(self.walk(merge), (self.start, [sneaked, merge]))

    def test_a_certified_key_or_pin_change_on_a_clean_base_is_adopted(self):
        key = self.commit({"kit.lock": self.lock("runner", extra="host-key.h2=%s\n" % self.keys["runner"][1])}, "add a host key")
        self.certify(key, "runner")
        pin = self.commit({"kit.lock": self.lock("runner", "4" * 64, "host-key.h2=%s\n" % self.keys["runner"][1]), "kit.pyz": "kit 4"}, "pin")
        self.certify(pin, "runner")
        self.assertEqual(self.walk(pin), (pin, []))


class GeneratedHistoryTest(PlainRepoTest):
    """Random first-parent histories of certified and uncertified commits that change kit.pyz, the checksum line, a host
    key, several of them or nothing, and reverts. The oracle tracks what each step wrote, apart from the code: every value
    in the followed pin was written by a certified step, and a certified step is followed exactly when it wrote every
    value in which its pin differs from the one followed before it."""

    def test_the_followed_pin_was_always_written_by_certified_steps(self):
        for seed in range(8):
            randomness = random.Random(seed)
            repo = self.repo = os.path.join(self.dir, "repo-%d" % seed)
            git(["init", "-q", "-b", "main", repo], self.dir)
            state = {"checksum": "1" * 64, "kit": "kit 0"}
            start = self.commit({"kit.lock": self.lock("runner"), "kit.pyz": state["kit"]}, "install the kit")
            states, history, followed = {start: dict(state)}, [start], start
            written_by_certified = set(state.items())
            for step in range(12):
                kind = randomness.choice(["change", "kit", "checksum", "key", "unkey", "kit+checksum", "key+checksum", "revert"])
                certified = randomness.random() < 0.5
                if kind == "revert" and len(history) > 1:
                    git(["-c", "user.name=t", "-c", "user.email=t@t", "revert", "--no-edit", "HEAD"], repo)
                    commit = git(["rev-parse", "HEAD"], repo).strip()
                    state = dict(states[history[-2]])
                else:
                    kind = "change" if kind == "revert" else kind
                    if kind == "unkey" and not any(part.startswith("host-key.") for part in state):
                        kind = "key"
                    if "kit" in kind.split("+"):
                        state["kit"] = "kit %d-%d" % (seed, step)
                    if "checksum" in kind.split("+"):
                        state["checksum"] = ("%d%d" % (seed, step)).ljust(64, "0")
                    if "key" in kind.split("+"):
                        state["host-key.k%d" % step] = self.keys["runner"][1]
                    keys = sorted(part for part in state if part.startswith("host-key."))
                    if kind == "unkey" and keys:
                        del state[randomness.choice(keys)]
                    extra = "".join("%s=%s\n" % (part, state[part]) for part in sorted(state) if part.startswith("host-key."))
                    files = {"kit.lock": self.lock("runner", state["checksum"], extra), "kit.pyz": state["kit"]}
                    commit = self.commit({"app.py": "A = %d\n" % step} if kind == "change" else files, "%s %d" % (kind, step))
                wrote = {part for part in set(state) | set(states[history[-1]]) if state.get(part) != states[history[-1]].get(part)}
                states[commit] = dict(state)
                if certified:
                    self.certify(commit, "runner")
                    written_by_certified |= {(part, state.get(part)) for part in wrote}
                differs = {part for part in set(state) | set(states[followed]) if state.get(part) != states[followed].get(part)}
                expected = commit if certified and differs <= wrote else followed
                history.append(commit)
                followed, skipped = pinchain.followed_commit(repo, commit, "main", os.path.join(self.dir, "fresh-%d-%d.json" % (seed, step)))
                where = (seed, step, kind, certified)
                self.assertEqual(followed, expected, where)
                self.assertLessEqual(set(states[followed].items()), written_by_certified, where)
                self.assertEqual(history[:len(history) - len(skipped)][-1], followed, where)


class ReaderMemoTest(PlainRepoTest):
    def test_a_reader_walks_from_the_start_once_per_tip_until_a_job_caches(self):
        self.commit({"kit.lock": self.lock("runner"), "kit.pyz": "kit"}, "install the kit")
        tip = self.commit({"app.py": "A = 1\n"}, "uncertified change")
        cache = os.path.join(self.dir, "pin.json")
        first = pinchain.followed_commit(self.repo, tip, "main", cache)
        with mock.patch.object(pinchain, "_vouched", side_effect=AssertionError("walked again")):
            self.assertEqual(pinchain.followed_commit(self.repo, tip, "main", cache), first)
        newer = self.commit({"app.py": "A = 2\n"}, "another")
        self.assertEqual(pinchain.followed_commit(self.repo, newer, "main", cache)[1], first[1] + [newer], "a new tip is walked")


class RewrittenHistoryTest(PlainRepoTest):
    def test_a_rewritten_target_keeps_the_host_on_the_followed_commit_until_the_owner_starts_over(self):
        self.commit({"kit.lock": self.lock("runner"), "kit.pyz": "kit"}, "install the kit")
        good = self.commit({"app.py": "A = 1\n"}, "certified change")
        self.certify(good, "runner")
        cache = os.path.join(self.dir, "pin.json")
        self.assertEqual(pinchain.followed_commit(self.repo, good, "main", cache, lambda sha: None), (good, []))
        git(["checkout", "-q", "--orphan", "rewritten"], self.repo)
        git(["rm", "-rfq", "."], self.repo)
        evil = self.commit({"kit.lock": self.lock("attacker"), "kit.pyz": "evil kit"}, "a new first commit")
        with mock.patch("sys.stdout") as out:
            self.assertEqual(pinchain.followed_commit(self.repo, evil, "main", cache, lambda sha: None), (good, []))
        self.assertIn("main was rewritten: the followed commit %s is no longer on it" % good[:10],
                      "".join(c.args[0] for c in out.write.call_args_list))
        self.assertEqual(pinchain.followed_commit(self.repo, evil, "main", cache), (good, []), "readers stay too")
        os.remove(cache)
        self.assertEqual(pinchain.followed_commit(self.repo, evil, "main", cache, lambda sha: None), (evil, []),
                         "the Owner deleting the cache starts over (the start of a history is trusted, as on a new host)")


class ChainTest(SandboxTest):
    def test_the_followed_commit_and_its_skipped_tail_are_cached_by_jobs_only(self):
        from unittest import mock
        sb = self.sb
        sb.poll()
        push_pin(sb, "release-2", "kit-gatekeeper[bot]", "Pin release-2")
        sb.poll(check=False)
        repo_dir = os.path.join(sb.dir, "hosts", "wsl-a", "state", "org_app", "repo")
        cache = os.path.join(sb.dir, "pin.json")
        tip = git(["rev-parse", "refs/remotes/origin/main"], repo_dir).strip()
        parent = git(["rev-parse", tip + "^"], repo_dir).strip()
        self.assertEqual(pinchain.followed_commit(repo_dir, tip, "main", cache), (parent, [tip]))
        self.assertFalse(os.path.exists(cache), "a reader without GitHub access does not write the cache")
        self.assertEqual(pinchain.followed_commit(repo_dir, tip, "main", cache, lambda sha: None), (parent, [tip]))
        with mock.patch.object(pinchain, "_vouched", side_effect=AssertionError("checked again")):
            self.assertEqual(pinchain.followed_commit(repo_dir, tip, "main", cache, lambda sha: None), (parent, [tip]))
        with open(cache, "w") as handle:
            handle.write('{"target": "main", "commit": [')
        self.assertEqual(pinchain.followed_commit(repo_dir, tip, "main", cache, lambda sha: None), (parent, [tip]), "a cache that does not parse starts over")
        with open(cache, "w") as handle:
            handle.write('{"target": "main", "commit": "0000000000000000000000000000000000000000", "skipped": []}')
        with self.assertRaisesRegex(errors.KitError, "is gone, so no kit is trusted"):
            pinchain.followed_commit(repo_dir, tip, "main", cache)


if __name__ == "__main__":
    unittest.main()
