"""The kinds of subscription as a table (see server.Source): read with what was saved about them, or
from scratch with nothing."""

import unittest
from unittest.mock import patch

import server

PRIOR = {"feed_url": "https://blog.example/feed.xml", "etag": "e1", "modified": "m1",
         "items": [{"url": "https://blog.example/1", "published": 5}], "scholar_checked": 0}


class SourceTableTests(unittest.TestCase):
    def test_every_saved_kind_has_an_entry(self):
        self.assertEqual(set(server.SOURCE_BY_NAME), {"list", "nrk", "hbomax", "citations", "scholar", "jellyfin",
                                               "audiobookshelf", "caldav", "feed", "page"})

    def test_a_feed_with_a_prior_is_asked_whether_it_changed(self):
        with patch.object(server.feeds, "fetch", return_value=None) as fetch:
            self.assertEqual(server.read_source("https://blog.example/", {**PRIOR, "source": "feed"}, False), ("feed", None))
        fetch.assert_called_once_with("https://blog.example/feed.xml", "e1", "m1")

    def test_with_no_prior_its_found_again_and_read_whole(self):
        with patch.object(server.caldav, "fetch", side_effect=server.caldav.CalDAVError("not a calendar")), \
                patch.object(server.feeds, "discover", return_value="https://blog.example/new.xml") as discover, \
                patch.object(server.feeds, "fetch", return_value={"items": []}) as fetch:
            self.assertEqual(server.read_source("https://blog.example/", None, False), ("feed", {"items": []}))
        discover.assert_called_once_with("https://blog.example/")
        fetch.assert_called_once_with("https://blog.example/new.xml")  # no etag: the whole feed

    def test_posts_it_has_are_read_again_only_with_no_prior(self):
        url = "https://tv.nrk.no/serie/skam"
        with patch.object(server.nrk, "fetch", return_value={"items": []}) as fetch:
            server.read_source(url, {**PRIOR, "source": "nrk"}, False)
            server.read_source(url, None, False)
        self.assertEqual([c.args for c in fetch.call_args_list], [(url, {"https://blog.example/1"}), (url, set())])
        with patch.object(server.pages, "fetch", return_value={"items": []}) as fetch:
            server.read_source("https://blog.example/", {**PRIOR, "source": "page"}, False)
        fetch.assert_called_once_with("https://blog.example/", {"https://blog.example/1"})

    def test_scholar_waits_unless_forced_or_from_scratch(self):
        url = "https://scholar.google.com/citations?user=abcDEF12AAAJ"
        prior = {**PRIOR, "source": "scholar", "scholar_checked": server.time.time()}
        with patch.object(server.scholar, "fetch", return_value={"items": []}) as fetch:
            self.assertEqual(server.read_source(url, prior, False), ("scholar", None))
            server.read_source(url, prior, True)
            server.read_source(url, None, False)
        self.assertEqual([c.args for c in fetch.call_args_list],
                         [(url, {"https://blog.example/1": 5}), (url,)])


if __name__ == "__main__":
    unittest.main()
