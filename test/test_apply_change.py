"""The one way a subscription's saved entry changes (see server.apply_change), and a page that says
it's gone (see server.refresh)."""

import copy
import urllib.error
from unittest.mock import patch

import server
from .support import fetch_post_metadata
from .test_server import ServerCase


class ApplyChangeTests(ServerCase):
    def urls(self):
        return [p["url"] for p in server.subscriptions[self.url]["items"]]

    def test_a_change_is_saved_and_counted(self):
        post = {"url": "https://example.com/2", "published": 2_000_000}
        self.assertTrue(server.apply_change(self.url, lambda s: {**s, "items": [post, *s["items"]]}))
        self.assertEqual(self.urls(), [post["url"], self.post["url"]])
        self.assertEqual(server.daily_limit["added"], 1)
        self.assertIn(post["url"], server.FEED_CACHE_FILE.read_text())

    def test_past_the_daily_limit_nothing_is_saved(self):
        with patch.object(server, "DAILY_CHANGE_LIMIT", 0):
            self.assertFalse(server.apply_change(self.url, lambda s: {**s, "items": []}))
        self.assertEqual(self.urls(), [self.post["url"]])
        self.assertTrue(server.daily_limit["paused"])

    def test_none_leaves_it(self):
        before = copy.deepcopy(server.subscriptions)
        self.assertFalse(server.apply_change(self.url, lambda s: None))
        self.assertEqual(server.subscriptions, before)

    def test_a_refresh_keeps_what_was_saved_while_it_read_its_source(self):
        older = {"url": "https://example.com/older", "published": 500_000}

        def fetch(*args):  # meanwhile, older videos are loaded (see load_older)
            server.apply_change(self.url, lambda s: {**s, "items": [*s["items"], older]})
            return {"title": "Example", "items": [copy.deepcopy(self.post)]}
        with patch.object(server.source_utils, "fetch", side_effect=fetch):
            server.refresh_subscription(self.url)
        self.assertEqual(self.urls(), [self.post["url"], older["url"]])


class GoneTests(ServerCase):
    def fetch(self, code):
        error = urllib.error.HTTPError("https://example.com/post", code, "", {}, None)
        with patch.object(server.source_utils, "open_url", side_effect=error):
            return fetch_post_metadata("https://example.com/post")

    def test_a_page_that_says_its_gone(self):
        for code in (404, 410):
            with self.subTest(code=code):
                self.assertTrue(self.fetch(code)["gone"])

    def test_a_page_that_failed_isnt_gone(self):
        for code in (403, 500, 503):
            with self.subTest(code=code):
                result = self.fetch(code)
                self.assertNotIn("gone", result)
                self.assertIn(str(code), result["error"])
