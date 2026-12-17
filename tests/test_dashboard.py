"""The dashboard page: dark cards for each queue, the host, the repos and the logs; live polling of /status.json."""
import io
import json
import os
import random
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

import harness

from kit import dashboard

SRC = os.path.join(harness.ROOT, "src")
DATA = {"time": 1.0, "queues": {"express": {"slots": 15, "holders": [], "waiters": []},
                                 "standard": {"slots": 3, "holders": [{"command": "sh run.sh", "by": "kit-runner", "seconds": 7}],
                                              "waiters": [{"command": "make <b>x</b>", "by": "pr 3", "seconds": 2}]},
                                 "heavy": {"slots": 1, "holders": [], "waiters": []}},
        "logs": [{"name": "queue-a.log", "tail": "line <one>"}, {"name": "queue-b.log", "tail": "two"}],
        "health": {"load": [3.2, 1.0, 0.5], "cpus": 2, "swap": {"used": 2048, "total": 4096}, "simulators": ["iPhone 17"]},
        "hosts": {"active": "mac", "state": "active", "hosts": {"mac": {}, "wsl": {}}},
        "repos": [{"repo": "org/app", "kit_version": "release-4", "tip": "abcdef1234567", "todos": 0, "stats": {"merges": 2, "mean_check_s": None},
                   "last_poll": {"checked": 1, "merged": 0, "waiting": [],
                                 "prs": [{"pr": 6, "title": "Fix <script>alert(1)</script>", "certificate": True, "ok": True, "failing": [],
                                          "flaky": [], "reviews": ["claude: pass"], "sign_off": ["owner-only file changed: kit.lock"]}]}}]}


