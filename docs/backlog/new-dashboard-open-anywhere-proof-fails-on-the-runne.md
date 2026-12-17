# dashboard open anywhere proof fails on the Runner's evidence host

status: open
added: 2026-12-17
kind: problem
guard: none yet

The step '--remote opens the ThinkPad dashboard through a tunnel on the Mac' fails in the Runner's evidence on #23, #34, #37 and #38 (it saw only 'Started a tunnel to tester@thinkpad...'), and passes in local kit test-drive. Find why the URL line or the sudo prompt is missing there.
