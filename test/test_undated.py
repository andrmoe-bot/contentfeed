"""A post whose date is unknown waits outside the main feed instead of being given one (see
server.missing_details); first_seen, once used as its date, is gone."""

import time
from unittest.mock import patch

import ranking
import server
from .test_server import ServerCase


class UndatedPostTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.undated = {"url": "https://example.com/undated", "title": "Undated", "published": None,
                        "estimated_minutes": 7, "media": None}
        server.subscriptions[self.url]["items"].append(self.undated)
        self.fetched_long_ago(self.undated)
        # Every part of ranking that reads a date: age points, age similarity and spreading by it.
        ranking.TERMS.update(age_per_year=-1, similar_age_weight=1, similar_length_weight=1,
                             above_similarity_penalty=-10)

    def test_an_undated_post_counts_as_missing_details(self):
        self.assertTrue(server.missing_details(self.undated))
        self.assertFalse(server.missing_details({**self.undated, "published": 1_000_000}))
        # Posts whose details can't be fetched stay in the main feed without a date.
        self.assertFalse(server.missing_details({**self.undated, "jellyfin": {"id": "1"}}))

    def test_it_waits_outside_the_main_feed(self):
        result = server.feed("score")
        self.assertEqual([p["url"] for p in result["items"]], [self.post["url"]])
        self.assertEqual(result["waiting"], 1)

    def test_its_subscriptions_page_lists_it_without_a_date(self):
        result = server.feed("score", subscription_url=self.url)
        self.assertEqual([p["url"] for p in result["incomplete"]], [self.undated["url"]])
        self.assertIsNone(result["incomplete"][0]["date"])
        self.assertNotIn("added", result["incomplete"][0])
        self.assertEqual({p["url"] for p in result["items"]}, {self.post["url"], self.undated["url"]})

    def test_its_age_is_left_out_of_similarity(self):
        item, other = ({**p, "date": p["published"], "sub": self.url} for p in (self.undated, self.post))
        now = time.time()
        percent, reason = ranking.similarity(item, other, ranking.TERMS, now)
        self.assertIn("age unknown; using length only", reason)
        length_only = round(50 + 0.5 * 100 * 5 / 7)  # the base, plus the remainder times the lengths' ratio
        self.assertEqual(percent, length_only)
        age = ranking.similarity_breakdown(item, other, ranking.TERMS, now)["components"][0]
        self.assertEqual((age["label"], age["percent"]), ("Age", None))
        self.assertEqual(server.feed("score", post_url=self.undated["url"])["item"]["date"], None)

    def test_its_page_date_lets_it_in(self):
        server.cache[self.undated["url"]]["published"] = 2_000_000
        with server.lock:
            server.state_version += 1
        self.assertEqual(server.feed("score")["waiting"], 0)


class FirstSeenTests(ServerCase):
    def test_merging_keeps_no_first_seen_and_puts_undated_posts_last(self):
        dated, undated = {"url": "https://a.example/1", "published": 5}, {"url": "https://a.example/2", "published": None}
        merged = server.merge_posts([{**dated, "first_seen": 1}], [undated, dated], now=10)
        self.assertEqual(merged, [dated, undated])

    def test_saved_posts_lose_it_when_loaded(self):
        server.subscriptions[self.url]["items"][0]["first_seen"] = 1
        server.save_json(server.FEED_CACHE_FILE, server.subscriptions)
        args = ["server.py", "--data-dir", str(server.FEED_CACHE_FILE.parent)]
        with patch("sys.argv", args), patch.object(server, "FeedHTTPServer"), \
                patch.object(server, "feed_interval", server.feed_interval), \
                patch.object(server, "feed"), patch.object(server, "lan_addresses", return_value=[]), \
                patch.object(server.threading, "Thread"), patch("builtins.print"):
            server.main()
        self.assertNotIn("first_seen", server.subscriptions[self.url]["items"][0])
        self.assertNotIn("first_seen", server.load_json(server.FEED_CACHE_FILE)[self.url]["items"][0])
