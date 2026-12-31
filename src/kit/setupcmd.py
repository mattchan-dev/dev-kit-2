"""Setup in as few steps as GitHub allows: `kit setup status` (what is done, what is missing, the next command for each),
`kit setup` (walks the missing steps for this machine's role and runs each after a yes), `kit setup features` (the
optional-feature tour), and the commands it strings together: `kit agent setup`, `kit lock add-host`, `kit host join`,
`kit reviewer setup`, `kit app add-key` and `kit github protect`.

What stays by hand, because GitHub needs a person: making the org and the Agent's account, clicking Create and Install
on the App, making the Agent's token, and the reviewer tool's own login. Docs: docs/setup/start-here.md.
"""
import base64
import fnmatch
import getpass
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from kit import appcmd, checks as checksmod, errors, features, friendly, github, gitutil, host as hostmod, hostsetup, launcher, lockfile, osusers, runner
from kit.cli import command, opt
from kit.settings import load_text

AGENT_CLONES = "~/kit-repos"
AGENT_USER = "kit-agent"
HOST_KEY = re.compile(r"ssh-ed25519 [A-Za-z0-9+/]+={0,2}")
HOST_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
REPO_NAME = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")


class Item(NamedTuple):
    area: str
    name: str
    state: str
    detail: str = ""
    fix: str = ""
    made_by: str = ""


HOST_SETUP = "host setup"


def api_base() -> str:
    return os.environ.get("KIT_GITHUB_API", "https://api.github.com").rstrip("/")


def web_base() -> str:
    return os.environ.get("KIT_GITHUB_WEB", "https://github.com").rstrip("/")


def client(token: str) -> github.RealGitHub:
    return github.RealGitHub(lambda: (token, time.time() + 3600), "", api_base())


def probe_path(path: str) -> Optional[bool]:
    """True or False when this user can tell whether path exists; None when a folder on the way is closed to it."""
    try:
        os.stat(path)
        return True
    except FileNotFoundError:
        parent = os.path.dirname(path)
        if parent and parent != path and probe_path(parent) is None:
            return None
        return False
    except PermissionError:
        return None
    except OSError:
        return False


def found(area: str, name: str, ok: Optional[bool], detail: str = "", fix: str = "", unknown: str = "", made_by: str = "") -> Item:
    if ok is None:
        return Item(area, name, "unknown", unknown or "cannot tell as %s; run this with sudo" % getpass.getuser(), fix, made_by)
    return Item(area, name, "ok" if ok else "missing", detail, "" if ok else fix, made_by)


def agent_token() -> str:
    """The Agent's token the way kit reads it: KIT_AGENT_GITHUB_TOKEN, else the token file `kit agent setup` writes."""
    return agent_token_and_problem()[0]


def agent_token_and_problem() -> Tuple[str, str]:
    """(the Agent's token or "", why there is none: "" when nothing is saved, else the reason, such as a token file that
    is not private)."""
    if not os.environ.get(github.AGENT_TOKEN_VAR, "").strip() and not os.path.exists(os.path.expanduser(github.AGENT_TOKEN_FILE)):
        return "", ""
    try:
        return github.gh_token_source(allow_gh=False)()[0], ""
    except errors.KitError as exc:
        return "", str(exc)


def state_lock(host: hostmod.Host, row) -> Optional[Dict[str, str]]:
    """kit.lock on the repo's target as the poll fetched it, read as the gatekeeper when an admin asks."""
    repo_dir = os.path.join(host.state_dir(), runner.slug(row.name), "repo")
    if probe_path(repo_dir) is not True:
        return None
    with launcher.reading_as_gatekeeper(host):
        tip = gitutil.rev("refs/remotes/origin/%s" % row.opts.get("target", "main"), cwd=repo_dir)
        text = gitutil.show(tip, "kit.lock", cwd=repo_dir) if tip else None
    return lockfile.parse(text) if text else None


def public_key(host: hostmod.Host) -> Optional[str]:
    path = host.signing_key() + ".pub"
    try:
        with open(path, encoding="utf-8") as handle:
            words = handle.read().split()
    except OSError:
        return None
    return " ".join(words[:2]) if len(words) >= 2 else None


def job_files(os_name: str) -> List[str]:
    if os_name == "macos":
        return ["/Library/LaunchDaemons/%s.%s.plist" % (hostsetup.LABEL, name) for name, _, _ in hostsetup.JOBS]
    return ["/etc/systemd/system/kit-%s.%s" % (name, "service" if schedule == "always" else "timer")
            for name, _, schedule in hostsetup.JOBS]


def host_items(host: hostmod.Host, os_name: str) -> List[Item]:
    area = "Runner host"
    config = hostmod.config_path()
    if not os.path.isfile(config):
        return [Item(area, "host setup", "missing", "no host config at %s" % config,
                     "sudo kit host setup --repo <org>/<repo> --apply")]
    items = [Item(area, "host config", "ok", config)]
    users = host.users()
    for role in ("runner", "gatekeeper", "reviewer"):
        items.append(found(area, "%s user (%s)" % (role, users[role]), osusers.entry(users[role]) is not None,
                           fix="sudo kit host setup --apply", made_by=HOST_SETUP))
    items.append(found(area, "launcher", os.path.isfile(friendly.INSTALLED_PYZ), friendly.INSTALLED_PYZ,
                       "sudo kit host setup --apply", made_by=HOST_SETUP))
    if os.path.isfile(friendly.INSTALLED_PYZ):
        update = launcher.update_source(host, friendly.INSTALLED_PYZ)
        source, why = update.source, update.why
        if source:
            items.append(Item(area, "launcher up to date", "missing", "every repo pins %s" % source[0].get("version", "?"),
                              "sudo kit host update-launcher"))
        elif update.current:
            items.append(Item(area, "launcher up to date", "ok", why))
        else:
            items.append(Item(area, "launcher up to date", "unknown", why, "sudo kit host check"))
    items.append(found(area, "signing key", probe_path(host.signing_key()), host.signing_key(), "sudo kit host setup --apply",
                       made_by=HOST_SETUP))
    row = host.github()
    items.append(found(area, "Gatekeeper App ids", bool(row.get("app-id") and row.get("installation-id")),
                       fix="sudo kit app create --org <org> (first host) or sudo kit app add-key (another host)"))
    key = row.get("app-key") or os.path.join(osusers.home(users["gatekeeper"]) or "~", ".kit", "gatekeeper-app.pem")
    items.append(found(area, "Gatekeeper App key", probe_path(key), key, "sudo kit app add-key"))
    jobs = [probe_path(path) for path in job_files(os_name)]
    items.append(found(area, "scheduled jobs", None if None in jobs else all(jobs), fix="sudo kit host setup --apply", made_by=HOST_SETUP))
    mine = public_key(host)
    for repo in host.repos():
        lock = state_lock(host, repo)
        name = "host key in %s's kit.lock" % repo.name
        if lock is None:
            items.append(Item(area, name, "unknown", "the poll has not fetched %s yet, or this user cannot read it" % repo.name,
                              "sudo kit setup status"))
            continue
        listed = lock.get("host-key." + host.name(), "")
        ok = bool(listed) and (mine is None or listed == mine)
        detail = "" if ok else ("kit.lock lists another key for %s" % host.name() if listed else "")
        items.append(Item(area, name, "ok" if ok else "missing", detail, "" if ok else "sudo kit host join"))
    if hostsetup.is_wsl():
        pid1 = subprocess.run(["ps", "-p", "1", "-o", "comm="], capture_output=True, text=True).stdout.strip()
        items.append(found(area, "WSL2 systemd", pid1 == "systemd", fix="set [boot] systemd=true in /etc/wsl.conf, then wsl --shutdown"))
    return items


