"""The secret guard: one set of patterns, two uses.

1. Block: find secrets on added lines of a commit, a push or a candidate tree, and secret files by name. A push
   or merge that contains one is a hard block; nobody can approve past it. If one leaks, rotate the key. A git command
   that fails stops the scan with an error, so what could not be read never counts as clean.
2. Scrub: replace secrets in logs, evidence and dashboard text before anything is shown or posted.

Reused from the old kit's scan_secrets.py and scrub_report.py. Findings name what was found and where, never the value.
"""
import codecs
import fnmatch
import os
import re
from collections import Counter
from typing import Dict, Iterable, List, Optional, Tuple

from kit import errors, gitutil

BLOCK_PATTERNS = {
    "a private key block": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "an OpenRouter key": r"sk-or-v1-[0-9a-f]{20,}",
    "an Anthropic key": r"sk-ant-[A-Za-z0-9_-]{20,}",
    "an OpenAI key": r"sk-(proj-)?[A-Za-z0-9]{32,}",
    "a GitHub token": r"\b(ghp|gho|ghs|ghu|ghr|github_pat)_[A-Za-z0-9_]{20,}",
    "an AWS access key": r"\bAKIA[0-9A-Z]{16}\b",
    "a Slack token": r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
    "a Google API key": r"\bAIza[0-9A-Za-z_-]{35}\b",
}
SECRET_FILE_NAMES = ["*.pem", "*.p8", "*.p12", "*.key", "AuthKey*", ".env", ".env.*", "id_rsa", "id_ed25519", "*.keystore"]
SECRET_FILE_ALLOW = [".env.example", ".env.sample", "*.pub"]
DEFAULT_ENV_FILES = [".env", ".env.local"]
MIN_VALUE_LENGTH = 8
COMMIT_ID = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
PUSHED_REF = re.compile(r"(?P<local_ref>.+) (?P<local>%s) (?P<remote_ref>[^ ]+) (?P<remote>%s)" % (COMMIT_ID, COMMIT_ID))

