"""Every command has help generated from its own definition, and its example runs (or at least parses)."""
import os
import shlex
import subprocess
import sys
import unittest

from harness import Sandbox

from kit import cli, commands  # noqa: F401


def help_problems(registry) -> list:
    problems = []
    for name, cmd in registry.items():
        if not cmd.summary.strip():
            problems.append("%s has no help text" % name)
        if not cmd.example.startswith("kit " + name):
            problems.append("%s has no example starting with `kit %s`" % (name, name))
            continue
        try:
            cmd.parser().parse_args(shlex.split(cmd.example)[2 + name.count(" "):])
        except SystemExit:
            problems.append("%s: its example does not parse" % name)
    return problems


class HelpTest(unittest.TestCase):
    def test_every_command_has_help_and_a_parsing_example(self):
        self.assertEqual(help_problems(cli.COMMANDS), [])

    def test_a_command_without_help_text_fails_the_check(self):
        broken = dict(cli.COMMANDS)
        broken["mystery"] = cli.Command("mystery", "", "", [], lambda a: 0, True)
        self.assertIn("mystery has no help text", help_problems(broken))

    def test_runnable_examples_run_in_a_sandbox(self):
        sb = Sandbox()
        try:
            sb.branch("examples")
            failures = []
            for name, cmd in sorted(cli.COMMANDS.items()):
                if not cmd.runnable_example:
                    continue
                argv = shlex.split(cmd.example)[1:]
                proc = sb.kit_run(argv, sb.agent, "agent", check=False)
                if proc.returncode != 0:
                    failures.append("%s: %s %s" % (cmd.example, proc.stdout[-300:], proc.stderr[-300:]))
            self.assertEqual(failures, [])
        finally:
            sb.cleanup()

    def test_top_help_lists_every_command(self):
        out = subprocess.run([sys.executable, "-m", "kit", "--help"], capture_output=True, text=True,
                             cwd=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")).stdout
        for name in cli.COMMANDS:
            self.assertIn("kit " + name, out)


if __name__ == "__main__":
    unittest.main()