def runner_only_item(gh, repo: str, rules: List[Dict], checks: List[str], app_id: int) -> Item:
    """Whether protect-main keeps everyone but the Gatekeeper App and admins from updating main. Unknown when this login may
    not see the bypass list, or when this machine does not know which App is the Gatekeeper's."""
    area, name = "GitHub", "%s main protected, quick check on the Runner" % repo
    apply = "kit github protect --repo %s --apply" % repo
    if not any(r.get("type") == "update" for r in rules) or "quick-check" in checks:
        return Item(area, name, "missing", "", apply)
    unseen = Item(area, name, "unknown", "only the Owner's login can see who may update main past the Runner", apply.replace(" --apply", ""))
    if gh is None:
        return unseen
    try:
        ruleset = named_ruleset(gh, repo, "protect-main", "branch")
    except errors.KitError:
        return unseen
    if ruleset is None or not any(r.get("type") == "update" and r.get("ruleset_id", ruleset.get("id")) == ruleset.get("id") for r in rules):
        return Item(area, name, "missing", "protect-main is not what limits who can update main", apply)
    if ruleset.get("bypass_actors") is None:
        return unseen
    apps = [b.get("actor_id") for b in ruleset["bypass_actors"] if b.get("actor_type") == "Integration"]
    others = other_updaters(ruleset, app_id) if app_id else [o for o in other_updaters(ruleset, 0) if not o.startswith("Integration ")]
    if others:
        return Item(area, name, "missing", "%s can update main past the Runner" % ", ".join(others),
                    "take them off the bypass list of protect-main in the repo's settings on GitHub")
    if not app_id and apps:
        return Item(area, name, "unknown", "this machine does not know the Gatekeeper App's id, so it cannot tell whether App %s is the "
                    "Gatekeeper's" % ", ".join(str(a) for a in apps), "run `kit setup status` on the Runner host")
    if app_id not in apps:
        return Item(area, name, "missing", "the Gatekeeper App is not on the bypass list of protect-main", apply)
    if not any(bypasses_pushes(b) for b in ruleset["bypass_actors"] if b.get("actor_type") == "Integration" and b.get("actor_id") == app_id):
        return Item(area, name, "missing", "the Gatekeeper App may bypass protect-main only for PRs, so its merges are refused", apply)
    return Item(area, name, "ok")


def github_items(repos: List[str], token: str, app_id: int = 0) -> List[Item]:
    area = "GitHub"
    items = []
    gh = client(token) if token else None
    for repo in repos:
        try:
            rules = (gh._call("GET", "/repos/%s/rules/branches/main" % repo) if gh else
                     anonymous_get("/repos/%s/rules/branches/main" % repo))
            settings = main_settings(gh, repo)
        except errors.KitError as exc:
            items.append(Item(area, "%s main protected" % repo, "unknown", str(exc), "kit github protect --repo %s" % repo))
            continue
        checks = [c.get("context") for r in rules or [] if r.get("type") == "required_status_checks"
                  for c in (r.get("parameters") or {}).get("required_status_checks", [])]
        if settings and not checksmod.quick_check_on_github(settings):
            items.append(runner_only_item(gh, repo, rules or [], checks, app_id))
            continue
        items.append(found(area, "%s main requires quick-check" % repo, "quick-check" in checks,
                           fix="kit github protect --repo %s --apply" % repo))
    return items


class GitHubGetError(errors.KitError):
    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


