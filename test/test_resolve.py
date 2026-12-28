"""A subscription's post as the feed shows it: its source's word and its page's, by one rule a field
(see server.sub_post)."""

import unittest
from unittest.mock import patch

import ranking
import server

URL = "https://blog.example/posts/1"
PAGE = {"url": URL, "title": "Page title", "description": "Page description", "image": "https://blog.example/p.jpg",
        "published": 2_000_000, "media": None, "estimated_minutes": 6}


def resolve_post(subscription, post, page):
    with patch.object(server, "cache", {post["url"]: page}):
        return server.sub_post(subscription, post)


class ResolveTests(unittest.TestCase):
    def test_the_sources_word_wins(self):
        post = {"url": URL, "title": "Feed title", "description": "Feed description", "image": "https://f.example/i.jpg",
                "published": 1_000_000, "media": "video", "estimated_minutes": 3}
        for source in ("feed", "list", "nrk"):
            with self.subTest(source=source):
                self.assertEqual(resolve_post({"source": source}, post, PAGE), post)

    def test_the_page_fills_in_what_the_source_doesnt_say(self):
        for source in ("feed", "list", "page", "nrk"):
            with self.subTest(source=source):
                post = resolve_post({"source": source}, {"url": URL, "title": URL, "description": "", "published": None}, PAGE)
                self.assertEqual({k: post[k] for k in PAGE}, PAGE)
                self.assertEqual(ranking.media_type(post), "article")
                self.assertFalse(server.missing_details(post))

    def test_a_post_known_only_by_its_address_is_its_page(self):
        self.assertEqual(resolve_post({"source": "feed"}, {"url": URL}, PAGE), PAGE)

    def test_without_a_page_the_post_is_as_its_source_said(self):
        post = {"url": URL, "title": "Feed title", "published": None}
        self.assertEqual(resolve_post({"source": "feed"}, post, {}), post)

    def test_an_approximate_date_gives_way_to_the_pages(self):
        post = resolve_post({"source": "feed"}, {"url": URL, "published": 1_000_000, "date_approx": True}, PAGE)
        self.assertEqual(post["published"], 2_000_000)
        self.assertNotIn("date_approx", post)

    def test_a_page_subscriptions_length_is_its_pages(self):
        post = {"url": URL, "estimated_minutes": 1}
        self.assertEqual(resolve_post({"source": "page"}, post, PAGE)["estimated_minutes"], 6)
        self.assertEqual(resolve_post({"page": True}, post, PAGE)["estimated_minutes"], 6)  # a feed that's gone
        self.assertEqual(resolve_post({"source": "feed"}, post, PAGE)["estimated_minutes"], 1)
