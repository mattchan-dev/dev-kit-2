# Dashboard: side-by-side Open PRs and Logs

Asked by the Owner on Dec 11, 2026.

## Goal

The Open PRs table and the logs are what the Owner watches. Today the logs sit below everything in a box capped at half the screen and show only 40 lines, and `kit dashboard` behaviour around the browser is not obvious.

## Change

- Top strip: Express, Standard, Heavy and Host health cards in one row of four (two on medium screens, one on phones). On wide screens each card is capped at 28% of the screen height and scrolls inside.
- Below: Repos and open PRs on the left, Logs on the right, split by a draggable divider. Default 60% / 40%, limits 30% to 75%. The choice is kept in the browser's local storage; double-click (or Enter on the focused divider) resets to 60%. Arrow keys move it by 2%.
- Wide screens (960 px and up) lock the page to the window height, so both panes reach the bottom edge and scroll on their own. Narrow screens hide the divider and stack the panes; Repos and open PRs is capped at 60% of the screen height there and scrolls inside.
- Logs show the last 150 lines (was 40); up to 32 KB of each log file is read.
- Feature proof: `tests/proofs/dashboard_split.py` drives the dashboard in headless Chrome and saves screenshots. It needs Chrome on the machine that runs it (every Runner host) and passes `--no-sandbox` when it runs as root. It adds one `feature` row to `kit-settings`, an Owner-only file, so the PR needs the Owner's yes on that row.
- `kit dashboard` opens the browser, serving the dashboard first if nothing is running. New `--no-open` prints the address instead (scripts, tests). The background service keeps `--serve`.

## Out of scope

Poll-error surfacing and the auto-merge nudge on the dashboard belong to the separate polish work.

## Done when

`tests/test_dashboard.py`: the strip holds the four cards before the panes, the splitter sits between Open PRs and Logs with the 30/60/75 values, the 960 px rules exist, a 400-line log shows its last 150 lines, and `kit dashboard --no-open` prints the address both when it starts the server and when one is already running, `--no-open` never starts a browser (a fake browser leaves no marker), and a 1 MB log is tailed by reading no more than its last 32 KB.