def anonymous_get(path: str):
    request = urllib.request.Request(api_base() + path, headers={"Accept": "application/vnd.github+json", "User-Agent": "dev-kit-2"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read() or b"null")
    except (OSError, ValueError) as exc:
        status = getattr(exc, "code", None)
        raise GitHubGetError("GitHub GET %s failed: %s" % (path, status or getattr(exc, "reason", exc)),
                             status if isinstance(status, int) else None)


def agent_items(root: Optional[str], settings, offline: bool = False) -> List[Item]:
    area = "Agent"
    token, problem = agent_token_and_problem()
    items = [found(area, "agent token", bool(token), problem, fix="kit agent setup --repo <org>/<repo>")]
    want = settings.role_login("agent") if settings else ""
    if token and want and not offline:
        try:
            login = client(token).login
            items.append(found(area, "token logs in as the agent (%s)" % want, github.same_login(login, want),
                               "it logs in as %s" % login, "kit agent setup --repo <org>/<repo> (with the Agent account's token)"))
        except errors.KitError as exc:
            items.append(Item(area, "token works", "missing", str(exc), "kit agent setup"))
    if root:
        origin = gitutil.run(["remote", "get-url", "origin"], cwd=root, check=False).stdout.strip()
        upstream = gitutil.run(["remote", "get-url", "upstream"], cwd=root, check=False).stdout.strip()
        if want:
            items.append(found(area, "origin is the agent's fork", ("/%s/" % want.lower()) in origin.lower().replace(":", "/"),
                               origin or "no origin", "kit agent setup --repo <org>/<repo>"))
        items.append(found(area, "upstream remote", bool(upstream), upstream, "git remote add upstream <org repo url>"))
    items.append(found(area, "agent wake (kit watch)", features.watch_installed(), fix="kit watch install --agent codex"))
    return items


def project_items(root: str, settings) -> List[Item]:
    area = "Project"
    items = []
    for role in ("owner", "agent"):
        login = settings.role_login(role)
        items.append(found(area, "%s role" % role, bool(login) and "<" not in login, login, "Owner: fill the `role %s` row in kit-settings" % role))
    try:
        with open(os.path.join(root, "kit.lock"), encoding="utf-8") as handle:
            lock = lockfile.parse(handle.read())
    except OSError:
        lock = {}
    hosts = sorted(k.split(".", 1)[1] for k in lock if k.startswith("host-key."))
    items.append(found(area, "a Runner host key in kit.lock", bool(hosts), ", ".join(hosts), "on the Runner host: sudo kit host join"))
    for feature in features.off(settings):
        if feature.has_state and feature.fits(root, settings)[0]:
            items.append(Item(area, "optional: %s" % feature.title, "off", feature.what, "kit setup features"))
    return items


def render(items: List[Item]) -> str:
    marks = {"ok": "ok  ", "missing": "TODO", "unknown": "??  ", "off": "off "}
    lines, area = [], ""
    for item in items:
        if item.area != area:
            area = item.area
            lines += ["", area + ":"]
        line = "  %s %s" % (marks[item.state], item.name)
        if item.detail and item.state != "ok":
            line += " (%s)" % item.detail
        elif item.detail:
            line += ": %s" % item.detail
        lines.append(line)
        if item.fix and item.state in ("missing", "unknown"):
            lines.append("       next: %s" % item.fix)
    todo = [i for i in items if i.state == "missing"]
    lines += ["", "Everything is set up." if not todo else "%d step%s to go. `kit setup` walks them." % (len(todo), "" if len(todo) == 1 else "s")]
    return "\n".join(lines).lstrip("\n")


def here() -> Tuple[Optional[str], object]:
    proc = gitutil.run(["rev-parse", "--show-toplevel"], cwd=os.getcwd(), check=False)
    root = proc.stdout.strip() if proc.returncode == 0 else None
    settings = None
    if root and os.path.isfile(os.path.join(root, "kit-settings")):
        with open(os.path.join(root, "kit-settings"), encoding="utf-8") as handle:
            settings = load_text(handle.read())
    return root, settings


def collect(offline: bool) -> List[Item]:
    root, settings = here()
    items: List[Item] = []
    host = hostmod.load()
    if os.path.isfile(hostmod.config_path()) or osusers.is_admin():
        items += host_items(host, this_os())
    if settings is not None:
        items += project_items(root, settings)
    token, token_problem = agent_token_and_problem()
    if token or token_problem:
        items += agent_items(root if settings is not None else None, settings, offline)
    if not offline:
        repos = [row.name for row in host.repos()]
        if settings is not None and not repos:
            from kit import prcmd
            try:
                repos = [prcmd.detect_repo(root, settings)]
            except errors.KitError:
                repos = []
        if repos:
            app_id = host.github().get("app-id", "")
            items += github_items(repos, agent_token(), int(app_id) if app_id.isdigit() else 0)
    if not items:
        items.append(Item("This machine", "nothing to check here", "missing",
                          "not a Runner host and not inside a kit project",
                          "sudo kit setup (a Runner host), or cd into a project's clone"))
    return items


@command("setup status", "Show what is set up and what is missing on this machine and its repos, with the next command for each",
         "kit setup status --offline", [opt("--offline", action="store_true", help="skip the checks that ask GitHub")],
         runnable_example=False)
def cmd_setup_status(args) -> int:
    items = collect(args.offline)
    print(render(items))
    return 1 if any(i.state == "missing" for i in items) else 0


@command("setup enroll", "Preview adding one project or host to automatic releases from the release source Agent clone",
         "kit setup enroll --repo my-org/my-app",
         [opt("--repo"), opt("--host"), opt("--dir", default=AGENT_CLONES, help="folder containing the Agent clones"),
          opt("--primary", help="existing signing Runner for the new project"),
          opt("--request", action="store_true", help="ask the primary Runner for one Owner decision in the release issue"),
          opt("--prepare", action="store_true", help="prepare kit-settings in separate PR worktrees without pushing")],
         runnable_example=False)
def cmd_setup_enroll(args) -> int:
    from pathlib import Path
    from kit import enroll
    return enroll.enroll(Path(gitutil.toplevel()), Path(args.dir).expanduser().resolve(), args.repo, args.host, args.prepare,
                         args.primary, args.request)


def yes_no(question: str, default: bool, assume: Optional[bool] = None) -> bool:
    if assume is not None:
        print("%s %s" % (question, "yes" if assume else "no"))
        return assume
    if not sys.stdin.isatty():
        print("%s (no terminal to ask: %s)" % (question, "yes" if default else "no"))
        return default
    answer = input("%s [%s] " % (question, "Y/n" if default else "y/N")).strip().lower()
    return default if not answer else answer.startswith("y")


@command("setup features", "Tour the optional kit features that are off in this project and turn on the ones you want",
         "kit setup features --list", [opt("--list", action="store_true", help="only list them; change nothing"),
                                       opt("--yes", action="store_true", help="turn on every feature the kit thinks fits")])
def cmd_setup_features(args) -> int:
    root, settings = here()
    if settings is None:
        raise errors.KitError("no kit-settings here; run this in a project's clone (after `kit install`)")
    if args.list:
        for feature in features.off(settings):
            fit, why = feature.fits(root, settings)
            print("%s: %s\n  %s: %s" % (feature.title, feature.what, "fits" if fit else "probably not now", why))
        return 0
    on, left = features.tour(root, lambda q, d: yes_no(q, d, (d if args.yes else None)))
    print("")
    print("Turned on: %s" % (", ".join(on) or "nothing"))
    if on:
        print("kit-settings is an Owner-only file: commit it and open the PR (`kit pr`); the Owner approves it there.")
    if left:
        print("Left off: %s. `kit setup status` lists them; `kit setup features` asks again." % ", ".join(left))
    return 0


class Step(NamedTuple):
    """needed says whether to run the step: True, False (already done), or a reason to skip it for now."""
    name: str
    needed: Callable[[], object]
    argv: List[str]
    why: str


def kit_argv() -> List[str]:
    pyz = runner.running_pyz()
    return [sys.executable, pyz] if pyz else [sys.executable, "-m", "kit"]


def this_os() -> str:
    return "macos" if sys.platform == "darwin" else "linux"


def host_setup_needed(repos: List[str], with_agent: bool) -> bool:
    """Whether `kit host setup --apply` has work left: no host config, a repo it does not serve yet, the agent user
    asked for but missing, or a piece `kit setup status` finds missing that host setup makes."""
    if not os.path.isfile(hostmod.config_path()):
        return True
    host = hostmod.load()
    served = {row.name for row in host.repos()}
    if any(repo not in served for repo in repos) or (with_agent and osusers.entry(AGENT_USER) is None):
        return True
    return any(item.state == "missing" and item.made_by == HOST_SETUP for item in host_items(host, this_os()))


def host_key_listed() -> bool:
    """Whether every served repo's kit.lock (as the poll fetched it) lists this host's key."""
    host = hostmod.load()
    mine = public_key(host)
    for row in host.repos():
        lock = state_lock(host, row)
        listed = lock.get("host-key." + host.name(), "") if lock else ""
        if not listed or (mine is not None and listed != mine):
            return False
    return bool(host.repos())


def launcher_step_needed() -> object:
    update = launcher.update_source(hostmod.load(), friendly.INSTALLED_PYZ)
    if update.current:
        return False
    if update.source is None:
        return "%s; `sudo kit host update-launcher` once it is" % update.why
    if not launcher.has_setup(update.source[1]):
        return ("the repos pin %s, which has no `kit setup`: as the launcher it would take `kit setup` away until the pin "
                "moves. Run `sudo kit host update-launcher` yourself if you want it anyway" % update.source[0].get("version", "?"))
    return True


def host_key_step_needed() -> object:
    """kit host join opens the kit.lock PR only from the Agent's clone on this machine; without one it can only print
    the line, so the step says so instead of failing."""
    if host_key_listed():
        return False
    agent_home = osusers.home(AGENT_USER)
    clones = [os.path.join(agent_home, "kit-repos", row.name.split("/")[1]) for row in hostmod.load().repos()] if agent_home else []
    if clones and all(os.path.isdir(os.path.join(clone, ".git")) for clone in clones):
        return True
    return ("the Agent's clone is not on this machine yet, so `kit host join` could only print the kit.lock line. Run "
            "`kit setup --role agent` as the agent user, then `sudo kit setup` again; or run `sudo kit host join` and add "
            "the line it prints from any agent clone")


FIRST_OR_ANOTHER = ("pass --first-host (the org's first Runner host: creates the Gatekeeper App) or --another-host (the org "
                    "has the App: adds this host's key)")


def host_kind(args) -> Optional[str]:
    """first or another (Runner host in the org), from the flags, else asked once on a terminal; None when unknown."""
    if args.first_host:
        return "first"
    if getattr(args, "another_host", False):
        return "another"
    if not getattr(args, "asked_kind", None) and not args.yes and not args.dry_run and sys.stdin.isatty():
        args.asked_kind = "first" if yes_no("Is this the org's first Runner host (it has no Gatekeeper App yet)?", True) else "another"
    return getattr(args, "asked_kind", None)


def app_step_needed(args, this_step: str) -> object:
    if hostmod.load().github().get("app-id"):
        return False
    kind = host_kind(args)
    if kind is None:
        return "not known whether the org has an App yet: " + FIRST_OR_ANOTHER
    if kind != this_step:
        return ("only on the org's first Runner host (--first-host)" if this_step == "first"
                else "does not apply: the step before creates the App and its key")
    return True


def host_steps(args) -> List[Step]:
    host = hostmod.load()
    kit = kit_argv() if osusers.is_admin() else ["sudo"] + kit_argv()
    org = args.repo[0].split("/")[0] if args.repo else (host.repos()[0].name.split("/")[0] if host.repos() else "")
    if not org:
        raise errors.KitError("kit setup --role host needs the repo it serves: sudo kit setup --role host --repo <org>/<repo> "
                              "(the Gatekeeper App and the jobs are made for that org)")
    with_agent = ["--with-agent"] if args.with_agent else []
    steps = [
        Step(HOST_SETUP, lambda: host_setup_needed(args.repo, args.with_agent),
             kit + ["host", "setup", "--apply"] + sum((["--repo", r] for r in args.repo), []) + with_agent
             + (["--name", args.name] if args.name else []),
             "OS users, sudo rule, signing key, scheduled jobs"),
        Step("Gatekeeper App (first host)", lambda: app_step_needed(args, "first"),
             kit + ["app", "create", "--org", org], "one click on GitHub; the kit then finds the install and fills the host row"),
        Step("Gatekeeper App key (another host)", lambda: app_step_needed(args, "another"),
             kit + ["app", "add-key", "--org", org], "one download on GitHub; the kit moves the key into place"),
        Step("host key in kit.lock", host_key_step_needed, kit + ["host", "join"],
             "opens the kit.lock PR as the Agent, or prints the line"),
        Step("launcher", launcher_step_needed,
             kit + ["host", "update-launcher"], "the kit the repos pin"),
        Step("check", lambda: True, ["sudo", "-u", hostmod.load().users()["gatekeeper"], "-H"] + [sys.executable, friendly.INSTALLED_PYZ, "host", "check"],
             "the runner and reviewer users can read none of the keys"),
    ]
    return steps


def agent_steps(args) -> List[Step]:
    if not args.repo:
        raise errors.KitError("kit setup --role agent needs the repo: kit setup --role agent --repo <org>/<repo>. "
                              "Another role? A Runner host: sudo kit setup --role host --repo <org>/<repo>; a project: "
                              "run kit setup inside its clone (docs/setup/start-here.md)")
    kit = kit_argv()
    clones = [os.path.expanduser(os.path.join(AGENT_CLONES, repo.split("/")[1])) for repo in args.repo]
    return [Step("agent token, fork and clone", lambda: not agent_token() or not all(os.path.isdir(os.path.join(c, ".git")) for c in clones),
                 kit + ["agent", "setup"] + sum((["--repo", r] for r in args.repo), []),
                 "the Agent's token (hidden input), its fork and its main clone"),
            Step("agent wake", lambda: not features.watch_installed(), ["sh", "-c", "cd %s && %s watch install --agent codex" % (
                shlex.quote(clones[0]), " ".join(shlex.quote(w) for w in kit))], "start an agent session when a PR waits on it")]


def project_steps(args) -> List[Step]:
    kit = kit_argv()
    root, settings = here()
    fresh = settings is None
    assume = ["--yes"] if args.yes else []
    return [Step("install the kit", lambda: fresh, kit + ["install"] + assume,
                 "kit.pyz, kit.lock, kit-settings, docs and the quick check, then a short tour of the optional features "
                 "(its yes rows go in the install commit)"),
            Step("optional features", lambda: "does not apply: the tour runs inside kit install" if fresh else True,
                 kit + ["setup", "features"] + assume,
                 "a short tour; each yes becomes a kit-settings line"),
            Step("open the install PR", lambda: fresh, kit + ["pr", "--summary", "Install dev-kit"], "the Owner merges this first PR by hand")]


def guess_role() -> str:
    if osusers.is_admin():
        return "host"
    root, settings = here()
    if root:
        return "project"
    return "agent"


ORG_STEPS = ("Make the GitHub organization (only a person can): open %s/account/organizations/new?plan=free , pick the "
             "Free plan and name it %s, then move or create the repos there. In its Settings > Member privileges allow "
             "forking of private repos (docs/setup/github-app.md, section 1).")
AGENT_STEPS = ("Make the Agent's own GitHub account (only a person can): in a private browser window open %s/signup , use an "
               "email that is not yours, turn on two-factor sign-in, then put its login in kit-settings as `role agent "
               "github=<login>` (the Owner approves that line).")


def account_problems(org: str, agent_login: Optional[str], get: Callable[[str], object]) -> List[str]:
    """What a person must make on GitHub before setup can go on: the org, and the Agent's account. Each problem is the
    instruction to fix it. A check that cannot reach GitHub says nothing rather than guess; agent_login None means
    kit-settings could not be read (a private repo read without a token), so the Agent's account is not judged."""
    problems = []
    if org:
        try:
            found_org = get("/orgs/%s" % org)
        except errors.KitError as exc:
            found_org = None if getattr(exc, "status", None) == 404 else {}
        if found_org is None:
            problems.append(ORG_STEPS % (web_base(), org))
    if agent_login is None:
        return problems
    if not agent_login or "<" in agent_login:
        problems.append(AGENT_STEPS % web_base())
    else:
        try:
            get("/users/%s" % agent_login)
        except errors.KitError as exc:
            if getattr(exc, "status", None) == 404:
                problems.append("kit-settings names %s as the agent, but GitHub has no such account. %s"
                                % (agent_login, AGENT_STEPS % web_base()))
    return problems


def agent_login_for(repo: str) -> Optional[str]:
    """The agent login kit-settings names: from this clone, else read from GitHub; None when it cannot be read."""
    root, settings = here()
    if settings is not None:
        return settings.role_login("agent")
    if not repo:
        return None
    try:
        data = anonymous_get("/repos/%s/contents/kit-settings" % repo)
        return load_text(base64.b64decode(data.get("content", "")).decode("utf-8")).role_login("agent")
    except (errors.KitError, ValueError, UnicodeDecodeError, AttributeError):
        return None


def wait_for_accounts(repo: str, assume: Optional[bool]) -> None:
    org = repo.split("/")[0] if repo else ""
    while True:
        problems = account_problems(org, agent_login_for(repo), anonymous_get)
        if not problems:
            return
        print("")
        print("Before setup can go on:")
        for problem in problems:
            print("  - " + problem)
        if assume is not None or not sys.stdin.isatty():
            raise errors.KitError("make the account(s) above on GitHub, then run `kit setup` again")
        input("Press Enter when that is done (Ctrl-C to stop) ")


@command("setup", "Walk the setup steps for this machine's role (Runner host, agent or project) and run each after a yes",
         "kit setup --role host --repo my-org/my-app --first-host",
         [opt("--role", choices=["host", "agent", "project"], help="default: host as an admin, project inside a clone, else agent"),
          opt("--repo", action="append", default=[], help="repo to serve or work on (repeatable)"),
          opt("--first-host", action="store_true", help="the org has no Gatekeeper App yet: create it"),
          opt("--another-host", action="store_true", help="the org has its Gatekeeper App: add this host's key"),
          opt("--with-agent", action="store_true", help="host: also make the agent OS user (kit-agent) on this machine"),
          opt("--name", default="", help="host: this host's name"),
          opt("--yes", action="store_true", help="run every step without asking"),
          opt("--dry-run", action="store_true", help="only list the steps")], runnable_example=False)
def cmd_setup(args) -> int:
    role = args.role or guess_role()
    if role == "host" and not args.dry_run and not osusers.is_admin():
        print("Setting up a Runner host needs an admin; running it again with sudo.")
        argv = ["sudo"] + kit_argv() + sys.argv[1:]
        os.execvp(argv[0], argv)
    if not args.dry_run:
        repo = args.repo[0] if args.repo else (hostmod.load().repos()[0].name if hostmod.load().repos() else "")
        wait_for_accounts(repo, True if args.yes else None)
    steps = {"host": host_steps, "agent": agent_steps, "project": project_steps}[role](args)
    print("kit setup for a %s. Each step says what it does; say no to skip it." % {"host": "Runner host", "agent": "agent machine",
                                                                                   "project": "project"}[role])
    for number, step in enumerate(steps, 1):
        unreadable = ""
        try:
            needed = step.needed()
        except (errors.KitError, OSError) as exc:
            needed, unreadable = True, str(exc)
        print("")
        print("%d. %s: %s" % (number, step.name, step.why))
        if unreadable:
            print("   cannot tell whether it is done (%s); offering it anyway" % unreadable)
        if isinstance(needed, str):
            print("   skipped for now: " + needed)
            continue
        if not needed:
            print("   already done")
            continue
        line = " ".join(shlex.quote(a) for a in step.argv)
        if args.dry_run:
            print("   $ " + line)
            continue
        if not yes_no("   run `%s`?" % line, True, True if args.yes else None):
            continue
        code = subprocess.run(step.argv).returncode
        if code != 0:
            print("   that step failed (exit %d). Fix what it says, then run `kit setup` again; done steps are skipped." % code)
            return code
    print("")
    left_to_commit = uncommitted_settings() if role == "project" else ""
    if left_to_commit:
        print("kit-settings has changes that are not committed yet (%s): put them on a branch and open the PR with "
              "`kit pr`; the Owner approves kit-settings." % left_to_commit)
    print("Done. `kit setup status` shows what is left, if anything.")
    return 0


def uncommitted_settings() -> str:
    """The checked-out branch, when this project's kit-settings has uncommitted changes; else ""."""
    root, _ = here()
    if not root:
        return ""
    if not gitutil.run(["status", "--porcelain", "--", "kit-settings"], cwd=root, check=False).stdout.strip():
        return ""
    return "on branch %s" % (gitutil.current_branch(root) or "?")


def write_private(path: str, text: str) -> None:
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    temp = path + ".new"
    if os.path.lexists(temp):
        os.unlink(temp)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temp, path)


