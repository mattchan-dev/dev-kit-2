# tests

covers: tests/
fingerprint: tests/=db54eeef470bc52a5d3dbd900375a74366765a7a

`python3 -m unittest discover -s tests`. `harness.py` builds a sandbox per test: a fake GitHub (bare repos with a pre-receive hook that plays the ruleset and write access), the Owner's and the Agent's clones, and one or two Runner host configs with their own signing keys. `test_gate.py` holds release 1's "done when" tests, `test_hosts.py` the two-host switch, `test_help.py` the help-text rule, `test_install.py` installing on an existing repo, `test_rules.py` small rule cases, `test_proofs.py` release 2's "done when" (planted bug in a required feature) and the proof rules, `test_layout.py` the ported layout cases, `test_hostsetup.py` host setup, `test_app.py` the App manifest flow against a fake GitHub, `test_doors_review.py` release 3's "done when" (doors, authoring-session review rejected, reviewer logins out of the runner's reach) and the review rules.
