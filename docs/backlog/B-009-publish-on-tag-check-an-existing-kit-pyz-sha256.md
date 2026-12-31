# Publish on tag: check an existing kit.pyz.sha256 on a rerun

status: done
done: 2026-12-31
added: 2026-12-18

When a rerun finds the same kit.pyz already published, scripts/publish_release.py never reads an existing kit.pyz.sha256, so a wrong checksum file on the release stays unnoticed. Download it and refuse (or report) when it does not name the published kit.pyz's sha256. From PR 53 review note 10d4da33.
