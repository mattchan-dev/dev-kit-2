"""Run every test in tests/ in parallel: one test per task, KIT_CPUS workers (else one per core), longest first by the
last run's times (kept in .test-times.json beside this file, git-ignored). Prints the failures and one summary line;
exits 1 when any test fails or errors. Each test is loaded by its own id, so a setUpClass or setUpModule fixture runs once
per test, and module-level state carries over between tests that share a worker process.

When `kit check` picks tests (kit-settings `pick=trace`), KIT_PICK_FILE names the picked ids plus every id the kit knows:
only the picked ones run, and so does any test the kit does not know yet. Each test runs between kit_trace.begin and
kit_trace.end (with its outcome) when the kit's trace hook is on PYTHONPATH, so the kit learns what each test ran.

    cd tests && python3 run_tests.py [--workers N] [name-filter ...]
"""
import argparse
import concurrent.futures
import io
import json
import os
import sys
import time
import unittest
from typing import Dict, Iterator, List, Optional, Tuple

try:
    import kit_trace
except ImportError:
    kit_trace = None

HERE = os.path.dirname(os.path.abspath(__file__))
TIMES_FILE = os.path.join(HERE, ".test-times.json")


def flatten(suite: unittest.TestSuite) -> Iterator[unittest.TestCase]:
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


FAILED_IMPORT = "unittest.loader._FailedTest."


def discover(folder: str) -> List[unittest.TestCase]:
    return list(flatten(unittest.defaultTestLoader.discover(folder, top_level_dir=folder)))


def load_times(path: str) -> Dict[str, float]:
    try:
        with open(path) as handle:
            found = json.load(handle)
        return {k: float(v) for k, v in found.items()} if isinstance(found, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_times(path: str, times: Dict[str, float]) -> None:
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        with open(tmp, "w") as handle:
            json.dump(times, handle, indent=0, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        pass


def longest_first(ids: List[str], times: Dict[str, float]) -> List[str]:
    """Tests with no recorded time go first: a new test may be the slowest."""
    return sorted(ids, key=lambda test_id: (test_id in times, -times.get(test_id, 0.0)))


def worker_count(explicit: int = 0) -> int:
    if explicit > 0:
        return explicit
    try:
        return max(1, int(os.environ.get("KIT_CPUS", "")))
    except ValueError:
        return max(1, os.cpu_count() or 1)


def start_worker(folder: str) -> None:
    os.chdir(folder)
    if folder not in sys.path:
        sys.path.insert(0, folder)


def run_one(test_id: str) -> Tuple[str, str, float, str]:
    """(id, outcome, seconds, report) for one test, run in a worker. outcome: ok, skip, fail or error."""
    if kit_trace is None:
        return run_suite(test_id, unittest.defaultTestLoader.loadTestsFromName(test_id))
    kit_trace.begin(test_id)
    outcome = (test_id, "error", 0.0, "")
    try:
        outcome = run_suite(test_id, unittest.defaultTestLoader.loadTestsFromName(test_id))
        return outcome
    finally:
        kit_trace.end(outcome[1])


def read_pick(path: str) -> Optional[Tuple[List[str], List[str]]]:
    """(picked ids, known ids) from the kit's pick file, or None to run everything."""
    if not path:
        return None
    try:
        with open(path) as handle:
            found = json.load(handle)
        return [str(t) for t in found["run"]], [str(t) for t in found["known"]]
    except (OSError, ValueError, TypeError, KeyError):
        return None


def picked_only(tests: List[unittest.TestCase], pick: Tuple[List[str], List[str]]) -> List[unittest.TestCase]:
    run, known = set(pick[0]), set(pick[1])
    return [t for t in tests if t.id() in run or t.id() not in known]


def run_suite(test_id: str, suite: unittest.TestSuite) -> Tuple[str, str, float, str]:
    started = time.time()
    result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0, buffer=True).run(suite)
    seconds = time.time() - started
    if result.errors:
        return test_id, "error", seconds, "\n".join(text for _, text in result.errors + result.failures)
    if result.failures or result.unexpectedSuccesses:
        return test_id, "fail", seconds, "\n".join(text for _, text in result.failures) or "unexpected success"
    if result.skipped and not result.testsRun - len(result.skipped):
        return test_id, "skip", seconds, result.skipped[0][1]
    return test_id, "ok", seconds, ""


def run_all(folder: str, ids: List[str], workers: int, times_file: str) -> Tuple[List[Tuple[str, str, float, str]], float]:
    times = load_times(times_file)
    started = time.time()
    outcomes = []
    with concurrent.futures.ProcessPoolExecutor(workers, initializer=start_worker, initargs=(folder,)) as pool:
        futures = {pool.submit(run_one, test_id): test_id for test_id in longest_first(ids, times)}
        for future in concurrent.futures.as_completed(futures):
            try:
                outcomes.append(future.result())
            except Exception as exc:
                outcomes.append((futures[future], "error", 0.0, "the worker running it died: %r" % exc))
    times = {test_id: seconds for test_id, outcome, seconds, _ in outcomes if outcome != "error" or seconds}
    save_times(times_file, dict(load_times(times_file), **times))
    return outcomes, time.time() - started


def report(outcomes: List[Tuple[str, str, float, str]], seconds: float, workers: int) -> Tuple[str, bool]:
    bad = sorted((o for o in outcomes if o[1] in ("fail", "error")), key=lambda o: o[0])
    lines = []
    for test_id, outcome, _, text in bad:
        lines += ["=" * 70, "%s: %s" % (outcome.upper(), test_id), "-" * 70, text.rstrip()]
    counts = {name: sum(1 for o in outcomes if o[1] == name) for name in ("fail", "error", "skip")}
    verdict = "FAILED (failures=%d, errors=%d, skipped=%d)" % (counts["fail"], counts["error"], counts["skip"]) if bad else \
        "OK (skipped=%d)" % counts["skip"]
    lines.append("Ran %d tests in %.1fs with %d workers: %s" % (len(outcomes), seconds, workers, verdict))
    return "\n".join(lines), not bad


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="Run the tests in parallel")
    parser.add_argument("--workers", type=int, default=0, help="worker processes (default: KIT_CPUS, else one per core)")
    parser.add_argument("--folder", default=HERE, help=argparse.SUPPRESS)
    parser.add_argument("--times-file", default=TIMES_FILE, help=argparse.SUPPRESS)
    parser.add_argument("filters", nargs="*", help="only test ids containing one of these")
    args = parser.parse_args(argv)
    folder = os.path.abspath(args.folder)
    start_worker(folder)
    tests = [t for t in discover(folder) if not args.filters or any(f in t.id() for f in args.filters)]
    pick = read_pick(os.environ.get("KIT_PICK_FILE", ""))
    if pick is not None:
        found = len(tests)
        tests = picked_only(tests, pick)
        print("picked %d of %d tests (kit check)" % (len(tests), found))
        if not tests:
            print("Ran 0 tests: OK")
            return 0
    if not tests:
        print("no tests found in %s" % folder)
        return 1
    broken = [run_suite(t.id(), unittest.TestSuite([t])) for t in tests if t.id().startswith(FAILED_IMPORT)]
    workers = worker_count(args.workers)
    outcomes, seconds = run_all(folder, [t.id() for t in tests if not t.id().startswith(FAILED_IMPORT)], workers, args.times_file)
    text, ok = report(outcomes + broken, seconds, workers)
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