SCRUB_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(-----END [A-Z ]*PRIVATE KEY-----|$)"), "[private key]"),
    (re.compile(r"\bsk-(?:or-v1-|ant-|proj-)?[A-Za-z0-9_-]{20,}"), "[key]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"), "[key]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[key]"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "[key]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "[key]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"), "[jwt]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 [key]"),
    (re.compile(r"(?i)\b([A-Z0-9_]*(?:api[_-]?key|secret|token|password|passwd|authorization)[A-Z0-9_]*)(\s*[=:]\s*)[\"']?[^\s\"',;&]{16,}"),
     r"\1\2[redacted]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[email]"),
    (re.compile(r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b"), "[udid]"),
    (re.compile(r"\b0000[0-9A-Fa-f]{4}-[0-9A-Fa-f]{16}\b"), "[udid]"),
    (re.compile(r"(?i)\b((?:development_?team|team_?id|teamidentifier|team)\s*[=:]\s*[\"']?)[A-Z0-9]{10}\b"), r"\1[team]"),
]


def scrub(text: Optional[str], extra: Optional[Iterable[str]] = None) -> str:
    if text is None:
        return ""
    for value in extra or []:
        if value:
            text = text.replace(value, "[redacted]")
    for pattern, replacement in SCRUB_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def scrub_lines(lines: Iterable[str]) -> List[str]:
    """Scrub as one block, so a secret that spans lines (a PEM key) is redacted whole, not line by line."""
    return scrub("\n".join(lines)).split("\n")


def local_values(root: str, env_files: Optional[List[str]] = None) -> Dict[str, str]:
    """NAME=value pairs from the git-ignored secret env files; short values are skipped (they match everywhere)."""
    values = {}
    for name in env_files or DEFAULT_ENV_FILES:
        path = os.path.join(root, name)
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                match = re.match(r"\s*(?:export\s+)?([A-Z][A-Z0-9_]*)=([^#\s]+)", line)
                if match:
                    value = match.group(2).strip("'\"")
                    if len(value) >= MIN_VALUE_LENGTH:
                        values[match.group(1)] = value
    return values


def is_secret_file(path: str) -> bool:
    base = path.rsplit("/", 1)[-1]
    if any(fnmatch.fnmatchcase(base, allow) for allow in SECRET_FILE_ALLOW):
        return False
    return any(fnmatch.fnmatchcase(base, pattern) for pattern in SECRET_FILE_NAMES)


def line_findings(text: str, values: Dict[str, str]) -> List[str]:
    found = [what for what, pattern in BLOCK_PATTERNS.items() if re.search(pattern, text)]
    found += ["the value of %s" % name for name, value in values.items() if value in text]
    return found


def read_diff(root: str, args: List[str]) -> str:
    """Read private Git output. Bytes that are not UTF-8 become replacement characters."""
    return gitutil.run_bytes(args, cwd=root, private=True).stdout.decode("utf-8", "replace")


def patch_path(header: str) -> str:
    """Git uses C escapes for quoted paths and a tab after unquoted paths with spaces."""
    path = header[4:].rstrip("\t")
    if path.startswith('"') and path.endswith('"'):
        raw, _ = codecs.escape_decode(path[1:-1].encode("utf-8"))
        return raw.decode("utf-8", "replace")
    return path


def diff_findings(lines: Iterable[str], values: Dict[str, str]) -> List[Tuple[str, str]]:
    """Git can hide binary-marked content in combined patches even with --text. Read ordinary patches instead.
    A merge introduces a line only when that result line is an addition against every parent."""
    found = set()
    commit, parent_count = "", 1
    additions = Counter()
    current, result_line = "?", None
    for line in lines:
        if line.startswith("commit "):
            _, revision, *parents = line.split()
            if revision != commit:
                additions.clear()
                commit, parent_count = revision, max(1, len(parents))
            current, result_line = "?", None
        elif line.startswith("diff --"):
            current, result_line = "?", None
        elif line.startswith("@@"):
            hunk = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
            if not hunk:
                raise errors.KitError("cannot read Git patch header during secret scan")
            result_line = int(hunk.group(1))
        elif result_line is None and line.startswith("+++ "):
            current = patch_path(line)
        elif result_line is not None and (not line or line.startswith(" ")):
            result_line += 1
        elif result_line is not None and line.startswith("+"):
            for what in line_findings(line[1:], values):
                if parent_count > 1:
                    key = (current, result_line, what)
                    additions[key] += 1
                    if additions[key] < parent_count:
                        continue
                found.add((what, current))
            result_line += 1
    return sorted(found)


def tree_findings(root: str, values: Dict[str, str]) -> List[Tuple[str, str]]:
    listed = gitutil.run_bytes(["ls-files", "-z"], cwd=root, private=True).stdout.split(b"\0")
    found = set()
    for raw in listed:
        if not raw:
            continue
        path = raw.decode("utf-8", "surrogateescape")
        if is_secret_file(path):
            found.add(("a secret file name", path))
        try:
            with open(os.path.join(root, path), "rb") as handle:
                data = handle.read()
        except OSError:
            continue
        if b"\0" in data[:8192]:
            continue
        for what in line_findings(data.decode("utf-8", "replace"), values):
            found.add((what, path))
    return sorted(found)


def secret_filenames(root: str, args: List[str]) -> List[Tuple[str, str]]:
    paths = read_diff(root, args).split("\0")
    return [("a secret file name", path) for path in paths if path and is_secret_file(path)]


def scan_changes(root: str, command: List[str], revisions: List[str], values: Dict[str, str]) -> List[Tuple[str, str]]:
    """Read names separately because binary files, empty files and renames can have no patch headers."""
    args = ["--no-replace-objects"] + command + ["--no-color", "--no-ext-diff", "--no-textconv", "--no-renames"]
    revisions_only = revisions + ["--"]
    names = ["--name-only", "-z", "--diff-filter=d"]
    patch = ["-p", "--text", "--no-prefix", "--submodule=short", "--unified=0", "--inter-hunk-context=0"]
    if command[0] == "log":
        names += ["-c", "--format="]
        patch += ["--diff-merges=separate", "--format=commit %H %P"]
    found = set(secret_filenames(root, args + names + revisions_only))
    found.update(diff_findings(gitutil.private_lines(args + patch + revisions_only, cwd=root), values))
    return sorted(found)


def read_tree_id(root: str, command: List[str]) -> str:
    tree = read_diff(root, ["--no-replace-objects"] + command).strip()
    if not re.fullmatch(COMMIT_ID, tree):
        raise errors.KitError("git %s did not return a tree ID for the secret scan" % command[0])
    return tree


def scan_range(root: str, base: str, head: str = "HEAD", values: Optional[Dict[str, str]] = None) -> List[Tuple[str, str]]:
    """Pin both trees once so each reader compares the same objects and never sees a user-supplied option."""
    trees = [read_tree_id(root, ["rev-parse", "--verify", "--end-of-options", revision + "^{tree}"])
             for revision in (base, head)]
    return scan_changes(root, ["diff"], trees, values or {})


def scan_staged(root: str, values: Dict[str, str]) -> List[Tuple[str, str]]:
    trees = [gitutil.working_base(root), read_tree_id(root, ["write-tree"])]
    return scan_changes(root, ["diff"], trees, values)


def scan_working(root: str, values: Dict[str, str]) -> List[Tuple[str, str]]:
    tracked = scan_changes(root, ["diff"], [gitutil.working_base(root)], values)
    untracked = secret_filenames(root, ["ls-files", "--others", "--exclude-standard", "-z"])
    return sorted(tracked + untracked)


def scan_push(root: str, values: Dict[str, str], hook_stdin: str = "") -> List[Tuple[str, str]]:
    """The commits a push would send. With pre-push hook input, each pushed range (none when it only deletes branches);
    else everything not on any remote. Require each pushed tip to resolve to a commit, including annotated tags.
    Include merge patches so edits made during a merge are scanned too.
    A remote commit this clone does not have gives no range, so all of the pushed history is scanned: another remote may
    already hold a commit that this one does not."""
    found = set()
    unpushed = ["--not", "--remotes"]
    ranges = []
    lines = hook_stdin.split("\n")
    if lines[-1] == "":
        lines.pop()
    for record_number, line in enumerate(lines, start=1):
        pushed = PUSHED_REF.fullmatch(line)
        if not pushed:
            raise errors.KitError("cannot read pre-push record %d. Nothing was scanned" % record_number)
        local_sha, remote_sha = pushed.group("local"), pushed.group("remote")
        if set(local_sha) == {"0"}:
            continue
        commit = local_sha + "^{commit}"
        if set(remote_sha) == {"0"}:
            ranges.append([commit] + unpushed)
        elif gitutil.rev(remote_sha, cwd=root, private=True):
            ranges.append(["%s..%s" % (remote_sha, commit)])
        else:
            ranges.append([commit])
    if not hook_stdin:
        ranges = [[gitutil.working_base(root) + "^{commit}"] + unpushed]
    for spec in ranges:
        found.update(scan_changes(root, ["log", "--root", "--no-notes", "--no-show-signature"], spec, values))
    return sorted(found)


def report(found: List[Tuple[str, str]]) -> str:
    lines = ["Found %s in %s" % (what, where) for what, where in found]
    if found:
        lines.append("Hard block: remove it from the commits (rewrite your branch), and rotate the key if it was ever pushed. "
                     "Nobody can approve past this.")
    return "\n".join(lines)
