"""`kit audit`: the permission audit. Lists every identity that can write to each repo and flags all but two:
the Owner and the Gatekeeper App, which it reports as separate identities.

GitHub identities come from the GitHub interface (collaborators, teams, deploy keys, apps). Credentials on the Runner
host are found by looking for GitHub login files in the home folders of the kit's OS users: the runner and reviewer
users must hold none.
"""
import json
import os
import pwd
import time
from typing import Dict, List

from kit import github, host as hostmod
from kit.settings import Settings

CREDENTIAL_FILES = [".git-credentials", ".config/gh/hosts.yml"]


def classify(identity: Dict[str, str], owner: str, app_login: str) -> str:
    if identity["kind"] == "user" and owner and identity["name"] == owner:
        return "Owner"
    if identity["kind"] == "app" and app_login and identity["name"] == app_login:
        return "Gatekeeper App"
    return "unexpected"


def host_credentials(host: hostmod.Host) -> List[Dict[str, str]]:
    found = []
    for role in ("runner", "reviewer"):
        name = host.users().get(role)
        try:
            home = pwd.getpwnam(name).pw_dir if name else ""
        except KeyError:
            continue
        for rel in CREDENTIAL_FILES:
            if home and os.path.exists(os.path.join(home, rel)):
                found.append({"kind": "host credential", "name": "%s user: ~/%s" % (role, rel), "permission": "maybe write"})
    return found


def run(repos: List[str], settings: Settings, host: hostmod.Host, gh: github.GitHub) -> Dict[str, object]:
    owner = settings.role_login("owner")
    app = settings.role_login("gatekeeper", "app")
    app_login = (app + github.APP_SUFFIX) if app and not app.endswith(github.APP_SUFFIX) else app
    report = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "repos": {}, "ok": True}
    extra = host_credentials(host)
    for repo in repos:
        rows = []
        for identity in gh.write_identities(repo):
            rows.append(dict(identity, role=classify(identity, owner, app_login)))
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
            lines.append("  %s %-15s %-14s %-24s %s" % (mark, row["role"], row["kind"], row["name"], row["permission"]))
        if not any(r["role"] == "Owner" for r in rows):
            lines.append("  note: the Owner has no write access listed here")
    lines.append("")
    lines.append("PASS: only the Owner and the Gatekeeper App can write" if report["ok"] else
                 "FAIL: remove write access from every FLAG line; auto-merge stays off for these repos until the audit is clean")
    return "\n".join(lines)


def save(host: hostmod.Host, report: Dict[str, object]) -> str:
    folder = host.state_dir()
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "audit.json")
    with open(path, "w") as handle:
        json.dump(report, handle, indent=1, sort_keys=True)
    return path
