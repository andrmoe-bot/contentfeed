import unittest
from unittest.mock import patch

import ranking
import server


class MediaTypeReasonTest(unittest.TestCase):
    def test_each_rule_says_why(self):
        cases = [
            ({"url": "https://youtube.com/watch?v=a", "youtube": "a"}, "video", "YouTube"),
            ({"url": "https://jf.example/1", "jellyfin": {"id": "1"}}, "video", "Jellyfin"),
            ({"url": "https://www.hbomax.com/no/en/show/x/s1/e1", "hbomax": True}, "video", "HBO Max"),
            ({"url": "https://a.example/1", "video": "https://a.example/1.mp4"}, "video", "video file"),
            ({"url": "https://nb.no/items/1", "media": "video"}, "video", "video recording"),
            ({"url": "https://pod.example/1", "audio": "https://pod.example/1.mp3"}, "audio", "audio file"),
            ({"url": "https://nb.no/items/2", "media": "audio"}, "audio", "audio recording"),
            ({"url": "https://tv.nrk.no/serie/x"}, "video", "NRK TV"),
            ({"url": "https://a.example/post", "media": None}, "article", "checked"),
            ({"url": "https://a.example/post"}, None, "nothing has checked"),
        ]
        for item, kind, words in cases:
            with self.subTest(item=item):
                got_kind, reason = ranking.media_type_reason(item)
                self.assertEqual(got_kind, kind)
                self.assertIn(words, reason)
                self.assertEqual(ranking.media_type(item), kind)

    def test_not_known_until_checked_wherever_it_is(self):
        # No rule for any one site: a post with no sign of what it is has no type until something checks it
        for url in ("https://a.example/x", "https://www.nb.no/items/URN:NBN:no-nb_dra_1994-12998P"):
            with self.subTest(url=url):
                self.assertIsNone(ranking.media_type({"url": url}))
                self.assertIsNone(ranking.media_type({"url": url, "loading": True}))
                self.assertEqual(ranking.media_type({"url": url, "media": None}), "article")
                self.assertEqual(ranking.media_type({"url": url, "media": "audio"}), "audio")

    def test_no_points_for_a_type_not_known_yet(self):
        terms = {**ranking.DEFAULT_TERMS, "article_bonus": 5, "audio_bonus": 5}
        item = {"url": "https://a.example/x", "sub": "https://a.example/feed", "last_viewed": None,
                "date": 0, "estimated_minutes": 10}
        labels = [label for label, _ in ranking.score(item, 0, terms)]
        self.assertNotIn("article", labels)
        self.assertNotIn("audio", labels)

    def test_the_first_rule_that_applies_wins(self):
        item = {"url": "https://youtube.com/watch?v=a", "youtube": "a", "audio": "https://a.example/a.mp3"}
        self.assertEqual(ranking.media_type_reason(item), ("video", "a YouTube video"))


class SubPostTest(unittest.TestCase):
    URL = "https://www.nb.no/items/URN:NBN:no-nb_dra_1994-12998P"

    def tearDown(self):
        server.cache.pop(self.URL, None)

    def test_a_feeds_post_gets_the_kind_of_recording_from_its_page(self):
        server.cache[self.URL] = {"url": self.URL, "media": "audio", "title": "From the page"}
        post = server.sub_post({"source": "feed"}, {"url": self.URL, "title": "From the feed"})
        self.assertEqual(ranking.media_type(post), "audio")
        self.assertEqual(post["title"], "From the feed")  # what the feed says wins

    def test_cached_direct_image_is_no_longer_a_preview_or_media_type(self):
        server.cache[self.URL] = {"url": self.URL, "image": self.URL, "media": None}
        post = server.sub_post({"source": "feed"}, {"url": self.URL})
        self.assertNotIn("image", post)
        self.assertEqual(ranking.media_type(post), "article")

    def test_what_the_feed_says_wins(self):
        server.cache[self.URL] = {"url": self.URL, "media": "audio"}
        post = server.sub_post({"source": "feed"}, {"url": self.URL, "media": "video"})
        self.assertEqual(post["media"], "video")

    def test_a_pages_post_gets_its_length_from_its_page_s_fetch(self):
        # Read with the page's list as the time to read it, before its video file's length was read
        server.cache[self.URL] = {"url": self.URL, "media": "video", "estimated_minutes": 229.5}
        post = {"url": self.URL, "estimated_minutes": 1}
        self.assertEqual(server.sub_post({"source": "page"}, post)["estimated_minutes"], 229.5)
        self.assertEqual(server.sub_post({"source": "feed"}, post)["estimated_minutes"], 1)  # a feed's says
        server.cache[self.URL] = {"url": self.URL, "media": None}  # not fetched yet, or no length found
        self.assertEqual(server.sub_post({"source": "page"}, post)["estimated_minutes"], 1)


class MediaTypeCountsTest(unittest.TestCase):
    def counts(self, posts):
        with patch.object(server, "read_entries", return_value=["sub"]), \
                patch.object(server, "read_folders", return_value=([], {})), \
                patch.object(server, "cache", {}), patch.object(server, "subscriptions", {"sub": {"items": posts}}):
            return server.subscription_status()[0]["media_types"]

    def test_types_and_rules_most_posts_first(self):
        posts = [
            {"url": "https://pod.example/1", "title": "Episode 1", "audio": "https://pod.example/1.mp3"},
            {"url": "https://pod.example/2", "title": "Episode 2", "audio": "https://pod.example/2.mp3"},
            {"url": "https://nb.no/items/3", "title": "Radio", "media": "audio"},
            {"url": "https://pod.example/news", "media": None},
            {"url": "https://cal.example/1", "title": "A task", "calendar_kind": "task"},  # has no media type
        ]
        counts = self.counts(posts)
        self.assertEqual([(t["type"], t["count"]) for t in counts], [("audio", 3), ("article", 1)])
        self.assertEqual([(r["count"], r["example"]) for r in counts[0]["reasons"]],
                         [(2, "Episode 1"), (1, "Radio")])
        self.assertEqual(counts[1]["reasons"][0]["example"], "https://pod.example/news")  # no title

    def test_not_known_yet_comes_last(self):
        posts = [{"url": "https://a.example/a", "title": "A"}, {"url": "https://b.example/b", "title": "B"},
                 {"url": "https://a.example/post", "title": "C", "media": None}]
        self.assertEqual([(t["type"], t["count"]) for t in self.counts(posts)], [("article", 1), (None, 2)])

    def test_no_posts(self):
        self.assertEqual(self.counts([]), [])
