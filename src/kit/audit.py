"""`kit audit`: the permission audit. Lists every identity that can write to each repo and flags unexpected main writers and unknown access.

GitHub identities come from the GitHub interface (collaborators, teams, deploy keys, apps). Credentials on the Runner
host are found by looking for GitHub login files in the home folders of the kit's OS users: the runner and reviewer
users must hold none.
"""
import hashlib
import json
import os
import re
import time
from typing import Dict, List

from kit import appaccess, errors, github, host as hostmod, osusers
from kit.settings import Settings

UNAVAILABLE = appaccess.UNAVAILABLE
CREDENTIAL_FILES = [".git-credentials", ".config/gh/hosts.yml"]


def classify(identity: Dict[str, str], owner: str, app_login: str) -> str:
    if identity["kind"] == "user" and owner and identity["name"] == owner:
        return "Owner"
    if identity["kind"] == "app" and app_login and identity["name"] == app_login:
        return "Gatekeeper App"
    if identity["kind"] == "app" and identity.get("branch_only") == "yes":
        return "branch writer"
    return "unexpected"


def host_credentials(host: hostmod.Host) -> List[Dict[str, str]]:
    found = []
    for role in ("runner", "reviewer"):
        name = host.users().get(role)
        home = osusers.home(name)
        if home is None:
            continue
        for rel in CREDENTIAL_FILES:
            if home and os.path.exists(os.path.join(home, rel)):
                found.append({"kind": "host credential", "name": "%s user: ~/%s" % (role, rel), "permission": "maybe write"})
    return found


def run(repos: List[str], settings: Settings, host: hostmod.Host, gh: github.GitHub) -> Dict[str, object]:
    owner = settings.role_login("owner")
    app = settings.role_login("gatekeeper", "app") or gh.login
    app_login = (app + github.APP_SUFFIX) if app and not app.endswith(github.APP_SUFFIX) else app
    report = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "repos": {}, "ok": True}
    extra = host_credentials(host)
    for repo in repos:
        rows = []
        try:
            identities = gh.write_identities(repo)
        except UNAVAILABLE as exc:
            reason = str(exc) if isinstance(exc, errors.KitError) else "incomplete GitHub data"
            identities = [dict(kind="audit", name="GitHub", permission="unverified: " + reason)]
        for identity in identities:
            rows.append(dict(identity, role=classify(identity, owner, app_login)))
        for identity in extra:
            rows.append(dict(identity, role="unexpected"))
        report["repos"][repo] = rows
        if any(r["role"] == "unexpected" for r in rows):
            report["ok"] = False
    return report


def acknowledgment_matches(body, command):
    body = body.strip()
    return body == command or bool(re.fullmatch(r"kit enroll yes [0-9a-f]{64}\n" + re.escape(command), body))


def release_warning(report, policy, gh, comments=None):
    if report["ok"]:
        return
    source = policy.option("release-source")
    repos = report["repos"]
    affected = {}
    revisions = {}
    blockers = set()
    for repo, rows in repos.items():
        for row in rows:
            if row["role"] != "unexpected":
                continue
            if row["kind"] == "app" and row.get("scope"):
                if repo == source and row["permission"].startswith(appaccess.HIDDEN):
                    revisions.setdefault(row["permission"], []).append(row["name"])
                    continue
                if repo != source and row["permission"] == appaccess.DIRECT:
                    affected.setdefault(repo, []).append(row["name"])
                    continue
            blockers.add("%s %s %s (%s)" % (repo, row["kind"], row["name"], row["permission"]))
    if not (affected or revisions):
        return
    groups = {}
    for repo, names in sorted(affected.items()):
        groups.setdefault(tuple(sorted(names)), []).append(repo)
    reasons = ["%s can write directly to main in %s." % (", ".join(names), ", ".join(projects))
               for names, projects in groups.items()]
    for revision, names in sorted(revisions.items()):
        reasons.append("%s has an %s for %s." % (source, revision, ", ".join(sorted(names))))
    if not source or source not in repos or sorted(repos) != sorted(policy.option("release-repos").split(",")):
        blockers.add("incomplete release repository coverage")
    if len(revisions) > 1:
        blockers.add("conflicting ruleset revisions")
    if blockers:
        reasons.append("Release blocked by " + ", ".join(sorted(blockers)) + ".")
    report["warning"] = " ".join(reasons) + " Ordinary auto-merge remains blocked."
    if blockers:
        return
    owner = policy.role_login("owner")
    snapshot = {name: sorted(json.dumps(r, sort_keys=True) for r in rows) for name, rows in repos.items()}
    digest = hashlib.sha256(json.dumps([source, owner, snapshot], sort_keys=True).encode()).hexdigest()
    command = "kit acknowledge release-audit " + digest
    report["command"] = command
    if comments is None:
        from kit import doors
        issue = gh.find_issue(source, doors.ISSUE_TITLE, [policy.role_login("agent"), owner])
        comments = gh.list_comments(source, issue) if issue else []
    for reply in comments:
        if (owner and reply["author"] == owner and reply.get("edited") is False and not reply.get("tampered")
                and acknowledgment_matches(reply["body"], command)):
            report["acknowledgment"] = reply["id"]
            report["warning"] = "Owner acknowledged for verified Kit releases only. " + report["warning"]
            break


def verify_release(plan, policy, machine, gh, comments=None):
    report = run(list(plan.repos), policy, machine, gh)
    release_warning(report, policy, gh, comments)
    if not report["ok"] and not report.get("acknowledgment"):
        raise errors.KitError("release blocked by permission audit; check kit audit --all")
    return report


def render(report: Dict[str, object]) -> str:
    if report.get("warning"):
        if report.get("acknowledgment"):
            return "Known risk: " + report["warning"]
        if not report.get("command"):
            return "FLAG " + report["warning"]
        return "FLAG " + report["warning"] + "\nOwner may acknowledge in the release issue with " + report["command"]
    lines = []
    for repo, rows in report["repos"].items():
        lines.append("%s:" % repo)
        for row in rows:
            mark = "ok  " if row["role"] != "unexpected" else "FLAG"
            lines.append("  %s %-15s %-14s %-24s %s" % (mark, row["role"], row["kind"], row["name"], row["permission"]))
        if not any(r["role"] == "Owner" for r in rows):
            lines.append("  note: the Owner has no write access listed here")
    lines.append("")
    lines.append("PASS: no unexpected main writers or unverified access" if report["ok"] else
                 "FAIL: resolve every FLAG before auto-merge can resume on this host")
    return "\n".join(lines)


def save(host: hostmod.Host, report: Dict[str, object], scoped=False) -> str:
    folder = host.state_dir()
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "audit.json")
    if scoped:
        try:
            with open(path) as handle:
                previous = json.load(handle)
        except (FileNotFoundError, ValueError):
            previous = {}
        if previous.get("warning") and previous.get("ok") is False:
            return path
        if report["ok"] and len(host.repos()) > 1:
            return path
    with open(path, "w") as handle:
        json.dump(report, handle, indent=1, sort_keys=True)
    return path
