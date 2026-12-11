# tests

covers: tests/
fingerprint: tests/=736bdebcca60eaf0491745755308a92f1f955a5e

`python3 -m unittest discover -s tests`. `harness.py` builds a sandbox per test: a fake GitHub (bare repos with a pre-receive hook that plays the ruleset and write access), the Owner's and the Agent's clones, and one or two Runner host configs with their own signing keys. `test_gate.py` holds release 1's "done when" tests, `test_hosts.py` the two-host switch, `test_help.py` the help-text rule, `test_install.py` installing on an existing repo, `test_rules.py` small rule cases.
