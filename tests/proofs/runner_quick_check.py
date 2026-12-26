"""Proof for "quick check on the Runner": `kit install --quick-check runner` writes no GitHub workflow; on a sandbox whose main
has `option quick-check runner`, the Runner alone holds a PR that breaks a quick-check rule and merges a clean one.
Writes $KIT_EVIDENCE_DIR/runner-quick-check.log."""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import old_repo
from harness import Sandbox, pyz

from kit import checks


def main() -> int:
    out_dir = os.environ.get("KIT_EVIDENCE_DIR") or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    kit = pyz()
    with tempfile.TemporaryDirectory(prefix="kit-proof-quick-") as folder:
        root = old_repo.make(folder)
        done = subprocess.run([sys.executable, kit, "install", "--quick-check", "runner", "--no-commit", "--pyz", kit], cwd=root,
                              capture_output=True, text=True)
        with open(os.path.join(root, "kit-settings"), encoding="utf-8") as handle:
            row = [line for line in handle.read().splitlines() if line.startswith("option   quick-check")]
        workflow = os.path.exists(os.path.join(root, checks.QUICK_CHECK_WORKFLOW))
    results = [("install writes the option and no GitHub workflow", done.returncode == 0 and len(row) == 1 and not workflow, (row, workflow))]
    log = ["== kit install --quick-check runner", done.stdout]
    sb = Sandbox(extra_settings="option   quick-check  runner\n", install_args=("--quick-check", "runner"))
    try:
        numbers = {}
        for name, files in (("bad", {"app/bad.js": "console.log('x')\n"}), ("clean", {"app/clean.js": "let x = 1\n"})):
            sb.branch(name)
            sb.commit(files, "Add %s.js" % name)
            numbers[name] = sb.open_pr("Add %s.js" % name)
            sb.approve(numbers[name])
        polled = sb.poll()
        merged = polled["merged"] + sb.poll()["merged"]
        log += ["== the Runner's poll, both PRs approved by the Owner", str(polled), "== merged: %s" % merged]
        results += [("the Runner holds the PR that breaks a rule", {"pr": numbers["bad"], "ok": False} in polled["checked"]
                     and numbers["bad"] not in merged, polled["checked"]),
                    ("the Runner merges the clean PR", numbers["clean"] in merged, merged)]
    finally:
        sb.cleanup()
    lines = ["%s  %s%s" % ("PASS" if ok else "FAIL", what, "" if ok else ": %s" % (got,)) for what, ok, got in results]
    with open(os.path.join(out_dir, "runner-quick-check.log"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(log + ["== checks"] + lines) + "\n")
    print("\n".join(lines))
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
