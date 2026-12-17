# Dashboard: answer at once while slow host checks refresh in the background

Asked by the Owner on Dec 17, 2026.

## Goal

The first `/status.json` after the dashboard starts waits for the host health checks. `xcrun simctl list devices booted -j` can take up to its 10 s timeout when CoreSimulatorService is cold (a fresh CI Mac, a user with no GUI session), so the page and the live dashboard test hang for 10 s. That timed out GitHub's `tests-macos` job on Dec 17, 2026 on PR #9 and five other branches.

## Change

- `dashboard.latest_health()` returns the last host health at once and starts one background thread to refresh it when the last check is over 15 s old. Only one check runs at a time. The existing timeouts (simctl 10 s, sysctl 5 s) stay.
- Until the first check finishes, the Host health card says "checking…" and still shows the Runner hosts.
- Queues, logs, repos and the hosts registry are unchanged (all fast local reads).

## Out of scope

Raising the live test's 10 s timeout. Other slow lookups (none measured: on the Mac health took 0.14 s and everything else in a snapshot 3 ms or less).

## Done when

`tests/test_dashboard.py`: with a fake `xcrun` that sleeps 20 s, `/status.json` answers in under 1 s and the Host health card says checking (on the old code it took 10 s); a slow health lookup returns at once, runs once, and its result shows up when it finishes; the card says checking only while health is unknown.
