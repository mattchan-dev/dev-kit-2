"""`kit host setup`: the Runner host's OS users, shared queue folder, sudo rule, signing key, host config and
scheduled jobs, for macOS or Linux behind one small interface. Prints the plan; `--apply` runs it (as an admin).

Users: runner (runs PR code only), gatekeeper (holds the signing key and the App key; runs the supervisor),
reviewer (holds peer-review logins; never runs PR code). Only the gatekeeper user may start commands as the runner.
"""
import os
import re
import shlex
import subprocess
import sys
from typing import Callable, Dict, List, Optional, Tuple

from kit import errors, osusers

INSTALL_DIR = "/usr/local/lib/kit"
POLL_EVERY_S = 120
LABEL = "dev.kit"
JOBS = [  # name, kit arguments, schedule
    ("poll", ["runner", "poll", "--all"], "every"),
    ("merge-ready", ["runner", "merge-ready", "--all"], "every"),
    ("sweep", ["runner", "sweep", "--all"], "daily"),
    ("audit", ["audit", "--all", "--scheduled"], "daily"),
    ("nightly", ["runner", "nightly", "--all"], "daily"),
    ("maintenance", ["runner", "maintenance", "--all"], "daily"),
    ("dashboard", ["dashboard", "--serve"], "always"),
]


class Step:
    def __init__(self, what: str, commands: List[List[str]], files: Dict[str, str] = None):
        self.what = what
        self.commands = commands
        self.files = files or {}


class HostOS:
    name = ""
    queue_dir = ""

    def __init__(self, users: Dict[str, str]):
        self.users = users

    def home(self, user: str) -> str:
        raise NotImplementedError

    def make_user(self, user: str, uid: int) -> List[List[str]]:
        raise NotImplementedError

    def job_files(self, python: str) -> Tuple[Dict[str, str], List[List[str]]]:
        raise NotImplementedError

    python = "/usr/bin/python3"

    def kit(self) -> List[str]:
        return [self.python, INSTALL_DIR + "/kit.pyz"]

    def extra_steps(self) -> List["Step"]:
        return []

    def owner_hints(self) -> List[str]:
        return []


def mac_nightly_disabled() -> bool:
    if sys.platform != "darwin":
        return False
    result = subprocess.run(["/bin/launchctl", "print-disabled", "system"], capture_output=True, text=True, check=True)
    return any(line.strip() == '"%s.nightly" => disabled' % LABEL for line in result.stdout.splitlines())


