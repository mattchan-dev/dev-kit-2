# Follow one PR across reviewer restarts

Use the existing review results on the Gatekeeper host. Keep a brief record of checked cases, open findings and explicit resolutions with the revision and reason. Give each reviewer a separate packet. A new PR starts clean.

Use the smaller patch only after a completed review with the same reviewer configuration and target on the same line of development. Otherwise review the full change. Keep the ordinary checks, reviewer isolation and exact revision requirements. No new service, authorization path or cross-host state transfer.

Demonstrate this with the review loop proof and a fake PR. Raise two findings, close one, restart and check what each reviewer sees. Restore an interrupted publication without another reviewer call. Exercise missing state, changed targets and unrelated history. Author questions are a separate change.
