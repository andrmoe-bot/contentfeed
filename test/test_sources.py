"""The kinds of subscription as a table (see server.Source): read with what was saved about them, or
from scratch with nothing."""

import json
import unittest
from contextlib import ExitStack
from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlparse

import server
from .support import temporary_data_dir

PRIOR = {"feed_url": "https://blog.example/feed.xml", "etag": "e1", "modified": "m1",
         "items": [{"url": "https://blog.example/1", "published": 5}]}


class SourceTableTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(temporary_data_dir())

    def test_every_saved_kind_has_an_entry(self):
        self.assertEqual(set(server.SOURCE_BY_NAME), {"list", "nrk", "nb", "hbomax", "jellyfin",
                                               "audiobookshelf", "caldav", "feed", "fdr", "page", "youtube"})

    def test_nb_newspaper_search_reads_only_matching_series(self):
        url = "https://www.nb.no/search?mediatype=aviser&series.exact=Salten"
        hits = [
            {"id": "issue", "metadata": {"title": "Salten ", "series": ["Salten"],
                                         "originInfo": {"issued": "19600621"}}},
            {"id": "other", "metadata": {"title": "Saltenposten", "series": ["Saltenposten"]}},
        ]
        pages = [BytesIO(json.dumps({"page": {"totalPages": 2, "totalElements": 2},
                                    "_embedded": {"items": [hit]}}).encode()) for hit in reversed(hits)]
        with patch.object(server.nb, "open_url", side_effect=pages) as opened:
            source, result = server.read_source(url, None, False)
        self.assertEqual(source, "nb")
        self.assertEqual(result["title"], "Salten")
        self.assertEqual([item["url"] for item in result["items"]], ["https://www.nb.no/items/issue"])
        self.assertIsNotNone(result["items"][0]["published"])
        params = parse_qs(urlparse(opened.call_args.args[0]).query)
        self.assertEqual(params["filter"], ["mediatype:aviser", 'series:"Salten"'])
        self.assertEqual(params["sort"], ["date,desc", "otherid,asc"])
        self.assertEqual([parse_qs(urlparse(call.args[0]).query)["page"]
                          for call in opened.call_args_list], [["0"], ["1"]])

    def test_nb_splits_searches_beyond_catalogue_paging_limit(self):
        def open_page(url, accept):
            filters = parse_qs(urlparse(url).query)["filter"]
            partition = next((value for value in filters if value.startswith("sesamid:")), "")
            if not partition:
                result = {"page": {"totalPages": 52, "totalElements": 2}}
            else:
                items = [{"id": "a1"}, {"id": "a2"}] if partition == "sesamid:a*" else []
                result = {"page": {"totalPages": int(bool(items)), "totalElements": len(items)},
                          "_embedded": {"items": items}}
            return BytesIO(json.dumps(result).encode())

        with patch.object(server.nb, "open_url", side_effect=open_page) as opened:
            hits = server.nb.catalog_hits([("filter", "mediatype:aviser")])
        self.assertEqual(set(hits), {"a1", "a2"})
        self.assertEqual(opened.call_count, 17)

    def test_nb_catalogue_media_types_and_search_filters(self):
        for media_type, key, term, media in (
            ("bøker", "series.exact", "Norges offentlige utredninger", "article"),
            ("tidsskrift", "title.exact", "Samtiden", "article"),
            ("film", "q", "Norge", "video"),
            ("radio", "q", "Dagsnytt", "audio"),
        ):
            with self.subTest(media_type=media_type):
                url = "https://www.nb.no/search?" + urlencode({"mediatype": media_type, key: term})
                issue = {"id": "item", "metadata": {"title": "Catalogue title",
                         "titleInfos": [{"title": term, "type": "alternative"}], "series": [term]}}
                body = json.dumps({"page": {"totalPages": 1, "totalElements": 1},
                                   "_embedded": {"items": [issue]}}).encode()
                with patch.object(server.nb, "open_url", return_value=BytesIO(body)) as opened:
                    source, result = server.read_source(url, None, False)
                params = parse_qs(urlparse(opened.call_args.args[0]).query)
                self.assertEqual(source, "nb")
                self.assertEqual(result["items"][0]["media"], media)
                self.assertIn(f"mediatype:{media_type}", params["filter"])
                if key == "q":
                    self.assertEqual(params["q"], [term])
                else:
                    self.assertIn(f'{key.split(".")[0]}:"{term}"', params["filter"])

    def test_a_feed_with_a_prior_is_asked_whether_it_changed(self):
        with patch.object(server.source_utils, "fetch", return_value=None) as fetch:
            self.assertEqual(server.read_source("https://blog.example/", {**PRIOR, "source": "feed"}, False), ("feed", None))
        fetch.assert_called_once_with("https://blog.example/feed.xml", "e1", "m1")

    def test_youtube_subscription_detection(self):
        channel_feed = "https://www.youtube.com/feeds/videos.xml?channel_id=UCabc"
        playlist_feed = "https://www.youtube.com/feeds/videos.xml?playlist_id=PLabc"
        for url, feed_url in (
            ("https://www.youtube.com/channel/UCabc/videos", channel_feed),
            ("https://www.youtube.com/playlist?list=PLabc", playlist_feed),
            (channel_feed, channel_feed),
        ):
            with self.subTest(url=url), patch.object(server.source_utils, "fetch", return_value={"feed_url": feed_url}) as fetch:
                self.assertEqual(server.read_source(url, None, False), ("youtube", {"feed_url": feed_url}))
                fetch.assert_called_once_with(feed_url)

        handle = "https://www.youtube.com/@channel"
        page = BytesIO(b'<script>{"externalId":"UCabc"}</script>')
        page.geturl = lambda: handle
        with patch.object(server.source_utils, "open_url", return_value=page), \
                patch.object(server.source_utils, "fetch", return_value={"feed_url": channel_feed}) as fetch:
            self.assertEqual(server.read_source(handle, None, False), ("youtube", {"feed_url": channel_feed}))
            fetch.assert_called_once_with(channel_feed)

    def test_existing_youtube_feed_keeps_its_url_and_validators(self):
        url = "https://example.com/old-youtube-link"
        feed_url = "https://www.youtube.com/feeds/videos.xml?channel_id=UCabc"
        prior = {**PRIOR, "source": "feed", "feed_url": feed_url, "older_loaded": 1}
        with patch.object(server.source_utils, "fetch", return_value=None) as fetch:
            self.assertEqual(server.read_source(url, prior, False), ("youtube", None))
            fetch.assert_called_once_with(feed_url, "e1", "m1")

    def test_with_no_prior_its_found_again_and_read_whole(self):
        with patch.object(server.caldav, "fetch", side_effect=server.caldav.CalDAVError("not a calendar")), \
                patch.object(server.source_utils, "discover", return_value="https://blog.example/new.xml") as discover, \
                patch.object(server.source_utils, "fetch", return_value={"items": []}) as fetch:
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
