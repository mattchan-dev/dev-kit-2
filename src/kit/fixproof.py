"""Fix proof for "Every correction becomes a check", from a `fix-proof` row on main:

    fix-proof  tests  run="cd tests && python3 -m unittest $(basename {file} .py)"  files=tests/test_*.py

The Runner takes the PR's changed or added test files (the ones files= matches), puts them on main's code, and runs
each one there and on the PR, as the runner user in the heavy queue. `{file}` is the test file's path from the repo
root. A test file that fails on main and passes on the PR proves the fix is covered; a small change to an existing
test counts the same as a new one; "fails on main" includes a test that cannot run there (a missing name it imports).
Changed helper files under the test folders go on main with them; a glob with a wildcard in its folder part
(src/**/*.test.ts) names tests that live beside the code, so only the matching files go. No test file changed and no
other code changed: the mark says "not used"; other code changed without a test that fails on main first: the mark is
a skip for the Owner.
"""
import os
import shlex
import shutil
import tempfile
from typing import Any, Callable, Dict, List, Optional, Tuple

from kit import gitutil, rules
from kit.settings import Row, Settings

ROW = "fix-proof"


def row_of(settings: Settings) -> Optional[Row]:
    rows = settings.of(ROW)
    return rows[0] if rows else None


def test_files(row: Row, changed: List[str], exists: Callable[[str], bool]) -> List[str]:
    return sorted(p for p in changed if rules.in_any(p, row.list_opt("files")) and exists(p))


def test_folders(row: Row) -> List[str]:
    """The folder of each files= glob whose folder part has no wildcard (tests/ for tests/test_*.py, src/kit/tests/ for
    src/kit/tests/test_*.py): helpers there go on main with the tests. src/**/*.test.ts gives none, because its tests
    live beside the product code."""
    folders = set()
    for glob in row.list_opt("files"):
        folder = glob.rpartition("/")[0]
        if folder and not any(c in folder for c in "*?["):
            folders.add(folder + "/")
    return sorted(folders)


def overlay_files(row: Row, changed: List[str], exists: Callable[[str], bool]) -> List[str]:
    """The test files plus every changed file under the test folders (helpers, fixtures), so a new test that imports a
    new helper fails on main for the fix it proves, not for a missing import."""
    folders = tuple(test_folders(row))
    return sorted(p for p in changed if exists(p) and (rules.in_any(p, row.list_opt("files")) or (folders and p.startswith(folders))))


def command(row: Row, path: str) -> str:
    return row.opts.get("run", "").replace("{file}", shlex.quote(path))


def settings_problems(settings: Settings) -> List[str]:
    problems = []
    for row in settings.of(ROW):
        if "{file}" not in row.opts.get("run", ""):
            problems.append("%s: fix-proof needs run=\"...{file}...\": the command that runs one test file" % row.where())
        if not row.list_opt("files"):
            problems.append("%s: fix-proof needs files=<globs> naming the test files, e.g. files=tests/test_*.py" % row.where())
    return problems


def overlay_commit(git_dir: str, base: str, head: str, files: List[str]) -> Tuple[str, str]:
    """(commit, tree): main's tree with the PR's versions of these test files on top. Nothing is pushed."""
    folder = tempfile.mkdtemp(prefix="kit-fix-proof-")
    env = {"GIT_INDEX_FILE": os.path.join(folder, "index")}
    try:
        gitutil.run(["read-tree", base], cwd=git_dir, env=env)
        for path in files:
            mode, _, blob = gitutil.out(["ls-tree", head, "--", path], cwd=git_dir).split("\t")[0].split()
            gitutil.run(["update-index", "--add", "--cacheinfo", "%s,%s,%s" % (mode, blob, path)], cwd=git_dir, env=env)
        tree = gitutil.out(["write-tree"], cwd=git_dir, env=env)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    commit = gitutil.out(["commit-tree", tree, "-p", base, "-m", "fix proof: the PR's test files on main"], cwd=git_dir,
                         env={"GIT_AUTHOR_NAME": "kit-gatekeeper", "GIT_AUTHOR_EMAIL": "kit-gatekeeper@localhost",
                              "GIT_COMMITTER_NAME": "kit-gatekeeper", "GIT_COMMITTER_EMAIL": "kit-gatekeeper@localhost"})
    return commit, tree


def failed(error: str) -> Dict[str, Any]:
    """The proof could not run (git or queue trouble): the mark becomes a skip with this reason; the certificate stands."""
    return {"files": [], "runs": [], "proven": [], "error": error[:300]}


def result(files: List[str], on_main: Dict[str, int], on_pr: Dict[str, int]) -> Dict[str, Any]:
    runs = [{"file": f, "main": on_main.get(f), "pr": on_pr.get(f)} for f in files]
    return {"files": files, "runs": runs, "proven": [r["file"] for r in runs if r["main"] != 0 and r["pr"] == 0]}
