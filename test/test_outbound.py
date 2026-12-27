import io
import socket
import threading
import time
import unittest
import urllib.error
from email.message import Message
from unittest.mock import patch

import outbound


class OutboundTests(unittest.TestCase):
    def setUp(self):
        # Each test changes the pacing or the hosts' state as it needs; none of it outlasts the test.
        for name in ("MIN_INTERVAL", "BACKOFF_BASE", "BACKOFF_MAX"):
            self.addCleanup(setattr, outbound, name, getattr(outbound, name))
        hosts = dict(outbound._hosts)
        self.addCleanup(lambda: (outbound._hosts.clear(), outbound._hosts.update(hosts)))
        outbound.MIN_INTERVAL = 1.0
        with outbound._condition:
            outbound._hosts.clear()

    def test_same_host_requests_are_serialized_and_spaced(self):
        outbound.MIN_INTERVAL = 0.03
        active = 0
        maximum = 0
        calls = []
        guard = threading.Lock()

        class Response(io.BytesIO):
            def close(self):
                super().close()
                time.sleep(0.015)

        def open_request(request, timeout):
            nonlocal active, maximum
            with guard:
                active += 1
                maximum = max(maximum, active)
                calls.append(time.monotonic())
            time.sleep(0.02)
            with guard:
                active -= 1
            return Response(b"ok")

        with patch.object(outbound.urllib.request, "urlopen", side_effect=open_request):
            threads = [threading.Thread(target=self._request) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        self.assertEqual(maximum, 1)
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(b - a >= outbound.MIN_INTERVAL - 0.005 for a, b in zip(calls, calls[1:])))

    def test_different_hosts_can_run_in_parallel(self):
        entered = []
        barrier = threading.Barrier(2)

        class Response(io.BytesIO):
            pass

        def open_request(request, timeout):
            entered.append(request.full_url if hasattr(request, "full_url") else request)
            barrier.wait(timeout=1)
            return Response(b"ok")

        with patch.object(outbound.urllib.request, "urlopen", side_effect=open_request):
            threads = [threading.Thread(target=self._request, args=(host,)) for host in ("a.test", "b.test")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=2)
        self.assertEqual(len(entered), 2)
        self.assertTrue(all(not thread.is_alive() for thread in threads))

    def test_429_retry_after_sets_cooldown(self):
        headers = Message()
        headers["Retry-After"] = "30"
        error = urllib.error.HTTPError("https://limited.test/", 429, "Too Many Requests", headers, None)
        with patch.object(outbound.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(urllib.error.HTTPError):
                outbound.urlopen("https://limited.test/resource")
        with outbound._condition:
            remaining = outbound._hosts["limited.test"]["next"] - time.monotonic()
        self.assertGreaterEqual(remaining, 29)

    def test_failures_in_a_row_double_the_wait_up_to_a_limit(self):
        waits = [self._fail(self._http_error(503)) for _ in range(9)]
        expected = [5, 10, 20, 40, 80, 160, 320, 600, 600]
        for wait, want in zip(waits, expected):
            self.assertAlmostEqual(wait, want, delta=0.5)

    def test_any_answer_ends_the_back_off(self):
        self._fail(self._http_error(503))
        self._fail(self._http_error(503))
        self.assertAlmostEqual(self._fail(self._http_error(404)), outbound.MIN_INTERVAL, delta=0.1)  # an answer
        self.assertEqual(outbound._hosts["host.test"]["failures"], 0)
        self.assertAlmostEqual(self._fail(self._http_error(503)), 5, delta=0.5)  # starts over

    def test_a_success_ends_the_back_off_too(self):
        self._fail(self._http_error(502))
        outbound._hosts["host.test"]["next"] = 0
        with patch.object(outbound.urllib.request, "urlopen", return_value=io.BytesIO(b"ok")):
            self._request("host.test")
        self.assertEqual(outbound._hosts["host.test"]["failures"], 0)

    def test_retry_after_is_a_floor_on_503_too(self):
        self.assertGreaterEqual(self._fail(self._http_error(503, "120")), 119)
        for _ in range(6):
            self._fail(self._http_error(503))  # 7 in a row: 320 s
        self.assertAlmostEqual(self._fail(self._http_error(503, "1")), 600, delta=0.5)  # the doubling is longer

    def test_timeouts_and_failed_connections_back_off(self):
        for error in (urllib.error.URLError(socket.timeout("timed out")), TimeoutError("timed out"),
                      urllib.error.URLError(ConnectionRefusedError(111, "refused"))):
            with self.subTest(error=error):
                outbound._hosts.clear()
                self.assertAlmostEqual(self._fail(error), 5, delta=0.5)

    def test_errors_about_the_request_leave_the_count_alone(self):
        self._fail(self._http_error(503))
        self.assertAlmostEqual(self._fail(ValueError("unknown url type")), outbound.MIN_INTERVAL, delta=0.1)
        self.assertEqual(outbound._hosts["host.test"]["failures"], 1)  # neither an answer nor a failure

    def test_a_timeout_while_reading_backs_off(self):
        class Slow(io.BytesIO):
            def read(self, *args):
                raise TimeoutError("timed out")
        with patch.object(outbound.urllib.request, "urlopen", return_value=Slow()):
            with self.assertRaises(TimeoutError):
                self._request("host.test")
        self.assertEqual(outbound._hosts["host.test"]["failures"], 1)

    def _fail(self, error, host="host.test"):
        """Make one request to host that fails with error, without waiting for an earlier back-off, and
        return how long the next request must wait."""
        with outbound._condition:
            if host in outbound._hosts:
                outbound._hosts[host]["next"] = 0
        with patch.object(outbound.urllib.request, "urlopen", side_effect=error), \
                patch("builtins.print"), self.assertRaises(type(error)):
            outbound.urlopen(f"https://{host}/x")
        with outbound._condition:
            return outbound._hosts[host]["next"] - time.monotonic()

    @staticmethod
    def _http_error(code, retry_after=None):
        headers = Message()
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        return urllib.error.HTTPError("https://host.test/x", code, "Error", headers, None)

    @staticmethod
    def _request(host="same.test"):
        with outbound.urlopen(f"https://{host}/") as response:
            response.read()


if __name__ == "__main__":
    unittest.main()
