# Plan: Runner hosts use a new kit release on their own

## Why

After release-5 was pinned (#36), the Owner had to install it on the ThinkPad by hand and asked for it to happen on its own (project thread, 2026-12-17; the Owner picked "install new kit on hosts" and said ok to this plan). Only `kit runner poll` handed over to the kit `kit.lock` pins; the nightly run, the sweep, the audit, the maintenance bots, the release run and the dashboard service ran whatever kit was installed at `/usr/local/lib/kit/kit.pyz`.

## What changes

1. One helper, `runner.run_pinned`, gives every scheduled job the poll's hand-over: `kit runner nightly`, `release-run`, `maintenance`, `sweep` and `kit audit` read `kit.lock` on main, check `kit.pyz` against its checksum, and when it is not the running kit, run the same command for that repo with the pinned kit (from the host's judges cache). A checksum mismatch refuses, as the poll does. Each job prints which kit ran it (`org/app: kit release-5`).
2. The dashboard service (`kit dashboard --serve`) starts in the pinned kit and checks the pin every minute; when main pins another kit it stops, and the service manager (launchd KeepAlive, systemd Restart=always) starts the launcher again, which hands over to the new pin. The page header and `/status.json` show the kit version.
3. No job ever writes `/usr/local/lib/kit/kit.pyz`: it is root-owned and an admin runs it with sudo, so a job that could replace it could get root. It stays a launcher.
4. `kit host check` warns (does not fail) when the launcher is not the pinned kit, and prints the download, checksum and `sudo install` line.
5. A lower release in `kit.lock` is followed the same way.

## Limits

A pinned kit older than this change has no pin check of its own: the dashboard it serves moves on at its next restart, not at the next pin change. Jobs are unaffected, since each starts from the launcher.

## Done when

`tests/test_pinned_kit.py`: main pins a new release and the nightly, release run, maintenance, sweep and audit run with it with no install; a downgrade is followed; a `kit.pyz` whose checksum does not match `kit.lock` makes every job refuse; the dashboard service stops when the pin changes and the restarted launcher serves the new version; `host check`'s warning and its install line.