def token_link(host_name: str) -> str:
    return "%s/settings/tokens/new?%s" % (web_base(), urllib.parse.urlencode(
        {"scopes": "repo,workflow", "description": "kit agent (%s)" % host_name}))


def main_settings(gh: Optional[github.RealGitHub], repo: str):
    """kit-settings on main; None when main has no such file. Raises when that is not known."""
    path = "/repos/%s/contents/kit-settings?ref=main" % repo
    try:
        data = gh._call("GET", path) if gh else anonymous_get(path)
    except errors.KitError as exc:
        if str(exc).endswith(("HTTP 404", "failed: 404")):
            return None
        raise
    if data.get("encoding") != "base64" or "content" not in data:
        raise errors.KitError("%s: GitHub answered without the text of kit-settings on main" % repo)
    try:
        raw = base64.b64decode("".join(data["content"].split()), validate=True)
        text = raw.decode("utf-8")
        if not text.strip():
            raise ValueError("it is empty")
        if data.get("size", len(raw)) != len(raw):
            raise ValueError("GitHub sent %d of its %d bytes" % (len(raw), data["size"]))
        return load_text(text)
    except ValueError as exc:
        raise errors.KitError("%s: kit-settings on main could not be read: %s" % (repo, exc))


def remote_settings(gh: Optional[github.RealGitHub], repo: str):
    try:
        return main_settings(gh, repo)
    except errors.KitError:
        return None


