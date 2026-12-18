"""`kit audit`: the permission audit. Lists every identity that can write to each repo and flags all but two:
the Owner and the Gatekeeper App, which it reports as separate identities.

The Owner may allow another app to write with a `role writer app=<slug>` row in kit-settings. Such an app counts as ok
only while a Restrict updates rule on each target branch stops its pushes and merges (a pull request rule alone lets it
merge its own PR) and only the Gatekeeper App and admins may skip that rule; otherwise it is flagged like any other writer.

GitHub identities come from the GitHub interface (collaborators, teams, deploy keys, apps). Credentials on the Runner
host are found by looking for GitHub login files in the home folders of the kit's OS users: the runner and reviewer
users must hold none.
"""
import json
import os
import time
from typing import Dict, List, Optional

from kit import github, host as hostmod, osusers
from kit.settings import Settings

CREDENTIAL_FILES = [".git-credentials", ".config/gh/hosts.yml"]


ALLOWED_BYPASS = ("role:admin", "org-admin")


def app_login_of(slug: str) -> str:
    return (slug + github.APP_SUFFIX) if slug and not slug.endswith(github.APP_SUFFIX) else slug


def allowed_writers(settings: Settings) -> List[str]:
    return [app_login_of(row.opts["app"]) for row in settings.of("role") if row.name == "writer" and row.opts.get("app")]


def classify(identity: Dict[str, str], owner: str, app_login: str, writers: Optional[List[str]] = None) -> str:
    if identity["kind"] == "user" and owner and identity["name"] == owner:
        return "Owner"
    if identity["kind"] == "app" and app_login and identity["name"] == app_login:
        return "Gatekeeper App"
    if identity["kind"] == "app" and identity["name"] in (writers or []):
        return "allowed writer"
    return "unexpected"


def guard_problem(guard: Dict[str, object], branch: str, app_login: str) -> str:
    if not guard.get("blocked"):
        return "no Restrict updates rule on %s stops pushes and merges" % branch
    bypass = guard.get("bypass")
    if bypass is None:
        return "the kit cannot read who may skip the rules on %s (the Gatekeeper App needs Administration: Read-only to see that list)" % branch
    others = [b for b in bypass if b != "app:" + app_login and b not in ALLOWED_BYPASS]
    if others:
        return "others may skip the rules on %s: %s" % (branch, ", ".join(others))
    return ""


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
    app = settings.role_login("gatekeeper", "app")
    app_login = app_login_of(app)
    writers = allowed_writers(settings)
    report = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "repos": {}, "ok": True}
    extra = host_credentials(host)
    for repo in repos:
        rows = []
        for identity in gh.write_identities(repo):
            rows.append(dict(identity, role=classify(identity, owner, app_login, writers)))
        if any(r["role"] == "allowed writer" for r in rows):
            problems = [p for p in (guard_problem(gh.main_guard(repo, b, app_login), b, app_login)
                                    for b in settings.targets()) if p]
            for row in rows:
                if row["role"] == "allowed writer" and problems:
                    row["role"], row["why"] = "unexpected", "allowed in kit-settings, but " + "; ".join(problems)
        for identity in extra:
            rows.append(dict(identity, role="unexpected"))
        report["repos"][repo] = rows
        if any(r["role"] == "unexpected" for r in rows):
            report["ok"] = False
    return report


def render(report: Dict[str, object]) -> str:
    lines = []
    for repo, rows in report["repos"].items():
        lines.append("%s:" % repo)
        for row in rows:
            mark = "ok  " if row["role"] != "unexpected" else "FLAG"
            note = "  ok (allowed in kit-settings; a Restrict updates rule on each target branch holds it back)" if row["role"] == "allowed writer" else ""
            lines.append("  %s %-15s %-14s %-24s %s%s" % (mark, row["role"], row["kind"], row["name"], row["permission"], note))
            if row.get("why"):
                lines.append("       %s" % row["why"])
        if not any(r["role"] == "Owner" for r in rows):
            lines.append("  note: the Owner has no write access listed here")
    lines.append("")
    lines.append("PASS: only the Owner, the Gatekeeper App and allowed apps the rules hold back can write" if report["ok"] else
                 "FAIL: remove write access from every FLAG line; auto-merge stays off for these repos until the audit is clean")
    return "\n".join(lines)


def save(host: hostmod.Host, report: Dict[str, object]) -> str:
    folder = host.state_dir()
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "audit.json")
    with open(path, "w") as handle:
        json.dump(report, handle, indent=1, sort_keys=True)
    return path
