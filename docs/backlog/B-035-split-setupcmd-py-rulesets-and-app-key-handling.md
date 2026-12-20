# Split setupcmd.py: rulesets and App key handling in their own modules

status: open
added: 2026-12-20

setupcmd.py covers status, the guided flow, agent setup, rulesets, App key handling and host join (1,027 lines, nine commands, as PR #67 left it). Move kit github protect (rulesets) and kit app add-key into their own modules, and replace the gh._call uses with public GitHub client methods. Keep a module named kit/setupcmd.py: launcher.has_setup tells a kit with `kit setup` apart by that file in the zip, so renaming it means changing that check in the same PR. Raised in PR #67's review; deferred there several times, so it is the next setup PR.
