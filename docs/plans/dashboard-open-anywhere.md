# Dashboard: open it from anywhere

Asked by the Owner on Dec 17, 2026.

## Goal

When the background service owns the dashboard, `kit dashboard` only printed a `sudo cat` hint, and opening the ThinkPad's dashboard from the Mac took several manual steps. The Owner wants one command for each case and the address always on screen.

## Change

- Sudo fallback: when no bookmark is readable, kit runs `sudo -u <gatekeeper> cat <service bookmark>` itself (sudo may ask for a password), checks the token against the running dashboard, and carries on. If sudo fails, the old hint is printed.
- `kit dashboard` always prints the full address with its token on its own line, also when the browser opened.
- `kit dashboard --print-url` prints only the address to stdout (no browser); errors go to stderr with a nonzero exit.
- `kit dashboard --remote <ssh target>` (run on the Mac) runs `kit dashboard --print-url` on the remote over `ssh -t`, so sudo can prompt there. It starts a background tunnel `ssh -f -N -L <local>:127.0.0.1:<remote port>`, local port 8766 by default (`--local-port`), reuses a tunnel already on that port, then prints and opens the local address. `--remote-kit` names the remote kit command; when `kit` is not found there, `python3 /usr/local/lib/kit/kit.pyz` is tried.
- `--remote --via-tailscale` skips the tunnel and builds `https://<host>.<tailnet>/?token=...` from `tailscale status --json` on the remote (or `--tailscale-host`). When `tailscale serve` does not forward the port, it says to run `tailscale serve --bg <port>` there.
- README lists the commands.

## Out of scope

Setting up `tailscale serve` or ssh keys for the Owner. Closing tunnels (kit prints the `pkill` line).

## Done when

`tests/test_dashboard_remote.py` passes with fake sudo, ssh, tailscale and browser, and fails when any of the five parts is removed. The `dashboard open anywhere` feature proof shows the terminal transcript and a screenshot of the dashboard opened through the tunnel.
