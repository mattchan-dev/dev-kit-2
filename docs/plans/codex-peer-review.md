# Codex peer review

Use Kit’s existing reviewer runner and JSON parser to replace the single configured reviewer. Keep reviews advisory and run them as the separate reviewer OS user.

The repository proof exercises the exact configured command with a stand-in Codex CLI. It checks the shell arguments, the packet-only permission settings, and the session and verdict that Kit parses. Keeping this check deterministic lets the Runner and nightly runs use it without model credentials.

The live ThinkPad test separately ran the real Codex CLI as the isolated reviewer. It found a fresh session, read a disposable packet, produced a parseable verdict, and denied reads outside the packet and writes inside it. [Live Runner output](https://github.com/mattchan-dev/dev-kit-2/pull/80#issuecomment-8005417484)
