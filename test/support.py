"""Shared setup for tests that use the server's data files."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import server


REAL_SUBMIT = server.submit_once  # Tests that run fetches use the real queue.


@contextmanager
def mock_page_jobs():
    """Record page jobs while letting other work use the real queue."""
    jobs = Mock()

    def submit(work, *args, **kwargs):
        if work is server.refresh:
            return jobs(*args, **kwargs)
        return REAL_SUBMIT(work, *args, **kwargs)

    with patch.object(server, "submit_once", side_effect=submit):
        yield jobs


def run_startup():
    """Run migrations against the test data directory without serving HTTP or starting background work."""
    args = ["server.py", "--data-dir", str(server.FEED_CACHE_FILE.parent)]
    with patch("sys.argv", args), patch.object(server, "FeedHTTPServer"), \
            patch.object(server, "feed_interval", server.feed_interval), \
            patch.object(server, "feed"), patch.object(server, "lan_addresses", return_value=[]), \
            patch.object(server, "load_state"), patch.object(server, "load_settings"), \
            patch.object(server.threading, "Thread"), patch("builtins.print"):
        server.main()


@contextmanager
def temporary_data_dir():
    """Use normal data-directory setup and restore the previous configuration on exit."""
    names = (*server.DATA_FILES, "SOURCE_TABLE", "SOURCE_BY_NAME")
    previous = {name: getattr(server, name) for name in names}
    with TemporaryDirectory() as directory:
        try:
            server.set_data_dir(Path(directory))
            yield
        finally:
            vars(server).update(previous)
