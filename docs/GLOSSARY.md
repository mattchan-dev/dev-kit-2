# Glossary

The users' own words for features, alphabetical. Feature proofs are named with these words.

- **dashboard split layout**: the dashboard shows Open PRs and Logs side by side with a divider you can drag (30% to 75%, double-click for 60%), remembers where you left it, and stacks the two on narrow screens.
- **release-door**: the Agent asks for the next release with `kit door release-tag`; after the Owner's yes, the Gatekeeper tags `main` as `release-N` (once per yes), and kit.pyz is published from that tag.
- **two-way door**: a door whose action can be undone; the Owner may say yes to all of them for a while (`kit door yes two-way`). Its old name was ask-first. A one-way door cannot be undone and needs a yes for every run.
