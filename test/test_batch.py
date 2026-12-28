"""Jobs queued together (see server.Batch): their progress, dropping those still waiting, and what runs
once none is left."""

import threading
import unittest
from unittest.mock import patch

import server


class BatchTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("pending", set()), ("site_queues", {}), ("batches", [])):
            patcher = patch.object(server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.gate = threading.Event()
        self.started = threading.Event()
        self.ran = []

        @server.job("test:")
        def work(arg):
            self.started.set()
            self.gate.wait(5)
            self.ran.append(arg)
        self.work = work
        self.finished = []

    def batch(self):
        return server.Batch(on_done=lambda b: self.finished.append(b))

    def submit(self, arg, batch=None):
        return server.submit_once(self.work, arg, site="one.example", batch=batch)

    def progress(self, batch):
        with patch.object(server, "full_refreshes", {"test": {"batch": batch, "phase": "details", "started": 0}}), \
                patch.object(server, "read_entries", return_value=["test"]), \
                patch.object(server, "read_folders", return_value=([], {})):
            status = server.subscription_status()[0]["full_refresh"]
        return status["done"], status["total"]

    def test_on_done_runs_once_its_jobs_are_done(self):
        batch = self.batch()
        for arg in ("a", "b"):
            self.submit(arg, batch)
        batch.seal()
        self.assertEqual(self.progress(batch), (0, 2))
        self.gate.set()
        self.assertTrue(batch.wait(5))
        self.assertEqual((self.ran, self.finished), (["a", "b"], [batch]))
        self.assertEqual(self.progress(batch), (2, 2))

    def test_an_empty_batch_is_done_when_sealed(self):
        batch = self.batch()
        batch.seal()
        self.assertEqual(self.finished, [batch])

    def test_a_job_already_pending_is_waited_for_but_not_dropped(self):
        self.submit("first")  # runs, held at the gate
        self.submit("a")  # queued before the batch asked for it
        batch = self.batch()
        for arg in ("a", "b", "c"):
            self.submit(arg, batch)
        batch.seal()
        batch.cancel()
        self.assertEqual(batch.dropped, {"test:b", "test:c"})
        self.assertEqual(self.finished, [])  # "a" is still to come
        self.gate.set()
        self.assertTrue(batch.wait(5))
        self.assertEqual(self.ran, ["first", "a"])
        self.assertEqual(self.progress(batch), (1, 3))
        self.assertEqual(server.pending, set())

    def test_cancelling_keeps_whats_done_and_running(self):
        batch = self.batch()
        for arg in ("a", "b", "c"):
            self.submit(arg, batch)
        batch.seal()
        self.assertTrue(self.started.wait(5))
        batch.cancel()  # "a" is running, held at the gate
        self.gate.set()
        self.assertTrue(batch.wait(5))
        self.assertTrue(batch.cancelled)
        self.assertEqual(self.ran, ["a"])
        self.assertEqual(self.progress(batch), (1, 3))