class MacOS(HostOS):
    name = "macos"
    queue_dir = "/Users/Shared/kit-queues"

    def home(self, user: str) -> str:
        return "/Users/" + user

    def make_user(self, user: str, uid: int) -> List[List[str]]:
        record = "/Users/" + user
        free_uid = "u=$(dscl . -list /Users UniqueID | awk '{print $2}' | sort -n | tail -1); u=$((u+1))"
        make = free_uid + " && " + " && ".join("dscl . -create %s" % shlex.quote(record) + extra for extra in (
            "", " UserShell /bin/zsh", " RealName 'kit %s'" % user, " UniqueID $u", " PrimaryGroupID 20",
            " NFSHomeDirectory %s" % shlex.quote(self.home(user)), " IsHidden 1")) + " && createhomedir -c -u " + shlex.quote(user)
        return [["sh", "-c", "id -u %s >/dev/null 2>&1 || { %s; }" % (shlex.quote(user), make)]]

    def log_dir(self) -> str:
        """launchd opens StandardOutPath as the job's UserName before Python starts (exit 78 if it cannot), so the logs
        live in a folder the gatekeeper user owns, never in root's /var/log."""
        return self.home(self.users["gatekeeper"]) + "/.kit/logs"

    def job_files(self, python: str) -> Tuple[Dict[str, str], List[List[str]]]:
        gatekeeper = self.users["gatekeeper"]
        files, commands = {}, [["sudo", "-u", gatekeeper, "-H", "mkdir", "-p", self.log_dir()],
                               ["sudo", "-u", gatekeeper, "-H", "chmod", "700", self.log_dir()]]
        for name, args, schedule in JOBS:
            label = "%s.%s" % (LABEL, name)
            log = "%s/%s.log" % (self.log_dir(), label)
            program = "".join("<string>%s</string>" % a for a in [python, INSTALL_DIR + "/kit.pyz"] + args)
            timing = {"every": "<key>StartInterval</key><integer>%d</integer>" % POLL_EVERY_S,
                      "daily": "<key>StartCalendarInterval</key><dict><key>Hour</key><integer>6</integer></dict>",
                      "always": "<key>KeepAlive</key><true/>"}[schedule]
            path = "/Library/LaunchDaemons/%s.plist" % label
            files[path] = ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                           '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>'
                           "<key>Label</key><string>%s</string><key>UserName</key><string>%s</string>"
                           "<key>ProgramArguments</key><array>%s</array>%s<key>RunAtLoad</key><true/>"
                           "<key>StandardOutPath</key><string>%s</string>"
                           "<key>StandardErrorPath</key><string>%s</string></dict></plist>\n"
                           % (label, gatekeeper, program, timing, log, log))
            if name == "nightly" and mac_nightly_disabled():
                continue
            commands.append(["sh", "-c", "launchctl bootout system %s 2>/dev/null; launchctl bootstrap system %s" % (path, path)])
        label = LABEL + ".keepawake"
        path = "/Library/LaunchDaemons/%s.plist" % label
        files[path] = ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                       '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>'
                       "<key>Label</key><string>%s</string><key>ProgramArguments</key><array><string>/usr/bin/caffeinate</string>"
                       "<string>-s</string></array><key>KeepAlive</key><true/><key>RunAtLoad</key><true/></dict></plist>\n" % label)
        commands.append(["sh", "-c", "launchctl bootout system %s 2>/dev/null; launchctl bootstrap system %s" % (path, path)])
        commands.append(["pmset", "-c", "sleep", "0", "disksleep", "0", "autorestart", "1"])
        return files, commands

    def owner_hints(self) -> List[str]:
        return ["macOS: System Settings > Energy: prevent sleep on power adapter, and start up automatically after a power failure."]


class Linux(HostOS):
    name = "linux"
    queue_dir = "/var/lib/kit/queues"

    def home(self, user: str) -> str:
        return "/home/" + user

    def make_user(self, user: str, uid: int) -> List[List[str]]:
        return [["sh", "-c", "id -u %s >/dev/null 2>&1 || useradd --create-home --shell /bin/bash %s" % (shlex.quote(user), shlex.quote(user))]]

    def extra_steps(self) -> List["Step"]:
        if not is_wsl():
            return []
        return [Step("WSL2: systemd must be PID 1 (set `[boot] systemd=true` in /etc/wsl.conf, then `wsl --shutdown` from Windows)",
                     [["sh", "-c", "[ \"$(ps -p 1 -o comm=)\" = systemd ] || { echo 'systemd is not running: enable it in /etc/wsl.conf'; exit 1; }"]]),
                Step("WSL2: the Windows side, as one script to run once in Windows (keeps the VM up, starts it at logon, no sleep "
                     "on power)", [["chmod", "644", WINDOWS_SCRIPT]], {WINDOWS_SCRIPT: windows_script(wsl_distro())})]

    def owner_hints(self) -> List[str]:
        if not is_wsl():
            return ["Keep this machine awake on power (no suspend), and on after a reboot."]
        return ["Windows (WSL2), once, from this WSL shell: powershell.exe -ExecutionPolicy Bypass -File \"$(wslpath -w %s)\" "
                "(sets vmIdleTimeout=-1 in .wslconfig, a logon task that starts %s, and no sleep or hibernate on power)"
                % (WINDOWS_SCRIPT, wsl_distro())]

    def job_files(self, python: str) -> Tuple[Dict[str, str], List[List[str]]]:
        files, commands = {}, []
        for name, args, schedule in JOBS:
            unit = "kit-%s" % name
            command = " ".join(shlex.quote(a) for a in [python, INSTALL_DIR + "/kit.pyz"] + args)
            restart = "Restart=always\n" if schedule == "always" else ""
            kind = "simple" if schedule == "always" else "oneshot"
            files["/etc/systemd/system/%s.service" % unit] = (
                "[Unit]\nDescription=dev-kit %s\n\n[Service]\nType=%s\nUser=%s\nExecStart=%s\n%s\n[Install]\nWantedBy=multi-user.target\n"
                % (name, kind, self.users["gatekeeper"], command, restart))
            if schedule == "always":
                commands.append(["systemctl", "enable", "--now", unit + ".service"])
                continue
            when = "OnUnitActiveSec=%ds\nOnBootSec=60s" % POLL_EVERY_S if schedule == "every" else "OnCalendar=*-*-* 06:00:00\nPersistent=true"
            files["/etc/systemd/system/%s.timer" % unit] = "[Unit]\nDescription=dev-kit %s timer\n\n[Timer]\n%s\n\n[Install]\nWantedBy=timers.target\n" % (name, when)
            commands.append(["systemctl", "enable", "--now", unit + ".timer"])
        commands.insert(0, ["systemctl", "daemon-reload"])
        return files, commands


