# tests

covers: tests/
fingerprint: tests/=13a5c7857978a0cb35cebcd534551c10892e53bb

`python3 -m unittest discover -s tests`. `harness.py` builds a sandbox per test: a fake GitHub (bare repos with a pre-receive hook that plays the ruleset and write access), the Owner's and the Agent's clones, and one or two Runner host configs with their own signing keys. `test_gate.py` holds release 1's "done when" tests, `test_hosts.py` the two-host switch, `test_help.py` the help-text rule, `test_install.py` installing on an existing repo, `test_rules.py` small rule cases, `test_proofs.py` release 2's "done when" (planted bug in a required feature) and the proof rules, `test_layout.py` the ported layout cases, `test_hostsetup.py` host setup, `test_app.py` the App manifest flow against a fake GitHub, `test_doors_review.py` release 3's "done when" (doors, authoring-session review rejected, hung reviewer, skip agreement) and `test_review_hardening.py` its unit cases (yes rules, verdict parser, trust, process-group timeout, both-way host check, Agent token, /tmp drop folders, launchd log path).
