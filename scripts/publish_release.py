#!/usr/bin/env python3
"""Publish kit.pyz for a release-N tag as a GitHub release, in two steps run by the kit-release workflow's two jobs.

Both run from the default branch's checkout, never from the tag, and check out nothing themselves: the tag checkout's
HEAD must be the tag's commit, so a tag made before this script existed is published too. Roles come from this
checkout's kit-settings. A run started by hand is honoured only for the Owner.

`build` (a job with read-only access) runs the tag's tests on Python 3.9, builds its kit.pyz twice, refuses if the
builds differ, and writes kit.pyz and kit.pyz.sha256 to --out.
`publish` (the only job that can write) runs no code from the tag: it checks the built files against each other and
against the sha256 in the tag request the Gatekeeper honoured in "kit: door requests" (the kit.pyz the Owner said yes
to). A tag with no such record is published only from a run the Owner started by hand. It attaches kit.pyz,
kit.pyz.sha256 and install.sh (made here from the checked sha256, see kit.installer) to the release; a published kit.pyz is never replaced.

    python3 scripts/publish_release.py build --tag release-8 --tag-checkout ../release --out dist
    python3 scripts/publish_release.py publish --tag release-8 --tag-checkout ../release --built dist
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from kit import doors, errors, github, gitutil, installer
from kit.settings import load_text

CHECKSUM = re.compile(r"sha256:[0-9a-f]{64}")


def refuse(message: str) -> None:
    raise errors.KitError("publish_release: " + message)


def door_checksum(comments, tag: str, commit: str, owner: str, agent: str, gatekeeper: str):
    """The sha256 in the tag request the Gatekeeper honoured for this tag, or None when it never created this tag."""
    posters = {a for a in (owner, agent) if a}
    by_id = {c["id"]: c for c in comments}
    found = None
    for comment in comments:
        if comment.get("author") != gatekeeper or comment.get("tampered"):
            continue
        for match in doors.TAG_RESULT.finditer(comment.get("body") or ""):
            if match.group("outcome") != "created":
                continue
            request = by_id.get(int(match.group("request")))
            if not request or request.get("author") not in posters or request.get("tampered"):
                continue
            asked = doors.TAG_REQUEST.search(request.get("body") or "")
            if not asked or asked.group("tag") != tag:
                continue
            if asked.group("commit") != commit:
                refuse("the door tagged %s at %s, but the tag points at %s" % (tag, asked.group("commit")[:12], commit[:12]))
            sums = CHECKSUM.findall(request.get("body") or "")
            if len(sums) != 1:
                refuse("the tag request for %s does not name one kit.pyz sha256" % tag)
            found = sums[0]
    return found


def build_twice(root: str, tag: str, out_dir: str, python: str) -> str:
    sums = []
    with tempfile.TemporaryDirectory(prefix="kit-publish-") as scratch:
        for out in (os.path.join(out_dir, "kit.pyz"), os.path.join(scratch, "kit.pyz")):
            done = subprocess.run([python, os.path.join(root, "scripts", "build_pyz.py"), "--version", tag, "--out", out],
                                  capture_output=True, text=True, check=True)
            sums.append(done.stdout.strip())
    if sums[0] != sums[1]:
        refuse("two builds of kit.pyz differ (%s, %s); the build is not reproducible" % tuple(sums))
    with open(os.path.join(out_dir, "kit.pyz.sha256"), "w", encoding="utf-8") as handle:
        handle.write("%s  kit.pyz\n" % sums[0].split(":", 1)[1])
    return sums[0]


class GhReleases:
    """GitHub releases through the gh CLI (GH_TOKEN and GH_REPO come from the workflow)."""

    def __init__(self, gh: str = "gh"):
        self.gh = gh

    def run(self, args, check=True):
        done = subprocess.run([self.gh] + args, capture_output=True, text=True)
        if check and done.returncode != 0:
            refuse("gh %s failed: %s" % (" ".join(args[:2]), (done.stderr or done.stdout).strip()))
        return done

    def assets(self, tag: str):
        done = self.run(["release", "view", tag, "--json", "assets"], check=False)
        if done.returncode != 0:
            if "release not found" in (done.stderr or ""):
                return None
            refuse("gh release view failed: %s" % (done.stderr or done.stdout).strip())
        return [a["name"] for a in json.loads(done.stdout).get("assets", [])]

    def published_asset(self, tag: str, name: str) -> bytes:
        with tempfile.TemporaryDirectory(prefix="kit-published-") as folder:
            self.run(["release", "download", tag, "--pattern", name, "--dir", folder])
            with open(os.path.join(folder, name), "rb") as handle:
                return handle.read()

    def create(self, tag: str, files, notes: str) -> None:
        self.run(["release", "create", tag] + list(files) + ["--verify-tag", "--title", tag, "--notes", notes])

    def upload(self, tag: str, files) -> None:
        self.run(["release", "upload", tag] + list(files))


def door_record(gh, repo: str, settings, tag: str, commit: str):
    owner, agent = settings.role_login("owner"), settings.role_login("agent")
    gatekeeper = (settings.role_login("gatekeeper", "app") or "kit-gatekeeper") + github.APP_SUFFIX
    issue = gh.find_issue(repo, doors.ISSUE_TITLE, [a for a in (owner, agent) if a])
    if issue is None:
        return None
    comments = doors.mark_tampered(gh, repo, gh.list_comments(repo, issue))
    from kit import enrollment, rollout
    for comment in comments:
        if comment["author"] != gatekeeper:
            continue
        result = doors.TAG_RESULT.match(comment["body"])
        if not result or result["outcome"] != "created":
            continue
        request = next((c for c in comments if c["id"] == int(result["request"])), None)
        intent = "<!-- kit:release-start %s %s -->" % (result["request"], result["used"])
        started = any(c["author"] == gatekeeper and c["body"] == intent for c in comments)
        if request and (started or request["body"].startswith(rollout.MARKER)):
            asked = doors.TAG_REQUEST.search(request["body"])
            if not asked or asked["tag"] != tag:
                continue
            scope = enrollment.confirmed(settings, comments[:comments.index(request)])
            if not any(
                    plan.source == repo and plan.commit == commit and request_id == request["id"] and
                    str(approval_id) == result["used"] for plan, request_id, approval_id in rollout.authorized(scope, comments)):
                refuse("the original rollout approval is missing or changed")
    return door_checksum(comments, tag, commit, owner, agent, gatekeeper)


def checked_commit(tag_checkout: str, tag: str, manual: bool, started_by: str, settings) -> str:
    if not doors.RELEASE_TAG.match(tag):
        refuse("%s is not a release-N tag" % tag)
    owner = settings.role_login("owner")
    if manual and (not owner or started_by.lower() != owner.lower()):
        refuse("only the Owner (%s) may start a publish by hand; this run was started by %s" % (owner or "no owner role",
                                                                                                started_by or "nobody"))
    commit = gitutil.rev(tag + "^{commit}", cwd=tag_checkout)
    if not commit or gitutil.rev("HEAD", cwd=tag_checkout) != commit:
        refuse("HEAD is not the commit of %s; check out the tag first" % tag)
    return commit


def build(tag_checkout: str, tag: str, manual: bool, started_by: str, settings, out_dir: str, run_tests, find_python,
          say=print) -> str:
    commit = checked_commit(tag_checkout, tag, manual, started_by, settings)
    python = find_python()
    if not python:
        refuse("no Python 3.9 to test and build with; install it with `uv python install 3.9`")
    run_tests(tag_checkout)
    built = build_twice(tag_checkout, tag, out_dir, python)
    say("built %s for %s at %s" % (built, tag, commit[:12]))
    return built


def built_checksum(built_dir: str) -> str:
    try:
        with open(os.path.join(built_dir, "kit.pyz"), "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        with open(os.path.join(built_dir, "kit.pyz.sha256"), encoding="utf-8") as handle:
            line = handle.read()
    except OSError as exc:
        refuse("the build job's files are missing from %s: %s" % (built_dir, exc))
    if line != "%s  kit.pyz\n" % digest:
        refuse("kit.pyz.sha256 from the build job does not name the built kit.pyz (sha256:%s)" % digest)
    return "sha256:" + digest


def publish(tag_checkout: str, tag: str, manual: bool, started_by: str, settings, gh, repo: str, releases, built_dir: str,
            say=print) -> str:
    commit = checked_commit(tag_checkout, tag, manual, started_by, settings)
    owner = settings.role_login("owner")
    built = built_checksum(built_dir)
    approved = door_record(gh, repo, settings, tag, commit)
    if approved is None:
        if not manual:
            refuse("no record that the Gatekeeper made %s through the release door; to publish it anyway, the Owner "
                   "starts the kit release workflow by hand for this tag" % tag)
        say("no release door record for %s; publishing because the Owner (%s) started this run by hand" % (tag, owner))
    elif approved != built:
        refuse("built %s, but the Owner said yes to %s at the release door" % (built, approved))
    else:
        say("matches the kit.pyz the Owner said yes to at the release door")
    with open(os.path.join(built_dir, "install.sh"), "w", encoding="utf-8") as handle:
        handle.write(installer.script(tag, built, repo))
    files = [os.path.join(built_dir, "kit.pyz"), os.path.join(built_dir, "kit.pyz.sha256"), os.path.join(built_dir, "install.sh")]
    def still_approved():
        if approved and door_record(gh, repo, settings, tag, commit) != approved:
            refuse("release approval changed during publication")

    names = releases.assets(tag)
    if names is None:
        notes = ("kit.pyz for %s (%s).\n\nUpgrade a project with:\n\n    kit upgrade --to %s --source "
                 "https://github.com/%s/releases/download\n\nSet up a new machine with:\n\n    curl -fsSL "
                 "https://github.com/%s/releases/download/%s/install.sh | sh -s -- --role host --repo <org>/<repo>\n\nFor an agent machine use "
                 "--role agent --repo <org>/<repo>; for a project, run kit setup inside its clone.\n" % (tag, built, tag, repo, repo, tag))
        still_approved()
        releases.create(tag, files, notes)
        say("published %s" % tag)
        return built
    if "kit.pyz" not in names and "kit.pyz.sha256" in names:
        refuse("%s has a kit.pyz.sha256 but no kit.pyz, so it was changed by hand; the Owner checks that release" % tag)
    if "kit.pyz" in names:
        digest = hashlib.sha256(releases.published_asset(tag, "kit.pyz")).hexdigest()
        have = "sha256:" + digest
        if have != built:
            refuse("%s already has a kit.pyz (%s) that differs from this build (%s); a published kit.pyz is never replaced"
                   % (tag, have, built))
        if "kit.pyz.sha256" in names and releases.published_asset(tag, "kit.pyz.sha256") != (digest + "  kit.pyz\n").encode():
            refuse("%s published kit.pyz.sha256 does not match the published kit.pyz (%s)" % (tag, have))
        missing = [f for f in files if os.path.basename(f) not in names]
        if missing:
            still_approved()
            releases.upload(tag, missing)
        say("%s was already published with this kit.pyz" % tag)
        return built
    still_approved()
    releases.upload(tag, files)
    say("attached kit.pyz to the existing %s release" % tag)
    return built


def publishing_settings():
    """Roles come from this checkout (the default branch), never from the tag being published."""
    with open(os.path.join(ROOT, "kit-settings"), encoding="utf-8") as handle:
        return load_text(handle.read())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    steps = parser.add_subparsers(dest="step", required=True)
    for name, folder, what in (("build", "--out", "folder to write kit.pyz and kit.pyz.sha256 to"),
                               ("publish", "--built", "folder with the build job's kit.pyz and kit.pyz.sha256")):
        step = steps.add_parser(name)
        step.add_argument("--tag", required=True)
        step.add_argument("--tag-checkout", required=True, help="checkout of the tag, HEAD at its commit")
        step.add_argument(folder, required=True, dest="folder", help=what)
        step.add_argument("--manual", action="store_true", help="this run was started by hand (honoured only for the Owner)")
        step.add_argument("--started-by", default=os.environ.get("GITHUB_TRIGGERING_ACTOR", ""),
                          help="login that started or re-ran this run (default: GITHUB_TRIGGERING_ACTOR)")
    args = parser.parse_args(argv)
    tag_checkout = os.path.abspath(args.tag_checkout)
    try:
        if args.step == "build":
            import release_tag
            os.makedirs(args.folder, exist_ok=True)
            build(tag_checkout, args.tag, args.manual, args.started_by, publishing_settings(), args.folder,
                  release_tag.run_tests, release_tag.python39)
            return 0
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        repo = os.environ.get("GH_REPO") or os.environ.get("GITHUB_REPOSITORY")
        if not token or not repo:
            refuse("needs GH_TOKEN and GH_REPO (the kit release workflow sets both)")
        gh = github.RealGitHub(lambda: (token, time.time() + 3600), "github-actions" + github.APP_SUFFIX)
        publish(tag_checkout, args.tag, args.manual, args.started_by, publishing_settings(), gh, repo, GhReleases(),
                args.folder)
    except (errors.KitError, subprocess.CalledProcessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
