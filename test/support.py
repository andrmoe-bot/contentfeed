"""Shared setup for tests that use the server's data files."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import ranking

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


def fetch_post_metadata(url):
    """Run the page job against an isolated cache and return the saved metadata."""
    with patch.object(server, "cache", {}) as cache, patch.object(server, "pending", set()), \
            patch.object(server, "batches", []), patch.object(server, "save_json"):
        server.refresh(url)
    return cache[url]


def mock_post_metadata(fetch):
    """Use a fake page response while letting the page job update the real cache."""
    def fill(url, item):
        item.update(fetch(url))

    return patch.object(server.pages, "fetch_page_metadata", side_effect=fill)


def refresh_status(url):
    return next(s["full_refresh"] for s in server.subscription_status() if s["url"] == url)


def match_percent(item, other, terms, now):
    return ranking.similarity_percent(item, other, terms, ranking.metric_for(terms), now)


def compare_match(item, other, terms, now):
    """Read the similarity score and the explanation used for a recent match."""
    metric = ranking.metric_for(terms)
    percent = ranking.similarity_percent(item, other, terms, metric, now)
    if item["url"] == other["url"]:
        return percent, "itself"
    if item["sub"] != other["sub"]:
        return percent, ranking.same_folder(item, other)
    return percent, ranking.similarity_reason(
        item, other, metric, ranking.known_minutes(item), ranking.known_minutes(other), now)


def run_startup():
    """Run migrations against the test data directory without serving HTTP or starting background work."""
    args = ["server.py", "--data-dir", str(server.FEED_CACHE_FILE.parent)]
    with patch("sys.argv", args), patch.object(server, "FeedHTTPServer"), \
            patch.object(server, "feed_interval", server.feed_interval), \
            patch.object(server, "feed"), patch.object(server.socket, "socket", side_effect=OSError), \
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