WINDOWS_SCRIPT = "/etc/kit/windows-setup.ps1"


def wsl_distro() -> str:
    return os.environ.get("WSL_DISTRO_NAME") or "Ubuntu"


def windows_script(distro: str) -> str:
    """What the WSL2 host needs on the Windows side, as a PowerShell script the Owner runs once (the task is registered for this user, so it should need no admin; not yet run on Windows)."""
    distro = re.sub(r"[^A-Za-z0-9._-]", "", distro) or "Ubuntu"
    return ("$ErrorActionPreference = 'Stop'\r\n"
            "$cfg = Join-Path $env:USERPROFILE '.wslconfig'\r\n"
            "$text = if (Test-Path $cfg) { Get-Content $cfg -Raw } else { '' }\r\n"
            "if ($text -notmatch 'vmIdleTimeout') {\r\n"
            "  if ($text -match '\\[wsl2\\]') { $text = $text -replace '\\[wsl2\\]', \"[wsl2]`r`nvmIdleTimeout=-1\" }\r\n"
            "  else { $text = $text + \"`r`n[wsl2]`r`nvmIdleTimeout=-1`r`n\" }\r\n"
            "  Set-Content -Path $cfg -Value $text\r\n"
            "}\r\n"
            "$action = New-ScheduledTaskAction -Execute 'wsl.exe' -Argument '-d %s --exec /bin/true'\r\n"
            "$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME\r\n"
            "Register-ScheduledTask -TaskName 'WSL keepalive (dev-kit)' -Action $action -Trigger $trigger -Force | Out-Null\r\n"
            "powercfg /change standby-timeout-ac 0\r\n"
            "powercfg /change hibernate-timeout-ac 0\r\n"
            "Write-Output 'Windows side done. Run: wsl --shutdown, then open %s again.'\r\n" % (distro, distro))


def is_wsl() -> bool:
    if os.environ.get("KIT_FAKE_WSL"):
        return os.environ["KIT_FAKE_WSL"] == "1"
    try:
        with open("/proc/version") as handle:
            return "microsoft" in handle.read().lower()
    except OSError:
        return False


def host_os(name: str, users: Dict[str, str]) -> HostOS:
    if name == "auto":
        name = "macos" if sys.platform == "darwin" else "linux"
    if name == "macos":
        return MacOS(users)
    if name == "linux":
        return Linux(users)
    raise errors.KitError("unsupported host OS %s; releases 1 to 4 support macOS and Linux" % name)


