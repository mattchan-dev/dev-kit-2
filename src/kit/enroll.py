"""Preview a single addition to automatic updates and prepare local policy PRs as the Agent."""
import re

from kit import errors, gitutil, lockfile, osusers, prcmd, review, rollout
from kit.settings import load_text

HOST = r"[a-z0-9][a-z0-9-]{0,40}"


def read_main(folder, expected=None):
    if not folder.is_dir():
        raise errors.KitError("Missing Agent clone for %s. Run kit setup --role agent --repo %s." % (expected, expected))
    urls = gitutil.run(["config", "--null", "--get-all", "remote.upstream.url"], cwd=folder).stdout
    rollout.require(urls.count("\0") == 1, "expected one upstream URL in %s" % folder)
    url = urls[:-1]
    effective = gitutil.run(["remote", "get-url", "--all", "upstream"], cwd=folder).stdout
    rollout.require(effective == url + "\n" and re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                                                            + rollout.REPO + "/?", url),
                    "expected an unmodified GitHub upstream in %s" % folder)
    repo = prcmd.repo_from_url(url)
    rollout.require(re.fullmatch(rollout.REPO, repo) and (not expected or repo == expected),
                    "check the upstream repository in %s" % folder)
    gitutil.run(["fetch", "-q", "--no-tags", "upstream", "refs/heads/main:refs/remotes/upstream/main"], cwd=folder)
    tip = gitutil.out(["show-ref", "--verify", "--hash", "refs/remotes/upstream/main"], cwd=folder)
    text = gitutil.show(tip, "kit-settings", cwd=folder)
    pin = lockfile.parse(gitutil.show(tip, "kit.lock", cwd=folder))
    rollout.require(text and pin.get("checksum") and pin.get("version"), repo + " needs kit setup --role project and an approved pin")
    return repo, tip, text, pin


def policy_text(repo, text, source, options, addition):
    settings = load_text(text)
    for role, field in (("owner", "github"), ("agent", "github"), ("gatekeeper", "app")):
        identity = source.role_login(role, field)
        rollout.require(identity and identity == settings.role_login(role, field), repo + " needs the same " + role)
    rollout.require(settings.targets() == ["main"] and review.reviewers(settings), repo + " needs main and a reviewer")
    lines = text.splitlines(keepends=True)
    for name, wanted in options.items():
        rows = [row for row in settings.of("option") if row.name == name]
        if not rows and repo == addition:
            lines.append(("" if lines[-1].endswith("\n") else "\n") + "option   %s %s\n" % (name, wanted))
            continue
        rollout.require(len(rows) == 1 and len(rows[0].args) == 2, repo + " needs exactly one " + name)
        row = rows[0]
        current = row.args[1]
        if current == wanted:
            continue
        rollout.require(name != "release-source" and wanted == current + "," + addition,
                        repo + " has conflicting " + name + ". Reconcile it before enrolling.")
        line = lines[row.line - 1]
        prefix = re.match(r"\s*option\s+" + name + r"\s+", line)
        rollout.require(prefix and line[prefix.end():].startswith(current), repo + " needs a manual policy edit")
        lines[row.line - 1] = prefix.group() + wanted + line[prefix.end() + len(current):]
    updated = "".join(lines)
    parsed = load_text(updated)
    rollout.require(all(parsed.option(k) == v for k, v in options.items()), repo + " needs a manual policy edit")
    return updated


def prepare(folder, tip, branch, original, updated):
    path = folder.with_name(folder.name + "-pr-" + branch)
    if not path.exists():
        gitutil.run(["worktree", "add", "-q", "--no-track", "-b", branch, str(path), tip], cwd=folder)
    policy = path / "kit-settings"
    rollout.require(not path.is_symlink() and (path / ".git").is_file() and policy.is_file() and not policy.is_symlink()
                    and policy.stat().st_nlink == 1
                    and gitutil.current_branch(path) == branch
                    and gitutil.out(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=path)
                    == gitutil.out(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=folder),
                    "inspect existing work at %s before continuing" % path)
    live = policy.read_bytes()
    status = gitutil.out(["status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"], cwd=path)
    mode_unchanged = not gitutil.out(["diff", "--summary", tip, "--", "kit-settings"], cwd=path)
    if live == updated.encode() and not status:
        rollout.require(mode_unchanged and gitutil.out(["rev-parse", "HEAD^@"], cwd=path) == tip
                        and gitutil.out(["diff", "--ignore-submodules=none", "--name-status", tip, "HEAD"], cwd=path) == "M\tkit-settings"
                        and gitutil.show_bytes("HEAD", "kit-settings", cwd=path) == live,
                        "inspect committed changes in %s before continuing" % path)
        print("Policy already committed in %s. Check the existing branch or PR." % path)
        return
    rollout.require(mode_unchanged and gitutil.rev("HEAD", cwd=path) == tip and status in ("", "M kit-settings")
                    and live in (original.encode(), updated.encode()),
                    "inspect local changes in %s, nothing overwritten" % path)
    if live != updated.encode():
        policy.write_text(updated, encoding="utf-8")
    print("Review kit-settings in", path)


