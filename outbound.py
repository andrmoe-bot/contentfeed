"""Per-host pacing for outbound HTTP requests.

Requests to a host go one at a time, at least MIN_INTERVAL apart. When the host shows it is struggling
or limiting us (see _failure), the next request to it waits longer, doubling with each such failure in
a row from BACKOFF_BASE up to BACKOFF_MAX, and at least as long as its Retry-After asks. Any answer from
the host, even an error like 404, ends that: the host is up and answering.
"""

import socket
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

MIN_INTERVAL = 1.0
BACKOFF_BASE = 5.0  # seconds after the first failure in a row
BACKOFF_MAX = 600.0  # the longest wait the doubling reaches
RETRY_AFTER_MAX = 3600.0  # the longest Retry-After honoured
BACKOFF_STATUSES = {429, 502, 503, 504}  # too many requests, or the host (or its gateway) can't serve now
USER_AGENT = "Mozilla/5.0 (compatible; ContentFeed/1.0)"  # for web pages, feeds and calendars
_condition = threading.Condition()
_hosts = {}


class _Response:
    def __init__(self, response, host):
        self._response, self._host, self._closed, self._failed = response, host, False, False

    def __getattr__(self, name):
        return getattr(self._response, name)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def read(self, *args):
        try:
            return self._response.read(*args)
        except (TimeoutError, ConnectionError):  # the host stopped answering partway
            self._failed = True
            raise

    def close(self):
        if not self._closed:
            self._closed = True
            try:
                self._response.close()
            finally:
                _release(self._host, "failed" if self._failed else "answered", reason="stopped answering partway")


def _release(host, outcome, *, retry_after=0.0, reason=""):
    """Let the host's next request go, MIN_INTERVAL from now, or after a failure the back-off (see
    _backoff), and at least retry_after seconds from now. outcome: "answered" (the host is fine, which
    ends a back-off), "failed" (see _failure) or "neither", such as for a malformed address, which
    leaves the count of failures as it is."""
    with _condition:
        state = _hosts[host]
        state["active"] = False
        wait = MIN_INTERVAL
        if outcome == "failed":
            state["failures"] += 1
            wait = max(wait, _backoff(state["failures"]), retry_after)
            print(f"Backing off {host} for {wait:.0f} s: {reason} "
                  f"({_ordinal(state['failures'])} failure in a row).")
        elif outcome == "answered":
            state["failures"] = 0
        state["next"] = max(state["next"], time.monotonic() + wait)
        _condition.notify_all()


def _backoff(failures):
    """The wait after this many failures in a row: BACKOFF_BASE, doubling each time, up to BACKOFF_MAX."""
    return min(BACKOFF_MAX, BACKOFF_BASE * 2 ** min(failures - 1, 30))


def _ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _retry_after(value):
    """Seconds to wait from a Retry-After header, given as seconds or as a date; 0 if there's none."""
    if not value:
        return 0
    try:
        return max(0, min(RETRY_AFTER_MAX, float(value)))
    except ValueError:
        try:
            return max(0, min(RETRY_AFTER_MAX, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()))
        except (TypeError, ValueError, OverflowError):
            return 0


def _failure(error):
    """Whether an error means the host is limiting us or can't answer now, so it should be left alone a
    while: one of BACKOFF_STATUSES, a timeout or a connection that failed. Other HTTP errors, such as
    404, are about the request, not the host."""
    if isinstance(error, urllib.error.HTTPError):
        return error.code in BACKOFF_STATUSES
    if isinstance(error, urllib.error.URLError):
        error = error.reason
    return isinstance(error, (TimeoutError, socket.timeout, ConnectionError, socket.gaierror))


def _open(request, timeout, redirect_handler):
    if redirect_handler is None:
        return urllib.request.urlopen(request, timeout=timeout)
    return urllib.request.build_opener(redirect_handler).open(request, timeout=timeout)


def urlopen(request, timeout=10, *, redirect_handler=None, paced=True):
    """Open one request at a time per host, spaced and backed off as the module says. paced=False skips
    that, for tiny requests that must answer at once, such as checking whether a calendar changed."""
    if not paced:
        return _open(request, timeout, redirect_handler)
    url = request.full_url if hasattr(request, "full_url") else str(request)
    host = urlparse(url).netloc.lower()
    with _condition:
        state = _hosts.setdefault(host, {"active": False, "next": 0.0, "failures": 0})
        while state["active"] or time.monotonic() < state["next"]:
            _condition.wait(max(0.01, state["next"] - time.monotonic()) if not state["active"] else None)
        state["active"] = True
    try:
        response = _open(request, timeout, redirect_handler)
    except BaseException as error:
        if isinstance(error, Exception) and _failure(error):
            retry_after = _retry_after(error.headers.get("Retry-After")) if isinstance(error, urllib.error.HTTPError) else 0
            reason = f"HTTP {error.code}" if isinstance(error, urllib.error.HTTPError) else (
                str(getattr(error, "reason", error)) or type(error).__name__)
            _release(host, "failed", retry_after=retry_after, reason=reason)
        else:  # an HTTP error such as 404 is an answer; anything else, such as stopping, is neither
            _release(host, "answered" if isinstance(error, urllib.error.HTTPError) else "neither")
        raise
    return _Response(response, host)
