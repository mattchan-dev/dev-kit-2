"""The dashboard page: dark cards for each queue, the host, the repos and the logs; live polling of /status.json."""
import io
import json
import os
import random
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

import harness

from kit import dashboard, runner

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
        for bad in ("2026-12-17T10:00:00Z", None, [1], {"t": 1}):
            self.assertIn("no poll time in its status", dashboard.repo_section(dict(repo, updated=bad), now=5.0), bad)

    def test_a_standby_host_says_it_is_not_the_active_runner_and_how_old_its_data_is(self):
        data = dict(DATA, time=90000.0, me="wsl", repos=[dict(DATA["repos"][0], updated=86400.0)])
        section = dashboard.cards(data, "tok")["repos"]
        self.assertIn("Standby host wsl is not the active Runner: this data is old, from 1970-01-02 00:00 UTC, 1h 0m ago.", section)
        self.assertIn("The active Runner is mac", section)
        self.assertNotIn("polled", section)
        self.assertNotIn("Standby", dashboard.cards(dict(data, me="mac"), "tok")["repos"])

    def test_a_standby_host_showing_the_active_hosts_fetched_status_says_whose_it_is_and_how_fresh(self):
        repo = dict(DATA["repos"][0], updated=86400.0, last_poll=dict(DATA["repos"][0]["last_poll"], host="mac"))
        section = dashboard.cards(dict(DATA, time=86440.0, me="wsl", repos=[repo]), "tok")["repos"]
        self.assertIn("Standby host wsl is not the active Runner: this is mac's status, from 1970-01-02 00:00 UTC, 40s ago.", section)
        self.assertNotIn("this data is old", section)
        self.assertIn("<span class=ok>polled 40s ago</span>", section)
        own = dict(repo, last_poll=dict(repo["last_poll"], host="wsl"))
        section = dashboard.cards(dict(DATA, time=86440.0, me="wsl", repos=[own]), "tok")["repos"]
        self.assertIn("this data is old", section, "status this standby host wrote itself is still flagged as old")
        self.assertNotIn("polled", section)

    def test_checked_and_merged_show_as_counts(self):
        poll = {"checked": [{"pr": 3, "ok": True}, {"pr": 4, "ok": False}, {"pr": 5, "ok": False, "needs_update": True}],
                "merged": [3], "waiting": []}
        section = dashboard.repo_section(dict(DATA["repos"][0], last_poll=poll, updated=1.0), now=2.0)
        self.assertIn("last poll: checked 3 PRs: 1 passed, 1 failed, 1 needs an update from main &middot; merged 1 PR", section)
        self.assertNotIn("&#x27;pr&#x27;", section)
        self.assertIn("last poll: checked 1 PR &middot; merged 0 PRs", dashboard.repo_section(DATA["repos"][0], now=2.0))
        stuck = {"checked": [{"pr": n, "ok": False, "needs_update": True} for n in range(13)], "merged": []}
        self.assertIn("checked 13 PRs: 0 passed, 13 need an update from main &middot; merged 0 PRs", dashboard.poll_counts(stuck))

    def test_a_pr_that_does_not_merge_onto_main_needs_an_update_instead_of_failing(self):
        repo = dict(DATA["repos"][0], last_poll={"prs": [{"pr": 7, "title": "t", "ok": False, "failing": ["merge"], "needs_update": True},
                                                         {"pr": 8, "title": "u", "ok": False, "failing": ["tests"]}]})
        view = dashboard.repo_view_html(repo, "org/app")
        self.assertIn("<span class='pill warn'>needs update from main</span>", view)
        self.assertIn("<span class='pill bad'>failed</span>", view)
        self.assertTrue(runner.needs_update({"results": [{"name": "merge", "ok": False, "lines": ["conflict"]}]}))
        self.assertFalse(runner.needs_update({"results": [{"name": "merge", "ok": True}, {"name": "tests", "ok": False}]}))
        self.assertFalse(runner.needs_update({"ok": True, "results": [{"name": "tests", "ok": True}]}))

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

    def tail_of(self, text):
        work = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", work]))
        with open(os.path.join(work, "queue-x.log"), "w") as handle:
            handle.write(text)
        with mock.patch.object(dashboard.queues, "log_dir", return_value=work):
            return dashboard.log_tails()[0]["tail"].splitlines()

    def test_log_tails_keep_the_last_150_lines(self):
        tail = self.tail_of("".join("line %d\n" % n for n in range(400)))
        self.assertEqual(dashboard.TAIL_LINES, 150)
        self.assertEqual(tail, ["line %d" % n for n in range(250, 400)])

    def test_a_tail_cut_inside_a_long_line_never_shows_that_partial_line(self):
        lines = ["%04d %s" % (n, "x" * 295) for n in range(400)]
        tail = self.tail_of("".join(line + "\n" for line in lines))
        self.assertLess(len(tail), dashboard.TAIL_LINES, "32 KB of 300-byte lines holds fewer than 150")
        self.assertEqual(tail, lines[-len(tail):])

    def test_a_tail_cut_right_after_a_line_end_keeps_the_next_whole_line(self):
        lines = ["%04d %s" % (n, "x" * 250) for n in range(400)]
        self.assertEqual(dashboard.TAIL_BYTES % 256, 0, "each line is 256 bytes, so the cut lands on a line start")
        tail = self.tail_of("".join(line + "\n" for line in lines))
        self.assertEqual(tail, lines[-(dashboard.TAIL_BYTES // 256):])

    def test_a_window_inside_one_endless_line_shows_its_end(self):
        tail = self.tail_of("y" * (dashboard.TAIL_BYTES * 2) + "end")
        self.assertEqual(tail, ["y" * (dashboard.TAIL_BYTES - 3) + "end"])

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
        self.assertLessEqual(sum(reads), dashboard.TAIL_BYTES + 1)

    def test_the_host_card_says_checking_until_the_first_health_lookup_finishes(self):
        card = dashboard.host_body(dict(DATA, health=None), "tok")
        self.assertIn("checking&hellip;", card)
        self.assertIn("Runner hosts", card)
        self.assertNotIn("Simulators", card)
        self.assertNotIn("checking", dashboard.host_body(DATA, "tok"))

    def test_a_failed_health_lookup_shows_its_error_instead_of_checking(self):
        def broken_health():
            raise OSError("no /proc")

        with mock.patch.dict(dashboard._HEALTH, {"at": 0.0, "value": None, "running": False}), \
                mock.patch.object(dashboard, "health", broken_health):
            dashboard.refresh_health()
            found = dashboard.latest_health(15)
        self.assertEqual(found, {"error": "OSError: no /proc"})
        card = dashboard.host_body(dict(DATA, health=found), "tok")
        self.assertIn("the health lookup failed: OSError: no /proc", card)
        self.assertNotIn("checking", card)

    def test_health_is_looked_up_in_the_background_and_answers_at_once(self):
        release, calls = threading.Event(), []

        def slow_health():
            calls.append(1)
            release.wait(10)
            return {"cpus": 1, "load": None, "simulators": ["iPhone 17"]}

        with mock.patch.dict(dashboard._HEALTH, {"at": 0.0, "value": None, "running": False}), \
                mock.patch.object(dashboard, "health", slow_health):
            started = time.time()
            self.assertIsNone(dashboard.latest_health(15))
            self.assertIsNone(dashboard.latest_health(15))
            self.assertLess(time.time() - started, 0.5)
            release.set()
            for _ in range(100):
                found = dashboard.latest_health(15)
                if found:
                    break
                time.sleep(0.02)
            self.assertEqual(found["simulators"], ["iPhone 17"])
            self.assertEqual(len(calls), 1, "one lookup at a time, and none again within 15 s")

    def test_a_health_thread_that_cannot_start_lets_the_next_call_try_again(self):
        with mock.patch.dict(dashboard._HEALTH, {"at": 0.0, "value": None, "running": False}), \
                mock.patch.object(dashboard.threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            with self.assertRaises(RuntimeError):
                dashboard.latest_health(15)
            self.assertFalse(dashboard._HEALTH["running"])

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
        env = harness.outer_env()
        env.update(HOME=work, PYTHONPATH=harness.python_path(SRC), KIT_DASHBOARD_DIR=os.path.join(work, "d"), KIT_QUEUE_DIR=os.path.join(work, "q"),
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
        env = harness.outer_env()
        env.update(HOME=work, PYTHONPATH=harness.python_path(SRC), KIT_DASHBOARD_DIR=os.path.join(work, "d"), KIT_QUEUE_DIR=os.path.join(work, "q"),
                   KIT_QUEUE_LOG_DIR=os.path.join(work, "l"), KIT_HOST_CONFIG=os.path.join(work, "none"))
        browser, marker = fake_browser(work)
        env.update(BROWSER=browser, DISPLAY="")
        proc = subprocess.Popen([sys.executable, "-m", "kit", "dashboard", "--no-open", "--port", str(port)], cwd=SRC, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (proc.terminate(), proc.communicate()))
        self.assertEqual(proc.stdout.readline().strip(), "Open it in a browser on this machine:")
        self.assertRegex(proc.stdout.readline().strip(), r"^http://127\.0\.0\.1:%d/\?token=[A-Za-z0-9_-]{24,}$" % port)
        self.assertFalse(os.path.exists(marker), "--no-open never starts a browser")

    def test_status_json_answers_at_once_while_simctl_is_slow(self):
        work = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", work]))
        stubs = os.path.join(work, "bin")
        os.makedirs(stubs)
        with open(os.path.join(stubs, "xcrun"), "w") as handle:
            handle.write("#!/bin/sh\nexec sleep 20\n")
        os.chmod(os.path.join(stubs, "xcrun"), 0o755)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = harness.outer_env()
        env.update(HOME=work, PYTHONPATH=harness.python_path(SRC), KIT_DASHBOARD_DIR=os.path.join(work, "d"), KIT_QUEUE_DIR=os.path.join(work, "q"),
                   KIT_QUEUE_LOG_DIR=os.path.join(work, "l"), KIT_HOST_CONFIG=os.path.join(work, "none"),
                   PATH=stubs + os.pathsep + env.get("PATH", os.defpath))
        proc = subprocess.Popen([sys.executable, "-m", "kit", "dashboard", "--serve", "--port", str(port)], cwd=SRC, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)

        def stop_dashboard_and_its_stubs():
            if proc.returncode is not None:
                return
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate(timeout=5)
        self.addCleanup(stop_dashboard_and_its_stubs)
        url_file = os.path.join(work, "d", "url.txt")
        for _ in range(100):
            if os.path.exists(url_file):
                break
            time.sleep(0.1)
        with open(url_file) as handle:
            token = handle.read().strip().split("token=")[1]
        started = time.time()
        status = json.loads(urllib.request.urlopen("http://127.0.0.1:%d/status.json?token=%s" % (port, token), timeout=30).read())
        self.assertLess(time.time() - started, 1.0, "a slow xcrun simctl never holds up /status.json")
        self.assertIn("checking&hellip;", status["cards"]["host"])


if __name__ == "__main__":
    unittest.main()
