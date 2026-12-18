"""Feature proof for "check cache": an agent runs `kit check` on a sandbox repo whose project check takes a few seconds,
like a test suite. A re-run on the same code reuses the pass and is much faster; an edit runs the check again; undoing
the edit reuses the pass; `--no-cache` always runs it. Saves each run's time and kit's output to KIT_EVIDENCE_DIR."""
import os
import sys
import time

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TESTS)

from harness import Sandbox, fake_os_users

SLOW_SECONDS = 4
SETTINGS = ('check slow-suite run="sh slow-suite.sh" queue=standard\n'
            'level proof checks=slow-suite queue=standard trigger=any\n')


def main() -> int:
    evidence = os.environ.get("KIT_EVIDENCE_DIR") or os.path.join(os.getcwd(), ".kit", "evidence")
    os.makedirs(evidence, exist_ok=True)
    sb = Sandbox(extra_settings=SETTINGS)
    try:
        cache = os.path.join(sb.dir, "cache")
        os_users = fake_os_users(sb.dir)
        runs_log = os.path.join(sb.dir, "runs.log")
        sb.write(sb.agent, "slow-suite.sh", "echo ran >> %s\nsleep %d\necho 'Ran 12 tests'\necho OK\n" % (runs_log, SLOW_SECONDS))
        sb.branch("work")

        def runs() -> int:
            if not os.path.isfile(runs_log):
                return 0
            with open(runs_log) as handle:
                return len(handle.read().split())

        def check(label: str, *extra: str):
            before = runs()
            started = time.time()
            out = sb.kit_run(["check", "--level", "proof"] + list(extra), sb.agent, "agent", check=False, KIT_CACHE_DIR=cache, **os_users)
            return {"label": label, "seconds": time.time() - started, "code": out.returncode,
                    "ran": runs() - before, "output": (out.stdout + out.stderr).strip()}

        app = os.path.join(sb.agent, "app", "main.py")
        with open(app) as handle:
            original = handle.read()
        results = [check("cold: empty cache"), check("warm: same code again")]
        sb.write(sb.agent, "app/main.py", original + "print('one more line')\n")
        results.append(check("after a 1-line edit"))
        sb.write(sb.agent, "app/main.py", original)
        results.append(check("edit undone"))
        results.append(check("--no-cache", "--no-cache"))
        cold, warm, edited, undone, forced = results

        checks = [
            ("every run passes", all(r["code"] == 0 for r in results), [r["code"] for r in results]),
            ("cold run ran the check", cold["ran"] == 1, cold["ran"]),
            ("warm run reused the pass (check not run)", warm["ran"] == 0 and "cached: passed on this exact tree" in warm["output"],
             warm["ran"]),
            ("warm run is at least 3x faster than cold", warm["seconds"] * 3 < cold["seconds"],
             "%.1fs vs %.1fs" % (warm["seconds"], cold["seconds"])),
            ("a 1-line edit runs the check again", edited["ran"] == 1 and edited["seconds"] >= SLOW_SECONDS, edited["ran"]),
            ("undoing the edit reuses the first pass", undone["ran"] == 0 and undone["seconds"] * 3 < cold["seconds"],
             "%.1fs" % undone["seconds"]),
            ("--no-cache always runs the check", forced["ran"] == 1 and forced["seconds"] >= SLOW_SECONDS, forced["ran"]),
        ]
        table = ["%-24s %6s  %s" % ("run", "time", "slow-suite check")]
        table += ["%-24s %5.1fs  %s" % (r["label"], r["seconds"], "ran (%ds suite)" % SLOW_SECONDS if r["ran"] else "reused the pass")
                  for r in results]
        report = table + ["", "checks:"] + ["%s  %s (saw %s)" % ("ok  " if ok else "FAIL", label, seen) for label, ok, seen in checks]
        with open(os.path.join(evidence, "timings.txt"), "w") as handle:
            handle.write("\n".join(report) + "\n")
        with open(os.path.join(evidence, "kit-check-output.log"), "w") as handle:
            for r in results:
                handle.write("== %s (%.1fs, exit %d)\n%s\n\n" % (r["label"], r["seconds"], r["code"], r["output"]))
        print("\n".join(report))
        return 0 if all(ok for _, ok, _ in checks) else 1
    finally:
        sb.cleanup()


if __name__ == "__main__":
    sys.exit(main())
