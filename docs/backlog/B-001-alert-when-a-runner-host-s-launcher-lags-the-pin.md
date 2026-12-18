# Alert when a Runner host's launcher lags the pinned kit

status: open
added: 2026-12-18

Until an admin installs the release kit host check names, the sweep and the audit (the two security controls) run an older kit than every other job. kit host check is the only place that says so. A dashboard banner or a To fix line on the next pin PR would make it visible without running host check. Raised in review of #38.
