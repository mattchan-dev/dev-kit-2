"""The reusable verify driver: it drives the real kit.pyz like a user, in a scratch repo with a fake GitHub (the
harness Sandbox the proofs share), and writes what that user would see to $KIT_EVIDENCE_DIR/<scenario>.log.

Feature proofs use it as a library:

    from verify import Drive

    def scenario(drive):
        drive.branch("helper", {"app/util.py": "X = 1\\n"}, "Add a helper")
        number = drive.open_pr("Add a helper")
        drive.poll()
        drive.show("the To fix list", drive.comment(number, tofix.MARKER))
        return "Nothing to fix." in drive.comment(number, tofix.MARKER)

    if __name__ == "__main__":
        sys.exit(Drive.main("helper", scenario))

As a script (`kit verify -- <scenario>` runs tests/verify.sh, which runs this):

    python3 tests/verify.py list          the scenarios: every proof in tests/proofs built on the driver
    python3 tests/verify.py <scenario>    run one, the same way its feature proof does
"""
import importlib
import os
import sys
import tempfile
from typing import Callable, Dict, List, Optional

TESTS = os.path.dirname(os.path.abspath(__file__))
PROOFS = os.path.join(TESTS, "proofs")
sys.path.insert(0, TESTS)

from harness import Sandbox

GATEKEEPER = "kit-gatekeeper[bot]"
REPO = "org/app"
REVIEWER_ROW = 'reviewer  claude  run="sh %s"  session=json:session_id  trusted=%s\n'


class Drive:
    """One sandbox, one log. reviewer is the fake reviewer's settings (shell lines, see test_doors_review.FAKE_REVIEWER):
    with it, kit-settings gets a `reviewer claude` row that runs it."""

    def __init__(self, name: str, extra_settings: str = "", extra_files: Optional[Dict[str, str]] = None,
                 reviewer: Optional[str] = None, reviewer_trusted: bool = True):
        self.name = name
        self.out_dir = os.environ.get("KIT_EVIDENCE_DIR") or os.getcwd()
        os.makedirs(self.out_dir, exist_ok=True)
        self.log: List[str] = []
        self.temp: List[str] = []
        if reviewer is not None:
            extra_settings = REVIEWER_ROW % (self.reviewer_tool(reviewer), "yes" if reviewer_trusted else "no") + extra_settings
        try:
            self.sb = Sandbox(extra_settings=extra_settings, extra_files=extra_files)
        except BaseException:
            self.remove_temp()
            raise

    def reviewer_tool(self, settings: str) -> str:
        from test_doors_review import FAKE_REVIEWER
        handle_fd, tool = tempfile.mkstemp(prefix="kit-proof-reviewer-", suffix=".sh")
        with os.fdopen(handle_fd, "w") as handle:
            handle.write(FAKE_REVIEWER)
        with open(tool + ".env", "w") as handle:
            handle.write(settings)
        self.temp += [tool, tool + ".env"]
        return tool

    def say(self, *lines: str) -> None:
        self.log.extend(lines)

    def show(self, title: str, text: str) -> None:
        self.say("== " + title, text)

    def kit(self, args: List[str], actor: str = "agent", cwd: Optional[str] = None, check: bool = True, log: bool = False):
        proc = self.sb.kit_run(args, cwd or (self.sb.agent if actor == "agent" else self.sb.dir), actor, check=check)
        if log:
            self.say("$ kit %s  (exit %d)" % (" ".join(args), proc.returncode), proc.stdout)
        return proc

    def trust_reviewer(self) -> None:
        self.kit(["peer-review", "--test", "claude", "--repo", REPO], actor=GATEKEEPER)

    def branch(self, name: str, files: Dict[str, str], message: str) -> None:
        self.sb.branch(name)
        self.sb.commit(files, message)

    def commit(self, files: Dict[str, str], message: str) -> None:
        self.sb.commit(files, message)

    def open_pr(self, summary: str, marks: Optional[List[str]] = None) -> int:
        return self.sb.open_pr(summary, marks=marks)

    def poll(self) -> dict:
        return self.sb.poll()

    def gh(self, actor: str = "agent"):
        return self.sb.fake(actor)

    def body(self, number: int) -> str:
        return self.gh().get_pr(REPO, number)["body"]

    def comment(self, number: int, marker: str) -> str:
        found = self.gh().find_comment(REPO, number, marker)
        return found["body"] if found else ""

    def close(self, ok: bool) -> None:
        self.say("RESULT: %s" % ("works" if ok else "FAILS"))
        self.sb.cleanup()
        self.remove_temp()
        with open(os.path.join(self.out_dir, self.name + ".log"), "w", encoding="utf-8") as handle:
            handle.write("\n".join(self.log) + "\n")
        print("\n".join(self.log))

    def remove_temp(self) -> None:
        for path in self.temp:
            if os.path.exists(path):
                os.unlink(path)

    @classmethod
    def main(cls, name: str, scenario: Callable[["Drive"], bool], **sandbox) -> int:
        drive = cls(name, **sandbox)
        ok = False
        try:
            ok = bool(scenario(drive))
        finally:
            drive.close(ok)
        return 0 if ok else 1


def scenarios() -> Dict[str, object]:
    """{scenario name: proof module} for every proof in tests/proofs that runs on the driver."""
    sys.path.insert(0, PROOFS)
    found = {}
    for file in sorted(os.listdir(PROOFS)):
        if not file.endswith(".py"):
            continue
        with open(os.path.join(PROOFS, file), encoding="utf-8") as handle:
            if "from verify import" not in handle.read():
                continue
        module = importlib.import_module(file[:-3])
        found[module.NAME] = module
    return found


def run(argv: List[str]) -> int:
    known = scenarios()
    if argv[:1] in ([], ["list"]):
        print("\n".join(known))
        return 0
    if argv[0] not in known:
        print("no scenario %r; the scenarios are: %s" % (argv[0], ", ".join(known)), file=sys.stderr)
        return 2
    module = known[argv[0]]
    return Drive.main(module.NAME, module.scenario, **getattr(module, "SANDBOX", {}))


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
