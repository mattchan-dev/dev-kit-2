# tests

covers: tests/
fingerprint: tests/=00ba2cafde8daa6cb2bef9505ea4fd930c6cf069

`python3 -m unittest discover -s tests`. `harness.py` builds a sandbox per test: a fake GitHub (bare repos with a pre-receive hook that plays the ruleset and write access), the Owner's and the Agent's clones, and one or two Runner host configs with their own signing keys. `test_gate.py` holds release 1's "done when" tests, `test_hosts.py` the two-host switch, `test_help.py` the help-text rule, `test_install.py` installing on an existing repo, `test_rules.py` small rule cases, `test_proofs.py` release 2's "done when" (planted bug in a required feature) and the proof rules, `test_layout.py` the ported layout cases, `test_hostsetup.py` host setup.
