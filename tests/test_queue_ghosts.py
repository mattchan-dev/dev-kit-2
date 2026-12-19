"""A queue record whose run died stops showing as running, even when its pid has come back as another process."""
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import harness

from kit import queues


def ps_says(text):
    return mock.patch.object(queues.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=text + "\n"))


class ProcessAgeTest(unittest.TestCase):
    def test_every_etime_shape_ps_prints_is_read(self):
        for text, seconds in (("00:07", 7), ("12:34", 754), ("3:02:01", 10921), ("2-01:00:00", 176400)):
            with ps_says("  " + text):
                self.assertEqual(queues.process_age_seconds(1), seconds, text)

    def test_no_answer_from_ps_is_unknown(self):
        with ps_says(""):
            self.assertIsNone(queues.process_age_seconds(1))
        with mock.patch.object(queues.subprocess, "run", side_effect=OSError("no ps")):
            self.assertIsNone(queues.process_age_seconds(1))

    def test_a_pid_is_reused_only_when_its_process_started_after_the_record(self):
        record = {"pid": 9, "queued_at": 1000.0, "started_at": 1001.0}
        with ps_says("00:30"):
            self.assertTrue(queues.pid_reused(record, now=5000.0), "process started at 4970, the record says 1000")
        with ps_says("1:06:40"):
            self.assertFalse(queues.pid_reused(record, now=5000.0), "process started at 1000, with its record")
        with ps_says(""):
            self.assertFalse(queues.pid_reused(record, now=5000.0), "unknown age keeps the record, as before")


class GhostRecordTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"KIT_QUEUE_DIR": self.dir})
        self.env.start()
        self.other = subprocess.Popen(["sleep", "30"])

    def tearDown(self):
        self.other.kill()
        self.other.wait()
        self.env.stop()
        shutil.rmtree(self.dir)

    def test_a_record_older_than_the_process_now_holding_its_pid_is_left_out(self):
        live = queues.Ticket("standard", "kit check --level quick-check")
        live.write(state="running", started_at=time.time())
        ghost = queues.Ticket("standard", "kit check --level quick-check")
        ghost.meta_path = os.path.join(os.path.dirname(live.meta_path), "%d-1.json" % self.other.pid)
        ghost.write(pid=self.other.pid, state="running", queued_at=time.time() - 46000, started_at=time.time() - 46000)
        pids = [r["pid"] for r in queues.all_meta(self.dir)]
        self.assertEqual(pids, [os.getpid()], "the dead run's record must not show, though its pid is alive again")


if __name__ == "__main__":
    unittest.main()
