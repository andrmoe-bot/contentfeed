import time
import unittest
from unittest.mock import patch

import server
from test_server import ServerCase

YEAR = 365 * 86400


class TagRuleTests(ServerCase):
    """Tagging a subscription's posts that meet a rule on one of their details."""

    def setUp(self):
        super().setUp()
        now = time.time()
        self.old_video = {"url": "https://www.youtube.com/watch?v=a", "title": "An Old Talk", "youtube": "a",
                          "description": "About tides", "published": now - 3 * YEAR, "estimated_minutes": 90,
                          "first_seen": now}
        self.new_episode = {"url": "https://example.com/ep.mp3", "title": "New episode", "audio": "https://example.com/ep.mp3",
                            "description": "", "published": now - 86400, "estimated_minutes": 30, "first_seen": now}
        self.paper = {"url": "https://arxiv.org/abs/1", "title": "A paper", "description": "Tidal models",
                      "authors": ["Ada Lovelace", "Alan Turing"], "published": None, "first_seen": now, "media": None}
        self.posts = [self.old_video, self.new_episode, self.paper]
        server.subscriptions[self.url]["items"] = self.posts

    def tag(self, field, op, value, color="red"):
        body, status = server.tag_posts_api({"url": self.url, "field": field, "op": op, "value": value, "tag": color})
        self.assertEqual(status, 200, body)
        return body["marked"]

    def tagged(self):
        return {p["url"]: server.colors[p["url"]] for p in self.posts if p["url"] in server.colors}

    def test_each_field_and_comparison(self):
        cases = [
            ("age", "over", YEAR, [self.old_video]),  # the paper has no date
            ("age", "under", YEAR, [self.new_episode]),
            ("length", "over", 60, [self.old_video]),  # the paper's length isn't known
            ("length", "under", 60, [self.new_episode]),
            ("title", "contains", "old", [self.old_video]),  # ignoring case
            ("title", "lacks", "OLD", [self.new_episode, self.paper]),
            ("description", "contains", "tid", [self.old_video, self.paper]),
            ("description", "lacks", "tid", [self.new_episode]),  # an empty description has no text
            ("author", "contains", "turing", [self.paper]),
            ("author", "lacks", "turing", []),  # only the paper has an author list
            ("address", "contains", "youtube.com", [self.old_video]),
            ("type", "is", "audio", [self.new_episode]),
            ("type", "isnt", "video", [self.new_episode, self.paper]),
        ]
        for field, op, value, expected in cases:
            with self.subTest(field=field, op=op):
                server.colors.clear()
                self.assertEqual(self.tag(field, op, value), len(expected))
                self.assertEqual(self.tagged(), {p["url"]: "red" for p in expected})

    def test_chooses_the_tag(self):
        self.tag("type", "is", "video", "white")
        self.assertEqual(self.tagged(), {self.old_video["url"]: "white"})

    def test_types_are_the_rankings_media_types(self):
        # Jellyfin, a page's video file and NRK TV are video, as ranking.media_type says; a paper is an article
        jellyfin = {"url": "https://jf.example/1", "title": "Film", "jellyfin": {"id": "1"}, "published": None, "first_seen": 0}
        nrk = {"url": "https://tv.nrk.no/serie/x/1", "title": "Episode", "published": None, "first_seen": 0}
        self.posts += [jellyfin, nrk]
        self.assertEqual(self.tag("type", "is", "video"), 3)
        self.assertEqual(self.tag("type", "is", "article", "white"), 1)
        self.assertEqual(self.tagged()[self.paper["url"]], "white")

    def test_kind_of_recording_from_the_page_cache(self):
        # A radio programme at the National Library, which the feed links to but doesn't say is audio
        radio = {"url": "https://www.nb.no/items/URN:NBN:no-nb_dra_1994-12998P", "title": "Fred på jordi",
                 "published": None, "first_seen": 0}
        self.posts.append(radio)
        server.cache[radio["url"]] = {"url": radio["url"], "media": "audio"}
        self.assertEqual(self.tag("type", "is", "audio"), 2)
        self.assertIn(radio["url"], self.tagged())

    def test_a_type_not_known_yet_meets_no_rule(self):
        # Like a length not known yet: neither "is" nor "isn't" any type
        radio = {"url": "https://www.nb.no/items/URN:NBN:no-nb_dra_2", "title": "Radio", "published": None, "first_seen": 0}
        self.posts.append(radio)
        self.tag("type", "isnt", "video")
        self.tag("type", "is", "article")
        self.assertNotIn(radio["url"], self.tagged())

    def test_tagged_posts_keep_their_tag(self):
        server.colors[self.old_video["url"]] = "green"
        self.assertEqual(self.tag("length", "over", 0), 1)
        self.assertEqual(self.tagged(), {self.old_video["url"]: "green", self.new_episode["url"]: "red"})

    def test_length_from_the_page_cache(self):
        del self.new_episode["estimated_minutes"]
        server.cache[self.new_episode["url"]] = {"estimated_minutes": 45}
        self.assertEqual(self.tag("length", "over", 40), 2)

    def test_rejects_bad_rules(self):
        for body in ({"field": "colour", "op": "is", "value": "x"},
                     {"field": "age", "op": "contains", "value": "x"},
                     {"field": "age", "op": "over", "value": "soon"},
                     {"field": "length", "op": "under", "value": -1},
                     {"field": "title", "op": "contains", "value": "  "},
                     {"field": "type", "op": "is", "value": "podcast"},
                     {"field": "title", "op": "contains", "value": "x", "tag": "blue"}):
            with self.subTest(body=body):
                _, status = server.tag_posts_api({"url": self.url, "tag": "red", **body})
                self.assertEqual(status, 400)
        self.assertEqual(server.colors, {})

    def test_unknown_subscription(self):
        body, status = server.tag_posts_api({"url": "https://elsewhere.example/feed", "field": "title",
                                             "op": "contains", "value": "a", "tag": "red"})
        self.assertEqual(status, 404)
        self.assertEqual(server.colors, {})


    def untag(self, posts, color="red", url=None):
        return server.untag_posts_api({"url": url or self.url, "posts": posts, "tag": color})

    def test_undo_removes_the_tags_it_gave(self):
        server.colors[self.paper["url"]] = "green"  # tagged before, so the rule leaves it alone
        body, _ = server.tag_posts_api({"url": self.url, "field": "length", "op": "over", "value": 0, "tag": "red"})
        self.assertEqual(sorted(body["tagged"]), sorted([self.old_video["url"], self.new_episode["url"]]))
        body, status = self.untag(body["tagged"])
        self.assertEqual((status, body["untagged"]), (200, 2))
        self.assertEqual(self.tagged(), {self.paper["url"]: "green"})

    def test_undo_keeps_tags_changed_since(self):
        body, _ = server.tag_posts_api({"url": self.url, "field": "length", "op": "over", "value": 0, "tag": "red"})
        server.colors[self.old_video["url"]] = "white"
        self.assertEqual(self.untag(body["tagged"])[0]["untagged"], 1)
        self.assertEqual(self.tagged(), {self.old_video["url"]: "white"})

    def test_undo_only_touches_the_subscriptions_posts(self):
        server.colors["https://elsewhere.example/post"] = "red"
        self.assertEqual(self.untag(["https://elsewhere.example/post"])[0]["untagged"], 0)
        self.assertEqual(server.colors, {"https://elsewhere.example/post": "red"})

    def test_undo_rejects_bad_requests(self):
        for posts, color in (("https://a", "red"), ([1], "red"), ([], "blue")):
            with self.subTest(posts=posts, color=color):
                self.assertEqual(self.untag(posts, color)[1], 400)
        self.assertEqual(self.untag([], url="https://elsewhere.example/feed")[1], 404)


if __name__ == "__main__":
    unittest.main()
