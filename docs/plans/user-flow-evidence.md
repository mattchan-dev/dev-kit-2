# Prove the changed user flow

A command that exits successfully can leave only a test count. The PR then claims a feature works even when nobody used it. Keep the command result and the evidence decision separate.

- Drive the changed flow through its real interface. Record the action, result, external doubles and any downstream effect. For a UI keep a screenshot or video from the run. For calls check the receiving end, including a positive control for silence. Use synthetic inputs only.
- Each feature writes journey.txt in its own evidence folder. Start with UI, CLI or API, then the action and observed result on separate lines. Keep text output for commands and requests. The reviewer checks the interaction against the actual change. File checks cannot establish that a test used the right interface or that a recording is genuine.
- Judge only files kept by the safe copier. Require a matching run and media in the same folder for UI. Repeat this check at publication. A dropped, missing or stale file must never earn the mark. Preserve checks and proof selection, including property and model rows. Existing scripts can still run. Until they supply this evidence, their command result stands and missing feature evidence needs Owner sign-off.
- Exercise both publication paths, including a new row on an agent branch. Demonstrate the difference with the real kit CLI in a disposable project and inspect the posted PR.
