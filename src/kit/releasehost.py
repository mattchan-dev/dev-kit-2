"""Run only from the administrator's frozen bootstrap. No release supplies privileged commands."""
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from kit import admission, audit, dashboard, errors, github, host, hosts, hostsetup, launcher, lockfile, osusers, rollout, runner, settings
from kit.rollout import require

BOOTSTRAP = "/etc/kit/release.pyz"
POLICY = "/etc/kit/release.policy"
LAUNCHER = hostsetup.INSTALL_DIR + "/kit.pyz"
RECEIPT = "/etc/kit/release.receipt"


def local_policy(machine):
    if not Path(POLICY).is_file():
        return None
    policy = settings.load(POLICY)
    if policy.option(admission.ISSUE):
        for row in machine.repos():
            if row.opts.get("enrolled"):
                require(re.fullmatch(rollout.REPO, row.name) and re.fullmatch("[0-9a-f]{64}", row.opts["enrolled"]),
                        "invalid local enrollment")
                policy.first("option", "release-repos").args[1] += "," + row.name
    return policy


def checked_pins(machine, gh, policy, plan):
    require(machine.name() in plan.hosts and sorted(row.name for row in machine.repos()) == list(plan.repos),
            "registered hosts or repositories differ from the approved release")
    for repo in plan.repos:
        ws = runner.Workspace(repo, gh, machine, target="main")
        ws.fetch()
        tip = ws.tip()
        rollout.certified(ws.git_dir, repo, tip)
        require(ws.pin_commit() == tip, repo + " has an uncertified pin")
        target = ws.settings_at(tip)
        require(target.role_login("owner") == policy.role_login("owner") and
                rollout.Release.from_settings(target, plan.commit, plan.tag, plan.checksum) == plan, repo + " has not opted in")
        lock, data = runner.pinned_kit(ws.git_dir, tip, machine.state_dir(), repo)
        require(lock.get("version") == plan.tag and lock.get("checksum") == plan.checksum, repo + " still awaits its pin")
        plan.verify(data)


def consistent_receipt(receipt):
    history = Path(receipt + ".history")
    return not history.exists() or (Path(receipt).exists() and history.read_bytes() == Path(receipt).read_bytes())


def probe(machine, gh, policy):
    require(policy, "missing local release policy")
    source = policy.option("release-source")
    plan = rollout.published(gh, policy, machine, source)
    if policy.option(admission.ISSUE) and (not plan or plan.checksum == launcher.own_checksum(LAUNCHER)):
        record = enrollment_probe(machine, gh, policy)
        if record is not None:
            return record
    if plan is None:
        return {}
    issue = gh.find_issue(source, rollout.doors.ISSUE_TITLE, [policy.role_login("agent"), policy.role_login("owner")])
    comments = gh.list_comments(source, issue)
    approved = next((a for p, _, a in rollout.authorized(policy, comments) if p == plan), None)
    require(approved, "release approval missing")
    marker = "<!-- kit:release-host %s %s -->" % (plan.identity, machine.name())
    installed = Path(RECEIPT).is_file() and Path(RECEIPT).read_text() == plan.identity
    if not consistent_receipt(RECEIPT):
        gh.upsert_comment(source, issue, marker, marker + "\n%s unverified on %s. Administrator must check the installation receipt." %
                          (plan.tag, machine.name()))
        raise errors.KitError("missing or changed installation receipt")
    if not installed:
        previous = gh.find_comment(source, issue, marker, gh.login)
        if previous and " verified on " in previous["body"]:
            gh.upsert_comment(source, issue, marker, marker + "\n%s unverified on %s. Installation receipt missing." %
                              (plan.tag, machine.name()))
    try:
        checked_pins(machine, gh, policy, plan)
        if installed:
            require(launcher.own_checksum(LAUNCHER) == plan.checksum, "previously installed release was rolled back")
    except (OSError, errors.KitError) as exc:
        if installed or "still awaits its pin" not in str(exc):
            gh.upsert_comment(source, issue, marker, marker + "\n%s on %s needs a pin or launcher check. See the host log." %
                              (plan.tag, machine.name()))
        raise
    try:
        access = audit.verify_release(plan, policy, machine, gh)
    except errors.KitError:
        gh.upsert_comment(source, issue, marker, marker + "\n%s permission audit blocked on %s. Check the host audit." %
                          (plan.tag, machine.name()))
        raise
    if installed:
        try:
            reconcile_jobs(repair=False)
        except (OSError, errors.KitError, subprocess.CalledProcessError):
            gh.upsert_comment(source, issue, marker, marker + "\n%s scheduled jobs need repair on %s." % (plan.tag, machine.name()))
        else:
            gh.upsert_comment(source, issue, marker, marker + "\n%s verified on %s. All %d certified pins, launcher checksum and scheduled jobs passed." %
                          (plan.tag, machine.name(), len(plan.repos)))
            return {}
    if Path(RECEIPT + ".failed").is_file() and Path(RECEIPT + ".failed").read_text() == plan.identity:
        gh.upsert_comment(source, issue, marker, marker + "\n%s setup failed on %s. Check the administrator job log." %
                          (plan.tag, machine.name()))
    record = dict(tag=plan.tag, commit=plan.commit, checksum=plan.checksum, approval=approved, issue=issue)
    if access.get("acknowledgment"):
        record.update(acknowledgment=access["acknowledgment"], command=access["command"])
    return record