def fake_browser(work):
    marker = os.path.join(work, "browser-opened")
    script = os.path.join(work, "fake-browser.sh")
    with open(script, "w") as handle:
        handle.write('#!/bin/sh\necho "$1" > %s\n' % marker)
    os.chmod(script, 0o755)
    return script, marker


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.page = dashboard.render_html(DATA, "tok")

    def test_dark_cards_for_queues_host_repos_and_logs(self):
        for needle in ("#0d1117", "#161b22", "id='queue-express'", "id='queue-standard'", "id='queue-heavy'", "id=host", "id=repos",
                       "id=logs", "1/3 busy", "1 waiting", "Make wsl the active host", "Booted simulators: 1", "Swap 2048 MB used of 4096 MB"):
            self.assertIn(needle, self.page)
        self.assertNotIn("Make mac the active host", self.page, "the active host has no switch button")

    def test_it_polls_status_json_instead_of_reloading_the_page(self):
        self.assertIn("/status.json", self.page)
        self.assertIn("updated ", self.page)
        self.assertNotIn("<meta http-equiv=refresh", self.page.replace("<noscript><meta http-equiv=refresh content=5></noscript>", ""))

    def test_log_picker_lists_every_log_and_shows_the_first(self):
        self.assertIn("<option value='queue-b.log'>queue-b.log</option>", self.page)
        self.assertIn("line &lt;one&gt;", self.page)

    def test_pull_requests_link_to_github_and_nothing_is_injected(self):
        self.assertIn("https://github.com/org/app/pull/6", self.page)
        self.assertIn("passed, certified", self.page)
        self.assertNotIn("<script>alert(1)", self.page)
        self.assertNotIn("<b>x</b>", self.page)

    def test_cards_hold_the_same_html_as_the_first_paint(self):
        for card_id, body in dashboard.cards(DATA, "tok").items():
            self.assertIn(body, self.page, card_id)

    def test_the_host_card_says_when_the_runner_last_polled_and_goes_red_when_it_stopped(self):
        repo = dict(DATA["repos"][0], updated=1000.0, last_poll=dict(DATA["repos"][0]["last_poll"], host="thinkpad"))
        fresh = dashboard.cards(dict(DATA, time=1040.0, repos=[repo]), "tok")["host"]
        self.assertIn("<div class=ok>Runner thinkpad last polled 40s ago</div>", fresh)
        stale = dashboard.cards(dict(DATA, time=1000.0 + dashboard.STALE_POLL_SECONDS + 3600, repos=[repo]), "tok")["host"]
        self.assertIn("<div class=bad><b>Runner thinkpad last polled 1h 10m ago</b>: its poll job may have stopped", stale)
        self.assertIn("kit host check", stale)
        self.assertIn("Runner: no poll recorded yet", dashboard.cards(dict(DATA, repos=[]), "tok")["host"])

    def test_the_newest_poll_of_any_repo_counts_for_the_runner(self):
        repos = [dict(DATA["repos"][0], updated=100.0), dict(DATA["repos"][0], repo="org/other", updated=1000.0)]
        self.assertIn("Runner last polled 20s ago", dashboard.runner_line(repos, 1020.0))

    def test_stale_starts_just_past_five_poll_intervals(self):
        repo = dict(DATA["repos"][0], updated=0.0)
        self.assertIn("class=ok", dashboard.runner_line([repo], float(dashboard.STALE_POLL_SECONDS)))
        self.assertIn("class=bad", dashboard.runner_line([repo], dashboard.STALE_POLL_SECONDS + 1.0))
        self.assertIn("<span class=bad>polled %s ago</span>" % dashboard.ago(dashboard.STALE_POLL_SECONDS + 1),
                      dashboard.repo_section(repo, now=dashboard.STALE_POLL_SECONDS + 1.0))

    def test_generated_poll_times_are_green_only_when_fresh(self):
        rand = random.Random(35)
        now = 1_000_000.0
        cases = []
        for _ in range(200):
            fresh = now - rand.uniform(0, dashboard.STALE_POLL_SECONDS - 2)
            cases.append((rand.choice([fresh, str(fresh), int(fresh)]), "green"))
            old = now - rand.uniform(dashboard.STALE_POLL_SECONDS + 1, 1e9)
            cases.append((rand.choice([old, str(old)]), "red"))
            ahead = now + rand.uniform(dashboard.CLOCK_SLACK_SECONDS + 1, 1e9)
            cases.append((rand.choice([ahead, str(ahead)]), "clock"))
        cases += [(v, "none") for v in (None, "", "x", "nan", "inf", "-inf", "1e999", "-1e999", [], {}, float("nan"), float("inf"))]
        for updated, expected in cases:
            line = dashboard.runner_line([dict(DATA["repos"][0], updated=updated)], now)
            self.assertEqual("<div class=ok>" in line, expected == "green", (updated, line))
            self.assertEqual("its poll job may have stopped" in line, expected == "red", (updated, line))
            self.assertEqual("ahead of this machine's clock" in line, expected == "clock", (updated, line))
            self.assertEqual("no poll recorded yet" in line, expected == "none", (updated, line))

    def test_a_poll_from_a_host_that_is_not_the_active_one_is_flagged(self):
        repo = dict(DATA["repos"][0], updated=1000.0, last_poll={"host": "mac"})
        line = dashboard.runner_line([repo], 1010.0, active="thinkpad")
        self.assertIn("The last poll came from mac, but the active host is thinkpad", line)
        self.assertNotIn("active host", dashboard.runner_line([repo], 1010.0, active="mac"))

    def test_one_repo_ahead_of_the_clock_does_not_hide_the_others(self):
        ok = dict(DATA["repos"][0], updated=990.0)
        ahead = dict(DATA["repos"][0], updated=5000.0)
        line = dashboard.runner_line([ok, ahead], 1000.0)
        self.assertIn("<div class=ok>Runner last polled 10s ago</div>", line)
        self.assertIn("1 repo status has a poll time up to 1h 6m ahead of this machine's clock", line)

    def test_a_poll_time_ahead_of_this_clock_is_flagged_not_shown_as_fresh(self):
        repo = dict(DATA["repos"][0], updated=2000.0)
        self.assertIn("1 repo status has a poll time up to 16m ahead of this machine's clock", dashboard.runner_line([repo], 1000.0))
        self.assertIn("<span class=warn>polled 16m ahead of this clock</span>", dashboard.repo_section(repo, now=1000.0))
        self.assertIn("class=ok", dashboard.runner_line([repo], 1950.0), "a few seconds of clock gap is normal")

    def test_each_repo_row_shows_its_own_poll_age(self):
        self.assertIn("<span class=ok>polled 2m ago</span>", dashboard.repo_section(dict(DATA["repos"][0], updated=1000.0), now=1120.0))

    def test_a_malformed_poll_time_does_not_break_the_page(self):
        for updated in ("2026-12-17T10:00:00Z", None, [], {"x": 1}, "nan-ish", "nan", "inf", "-inf", "1e999", float("nan"), float("-inf")):
            repo = dict(DATA["repos"][0], updated=updated)
            data = dict(DATA, repos=[repo])
            cards = dashboard.cards(data, "tok")
            self.assertIn("no poll time in its status", cards["repos"])
            self.assertIn("Runner: no poll recorded yet", cards["host"])

    def test_a_malformed_status_does_not_break_the_repo_view(self):
        for prs in ([{"pr": 1}], [{}], ["junk"], None, [{"pr": 2, "failing": None, "reviews": [3], "sign_off": "x"}]):
            page = dashboard.repo_view_html({"repo": "org/app", "last_poll": {"prs": prs}})
            self.assertIn("<table>", page)
        self.assertNotIn("class=>", self.page)
        self.assertNotIn("class='pill '", self.page)

    def test_the_dashboard_listens_on_this_machine_only_by_default(self):
        import inspect
        from kit import cli, commands
        self.assertIs(cli.COMMANDS["dashboard"].handler, commands.cmd_dashboard)
        self.assertEqual(inspect.signature(dashboard.serve).parameters["bind"].default, "127.0.0.1")
        self.assertEqual(cli.COMMANDS["dashboard"].parser().parse_args([]).bind, "127.0.0.1")

    def test_open_prs_and_logs_sit_side_by_side_with_a_draggable_splitter(self):
        strip, panes = self.page.index("<div class=strip>"), self.page.index("<div class=panes>")
        self.assertLess(strip, panes)
        for card in ("id='queue-express'", "id='queue-standard'", "id='queue-heavy'", "id=host"):
            self.assertTrue(strip < self.page.index(card) < panes, card)
        repos, bar, logs = (self.page.index(x) for x in ("id=repos", "id=splitter", "id=logs"))
        self.assertTrue(panes < repos < bar < logs)
        for needle in ("role=separator", "aria-valuemin=30", "aria-valuemax=75", "aria-valuenow=60", "--split:60%",
                       "@media (min-width:960px)", "max-height:28vh", "height:100vh", "localStorage", "dblclick", "pointerdown", "#repos{max-height:60vh;overflow:auto}"):
            self.assertIn(needle, self.page)
        self.assertEqual((dashboard.SPLIT_DEFAULT, dashboard.SPLIT_MIN, dashboard.SPLIT_MAX), (60, 30, 75))

    def test_log_tails_keep_the_last_150_lines(self):
        work = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", work]))
        with open(os.path.join(work, "queue-x.log"), "w") as handle:
            handle.write("".join("line %d\n" % n for n in range(400)))
        with mock.patch.object(dashboard.queues, "log_dir", return_value=work):
            tail = dashboard.log_tails()[0]["tail"].splitlines()
        self.assertEqual(dashboard.TAIL_LINES, 150)
        self.assertEqual(tail, ["line %d" % n for n in range(250, 400)])

    def test_log_tails_read_only_the_end_of_a_big_log(self):
        work = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", work]))
        with open(os.path.join(work, "queue-big.log"), "w") as handle:
            handle.write("".join("line %d\n" % n for n in range(100000)))
        reads = []

        class CountingReader(io.BufferedReader):
            def read(self, size=-1):
                data = super().read(size)
                reads.append(len(data))
                return data

        with mock.patch.object(dashboard.queues, "log_dir", return_value=work), \
                mock.patch.object(dashboard, "open", create=True, side_effect=lambda path, mode: CountingReader(io.FileIO(path, "r"))):
            tail = dashboard.log_tails()[0]["tail"].splitlines()
        self.assertEqual(tail, ["line %d" % n for n in range(99850, 100000)])
        self.assertLessEqual(sum(reads), dashboard.TAIL_BYTES)

    def test_kit_dashboard_opens_the_browser_unless_told_not_to(self):
        from kit import cli, commands
        self.assertIs(cli.COMMANDS["dashboard"].handler, commands.cmd_dashboard)
        parser = cli.COMMANDS["dashboard"].parser()
        self.assertFalse(parser.parse_args([]).no_open)
        self.assertTrue(parser.parse_args(["--no-open"]).no_open)

    def test_the_standalone_repo_view_is_styled_and_complete(self):
        page = dashboard.repo_view_page(DATA["repos"][0])
        self.assertIn("<style>", page)
        self.assertIn("Compliant", page)
        self.assertIn("<td>#6 ", page)