def ensure_fork(gh: github.RealGitHub, repo: str, login: str, name: str, wait_s: float = 60, sleep=time.sleep) -> str:
    fork = "%s/%s" % (login, name)
    try:
        gh._call("GET", "/repos/%s" % fork)
        return fork
    except errors.KitError:
        pass
    gh._call("POST", "/repos/%s/forks" % repo, {"name": name, "default_branch_only": True})
    waited = 0.0
    while True:
        try:
            gh._call("GET", "/repos/%s" % fork)
            return fork
        except errors.KitError:
            if waited >= wait_s:
                raise errors.KitError("GitHub has not finished making the fork %s; run `kit agent setup` again in a minute" % fork)
            sleep(2)
            waited += 2


def credential_helper(login: str, token_file: str) -> str:
    return "!f() { test \"$1\" = get && echo username=%s && echo \"password=$(cat %s)\"; }; f" % (shlex.quote(login), shlex.quote(token_file))


def ensure_clone(folder: str, fork_url: str, upstream_url: str, login: str, token_file: str) -> str:
    if not os.path.isdir(os.path.join(folder, ".git")):
        os.makedirs(os.path.dirname(folder), exist_ok=True)
        gitutil.run(["-c", "credential.helper=" + credential_helper(login, token_file), "clone", "-q", fork_url, folder], cwd=os.path.dirname(folder))
    gitutil.run(["config", "credential.https://github.com.helper", credential_helper(login, token_file)], cwd=folder)
    remotes = gitutil.out(["remote"], cwd=folder).split()
    gitutil.run(["remote", "set-url" if "origin" in remotes else "add", "origin", fork_url], cwd=folder)
    gitutil.run(["remote", "set-url" if "upstream" in remotes else "add", "upstream", upstream_url], cwd=folder)
    gitutil.run(["fetch", "-q", "upstream"], cwd=folder, check=False)
    return folder


@command("agent setup", "As the agent OS user: save the Agent's token (hidden input, mode 600), fork each repo and make one "
         "main clone per repo with origin = the fork and upstream = the org repo",
         "kit agent setup --repo my-org/my-app",
         [opt("--repo", action="append", default=[], required=True, help="the org repo (repeatable)"),
          opt("--fork-name", default="", help="name for the fork when it must differ from the repo's (one --repo only)"),
          opt("--dir", default=AGENT_CLONES, help="where the main clones go (default ~/kit-repos)")], runnable_example=False)
def cmd_agent_setup(args) -> int:
    for repo in args.repo:
        if not REPO_NAME.fullmatch(repo):
            raise errors.KitError("--repo is <org>/<name>; got %r" % repo)
    token_file = os.path.expanduser(github.AGENT_TOKEN_FILE)
    token = agent_token()
    if not token:
        print("The Agent's GitHub token. In a browser signed in as the Agent account (not your own), open:")
        print("  " + token_link(os.uname().nodename.split(".")[0]))
        print("pick an expiry, click Generate, and paste the token here.")
        if not sys.stdin.isatty():
            raise errors.KitError("no terminal to paste the token into; run `kit agent setup` in a terminal, or export "
                                  "KIT_AGENT_GITHUB_TOKEN=<token> first")
        token = getpass.getpass("Agent token (hidden): ").strip()
        if not token:
            raise errors.KitError("no token given; nothing saved")
    gh = client(token)
    login = gh.login
    for repo in args.repo:
        settings = remote_settings(gh, repo)
        want = settings.role_login("agent") if settings else ""
        if want and not github.same_login(login, want):
            raise errors.KitError("that token logs in as %s, but %s's kit-settings names %s as the agent; nothing saved. Make the "
                                  "token while signed in as %s" % (login, repo, want, want))
    write_private(token_file, token + "\n")
    print("saved the token for %s in %s (mode 600; kit reads it when KIT_AGENT_GITHUB_TOKEN is not set)" % (login, token_file))
    for repo in args.repo:
        name = args.fork_name if args.fork_name and len(args.repo) == 1 else repo.split("/")[1]
        fork = ensure_fork(gh, repo, login, name)
        folder = os.path.join(os.path.expanduser(args.dir), repo.split("/")[1])
        ensure_clone(folder, "%s/%s.git" % (web_base(), fork), "%s/%s.git" % (web_base(), repo), login, token_file)
        print("%s: fork %s, main clone %s (origin = fork, upstream = %s). PR worktrees go beside it as %s-pr-<branch>."
              % (repo, fork, folder, repo, os.path.basename(folder)))
    print("Next, in a main clone: kit watch install --agent codex")
    return 0


def add_host_line(text: str, name: str, key: str) -> str:
    """kit.lock with host-key.<name>=<key>, replacing an old line for that name; every other line kept."""
    line = "host-key.%s=%s" % (name, key)
    out, placed = [], False
    for raw in text.splitlines():
        if raw.startswith("host-key.%s=" % name):
            if not placed:
                out.append(line)
                placed = True
            continue
        out.append(raw)
    if not placed:
        out.append(line)
    return "\n".join(out) + "\n"


@command("lock add-host", "Add or replace a Runner host's signing key in this clone's kit.lock, on its own branch (then `kit pr`)",
         "kit lock add-host thinkpad \"ssh-ed25519 AAAAC3...\"",
         [opt("name", help="the host's name"), opt("key", help="its public key, as `kit host keygen` prints it")],
         runnable_example=False)
def cmd_lock_add_host(args) -> int:
    key = args.key.split("=", 1)[1] if args.key.startswith("host-key.") else args.key
    if not HOST_NAME.fullmatch(args.name) or not HOST_KEY.fullmatch(key.strip()):
        raise errors.KitError("expected a host name (lowercase letters, digits, dashes) and an ssh-ed25519 public key")
    root = gitutil.toplevel()
    path = os.path.join(root, "kit.lock")
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    new = add_host_line(text, args.name, key.strip())
    if new == text:
        print("kit.lock already lists that key for %s" % args.name)
        return 0
    own_branch = "kit/host-key-%s" % args.name
    branch = gitutil.current_branch(root)
    if branch in ("main", "master", "") or branch is None:
        gitutil.run(["checkout", "-q", "-B", own_branch], cwd=root)
    elif branch != own_branch:
        raise errors.KitError("this clone is on %s; kit.lock is Owner-only, so its host line goes in its own PR. Switch to main "
                              "first (git checkout main), then run this again" % branch)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(new)
    gitutil.run(["add", "kit.lock"], cwd=root)
    gitutil.run(["commit", "-q", "-m", "Add the %s Runner host's signing key to kit.lock" % args.name], cwd=root)
    print("committed on %s. Next: kit pr --summary \"Add the %s Runner host\" (kit.lock is Owner-only: the Owner approves it)"
          % (own_branch, args.name))
    return 0


def sudo_as_argv(user: str, argv: List[str]) -> List[str]:
    return ["sudo", "-u", user, "-H"] + argv