def public(source, endpoint):
    with urllib.request.urlopen("https://api.github.com/repos/" + source + endpoint, timeout=20) as response:
        return json.load(response)


def confirm(policy, machine, record):
    plan = rollout.Release.from_settings(policy, record["commit"], record["tag"], record["checksum"])
    require(machine.name() in plan.hosts and sorted(row.name for row in machine.repos()) == list(plan.repos),
            "host or repository outside enrollment")
    reply = public(plan.source, "/issues/comments/%d" % int(record["approval"]))
    require(reply["user"]["login"] == policy.role_login("owner") and reply["created_at"] == reply["updated_at"]
            and reply["issue_url"] == "https://api.github.com/repos/%s/issues/%d" % (plan.source, int(record["issue"]))
            and reply["body"].strip() == "kit door yes " + plan.identity, "Owner approval does not match")
    if "acknowledgment" in record:
        ack = public(plan.source, "/issues/comments/%d" % int(record["acknowledgment"]))
        require(ack["user"]["login"] == policy.role_login("owner") and ack["created_at"] == ack["updated_at"]
                and ack["issue_url"] == reply["issue_url"] and audit.acknowledgment_matches(ack["body"].strip(), record["command"])
                and re.fullmatch(r"kit acknowledge release-audit [0-9a-f]{64}", record["command"]),
                "Owner acknowledgment does not match")
    require(public(plan.source, "/git/ref/tags/" + plan.tag)["object"]["sha"] == plan.commit and
            public(plan.source, "/releases/latest")["tag_name"] == plan.tag, "not the current published tag")
    return plan


def check_mac_dashboard(output, restarted):
    """A pin change exits with 75. Verify the replacement, including a full handover interval to rule out rapid restarts."""
    pid = re.search(r"^\s*pid = ([1-9][0-9]*)$", output, re.M)
    require(pid and re.search(r"^\s*state = running$", output, re.M), "dashboard is not running")
    process = pid[1]

    def verify_listener():
        listener = subprocess.run(["/usr/sbin/lsof", "-nP", "-a", "-p", process, "-iTCP@127.0.0.1:8765", "-sTCP:LISTEN", "-t"],
                                  capture_output=True, check=True, timeout=5)
        require(listener.stdout.strip() == process.encode(), "dashboard process does not own the listener")

    try:
        if restarted:
            elapsed = subprocess.run(["/bin/ps", "-p", process, "-o", "etime="], check=True, capture_output=True,
                                     text=True, timeout=5).stdout.strip()
            match = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)", elapsed)
            require(match, "dashboard uptime unavailable")
            days, hours, minutes, seconds = map(int, match.groups("0"))
            require(((days * 24 + hours) * 60 + minutes) * 60 + seconds >= dashboard.HAND_OVER_RETRY_SECONDS,
                    "dashboard restarted recently, waiting for a stable handover")
        verify_listener()
        reply = subprocess.run(["/usr/bin/curl", "-q", "--noproxy", "*", "--silent", "--max-time", "3",
                                "--max-filesize", "64", "--write-out", "\n%{http_code}", "http://127.0.0.1:8765/"],
                               capture_output=True, check=True, timeout=5)
        require(reply.stdout == b"token needed\n403", "dashboard did not return its authentication challenge")
        verify_listener()
    except (OSError, subprocess.SubprocessError) as exc:
        raise errors.KitError("release: dashboard failed its local health check") from exc


