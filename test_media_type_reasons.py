import unittest

import ranking
import server


class MediaTypeReasonTest(unittest.TestCase):
    def test_each_rule_says_why(self):
        cases = [
            ({"url": "https://youtube.com/watch?v=a", "youtube": "a"}, "video", "YouTube"),
            ({"url": "https://jf.example/1", "jellyfin": {"id": "1"}}, "video", "Jellyfin"),
            ({"url": "https://a.example/1", "video": "https://a.example/1.mp4"}, "video", "video file"),
            ({"url": "https://nb.no/items/1", "media": "video"}, "video", "video recording"),
            ({"url": "https://pod.example/1", "audio": "https://pod.example/1.mp3"}, "audio", "audio file"),
            ({"url": "https://nb.no/items/2", "media": "audio"}, "audio", "audio recording"),
            ({"url": "https://tv.nrk.no/serie/x"}, "video", "NRK TV"),
            ({"url": "https://a.example/p.jpg", "image": "https://a.example/p.jpg"}, "image", "picture"),
            ({"url": "https://a.example/post"}, "article", "none of the rules"),
        ]
        for item, kind, words in cases:
            with self.subTest(item=item):
                got_kind, reason = ranking.media_type_reason(item)
                self.assertEqual(got_kind, kind)
                self.assertIn(words, reason)
                self.assertEqual(ranking.media_type(item), kind)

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
        self.assertEqual(post["title"], "From the feed")  # only the kind is taken from the page

    def test_what_the_feed_says_wins(self):
        server.cache[self.URL] = {"url": self.URL, "media": "audio"}
        post = server.sub_post({"source": "feed"}, {"url": self.URL, "media": "video"})
        self.assertEqual(post["media"], "video")


class MediaTypeCountsTest(unittest.TestCase):
    def test_types_and_rules_most_posts_first(self):
        posts = [
            {"url": "https://pod.example/1", "title": "Episode 1", "audio": "https://pod.example/1.mp3"},
            {"url": "https://pod.example/2", "title": "Episode 2", "audio": "https://pod.example/2.mp3"},
            {"url": "https://nb.no/items/3", "title": "Radio", "media": "audio"},
            {"url": "https://pod.example/news"},
        ]
        counts = server.media_type_counts(posts)
        self.assertEqual([(t["type"], t["count"]) for t in counts], [("audio", 3), ("article", 1)])
        self.assertEqual([(r["count"], r["example"]) for r in counts[0]["reasons"]],
                         [(2, "Episode 1"), (1, "Radio")])
        self.assertEqual(counts[1]["reasons"][0]["example"], "https://pod.example/news")  # no title

    def test_no_posts(self):
        self.assertEqual(server.media_type_counts([]), [])


if __name__ == "__main__":
    unittest.main()
