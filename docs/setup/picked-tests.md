# Picked tests in another project

On an agent's machine, `kit check` can run only the tests tied to the edits since the last local pass. The Runner's full check, CI and the scheduler always run every test.

## Turn it on

Add `pick=trace` to the project's test check row in `kit-settings`. List paths whose change should run every test in `pick-all=` (for example the test runner itself):

```
check  tests  run="python3 run_tests.py"  pick=trace  pick-all=run_tests.py
```

## What the test runner must do

`kit check` starts the row's command with three things in its environment:

- `PYTHONPATH` starts with a hook folder, so `import kit_trace` works.
- `KIT_PICK_FILE`, when kit picked tests, names a JSON file: `run` lists the test ids to run, and `known` lists every id kit knows. Run the ids in `run`, plus any id that is not in `known` (a new test). With no `KIT_PICK_FILE`, run everything.
- `KIT_TRACE_DIR` and `KIT_TRACE_TEST`, which the hook uses. Leave them alone.

Run each test between `kit_trace.begin(test_id)` and `kit_trace.end(outcome)`, where `outcome` is `ok`, `skip`, `fail` or `error`. Take `KIT_PICK_FILE` out of `os.environ` once it is read, so a test runner a test starts does not pick too.

A minimal unittest runner:

```python
import json, os, sys, unittest

try:
    import kit_trace
except ImportError:
    kit_trace = None

tests = []
def walk(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            walk(item)
        else:
            tests.append(item)
walk(unittest.defaultTestLoader.discover("tests"))

pick_file = os.environ.pop("KIT_PICK_FILE", "")
if pick_file:
    pick = json.load(open(pick_file))
    tests = [t for t in tests if t.id() in pick["run"] or t.id() not in pick["known"]]

failed = False
for test in tests:
    if kit_trace:
        kit_trace.begin(test.id())
    result = unittest.TestResult()
    test.run(result)
    outcome = "error" if result.errors else "fail" if result.failures else "skip" if result.skipped else "ok"
    failed = failed or outcome in ("fail", "error")
    if kit_trace:
        kit_trace.end(outcome)
sys.exit(1 if failed else 0)
```

The kit's own `tests/run_tests.py` does the same with worker processes. The limits of what tracing sees are in `docs/plans/picked-tests.md` in the kit's repo.