def check_execution(system, name, check):
    if system == "macos":
        output = subprocess.run(check, check=True, capture_output=True, text=True).stdout
        last = re.search(r"^\s*last exit (?:code|status) = (.+)$", output, re.M)
        status = last[1].strip() if last else None
        code = re.fullmatch(r"([0-9]+)(?::\s*\S.*)?", status or "")
        restarted = name == "dashboard" and code is not None and code[1] == str(dashboard.PIN_CHANGED_EXIT)
        require((restarted or status in (None, "0", "(never exited)")) and "last terminating signal =" not in output,
                name + " failed on its last execution")
        if name == "dashboard":
            check_mac_dashboard(output, restarted)
    else:
        subprocess.run(check, check=True, stdout=subprocess.DEVNULL)
        result = subprocess.run(["systemctl", "show", "kit-" + name + ".service", "--property=Result", "--value"],
                                capture_output=True, text=True, check=True)
        require(result.stdout.strip() == "success", name + " failed on its last execution")


def reconcile_jobs(repair=True):
    system = hostsetup.host_os("auto", host.DEFAULT_USERS)
    files, commands = system.job_files(system.python)
    for path, text in files.items():
        file = Path(path)
        if file.is_symlink() or (file.exists() and file.read_text() != text):
            raise errors.KitError("release: administrator must review changed job " + path)
    for path, text in files.items():
        if not os.path.exists(path):
            require(repair, "missing job " + path)
            with open(path, "x") as file:
                file.write(text)
    if repair and system.name == "linux":
        hostsetup.run_commands(hostsetup.Step("enable the enrolled timers", commands))
    for name, _, schedule in hostsetup.JOBS:
        if system.name == "macos":
            if name == "nightly" and hostsetup.mac_nightly_disabled():
                continue
            label = hostsetup.LABEL + "." + name
            check = ["/bin/launchctl", "print", "system/" + label]
            if repair and subprocess.run(check, capture_output=True).returncode:
                subprocess.run(["/bin/launchctl", "bootstrap", "system", "/Library/LaunchDaemons/" + label + ".plist"], check=True)
        else:
            check = ["systemctl", "is-active", "--quiet", "kit-" + name + (".service" if schedule == "always" else ".timer")]
            subprocess.run(["systemctl", "is-enabled", "--quiet", check[-1]], check=True)
        check_execution(system.name, name, check)


def recover(installed, receipt):
    pending = Path(receipt + ".pending")
    if not pending.exists():
        return
    identity, before, after = pending.read_text().split()
    backup = Path(receipt + ".rollback")
    if not Path(receipt).exists() or Path(receipt).read_text() != identity:
        current = launcher.own_checksum(installed)
        require(current in (before, after), "administrator changed the launcher during setup")
        if current == after and before != after:
            launcher.install_bytes(installed, backup.read_bytes(), before)
    else:
        history = Path(receipt + ".history.new")
        history.write_text(identity)
        history.chmod(0o644)
        history.replace(receipt + ".history")
    pending.unlink()
    backup.unlink(missing_ok=True)