class RunnerStatusTest(harness.SandboxTest):
    def test_the_status_the_runner_publishes_feeds_the_last_poll_lines(self):
        self.sb.poll()
        first = json.loads(harness.git(["show", "refs/kit/status:status.json"], self.sb.base))["updated"]
        before = time.time()
        self.sb.poll()
        status = json.loads(harness.git(["show", "refs/kit/status:status.json"], self.sb.base))
        self.assertGreater(status["updated"], first, "a poll with nothing to do still rewrites the poll time")
        self.assertIsInstance(status["updated"], float)
        self.assertGreaterEqual(status["updated"], before)
        host = status["last_poll"]["host"]
        self.assertTrue(host)
        line = dashboard.runner_line([status], status["updated"] + 30)
        self.assertIn("<div class=ok>Runner %s last polled 30s ago</div>" % host, line)
        self.assertIn("<span class=ok>polled 30s ago</span>", dashboard.repo_section(status, now=status["updated"] + 30))


class LiveTest(unittest.TestCase):
    def test_status_json_carries_the_cards_and_the_page_needs_the_token(self):
        work = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", work]))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if not k.startswith("KIT_")}
        env.update(HOME=work, PYTHONPATH=SRC, KIT_DASHBOARD_DIR=os.path.join(work, "d"), KIT_QUEUE_DIR=os.path.join(work, "q"),
                   KIT_QUEUE_LOG_DIR=os.path.join(work, "l"), KIT_HOST_CONFIG=os.path.join(work, "none"))
        browser, marker = fake_browser(work)
        env.update(BROWSER=browser, DISPLAY="")
        proc = subprocess.Popen([sys.executable, "-m", "kit", "dashboard", "--serve", "--port", str(port)], cwd=SRC, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (proc.terminate(), proc.communicate()))
        url_file = os.path.join(work, "d", "url.txt")
        for _ in range(100):
            if os.path.exists(url_file):
                break
            time.sleep(0.1)
        with open(url_file) as handle:
            url = handle.read().strip()
        token = url.split("token=")[1]
        status = json.loads(urllib.request.urlopen("http://127.0.0.1:%d/status.json?token=%s" % (port, token), timeout=10).read())
        self.assertEqual(sorted(k for k in status["cards"]), ["host", "queue-express", "queue-heavy", "queue-standard", "repos"])
        page = urllib.request.urlopen(url, timeout=10)
        self.assertIn("default-src 'none'", page.headers["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", page.headers["Content-Security-Policy"])
        bad = urllib.request.Request("http://127.0.0.1:%d/switch" % port, data=b"token=x", headers={"Content-Length": "nope"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(bad, timeout=10)
        self.assertEqual(caught.exception.code, 400)
        self.assertTrue(dashboard.is_dashboard(port))
        with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9", "no_proxy": "", "NO_PROXY": ""}):
            self.assertTrue(dashboard.is_dashboard(port), "local checks never go through a proxy")
            self.assertEqual(dashboard.usable_url(url_file, port), url)
        self.assertIn("#0d1117", page.read().decode())
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen("http://127.0.0.1:%d/status.json" % port, timeout=10)
        self.assertEqual(caught.exception.code, 403)
        again = subprocess.run([sys.executable, "-m", "kit", "dashboard", "--no-open", "--port", str(port)], cwd=SRC, env=env,
                               capture_output=True, text=True, timeout=60)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("already running. Open it in a browser on this machine:\n  " + url, again.stdout)
        self.assertFalse(os.path.exists(marker), "--no-open never starts a browser")
        opened = subprocess.run([sys.executable, "-m", "kit", "dashboard", "--port", str(port)], cwd=SRC, env=env,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.assertIn("already running. Opened it in your browser.", opened.stdout)
        with open(marker) as handle:
            self.assertEqual(handle.read().strip(), url)

    def test_no_open_serves_and_prints_the_address_without_a_browser(self):
        work = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", work]))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if not k.startswith("KIT_")}
        env.update(HOME=work, PYTHONPATH=SRC, KIT_DASHBOARD_DIR=os.path.join(work, "d"), KIT_QUEUE_DIR=os.path.join(work, "q"),
                   KIT_QUEUE_LOG_DIR=os.path.join(work, "l"), KIT_HOST_CONFIG=os.path.join(work, "none"))
        browser, marker = fake_browser(work)
        env.update(BROWSER=browser, DISPLAY="")
        proc = subprocess.Popen([sys.executable, "-m", "kit", "dashboard", "--no-open", "--port", str(port)], cwd=SRC, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (proc.terminate(), proc.communicate()))
        self.assertEqual(proc.stdout.readline().strip(), "Open it in a browser on this machine:")
        self.assertRegex(proc.stdout.readline().strip(), r"^http://127\.0\.0\.1:%d/\?token=[A-Za-z0-9_-]{24,}$" % port)
        self.assertFalse(os.path.exists(marker), "--no-open never starts a browser")


if __name__ == "__main__":
    unittest.main()