def host_key_pr_script(clone: str, name: str, key: str, target: str) -> str:
    """bash, run as the Agent: a fresh worktree beside its clone (anything left at that path from an earlier run is removed
    first), the kit.lock line and the PR from there, then the worktree is removed again; exits with the PR step's code."""
    return ("cd {clone} && git fetch -q upstream && {{ git worktree remove --force {wt} 2>/dev/null; rm -rf {wt}; "
            "git worktree prune; }} && git worktree add -q -B kit/host-key-{name} {wt} upstream/{target} && "
            "(cd {wt} && kit lock add-host {name} {key} && kit pr --summary {summary}); made=$?; "
            "git worktree remove --force {wt}; exit $made").format(
        clone=shlex.quote(clone), wt=shlex.quote("%s-pr-host-key-%s" % (clone, name)), name=shlex.quote(name),
        target=shlex.quote(target), key=shlex.quote(key), summary=shlex.quote("Add the %s Runner host's signing key" % name))


@command("host join", "Admin: make this host's signing key (kept if it exists) and add it to each repo's kit.lock: as the "
         "Agent through `kit pr` when this machine has the agent user and its clone, else print the line",
         "kit host join --dry-run", [opt("--agent-user", default=AGENT_USER), opt("--dry-run", action="store_true")],
         runnable_example=False)
def cmd_host_join(args) -> int:
    host = hostmod.load()
    gatekeeper = host.users()["gatekeeper"]
    kit = [sys.executable, friendly.INSTALLED_PYZ if os.path.isfile(friendly.INSTALLED_PYZ) else (runner.running_pyz() or "kit.pyz")]
    keygen = sudo_as_argv(gatekeeper, kit + ["host", "keygen"])
    if args.dry_run:
        print("$ " + " ".join(shlex.quote(a) for a in keygen) + "   (makes the key if there is none, prints its kit.lock line)")
        print("then, for each repo: the kit.lock PR from the Agent's clone, or the line to add by hand")
        return 0
    proc = subprocess.run(keygen, capture_output=True, text=True, cwd="/")
    line = proc.stdout.strip().splitlines()[-1] if proc.returncode == 0 and proc.stdout.strip() else ""
    if not line.startswith("host-key."):
        raise errors.KitError("could not make or read this host's key as %s: %s" % (gatekeeper, proc.stderr.strip() or proc.stdout.strip()))
    name, key = line[len("host-key."):].split("=", 1)
    if not HOST_NAME.fullmatch(name) or not HOST_KEY.fullmatch(key.strip()):
        raise errors.KitError("`kit host keygen` printed an unexpected line as %s: %r" % (gatekeeper, line))
    print(line)
    agent_home = osusers.home(args.agent_user)
    left = []
    for repo in host.repos():
        lock = state_lock(host, repo)
        if lock and lock.get("host-key." + name) == key:
            print("%s: kit.lock already lists this host" % repo.name)
            continue
        clone = os.path.join(agent_home, "kit-repos", repo.name.split("/")[1]) if agent_home else ""
        if not clone or not os.path.isdir(os.path.join(clone, ".git")):
            left.append(repo.name)
            continue
        script = host_key_pr_script(clone, name, key, repo.opts.get("target", "main"))
        argv = sudo_as_argv(args.agent_user, ["bash", "-lc", script])
        if subprocess.run(argv, cwd="/").returncode != 0:
            left.append(repo.name)
    for repo in left:
        print("%s: add this line to kit.lock in a PR (Owner-only file), from an agent clone: kit lock add-host %s %s && kit pr"
              % (repo, name, shlex.quote(key)))
    print("After the Owner merges it: kit host switch %s, when this host takes over from another." % name)
    return 1 if left else 0


@command("reviewer setup", "Admin: get a peer-review tool ready on this Runner host: log it in as the reviewer user, then "
         "test it as the gatekeeper", "kit reviewer setup claude --repo my-org/my-app",
         [opt("tool", choices=["claude", "codex"]), opt("--repo", required=True)], runnable_example=False)
def cmd_reviewer_setup(args) -> int:
    host = hostmod.load()
    users = host.users()
    reviewer = users["reviewer"]
    home = osusers.home(reviewer)
    if home is None:
        raise errors.KitError("the reviewer user %s does not exist; run `sudo kit host setup --apply` first" % reviewer)
    found_tool = subprocess.run(sudo_as_argv(reviewer, ["bash", "-lc", "command -v %s" % args.tool]), capture_output=True, cwd="/")
    if found_tool.returncode != 0:
        raise errors.KitError("%s is not on the reviewer user's PATH. Install it for %s (for example `sudo -u %s -H bash -lc "
                              "'curl -fsSL https://claude.ai/install.sh | bash'` for claude), then run this again"
                              % (args.tool, reviewer, reviewer))
    logins = {"claude": [".claude/.credentials.json", ".claude.json"], "codex": [".codex/auth.json"]}[args.tool]
    if not any(probe_path(os.path.join(home, p)) for p in logins):
        print("Log %s in as %s now. When it is ready, quit it (/exit for claude)." % (args.tool, reviewer))
        login = {"claude": "claude", "codex": "codex login"}[args.tool]
        subprocess.run(sudo_as_argv(reviewer, ["bash", "-lc", login]), cwd="/")
    test = sudo_as_argv(users["gatekeeper"], [sys.executable, friendly.INSTALLED_PYZ, "peer-review", "--test", args.tool, "--repo", args.repo])
    code = subprocess.run(test, cwd="/").returncode
    if code == 0:
        print("Its reviews are advice until the Owner sets trusted=yes on the `reviewer %s` row in kit-settings." % args.tool)
    return code


DOWNLOAD_NAME = re.compile(r".*\.private-key\.pem$")


def wait_for_pem(folder: str, since: float, slug: str, timeout: float, sleep=time.sleep) -> str:
    waited = 0.0
    while waited <= timeout:
        try:
            names = os.listdir(folder)
        except OSError as exc:
            raise errors.KitError("cannot read %s (%s); pass --from <folder the browser saves to>" % (folder, exc.strerror))
        for name in sorted(names):
            path = os.path.join(folder, name)
            if DOWNLOAD_NAME.match(name) and name.startswith(slug) and os.path.isfile(path) and os.path.getmtime(path) >= since - 1:
                return path
        sleep(1)
        waited += 1
    raise errors.KitError("no new %s.*.private-key.pem in %s within %d s; run `kit app add-key` again" % (slug, folder, timeout))


def downloads_folder() -> str:
    sudo_user = os.environ.get("SUDO_USER")
    home = osusers.home(sudo_user) if sudo_user else os.path.expanduser("~")
    return os.path.join(home or os.path.expanduser("~"), "Downloads")


@command("app add-key", "Admin, on another Runner host: make a new key for the existing Gatekeeper App in your browser; the "
         "kit moves the download to the gatekeeper user (mode 600) and deletes the download",
         "kit app add-key --org my-org --app-id 123456",
         [opt("--org", default="", help="the org (default: the first repo row's)"),
          opt("--app-id", default="", help="the App's id (default: this host's github row; ask the first host's `kit setup status`)"),
          opt("--app-slug", default="", help="default: the github row's, else kit-gatekeeper"),
          opt("--from", dest="downloads", default="", help="the folder the browser saves to (default: ~/Downloads of the sudo user)"),
          opt("--key-path", default="", help="where the key goes (default: the gatekeeper user's ~/.kit/gatekeeper-app.pem)"),
          opt("--force", action="store_true", help="replace a key already at --key-path"),
          opt("--timeout", type=float, default=900)], runnable_example=False)
