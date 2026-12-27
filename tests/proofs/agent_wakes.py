"""Proof for "agent wakes on To fix": the Owner comments on a PR the Runner already checked, with no new push, and
`kit watch` (as the schedule runs it) starts an agent session on its own, in a worktree of the PR's branch, with the PR
and the To fix list. Running it again starts nothing; a second Owner comment starts a new session; a custom
`--agent-command` gets the same session; a fresh claim by an agent on another host holds it back. A sandbox with a fake GitHub, a real Runner poll and a stand-in agent.
Writes $KIT_EVIDENCE_DIR/agent-wakes.log."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import Sandbox, git

from kit import tofix, watch

FAKE_AGENT = ('n=$(ls "$OUT" 2>/dev/null | wc -l); f="$OUT/session-$((n+1)).txt"; '
              '{ echo "pwd=$(pwd)"; echo "KIT_PR=$KIT_PR KIT_PR_BRANCH=$KIT_PR_BRANCH"; cat; } > "$f.tmp" && mv "$f.tmp" "$f"')


def wait_for(check, seconds=30.0):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.3)
    return False


def main() -> int:
    out_dir = os.environ.get("KIT_EVIDENCE_DIR") or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    sb = Sandbox()
    log, checks = [], []
    try:
        sessions = os.path.join(sb.dir, "sessions")
        os.makedirs(sessions)
        codex = os.path.join(sb.dir, "bin", "codex")
        sb.write(sb.dir, "bin/codex", '#!/bin/sh\nfor argument in "$@"; do last=$argument; done\n'
                 '[ "$last" = - ] || exit 1\n' + FAKE_AGENT + "\n")
        os.chmod(codex, 0o755)
        proof_path = os.path.dirname(codex) + os.pathsep + os.environ["PATH"]
        sb.branch("helper")
        sb.commit({"app/util.py": "def first(items):\n    return items[0]\n"}, "Add a helper")
        number = sb.open_pr("Add a helper")
        git(["checkout", "-q", "--detach"], sb.agent)
        sb.poll()
        gh = sb.fake("x")
        head = gh.get_pr("org/app", number)["head_sha"]

        def to_fix() -> str:
            return gh.find_comment("org/app", number, tofix.MARKER)["body"]

        def claim() -> str:
            found = gh.find_comment("org/app", number, watch.CLAIM_MARKER)
            return found["body"] if found else ""

        def kit_watch(label: str, how=("--agent", "codex")) -> str:
            proc = sb.kit_run(["watch"] + list(how), sb.agent, "agent", check=False, OUT=sessions,
                              PATH=proof_path, KIT_WATCH_HOST="thinkpad")
            log.append("$ kit watch  (%s: exit %d)\n%s%s" % (label, proc.returncode, proc.stdout, proc.stderr))
            return proc.stdout

        log += ["== the Runner checked PR #%d at head %s; no session yet" % (number, head[:10]), to_fix()]
        sb.fake("owner").add_comment("org/app", number, "Please handle an empty list")
        sb.poll()
        log += ["== the Owner commented, no new push; the Runner's next poll", to_fix()]
        first = kit_watch("the schedule runs it")
        done = wait_for(lambda: os.path.exists(os.path.join(sessions, "session-1.txt")) and watch.parse_claim(claim()).get("state") == "done")
        text = open(os.path.join(sessions, "session-1.txt")).read() if done else ""
        log += ["== what the stand-in agent got", text, "== claim comment", claim()]
        checks += [("an Owner comment on a checked head starts a session", "started a session for PR #%d" % number in first and done, first.strip()),
                   ("it runs in a worktree of the PR's branch, not the main clone",
                    "pwd=%s" % os.path.realpath(os.path.join(sb.dir, "agent-clone-pr-helper")) in text, text.splitlines()[0] if text else "none"),
                   ("it gets the PR, the branch and the Owner's item", "KIT_PR=%d KIT_PR_BRANCH=helper" % number in text
                    and "Please handle an empty list" in text and watch.AGENT_PROMPT in text, "watcher prompt, PR and list on stdin")]
        again = kit_watch("again, nothing new")
        checks.append(("the same open items never start a second session", "nothing new waits" in again
                       and not os.path.exists(os.path.join(sessions, "session-2.txt")), again.strip()))
        sb.fake("owner").add_comment("org/app", number, "Also add a test")
        sb.poll()
        second = kit_watch("after a second Owner comment")
        got = wait_for(lambda: os.path.exists(os.path.join(sessions, "session-2.txt")))
        checks.append(("a second Owner comment starts a new session", "started a session" in second and got, second.strip()))
        wait_for(lambda: watch.parse_claim(claim()).get("state") == "done")
        sb.fake("owner").add_comment("org/app", number, "Say what an empty list returns")
        sb.poll()
        custom = kit_watch("with the Owner's own --agent-command", ("--agent-command", FAKE_AGENT))
        got = wait_for(lambda: os.path.exists(os.path.join(sessions, "session-3.txt")))
        text = open(os.path.join(sessions, "session-3.txt")).read() if got else ""
        checks.append(("a custom --agent-command starts a session with the PR and the list", "started a session" in custom
                       and "KIT_PR=%d KIT_PR_BRANCH=helper" % number in text and "Say what an empty list returns" in text,
                       custom.strip()))
        wait_for(lambda: watch.parse_claim(claim()).get("state") == "done")
        sb.fake("agent").upsert_comment("org/app", number, watch.CLAIM_MARKER, watch.claim_text("working", "mac", head, []))
        sb.fake("owner").add_comment("org/app", number, "And a docstring-free name")
        sb.poll()
        held = kit_watch("while an agent on the Mac claims the PR")
        checks.append(("a fresh claim from another host holds it back", "nothing new waits" in held
                       and not os.path.exists(os.path.join(sessions, "session-4.txt")), held.strip()))
    finally:
        sb.cleanup()
    report = ["%s  %s (saw %s)" % ("ok  " if ok else "FAIL", label, seen) for label, ok, seen in checks]
    ok = bool(checks) and all(c[1] for c in checks)
    log += ["== checks"] + report + ["RESULT: %s" % ("works" if ok else "FAILS")]
    with open(os.path.join(out_dir, "agent-wakes.log"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(log) + "\n")
    print("\n".join(report))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
