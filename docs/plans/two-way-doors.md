# Doors: rename the "ask-first" kind to "two-way"

Asked by the Owner on Dec 17, 2026.

## Goal

Door kinds read as a pair: one-way (cannot be undone) and two-way (can be undone). Today the second kind is called "ask-first", which hides that it is the reversible half and makes "doors" sound like one-way doors only.

## Change

- `kit-settings`: `door <name> two-way run="..."` is the new spelling. `ask-first` still parses as the same kind, so existing rows keep working, and `kit check` (settings) says "rename ask-first to two-way" for each such row without failing.
- The Owner's batch yes in the "kit: door requests" issue: `kit door yes two-way [until YYYY-MM-DD]`. `kit door yes ask-first ...` still counts, so a yes already given stays valid until it runs out. Neither ever opens a one-way door.
- A door may not be named `two-way`, `ask-first` or `one-way`, so a door's name never reads as a batch keyword.
- Request ids do not change (they never included the kind), so open requests and their yes comments carry over.
- Wording: request comments, `kit door --help`, error messages, the commented door examples in the kit-settings template, docs/setup/doors-and-review.md, docs/setup/automation.md, docs/STATUS.md and the glossary say two-way.
- Ships in the next kit release; projects on release-4 or earlier are judged by their own release and see no change.

## Out of scope

Adding door or reviewer rows to this repo's own kit-settings (a separate Owner decision). Removing the `ask-first` spelling; that can happen in a later release once no project uses it.

## Done when

tests/test_doors_review.py and tests/test_review_hardening.py pass with their doors rewritten as two-way, plus new cases: an `ask-first` row and a `kit door yes ask-first` comment still work; `kit door yes two-way` opens every two-way door and never a one-way door; a door named `two-way` is refused; the settings check names each `ask-first` row and passes.
