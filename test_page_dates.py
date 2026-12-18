"""A post's date from its own page, for a subscription whose source gives none (see server.sub_post)."""

import unittest
from unittest import mock

import server
import test_content_length

PAGE = "https://blog.example/posts/1"
DAY = 1_772_712_000  # 2026-03-05T12:00:00Z


def fetch(html: str) -> dict:
    """fetch_metadata of PAGE, served as html."""
    page = test_content_length.Response(html.encode(), "text/html; charset=utf-8", PAGE)
    with mock.patch.object(server.feeds, "open_url", return_value=page):
        return server.fetch_metadata(PAGE)


class PageDateTests(unittest.TestCase):
    def test_each_place_a_page_states_its_date(self):
        for head in ('<meta property="article:published_time" content="2026-03-05T12:00:00Z">',
                     '<meta itemprop="datePublished" content="2026-03-05T12:00:00+00:00">',
                     '<script type="application/ld+json">{"@type": "BlogPosting", '
                     '"datePublished": "2026-03-05T12:00:00Z"}</script>',
                     '<p>Posted <time datetime="2026-03-05T12:00:00Z">March 5</time></p>'):
            with self.subTest(head=head):
                self.assertEqual(fetch(head + "<p>Some text.</p>")["published"], DAY)

    def test_a_date_only_written_in_the_text_is_not_taken(self):
        result = fetch("<p>On March 5, 2026 we went to the sea.</p>")
        self.assertNotIn("published", result)


class SubPostDateTests(unittest.TestCase):
    def sub_post(self, post: dict, source: str = "feed") -> dict:
        page = {"url": PAGE, "published": DAY, "media": None}
        with mock.patch.dict(server.cache, {PAGE: page}, clear=True):
            return server.sub_post({"source": source, "title": "Blog"}, post)

    def test_a_post_without_a_date_takes_its_pages(self):
        for source in ("feed", "page", "nrk"):
            with self.subTest(source=source):
                post = self.sub_post({"url": PAGE, "title": "Post", "published": None, "first_seen": 5})
                self.assertEqual(post["published"], DAY)
                self.assertEqual(server.post_date(post), DAY)

    def test_an_approximate_date_gives_way_to_the_pages(self):
        post = self.sub_post({"url": PAGE, "title": "Post", "published": DAY - 86400 * 30, "date_approx": True,
                              "estimated_minutes": 5, "first_seen": 5})
        self.assertEqual(post["published"], DAY)
        self.assertNotIn("date_approx", post)
        self.assertFalse(server.missing_details(post))

    def test_a_date_the_source_gives_is_kept(self):
        post = self.sub_post({"url": PAGE, "title": "Post", "published": DAY - 86400, "first_seen": 5})
        self.assertEqual(post["published"], DAY - 86400)

    def test_a_page_without_a_date_changes_nothing(self):
        with mock.patch.dict(server.cache, {PAGE: {"url": PAGE, "media": None}}, clear=True):
            post = server.sub_post({"source": "feed"}, {"url": PAGE, "published": None, "date_approx": True})
        self.assertIsNone(post["published"])
        self.assertTrue(post["date_approx"])


if __name__ == "__main__":
    unittest.main()
