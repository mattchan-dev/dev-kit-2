"""Exercise the configured Codex row with controlled CLI output. The Runner login is tested separately on the host."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from kit import review, settings


def main():
    root = Path(__file__).resolve().parents[2]
    row, = review.reviewers(settings.load(str(root / "kit-settings")))
    if row.name != "codex" or row.opts["trusted"] != "no":
        raise SystemExit("Expected Codex to be the advisory reviewer")
    with tempfile.TemporaryDirectory() as folder:
        executable = Path(folder) / ".local" / "bin" / "codex"
        executable.parent.mkdir(parents=True)
        executable.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = --version ]; then echo "codex-cli 0.180.0"; exit 0; fi\n'
            '[ "$1" = exec ] && [ "$2" = --ignore-user-config ] && [ "$4" = approval_policy=never ] &&\n'
            '[ "$5" = --config ] && [ "$6" = default_permissions=kit-review ] &&\n'
            '[ "$7" = --config ] && [ "$9" = --web-search ] && [ "${10}" = disabled ] &&\n'
            '[ "${11}" = --json ] && [ "${12}" = --skip-git-repo-check ] && [ "${13}" = - ] || exit 1\n'
            'case "$8" in permissions.kit-review.filesystem=*workspace_roots*) ;; *) exit 1;; esac\n'
            'test -n "$(cat)" || exit 1\n'
            'printf "%s\\n" \'{"type":"thread.started","thread_id":"fresh-review-thread"}\'\n'
            'printf "%s\\n" \'{"type":"item.completed","item":{"type":"agent_message","text":"## Implementation review\\nPassed.\\n## Design review\\nPassed.\\nVERDICT: approve"}}\'\n'
        )
        executable.chmod(0o700)
        shell = review.shell_runner(lambda line: ["/bin/sh", "-c", line], {"HOME": folder, "PATH": review.SAFE_PATH})
        connection = review.test_tool(row, shell, folder)
        if not connection["ok"]:
            raise SystemExit("; ".join(connection["problems"]))
        result = review.run_review(row, {"number": 1, "head_sha": "candidate", "body": "session: codex:author"}, folder, shell, {})
        if result["session"] != connection["session"] or result["verdict"] != "approve" or result["counts"]:
            raise SystemExit("Expected a parseable advisory verdict from the configured Codex command")
    line = "PASS: configured Codex command resolves under the Runner PATH and returns an advisory JSON verdict"
    print(line)
    evidence = os.environ.get("KIT_EVIDENCE_DIR")
    if evidence:
        (Path(evidence) / "codex-review.log").write_text(line + "\n")


if __name__ == "__main__":
    main()