def cmd_app_add_key(args) -> int:
    host = hostmod.load()
    row = host.github()
    org = args.org or (host.repos()[0].name.split("/")[0] if host.repos() else "")
    slug = args.app_slug or row.get("app-slug") or "kit-gatekeeper"
    if not org:
        raise errors.KitError("which org? pass --org")
    key_path = args.key_path or appcmd.default_key_path()
    appcmd.check_writable(key_path, args.force)
    entry = appcmd.gatekeeper_entry()
    owner = (entry.uid, entry.gid) if entry and osusers.is_admin() else None
    folder = args.downloads or downloads_folder()
    start = time.time()
    print("Open %s/organizations/%s/settings/apps/%s in the browser where you are signed in as an org owner," % (web_base(), org, slug))
    print("scroll to Private keys and click \"Generate a private key\". Waiting for the download in %s ..." % folder)
    pem_path = wait_for_pem(folder, start, slug, args.timeout)
    with open(pem_path, encoding="utf-8") as handle:
        pem = handle.read()
    if "PRIVATE KEY-----" not in pem:
        raise errors.KitError("%s is not a private key; nothing moved" % pem_path)
    harden = entry is not None and os.path.dirname(os.path.abspath(key_path)) == os.path.join(entry.home, ".kit")
    appcmd.write_key(key_path, pem, owner, args.force, harden)
    os.unlink(pem_path)
    print("moved the key to %s (mode 600) and deleted %s" % (key_path, pem_path))
    app_id = args.app_id or row.get("app-id", "")
    if app_id:
        installation = appcmd.find_installation(app_id, key_path, api_base(), org, timeout=30)
        if installation and not os.path.isfile(hostmod.config_path()):
            print("No host config here yet; once there is one: sudo kit host set-app --app-id %s --installation-id %s "
                  "--app-slug %s --app-key %s" % (app_id, installation, slug, key_path))
            return 0
        if installation:
            appcmd.write_github_row({"app-id": app_id, "installation-id": str(installation), "app-key": key_path, "app-slug": slug})
            print("this host's github row now has app-id=%s installation-id=%s" % (app_id, installation))
            return 0
    print("Then: sudo kit host set-app --app-id <id> --installation-id <id> (both are in `kit setup status` on the first host)")
    return 0


