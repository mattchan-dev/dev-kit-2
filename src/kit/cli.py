"""Command line. Every command is defined once here; `kit --help` and `kit <command> --help` are generated from it.

A command's definition holds its one-line summary, an example that runs, and its options. The kit's own tests fail
when a command has no summary or example, or its example does not parse.
"""
import argparse
import json
import os
import sys
from typing import Callable, Dict, List, Optional

from kit import VERSION, errors, friendly

COMMANDS: Dict[str, "Command"] = {}


class Command:
    def __init__(self, name: str, summary: str, example: str, options: List[tuple], handler: Callable, runnable_example: bool,
                 details: str = ""):
        self.details = details
        self.name = name
        self.summary = summary
        self.example = example
        self.options = options
        self.handler = handler
        self.runnable_example = runnable_example

    def parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(prog="kit " + self.name, description=self.summary,
                                         epilog=(self.details.strip() + "\n\n" if self.details else "") + "Example:\n  " + self.example, formatter_class=argparse.RawDescriptionHelpFormatter)
        for flags, kwargs in self.options:
            parser.add_argument(*flags, **kwargs)
        return parser


def command(name: str, summary: str, example: str, options: Optional[List[tuple]] = None, runnable_example: bool = True,
            details: str = ""):
    def register(handler: Callable) -> Callable:
        COMMANDS[name] = Command(name, summary, example, options or [], handler, runnable_example, details)
        return handler
    return register


def opt(*flags: str, **kwargs) -> tuple:
    return flags, kwargs


def top_help() -> str:
    width = max(len(n) for n in COMMANDS)
    lines = ["kit %s: one gate between coding agents and main." % VERSION, "", "Commands:"]
    lines += ["  kit %-*s  %s" % (width, name, cmd.summary) for name, cmd in sorted(COMMANDS.items())]
    lines += ["", "`kit <command> --help` shows its options and an example."]
    return "\n".join(lines)


def find(argv: List[str]) -> tuple:
    for size in (2, 1):
        name = " ".join(argv[:size])
        if len(argv) >= size and name in COMMANDS:
            return COMMANDS[name], argv[size:]
    return None, argv


def main(argv: List[str]) -> int:
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(line_buffering=True)
    from kit import commands  # registers the commands
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(top_help())
        return 0
    if argv[0] in ("--version", "version"):
        print(VERSION)
        return 0
    try:
        os.getcwd()
    except OSError:  # the shell's folder is private to another user (`sudo -u kit-gatekeeper` from inside /Users/<you>) or gone
        os.chdir("/")
    cmd, rest = find(argv)
    if cmd is None:
        print("kit: unknown command `%s`. `kit --help` lists the commands." % " ".join(argv[:2]), file=sys.stderr)
        return 2
    args = cmd.parser().parse_args(rest)
    try:
        result = cmd.handler(args)
        return int(result or 0)
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:  # the reader went away (`kit stats | head`): not a failure
        quiet_stdout()
        return 0
    except Exception as exc:  # one plain line and the command to run; a kit bug also leaves its trace (friendly.report)
        if os.environ.get("KIT_DEBUG"):
            raise
        return friendly.report(exc, cmd.name, list(argv))


def quiet_stdout() -> None:
    """Point stdout at /dev/null so Python's exit flush cannot raise BrokenPipeError again."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
    except (OSError, ValueError, AttributeError):
        pass
