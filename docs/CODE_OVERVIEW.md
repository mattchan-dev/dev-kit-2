# Code overview

Pointers to one file per code area in `docs/overview/`. Generated; edit the area files, not this one. The big-picture diagram is in the README.

In an area file, write one bullet per covered file, sorted by file name, with a blank line between bullets. Never edit its `fingerprint:` or `last-confirmed:` lines: run `kit overview confirm <area>` (it writes a note in `docs/overview.d/`) and the Runner writes those lines at merge.

- [scripts](overview/scripts.md): scripts/
- [src](overview/src.md): src/
- [tests](overview/tests.md): tests/