def ruleset_body(app_id: int, name: str, target: str, include: List[str], rules: List[Dict]) -> Dict:
    return {"name": name, "target": target, "enforcement": "active",
            "conditions": {"ref_name": {"include": include, "exclude": []}}, "rules": rules,
            "bypass_actors": [{"actor_id": app_id, "actor_type": "Integration", "bypass_mode": "always"},
                              {"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]}


MAIN_RULES = [{"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "update"},
              {"type": "required_status_checks", "parameters": {"strict_required_status_checks_policy": False,
                                                                "required_status_checks": [{"context": "quick-check"}]}}]
TAG_RULES = [{"type": "creation"}, {"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "update"}]


def ref_matches(pattern: str, ref: str, default_branch: Callable[[], str]) -> bool:
    """Whether a ruleset's ref pattern covers ref, as GitHub reads it: `*` stays inside one path part, and a whole part `**`
    before another is any number of parts, none included."""
    if pattern == "~ALL":
        return True
    if pattern == "~DEFAULT_BRANCH":
        return ref == "refs/heads/" + default_branch()
    return parts_match(pattern.split("/"), ref.split("/"))


def parts_match(patterns: List[str], parts: List[str]) -> bool:
    """Whether the path parts fit the pattern's parts, one by one."""
    if not patterns or not parts:
        return not patterns and not parts
    if patterns[0] == "**" and len(patterns) > 1:
        return any(parts_match(patterns[1:], parts[skipped:]) for skipped in range(len(parts)))
    return fnmatch.fnmatchcase(parts[0], patterns[0]) and parts_match(patterns[1:], parts[1:])


WILDCARD = re.compile(r"[*?\[{\\]")


def pattern_shape(pattern: str) -> Tuple[Optional[List[str]], str, str]:
    """A ref pattern as every check below reads it: its parent path parts (None when one of them holds a wildcard, so
    nothing is known about where it reaches), the last part's text before its first wildcard, and the rest of that part.
    `*` stays inside one path part, as in ref_matches, so two patterns can share a ref only when their parents are the same."""
    parts = pattern.split("/")
    parents = None if any(WILDCARD.search(part) for part in parts[:-1]) else parts[:-1]
    fixed = WILDCARD.split(parts[-1])[0]
    return parents, fixed, parts[-1][len(fixed):]


def covers_all(pattern: str, wanted: str) -> bool:
    """Whether an included ref pattern surely covers every ref that wanted, a pattern ending in `*`, does: the same parents,
    a plain start that wanted's start begins with, and one `*`. Any other pattern counts as one that may not, which only
    adds wanted next to it."""
    if pattern == "~ALL":
        return True
    parents, fixed, rest = pattern_shape(pattern)
    wanted_parents, start, _ = pattern_shape(wanted)
    return parents == wanted_parents and rest == "*" and start.startswith(fixed)


def only_covers(pattern: str, wanted: str, default_branch: Callable[[], str]) -> bool:
    """Whether an included ref pattern covers nothing but what wanted does: that one ref, or, for a wanted ending in `*`,
    the same parents and a last part that begins with wanted's start. A pattern with more path parts, such as
    refs/tags/release-old/*, reaches tags that refs/tags/release-* does not, so it is not inside."""
    if pattern == "~DEFAULT_BRANCH":
        return ref_matches(pattern, wanted, default_branch)
    parents, fixed, _ = pattern_shape(pattern)
    wanted_parents, start, rest = pattern_shape(wanted)
    if rest != "*":
        return pattern == wanted
    return parents == wanted_parents and fixed.startswith(start)


def may_leave_out(pattern: str, wanted: str) -> bool:
    """Whether an excluded ref pattern could take out any ref that wanted, a pattern ending in `*`, covers: the same
    parents, and a last part whose plain start fits wanted's. A wildcard in a parent part counts as one that could."""
    if pattern == "~ALL":
        return True
    parents, fixed, rest = pattern_shape(pattern)
    wanted_parents, start, _ = pattern_shape(wanted)
    if parents is None:
        return True
    return parents == wanted_parents and (fixed.startswith(start) or (bool(rest) and start.startswith(fixed)))


def named_ruleset(gh, repo: str, name: str, target: str) -> Optional[Dict]:
    """The repo's own ruleset with this name, whole; None when there is none. Raises when GitHub does not answer, when the
    name is taken by a ruleset for something else than target ("branch" or "tag"), by one the org sets, or by several."""
    found = [r for r in gh._pages("/repos/%s/rulesets" % repo) if r.get("name") == name]
    if not found:
        return None
    if len(found) > 1:
        raise errors.KitError("%s: %d rulesets are named %s; rename the others in the settings on GitHub" % (repo, len(found), name))
    if found[0].get("source_type") != "Repository" or found[0].get("target") != target:
        raise errors.KitError("%s: the ruleset %s is not the repo's own %s ruleset (it is a %s ruleset from the %s); rename it in the "
                              "settings on GitHub" % (repo, name, target, found[0].get("target"), str(found[0].get("source_type")).lower()))
    full = gh._call("GET", "/repos/%s/rulesets/%s" % (repo, found[0]["id"]))
    if not isinstance(full, dict):
        raise errors.KitError("%s: GitHub answered without the ruleset %s" % (repo, name))
    return full


def readable_ruleset(gh, repo: str, name: str, target: str) -> Optional[Dict]:
    """named_ruleset, but one whose bypass list this login may not see, or that came without its rules or refs, raises too: a
    change sends the whole ruleset back, so it would drop what is missing here."""
    full = named_ruleset(gh, repo, name, target)
    if full is not None and full.get("bypass_actors") is None:
        raise errors.KitError("%s: this login cannot see who may bypass the ruleset %s; use a login that is an admin of the repo" % (repo, name))
    if full is not None:
        refs = (full.get("conditions") or {}).get("ref_name") or {}
        if not full.get("id") or not full.get("enforcement") or not all(
                isinstance(part, list) for part in (full["bypass_actors"], full.get("rules"), refs.get("include"), refs.get("exclude"))):
            raise errors.KitError("%s: GitHub answered with only a part of the ruleset %s; run this again" % (repo, name))
    return full


def protect_plan(gh, repo: str, app_id: int, release_tags: bool, on_github: bool = True) -> List[Tuple[str, str, str, Optional[Dict]]]:
    """(what, method, path, body) for each change, from what GitHub has now: a missing ruleset is made; an existing one only
    gains the App on its bypass list, the quick-check requirement and main itself, and is turned on when it is off. Raises when
    one cannot be read, when one leaves out main or a release tag by name, when anyone but the App and admins may make
    release tags, and, with the quick check on the Runner, when anyone but them may update main. A release-tags ruleset
    gains each missing rule. A ruleset that covers other branches or tags too raises before any change but more refs, because
    the change would count for those as well. With `option quick-check runner` (on_github False) the quick-check requirement
    is left out, or taken off, because no GitHub job would ever answer it, and main gets the rule that only the bypass list
    may update it, so the Gatekeeper stays the gate. Nothing else is ever removed."""
    plan = []

    def default_branch() -> str:
        name = (gh._call("GET", "/repos/%s" % repo) or {}).get("default_branch")
        if not isinstance(name, str) or not name:
            raise errors.KitError("%s: GitHub did not say which branch is the default, so a ruleset that names ~DEFAULT_BRANCH "
                                  "cannot be judged; run this again" % repo)
        return name

    wanted = [("protect-main", "branch", ["refs/heads/main"], MAIN_RULES if on_github else MAIN_RULES[:-1])]
    if release_tags:
        wanted.append(("release-tags", "tag", ["refs/tags/release-*"], TAG_RULES))
    for name, target, include, rules in wanted:
        full = readable_ruleset(gh, repo, name, target)
        if full is None:
            plan.append(("make ruleset %s on %s" % (name, repo), "POST", "/repos/%s/rulesets" % repo,
                         ruleset_body(app_id, name, target, include, rules)))
            continue
        others = other_updaters(full, app_id) if target == "tag" or not on_github else []
        if others:
            raise errors.KitError("%s can %s; take them off the bypass list of %s in the repo's settings on GitHub, then run this again"
                                  % (", ".join(others), "make, move or delete release tags" if target == "tag" else
                                     "update main past the Runner, which is the only check there", name))
        bypass = list(full["bypass_actors"])
        changed = []
        refs = full["conditions"]["ref_name"]
        covered, left_out = list(refs["include"]), list(refs["exclude"])
        wider = [p for p in covered if not only_covers(p, include[0], default_branch)]
        if any(may_leave_out(p, include[0]) if target == "tag" else ref_matches(p, include[0], default_branch) for p in left_out):
            raise errors.KitError("%s: the ruleset %s leaves out %s; take that off its excluded refs in the repo's settings on GitHub"
                                  % (repo, name, include[0]))
        if not any(covers_all(p, include[0]) if target == "tag" else ref_matches(p, include[0], default_branch) for p in covered):
            covered += include
            changed.append("cover %s" % include[0])
        only_refs = list(changed)
        if full["enforcement"] != "active":
            changed.append("turn it on")
        ours = [b for b in bypass if b.get("actor_type") == "Integration" and int(b.get("actor_id") or 0) == app_id]
        if ours and not any(bypasses_pushes(b) for b in ours):
            bypass = [dict(b, bypass_mode="always") if b in ours else b for b in bypass]
            changed.append("let the App bypass it for pushes too, not only for PRs")
        if not ours:
            bypass.append({"actor_id": app_id, "actor_type": "Integration", "bypass_mode": "always"})
            changed.append("add the App to its bypass list")
        new_rules = list(full["rules"])
        if target == "tag":
            missing = [r for r in rules if r["type"] not in [have.get("type") for have in new_rules]]
            if missing:
                new_rules += missing
                changed.append("limit %s to the bypass list" % ", ".join(r["type"] for r in missing))
        if target == "branch":
            checks = [r for r in new_rules if r.get("type") == "required_status_checks"]
            contexts = [c.get("context") for r in checks for c in (r.get("parameters") or {}).get("required_status_checks", [])]
            if not on_github and not any(r.get("type") == "update" for r in new_rules):
                new_rules.append({"type": "update"})
                changed.append("let only the bypass list update main")
            if not on_github and "quick-check" in contexts:
                new_rules = [r for r in (without_quick_check(rule) for rule in new_rules) if r]
                changed.append("stop requiring quick-check")
            elif on_github and "quick-check" not in contexts:
                if checks:
                    checks[0].setdefault("parameters", {}).setdefault("required_status_checks", []).append({"context": "quick-check"})
                else:
                    new_rules.append(MAIN_RULES[-1])
                changed.append("require quick-check")
        if wider and changed != only_refs:
            raise errors.KitError("%s: the ruleset %s also covers other %s (%s), so this change would count for those too: %s. Make it "
                                  "cover only %s in the repo's settings on GitHub, or rename it, then run this again"
                                  % (repo, name, "tags" if target == "tag" else "branches", ", ".join(wider),
                                     " and ".join(c for c in changed if c not in only_refs), include[0]))
        if changed:
            plan.append(("%s: %s" % (name, " and ".join(changed)), "PUT", "/repos/%s/rulesets/%s" % (repo, full["id"]),
                         {"enforcement": "active", "conditions": {"ref_name": {"include": covered, "exclude": left_out}},
                          "bypass_actors": bypass, "rules": new_rules}))
    return plan


def bypasses_pushes(actor: Dict) -> bool:
    """Whether this bypass entry lets a direct push through, as the Gatekeeper's merge needs; `pull_request` does not."""
    return actor.get("bypass_mode", "always") in ("always", "exempt")


def other_updaters(ruleset: Dict, app_id: int) -> List[str]:
    """Who else than this App and admins may bypass the ruleset."""
    expected = [("RepositoryRole", 5), ("Integration", app_id)]
    return ["%s %s" % (b.get("actor_type"), b.get("actor_id")) for b in ruleset["bypass_actors"]
            if (b.get("actor_type"), b.get("actor_id")) not in expected and b.get("actor_type") != "OrganizationAdmin"]


def without_quick_check(rule: Dict) -> Optional[Dict]:
    """The rule with quick-check off its required checks; None when that leaves it nothing to require."""
    if rule.get("type") != "required_status_checks":
        return rule
    wanted = (rule.get("parameters") or {}).get("required_status_checks", [])
    kept = [c for c in wanted if c.get("context") != "quick-check"]
    return dict(rule, parameters=dict(rule["parameters"], required_status_checks=kept)) if kept else None


def owner_token() -> str:
    env = {k: v for k, v in os.environ.items() if k not in github.AMBIENT_TOKEN_VARS}
    try:
        proc = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, env=env)
    except OSError:
        proc = None
    if proc is None or proc.returncode != 0 or not proc.stdout.strip():
        raise errors.KitError("this needs your own GitHub login as an org owner: run `gh auth login` (as the Owner, not the "
                              "Agent), then this again")
    return proc.stdout.strip()


@command("github protect", "Owner: make or fix the repo's rulesets (main needs quick-check, only the Gatekeeper App and admins "
         "bypass; optional release-* tags that never move) with your own gh login. Shows the plan; --apply makes it",
         "kit github protect --repo my-org/my-app --app-id 123456",
         [opt("--repo", action="append", required=True, default=[]), opt("--app-id", default="", help="default: this host's github row"),
          opt("--release-tags", action="store_true", help="also protect release-* tags (the kit's own repo)"),
          opt("--apply", action="store_true")], runnable_example=False)
def cmd_github_protect(args) -> int:
    app_id = args.app_id or hostmod.load().github().get("app-id", "")
    if not str(app_id).isdigit():
        raise errors.KitError("which App? pass --app-id (the number on the App's settings page, or in `kit setup status`)")
    gh = client(owner_token())
    total, stopped = 0, 0
    for repo in args.repo:
        try:
            settings = main_settings(gh, repo)
        except errors.KitError as exc:
            stopped += 1
            print("%s: nothing changed, because kit-settings on main says where the quick check runs and it could not be read: %s" % (repo, exc))
            continue
        if settings is None:
            print("%s: main has no kit-settings yet, so this plans for the quick check on GitHub" % repo)
        on_github = not settings or checksmod.quick_check_on_github(settings)
        try:
            plan = protect_plan(gh, repo, int(app_id), args.release_tags, on_github)
        except errors.KitError as exc:
            stopped += 1
            print("%s: nothing changed: %s" % (repo, exc))
            continue
        if not plan:
            print("%s: already protected; nothing to change" % repo)
        for what, method, path, body in plan:
            total += 1
            if args.apply:
                gh._call(method, path, body)
                print("done: " + what)
            else:
                print("would %s" % what)
    if total and not args.apply:
        print("Run again with --apply to make these changes.")
    return 1 if stopped else 0
