# Plan: `kit pr` posts the author's feature proof on the PR

Status: approved by the Owner on Dec 17 2026, including the new feature row.

## Problem

The standing rule is that every user-visible change carries its proof on the PR itself. Today only the Runner publishes evidence, and it runs the `feature` rows from main's `kit-settings`. A feature row that is new in a PR never runs there until it merges, so the PR shows no proof at all. On PR #9 the Agent filled the gap by hand: it pushed its `kit test-drive` folder to `refs/kit/evidence/pr-9` on its fork (commit d6c9b03) and posted a comment marked `kit:author-evidence`. That is too fiddly to repeat by hand, so `kit pr` should do it.

Proof is not always a browser check. A proof is whatever a `feature` row's script does to show the feature working like a user would: run a CLI command and keep its output, call an API and keep the response, drive a browser and keep screenshots, record a video, or draw a diagram. Nothing here is specific to browsers; `kit pr` publishes whatever the proof wrote to `KIT_EVIDENCE_DIR`.

## What changes

1. **`kit pr` publishes the author's evidence.** After it opens or updates the PR, and only when the author's last `kit test-drive` is fresh (same rule as today: clean tree, and only docs changed since), it:
   - copies the evidence through the same safe copier the Runner uses (`proofs.collect`: known file types only, no dotfiles or links, size caps, text scrubbed by the secret guard), limited to the folders of the proofs named in the test-drive summary;
   - writes it as one commit (author `kit-agent`) on `refs/kit/evidence/pr-<n>` and pushes that ref to `origin`, the Agent's fork, with the Agent's own push login;
   - posts or updates one comment marked `<!-- kit:author-evidence -->`, rendered by the same `proofs.render_evidence` the Runner uses, titled "Evidence (Agent's `kit test-drive` on <short sha>; advisory, the Runner's evidence comment is the one that counts)". Each proof shows its verdict and command, then its evidence by kind: pictures inline, Mermaid inline, video linked, and text (logs, command output, JSON, Markdown) as a short inline excerpt (last 20 lines) with a link to the full file. Today the renderer only links text, which hides the proof of a CLI or API feature behind a click; the excerpt fixes that for the Runner's comment too.
2. **Stale or missing test-drive.** If the summary is stale, `kit pr` pushes nothing and, if an author-evidence comment already exists, rewrites it to say it is stale and to run `kit test-drive` again, so old pictures never pass for current ones. With no summary at all it does nothing, as today.
3. **One shared step.** The ref-writing part of `runner.publish_evidence` moves into one function in `proofs.py` that both the Runner and `kit pr` call (who signs the commit, which remote, which marker). No second copy of the logic.
4. **Clean evidence folders.** `kit test-drive` empties each proof's own folder before it runs, so leftovers from an earlier run can't be published as if new.
5. **The preflight mark links the proof.** When the test-drive is fresh and every proof works, the "Feature proof with evidence" reason names the evidence commit, so the Owner can click through from the preflight list.
6. **Failures don't block the PR.** If the push or the comment fails, `kit pr` still finishes, prints why, and the PR body says the evidence was not published (same pattern as the Runner).

The Runner's own evidence comment (`kit:evidence`) is unchanged. Both comments stay: the author's is advisory, the Runner's counts once the feature row is on main.

## Done when (a test in `tests/`)

Using the file-backed fake GitHub and a local bare repo as the fork:
- after a passing `kit test-drive`, `kit pr` pushes `refs/kit/evidence/pr-<n>` to the fork and posts one `kit:author-evidence` comment whose links point at that commit on the fork;
- a text-only proof (a log and a JSON file, no pictures) shows its excerpt inline, and a picture proof shows inline;
- a second `kit pr` updates the same comment instead of adding another;
- after a code change without a new test-drive, `kit pr` pushes nothing and the comment says stale;
- a `.env` or symlink planted in the evidence folder is not published, and a token in a log is scrubbed;
- a failed push still opens the PR and says the evidence was not published.

## Proof for this PR (standing rule)

This changes what a user sees on a PR, so it gets its own proof:
- new `feature` row `kit pr posts evidence` with `tests/proofs/pr_evidence.py`, a plain CLI proof (no browser): it runs `kit test-drive` and `kit pr` against the fake GitHub and a bare fork, then saves the command output, the rendered comment and the pushed ref listing to `KIT_EVIDENCE_DIR` as text;
- the name goes in `docs/GLOSSARY.md`.

The PR then uses its own new code to post its own evidence. `kit-settings` is Owner-only, so this row needed the Owner's yes (given).

## Who does the work

After the Owner's yes, the Agent session on the Owner's machine does the whole job in its own clone: code, tests, `kit check`, `kit test-drive`, and `kit pr` with its own preflight marks. Cloud threads can't push.

## Overlap

PR #10 (one step for every kit-made PR) also edits `prcmd.py`. Whichever merges second rebases; the change here is a new step after the PR is opened, so the conflict should be small.

## Owner decisions

- Plan approved, and the `kit pr posts evidence` feature row in `kit-settings` approved (Dec 17 2026).
- Owner asked that proof stay generic, not only browser checks (folded in above).
- Defaults: post the author comment on every PR with a fresh test-drive (not only when the feature row is new in the PR); no opt-out flag for now.
