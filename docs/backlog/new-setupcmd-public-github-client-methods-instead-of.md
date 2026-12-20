# setupcmd: public GitHub client methods instead of gh._call

status: open
added: 2026-12-20

setupcmd calls the private RealGitHub._call for repo contents, forks, branch rules and rulesets (8 places). Add the few public methods to github.RealGitHub (and the fake) and use them. Raised in PR #67's review.