def apply(plan, data, installed, receipt, setup):
    recover(installed, receipt)
    plan.verify(data)
    require(consistent_receipt(receipt),
            "administrator must verify the missing or changed installation receipt")
    previous = Path(installed).read_bytes()
    if Path(receipt).exists() and Path(receipt).read_text() == plan.identity:
        require(previous == data, "launcher changed after installation. Check for an administrator rollback")
        setup()
        return
    require(previous == data or 0 < rollout.upgrade.release_number(launcher.version_of(previous)) <
            rollout.upgrade.release_number(plan.tag), "automatic downgrades are disabled")
    backup = Path(receipt + ".rollback")
    if previous != data:
        launcher.install_bytes(str(backup), previous, lockfile.checksum(previous))
    with open(receipt + ".pending.new", "w") as pending:
        pending.write(" ".join([plan.identity, lockfile.checksum(previous), plan.checksum]))
        pending.flush()
        os.fsync(pending.fileno())
    os.replace(receipt + ".pending.new", receipt + ".pending")
    if previous != data:
        launcher.install_bytes(installed, data, plan.checksum)
    try:
        setup()
        require(launcher.own_checksum(installed) == plan.checksum, "launcher verification failed")
        staged = Path(receipt + ".new")
        staged.write_text(plan.identity)
        staged.chmod(0o644)
        staged.replace(receipt)
    except Exception:
        recover(installed, receipt)
        raise
    recover(installed, receipt)


def enrolled_probe(account):
    with tempfile.TemporaryFile() as result:
        descriptor = result.fileno()
        child = subprocess.run([sys.executable, "-I", "-S", BOOTSTRAP, "host", "release-probe", "--result-fd", str(descriptor)],
                               cwd="/", user=account.uid, group=account.gid, extra_groups=[], pass_fds=(descriptor,),
                               env=dict(os.environ, HOME=account.home, USER=account.name, LOGNAME=account.name),
                               stdout=subprocess.DEVNULL, timeout=300)
        require(child.returncode == 0, "waiting for certified pins or a working Gatekeeper probe")
        result.seek(0)
        payload = result.read(4097)
    require(len(payload) <= 4096, "oversized Gatekeeper release result")
    try:
        record = json.loads(payload)
    except (ValueError, RecursionError) as exc:
        raise errors.KitError("missing or invalid Gatekeeper release result") from exc
    require(isinstance(record, dict), "expected a Gatekeeper release object")
    return record


def install_approved(policy, machine, record, plan, account):
    confirm(policy, machine, record)
    data = rollout.artifact(plan)
    require(enrolled_probe(account) == record, "release eligibility changed during download")
    require(confirm(policy, machine, record) == plan, "release changed during download")
    try:
        apply(plan, data, LAUNCHER, RECEIPT, reconcile_jobs)
    except Exception:
        Path(RECEIPT + ".failed").write_text(plan.identity)
        raise
    Path(RECEIPT + ".failed").unlink(missing_ok=True)