def plan(os_name: str, pyz_path: str, users: Dict[str, str], repos: List[str], first_uid: int = 650,
         host_name: str = "", python: str = "", agent_user: str = "") -> List[Step]:
    host = host_os(os_name, users)
    host.python = python or host.python
    pyz_path = os.path.abspath(pyz_path)
    runner, gatekeeper, reviewer = users["runner"], users["gatekeeper"], users["reviewer"]
    host_name = host_name or os.uname().nodename.split(".")[0].lower()
    steps = list(host.extra_steps())
    for offset, user in enumerate((runner, gatekeeper, reviewer)):
        steps.append(Step("make the %s OS user (non-admin)" % user,
                          host.make_user(user, first_uid + offset) + [["chmod", "700", host.home(user)]]))
    if agent_user:
        steps.append(Step("make the %s OS user (non-admin, no sudo): the Agent's own account on this machine; then, as it, "
                          "`kit agent setup --repo <org>/<repo>`" % agent_user,
                          host.make_user(agent_user, first_uid + 3) + [["chmod", "700", host.home(agent_user)]]))
    steps.append(Step("shared queue folder, sticky like /tmp, so every OS user waits in one line",
                      [["mkdir", "-p", host.queue_dir], ["chmod", "1777", host.queue_dir]]))
    sudoers = ("# dev-kit: only the gatekeeper user may run commands as the runner user (PR code) and the reviewer user\n"
               "%s ALL=(%s) NOPASSWD: ALL\n%s ALL=(%s) NOPASSWD: ALL\n" % (gatekeeper, runner, gatekeeper, reviewer))
    steps.append(Step("sudo rule: gatekeeper may start commands as runner and reviewer, nobody else",
                      [["visudo", "-cf", "/etc/kit/sudoers.new"], ["chmod", "440", "/etc/kit/sudoers.new"],
                       ["mv", "/etc/kit/sudoers.new", "/etc/sudoers.d/kit"]], {"/etc/kit/sudoers.new": sudoers}))
    launcher = INSTALL_DIR + "/kit.pyz"
    already_installed_by_install_sh = os.path.realpath(pyz_path) == os.path.realpath(launcher)
    copy = [] if already_installed_by_install_sh else [["cp", pyz_path, launcher]]
    steps.append(Step("install the host's starting kit (the judge is still whatever kit.lock on each target pins)",
                      [["mkdir", "-p", INSTALL_DIR]] + copy + [["chmod", "755", launcher]]))
    key = host.home(gatekeeper) + "/.kit/signing/kit_signing_ed25519"
    config = ("host     name=%s\nusers    runner=%s gatekeeper=%s reviewer=%s\nsigning  key=%s\nstate    dir=%s/.kit/state\n%s"
              "# github  app-id=<id> installation-id=<id> app-key=%s/.kit/gatekeeper-app.pem app-slug=kit-gatekeeper\n"
              % (host_name, runner, gatekeeper, reviewer, key, host.home(gatekeeper), "".join("repo     %s target=main\n" % r for r in repos),
                 host.home(gatekeeper)))
    steps.append(Step("host config (no secrets in it); kept if it already exists",
                      [["mkdir", "-p", "/etc/kit"], ["sh", "-c", "[ -f /etc/kit/host ] || mv /etc/kit/host.new /etc/kit/host"],
                       ["chmod", "644", "/etc/kit/host"]], {"/etc/kit/host.new": config}))
    steps.append(Step("this host's signing key pair under the gatekeeper user (kept if it exists); add the printed "
                      "`host-key.%s=...` line to each kit.lock (Owner's yes)" % host_name,
                      [["sudo", "-u", gatekeeper, "-H"] + host.kit() + ["host", "keygen"]]))
    files, commands = host.job_files(host.python)
    steps.append(Step("scheduled jobs: poll every %d s, merge-ready every %d s; auto-revert sweep, permission audit, nightly run and maintenance bots daily; dashboard always" % (POLL_EVERY_S, POLL_EVERY_S),
                      commands, files))
    steps.append(Step("check the separation: the runner user cannot read the signing key, the App key or the reviewer's "
                      "logins, and the reviewer user cannot read the gatekeeper's keys or state",
                      [["sudo", "-u", gatekeeper, "-H"] + host.kit() + ["host", "check"]]))
    return steps


def app_configured(host_os: "HostOS", github_row: Dict[str, str]) -> bool:
    """The Gatekeeper App is set up: its key is on disk, or the host config already has its ids."""
    key = github_row.get("app-key") or host_os.home(host_os.users["gatekeeper"]) + "/.kit/gatekeeper-app.pem"
    return bool(github_row.get("app-id")) or os.path.exists(key)


