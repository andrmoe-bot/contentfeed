"""Shared setup for tests that use the server's data files."""

from contextlib import ExitStack, contextmanager
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import urlencode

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
    def fill(url, item, read_video_page=None):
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
    pair = [
        {**{"date": None, "title": item["url"]}, **item, "last_viewed": None},
        {**{"date": None, "title": other["url"]}, **other, "last_viewed": now},
    ]
    match_terms = dict(terms, similar_penalty=-1)
    ranked = ranking.rank("chronological", pair, now, match_terms, lazy=True)
    match = ranked.source[0].get("similar")
    return percent, match["why"] if match else None


def apply_recent_matches(items, now, terms):
    """Take the recent-match results from the ranking without reordering the fixtures."""
    ranked = ranking.rank("chronological", items, now, terms, lazy=True)
    for item, result in zip(items, ranked.source):
        item["similar"] = result["similar"]


def subscription_feed(subscription, *, post_url=None, now=None, until=None, terms=None, **options):
    url = "https://example.test/feed"
    with patch.object(server, "subscriptions", {url: {"title": "Example", **subscription}}), \
            patch.object(server, "read_entries", return_value=[url]), \
            patch.object(server, "read_folders", return_value=([], {})), patch.object(server, "ranked_cache", {}), \
            patch.object(server, "cache", {}), patch.object(server, "schedule_subscription"), ExitStack() as stack:
        if now is not None:
            stack.enter_context(patch.object(server.time, "time", return_value=now))
            active_mode = server.active_mode
            stack.enter_context(patch.object(server, "active_mode", side_effect=lambda *args: {
                **active_mode(*args), "until": until, "source": "none",
            }))
        if post_url is not None:
            return server.feed("score", post_url=post_url)
        return server.feed("score", terms=terms, subscription_url=url, **options)


def upload_list(name, data):
    handler = server.Handler.__new__(server.Handler)
    handler.path = "/api/lists?" + urlencode({"name": name})
    handler.headers = {"Content-Length": str(len(data))}
    handler.rfile = BytesIO(data)
    with patch.object(handler, "_json") as send:
        handler.do_POST()
    result = send.call_args.args[0]
    return result["error"], result.get("url")


def run_startup(directory=None, *, read_state=False, read_settings=False):
    """Run startup against the test data directory without HTTP or background work."""
    args = ["server.py", "--data-dir", str(directory or server.FEED_CACHE_FILE.parent)]
    with patch("sys.argv", args), patch.object(server, "FeedHTTPServer"), \
            patch.object(server, "feed_interval", server.feed_interval), \
            patch.object(server, "feed"), patch.object(server.socket, "socket", side_effect=OSError), \
            patch.object(server.threading, "Thread"), patch("builtins.print"), ExitStack() as stack:
        if not read_state:
            for name in ("viewed", "colors", "not_next_up"):
                stack.enter_context(patch.object(server, name, {}))
        if not read_settings:
            stack.enter_context(patch.object(server, "modes", []))
        server.main()


@contextmanager
def temporary_data_dir():
    """Use normal data-directory setup and restore the previous configuration on exit."""
    names = (*server.DATA_FILES, "SOURCE_TABLE", "SOURCE_BY_NAME")
    previous = {name: getattr(server, name) for name in names}
    with TemporaryDirectory() as directory:
        try:
            with patch.object(server, "subscriptions", {}), patch.object(server, "cache", {}), \
                    patch.object(server, "daily_limit", {}):
                run_startup(directory)
            yield
        finally:
            vars(server).update(previous)