def tick():
    require(osusers.FAKE_ENV not in os.environ and osusers.is_admin() and sys.flags.isolated and sys.flags.no_site and os.path.abspath(sys.argv[0]) == BOOTSTRAP,
            "use the enrolled, isolated bootstrap")
    os.environ.clear()
    os.environ.update(PATH="/usr/bin:/bin:/usr/sbin:/sbin", HOME="/var/root", KIT_HOST_CONFIG="/etc/kit/host")
    for path in (BOOTSTRAP, POLICY, "/etc/kit", "/etc/kit/host", "/usr/local", "/usr/local/lib", hostsetup.INSTALL_DIR, LAUNCHER):
        info = os.lstat(path)
        require(info.st_uid == 0 and not info.st_mode & 0o022 and not os.path.islink(path), "unsafe bootstrap path " + path)
    machine = host.load()
    policy = local_policy(machine)
    require(machine.users() == host.DEFAULT_USERS, "nonstandard service users need manual setup")
    account = osusers.entry(host.DEFAULT_USERS["gatekeeper"])
    require(account and account.uid != 0, "Gatekeeper must be unprivileged")
    with open(BOOTSTRAP, "rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        recover(LAUNCHER, RECEIPT)
        record = enrolled_probe(account)
        if "enrollment" in record:
            install_membership(policy, machine, record, account)
        elif record:
            plan = rollout.Release.from_settings(policy, record["commit"], record["tag"], record["checksum"])
            install_approved(policy, machine, record, plan, account)


def enrollment_probe(machine, gh, policy):
    pending = admission.latest(policy, machine, gh)
    if not pending or not pending[2]:
        return None
    decision, question, approval = pending
    plan = decision.plan
    projects = admission.inspect_projects(machine, gh, policy, plan)
    if any(needed for _, _, needed in projects.values()):
        return {}
    child = projects[plan.repo][0]
    with child.git_lock():
        registry, _ = hosts.load(child.git_dir, gh.git_env())
    require(hosts.may_take_jobs(registry, plan.primary), "primary Runner is not active")
    require(launcher.own_checksum(LAUNCHER) == plan.checksum, "finish the current rollout first")
    reconcile_jobs(repair=False)
    return dict(enrollment=decision.identity, request=decision.request, question=question["id"], approval=approval,
                warning=decision.warning, acknowledgment=decision.acknowledgment)


def confirm_membership(policy, machine, record):
    require(policy.option(admission.ISSUE), "administrator has not enabled enrollment")
    source, issue = policy.option("release-source"), int(policy.option(admission.ISSUE))
    require(all(type(record.get(k)) is int for k in ("request", "question", "approval"))
            and 0 < record["request"] < record["question"] < record["approval"], "invalid enrollment comment order")

    def read(key, login):
        comment = public(source, "/issues/comments/%d" % record[key])
        require(login and comment["user"]["login"] == login and comment["created_at"] == comment["updated_at"]
                and comment["issue_url"] == "https://api.github.com/repos/%s/issues/%d" % (source, issue),
                "wrong enrollment issue, author or edited comment")
        return comment["body"]

    intent = read("request", policy.role_login("agent"))
    plan = admission.Plan(**json.loads(intent.splitlines()[-1]))
    plan.validate(policy)
    decision = admission.Decision(plan, issue, record["request"], record["warning"], record["acknowledgment"])
    require(plan.intent() == intent and decision.identity == record["enrollment"]
            and machine.name() in plan.hosts and sorted(r.name for r in machine.repos()) == sorted(set(plan.bases) - {plan.repo})
            and read("question", policy.role_login("gatekeeper", "app") + github.APP_SUFFIX) == decision.question()
            and read("approval", policy.role_login("owner")).strip() == decision.answer(), "enrollment approval changed")
    require(launcher.own_checksum(LAUNCHER) == plan.checksum and launcher.version_of(Path(LAUNCHER).read_bytes()) == plan.tag
            and public(source, "/releases/latest")["tag_name"] == plan.tag, "finish the current release first")
    return decision


def install_membership(policy, machine, record, account):
    path = Path(host.config_path())
    original = path.read_bytes()
    original_policy = Path(POLICY).read_bytes()
    decision = confirm_membership(policy, machine, record)
    require(consistent_receipt(RECEIPT) and Path(RECEIPT).is_file(), "verify the current installation receipt")
    require(enrolled_probe(account) == record and confirm_membership(policy, machine, record) == decision,
            "enrollment eligibility changed")
    row = "\nrepo %s target=main enrolled=%s\n" % (decision.plan.repo, decision.identity)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        out.write(original + row.encode())
        out.flush()
        os.fsync(out.fileno())
    try:
        require(path.read_bytes() == original and Path(POLICY).read_bytes() == original_policy
                and local_policy(host.load()).option("release-repos") == policy.option("release-repos"),
                "administrator changed host configuration")
        metadata = path.stat()
        if temporary.stat().st_gid != metadata.st_gid:
            os.chown(temporary, -1, metadata.st_gid)
        temporary.chmod(metadata.st_mode & 0o777)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