def render(steps: List[Step], os_name: str, apply: bool, hints: List[str] = (), configured_gatekeeper: str = "") -> str:
    """`configured_gatekeeper` is the gatekeeper user's name when its App is already set up (then the first-time checklist is skipped)."""
    lines = ["kit host setup for %s%s" % (os_name, "" if apply else " (plan only; run again with --apply as an admin to do it)")]
    for number, step in enumerate(steps, 1):
        lines.append("")
        lines.append("%d. %s" % (number, step.what))
        for path, text in step.files.items():
            lines.append("   write %s (%d lines)" % (path, text.count("\n")))
        for command in step.commands:
            lines.append("   $ " + " ".join(shlex.quote(c) for c in command))
    if configured_gatekeeper:
        lines += ["", "Gatekeeper App is already configured. Verify with: sudo -u %s -H python3 %s/kit.pyz host check"
                  % (configured_gatekeeper, INSTALL_DIR)]
    else:
        lines += ["", "Then (Owner): `sudo python3 kit.pyz app create --org <org>` makes the Gatekeeper GitHub App and saves its key for the gatekeeper user; then `kit host set-app` and `kit host check` (docs/setup/github-app.md). Run the first `kit audit`."]
    lines += ["Owner: " + h for h in hints]
    return "\n".join(lines)


def execute(steps: List[Step]) -> None:
    if not osusers.is_admin():
        raise errors.NeedsUser("kit host setup --apply makes users, folders and services, so it needs an admin")
    for step in steps:
        for path, text in step.files.items():
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as handle:
                handle.write(text)
        run_commands(step)


def run_commands(step: "Step") -> None:
    """Run a step's commands from /, so `sudo -u <kit user>` never starts in a folder that user cannot read
    (which prints "shell-init: getcwd ... Permission denied")."""
    for command in step.commands:
        proc = subprocess.run(command, cwd="/")
        if proc.returncode != 0:
            raise errors.KitError("step failed: %s" % " ".join(command))


# Where the reviewer tools keep their logins, relative to the reviewer's home. Checked one by one, because a home of
# mode 711 hides its listing but still lets anyone open a file whose name they know.
REVIEWER_LOGINS = [".claude.json", ".claude", ".claude/.credentials.json", ".codex", ".codex/auth.json", ".gemini",
                   ".gemini/oauth_creds.json", ".config/gh/hosts.yml", ".config/gcloud", ".antigravity"]


def sudo_can_read(user: str, path: str) -> Optional[bool]:
    """Whether user can read path (True/False), or None when the test itself could not run (sudo rule missing?)."""
    proc = subprocess.run(["sudo", "-n", "-u", user, "--", "test", "-r", path], capture_output=True, cwd="/")
    return {0: True, 1: False}.get(proc.returncode)


def user_home(user: str) -> Optional[str]:
    return osusers.home(user)


def check_separation(user: str, paths: List[str], can_read: Callable[[str, str], Optional[bool]] = sudo_can_read) -> List[str]:
    """Problems: any of paths the user can read."""
    problems = []
    for path in paths:
        found = can_read(user, path)
        if found:
            problems.append("the %s user can read %s" % (user, path))
        elif found is None:
            problems.append("could not test %s as %s (sudo rule missing?)" % (path, user))
    return problems


def separation_problems(users: Dict[str, str], gatekeeper_secrets: List[str],
                        can_read: Callable[[str, str], Optional[bool]] = sudo_can_read,
                        home_of: Callable[[str], Optional[str]] = user_home) -> List[str]:
    """`kit host check`, both ways: the runner user (PR code) can read neither the gatekeeper's secrets nor the reviewer's
    logins, and the reviewer user (AI tools reading untrusted PRs) cannot read the gatekeeper's secrets. A missing
    runner or reviewer user is a failure, not a pass."""
    runner, reviewer = users["runner"], users["reviewer"]
    problems = []
    homes = {}
    for role, name in (("runner", runner), ("reviewer", reviewer)):
        homes[role] = home_of(name)
        if homes[role] is None:
            problems.append("the %s user %s does not exist on this host; create it with `kit host setup`" % (role, name))
    reviewer_paths = []
    if homes["reviewer"]:
        reviewer_paths = [homes["reviewer"]] + [os.path.join(homes["reviewer"], p) for p in REVIEWER_LOGINS]
    if homes["runner"]:
        problems += check_separation(runner, gatekeeper_secrets + reviewer_paths, can_read)
    if homes["reviewer"]:
        problems += check_separation(reviewer, gatekeeper_secrets, can_read)
    return problems