def enroll(root, clones, repo, host, write, primary=None, request=False):
    rollout.require(not osusers.is_admin(), "run enrollment as the Agent without sudo")
    rollout.require(bool(repo) != bool(host), "choose one --repo org/project or --host name")
    rollout.require(not (primary or request) or (primary and repo and not write),
                    "use --request with --repo and --primary, separately from --prepare")
    addition = repo or host
    rollout.require(re.fullmatch(rollout.REPO if repo else HOST, addition), "invalid destination")
    source_repo, source_tip, source_text, pin = read_main(root)
    source = load_text(source_text)
    options = {name: source.option(name) for name in ("release-source", "release-repos", "release-hosts")}
    field = "release-repos" if repo else "release-hosts"
    if addition not in options[field].split(","):
        options[field] += "," + addition
    repos, hosts = options["release-repos"].split(","), options["release-hosts"].split(",")
    rollout.require(source_repo == options["release-source"] and source_repo in source.option("release-repos").split(","),
                    "run in the enrolled release source Agent clone")
    for names, pattern in ((repos, rollout.REPO), (hosts, HOST)):
        rollout.require(len(set(n.lower() for n in names)) == len(names) and all(re.fullmatch(pattern, n) for n in names),
                        "invalid or duplicate destination")
    print("Proposed projects: " + ", ".join(repos))
    print("Proposed hosts: " + ", ".join(hosts))
    print("Only use names the Owner agrees to publish in the release issue.")
    changes = []
    bases = {}
    signers = {}
    for name in repos:
        folder = root if name == source_repo else clones / name.split("/")[1]
        if name != source_repo:
            _, tip, text, target_pin = read_main(folder, name)
        else:
            tip, text, target_pin = source_tip, source_text, pin
        bases[name] = tip
        rollout.require(all(target_pin.get(k) == pin[k] for k in ("version", "checksum")), name + " needs the same approved Kit pin")
        keys = lockfile.host_keys(target_pin)
        if primary and name == repo:
            rollout.require(primary in keys and primary in lockfile.host_keys(pin), "primary must already have an approved signing key")
        rollout.require(keys, name + " needs an approved Runner key. Check kit host join --dry-run on the signing host.")
        for machine, key in keys.items():
            rollout.require(signers.setdefault(machine, key) == key, name + " has a conflicting key for " + machine)
        updated = policy_text(name, text, source, options, addition)
        if text != updated:
            changes.append((folder, tip, text, updated))
        print(name + (" needs a policy PR" if text != updated else " already matches on main"))
    if primary:
        from kit import admission
        plan = admission.Plan(source_repo, repo, primary, hosts, bases, pin["version"], pin["checksum"])
        plan.validate(source)
        print("Primary Runner:", primary)
        if request:
            from kit import github
            print(admission.propose(plan, source, github.for_role("agent")))
        else:
            print("Repeat with --request to publish these names and ask for one Owner decision.")
        return 0
    if host and host not in signers:
        print("This host cannot sign checks. For a new signing Runner, review kit host join --dry-run on that host first.")
    if write:
        for folder, tip, text, updated in changes:
            prepare(folder, tip, "enroll-" + addition.replace("/", "_"), text, updated)
        if changes:
            print("Agent: review each diff, commit kit-settings, run kit check and kit test-drive, then open or update with kit pr.")
    elif changes:
        print("Repeat with --prepare for isolated worktrees. No changes have been published.")
    print("Owner: approve each policy PR. Administrator: register every project on each host and review /etc/kit/release.policy.")
    print("See docs/setup/start-here.md for registration and the separate host update steps.")
    print("Verify host setup and the next approved release on every host. This command never installs, pushes or approves.")
    return 0
