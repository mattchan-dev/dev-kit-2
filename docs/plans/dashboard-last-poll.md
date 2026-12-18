# Plan: the dashboard shows when the Runner last polled

## Why

The Owner asked (project thread, 2026-12-17) how to see whether the Runner is running and what it is doing. The dashboard showed queues, host health and open PRs, but nothing said when the Runner last polled, so a stopped poll job looked the same as a quiet repo.

## What changes

- The host card's "Runner hosts" section gets one line from the newest poll of any repo: "Runner <host> last polled 40s ago", green while fresh, red after five poll intervals (`5 * POLL_EVERY_S`, 10 minutes) with the commands to run on that host.
- A warning when the last poll came from a host other than the active one (after a switch), and when a repo's poll time is more than a minute ahead of this machine's clock (that repo does not count as fresh, and does not hide the others).
- Each repo row shows its own "polled N ago", red when stale.
- The data is what the Runner already publishes on every poll: `updated` (epoch seconds) and `last_poll.host` in `refs/kit/status:status.json`. The dashboard reads that ref from the host's own state clone, cached for 5 seconds, so the age is off by at most that much on the Runner host. A dashboard on another machine sees the ref only as fresh as that machine's last fetch of it, so its age can read high; open the Runner host's dashboard (`kit dashboard --remote`) to judge liveness. A poll time that is missing or not a finite number counts as none.

## Not in this change

A `feature` row for it: this small view change was kept to the plan's scope; a later change could add a proof that serves the dashboard against a sandbox status and screenshot both states, like `dashboard split layout`.

## Done when

`tests/test_dashboard.py`: fresh, stale at the boundary, none, malformed and non-finite times, clock ahead, wrong active host, newest of several repos, generated poll times green only when fresh, and the status a real sandbox poll publishes.
