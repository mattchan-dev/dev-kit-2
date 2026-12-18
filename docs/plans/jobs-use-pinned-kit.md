# Plan: Runner hosts use a new kit release on their own

## Why

After release-5 was pinned (#36), the Owner had to install it on the ThinkPad by hand and asked for it to happen on its own (project thread, 2026-12-17; the Owner picked "install new kit on hosts" and said ok to this plan). Only `kit runner poll` handed over to the kit `kit.lock` pins; the nightly run, the sweep, the audit, the maintenance bots, the release run and the dashboard service ran whatever kit was installed at `/usr/local/lib/kit/kit.pyz`.

## What changes

1. One helper, `runner.run_pinned`, gives the scheduled jobs the poll's hand-over: `kit runner nightly`, `release-run` and `maintenance` read `kit.lock` on main, check `kit.pyz` against its checksum, and when it is not the running kit, run the same command for that repo (its command line is rebuilt from the job's parsed arguments and its own option table, `cli.argv_of`, so a new option is carried with no extra code) with the pinned kit (from the host's judges cache). As with the poll, the pinned kit finds its own checksum pinned and runs the job itself; since #40 a kit that was handed over to also never hands over again (one hand-over at most). A checksum mismatch refuses, as the poll does. Each job prints which kit ran it (`org/app: kit release-5`).  The sweep and `kit audit` are the exceptions. They are security controls: the audit reports who can write to every repo, and the sweep is the backstop for commits that reached main without the gate, so both always run with the installed launcher. An uncertified commit could carry a matching `kit.pyz`/`kit.lock` pair; following it would let that commit choose the code that judges it, and a broken pair would turn the sweep off. The sweep does use the same per-repo loop (without the hand-over), so a repo that fails never stops the rest, and it now exits 1 when any repo fails (it used to exit 0 always).
2. The dashboard service (`kit dashboard --serve`, run as the gatekeeper user like every job, so no new user runs code from main) starts in the pinned kit and checks the pin every minute. When main pins another kit it exits with code 75, and the service manager (launchd KeepAlive, systemd Restart=always; a non-zero exit also satisfies an on-failure rule) starts the launcher again, which hands over to the new pin. It follows the first host repo whose pinned kit can be run; jobs follow each repo's own. A pinned kit that fails its checksum, or cannot be cached or started, is not run: the read-only dashboard keeps serving with its own kit and logs why, so it never crash-loops: its pin check compares with the pin it saw at start, not with the kit it runs, so a failed hand-over does not restart it every minute. The page header and `/status.json` show the kit version.
3. No job ever writes `/usr/local/lib/kit/kit.pyz`: it is root-owned and an admin runs it with sudo, so a job that could replace it could get root. It stays a launcher.
4. `kit host check` warns (does not fail) for each repo whose pinned kit is not the launcher, and prints the line an admin runs: download into a fresh `mktemp -d` folder (no other user can swap the file between the check and the install), check the checksum, `sudo install` beside the launcher, check that copy, then move it over the launcher (a failed check never leaves a bad launcher). Values from `kit.lock` are quoted, the version must be a plain name and the checksum 64 hex digits (else no install line), and every operand follows `--` or is a URL, so no value from main can become an option of the admin's `gh`, `curl` or `cp`. The warning says the sweep and the audit still run the old launcher, and that main chose the new kit and this check did not review it. When repos pin different kits (a repo that pins the launcher's own kit included), or what a repo pins cannot be read or has not been polled yet, it prints no install line, since the launcher runs the sweep and the audit for all of them. (Code: `kit/launcher.py`.)
5. A lower release in `kit.lock` is followed the same way.

## Limits

A repo whose `kit.lock` has no checksum, or whose pinned `kit.pyz` is neither on main nor in the host's release cache, now fails every scheduled job, not only the poll. A standby host hands over before it reports that it is standby, so the pinned kit decides.

A handed-over job fetches the repo twice (the launcher to read the pin, then the pinned kit); a fetch per repo per job.

The checksum in `kit.lock` proves the file is the one main pins, not who made it: whoever can merge to main chooses the kit every job but the sweep and the audit runs as the gatekeeper user. That was already true of the poll; this extends it to the other jobs and the dashboard service. A commit that bypassed the gate could do the same until the sweep reverted it; the follow-up (docs/plans/follow-certified-pin.md) makes hosts follow only a commit the gate let through. The host-wide dashboard follows one repo's pin (the first it can run), so that repo decides the dashboard's code for every repo on the host.

A pinned kit older than this change has no pin check of its own: the dashboard it serves moves on at its next restart, not at the next pin change. Jobs are unaffected, since each starts from the launcher (tested with release-5 as the pinned kit). Run from source (`python3 -m kit`), a job always hands over, as the poll does, since there is no running kit.pyz to compare.

A pinned kit that exits right after the dashboard hands over to it (a crash, or an option it does not know) would make the service manager restart the launcher, which hands over again. The dashboard records each hand-over; starting again within two minutes for the same pin, it serves with the launcher's kit until the pin changes. A restart after that window, deliberate or not, hands over again.

A job's command line is rebuilt from the launcher's parser. An option a rolled-back older kit does not know makes that repo's job fail with the parser's error; default options are not passed on, so only a job run with a non-default option is affected.

`kit host check` run by an admin may not be able to read the gatekeeper's state clones (permissions, or git's refusal of a clone another user owns); it then says so and asks for the check to be run as the gatekeeper user.

The sweep reads `kit-settings` at main's tip before it runs, as it did before this change, so a commit past the gate that breaks `kit-settings` can still stop the sweep for that repo (filed in the backlog as "sweep stops for a repo when a commit past the gate breaks kit-settings").

## Not done: one hand-over in the CLI dispatch

The review suggested handing over once at entry for commands marked as scheduled. A job loops over repos that can pin different kits, and needs each repo fetched first, so the hand-over stays per repo. Forgetting it is caught instead: the test runs every job in `hostsetup.JOBS` (plus the release run) and fails if one does not hand over.

## Done when

`tests/test_pinned_kit.py`: main pins a new release and the nightly, release run and maintenance run with it with no install; the sweep and the audit stay on the launcher with a new pin and with a broken one; a downgrade is followed; a `kit.pyz` whose checksum does not match `kit.lock` makes every job refuse; the dashboard service stops when the pin changes and the restarted launcher serves the new version; `host check`'s warning and its install line.
