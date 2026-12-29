import json
import unittest
from contextlib import ExitStack
from urllib.error import HTTPError
from unittest.mock import patch

from subscription_sources import hbomax
import server
from .support import fetch_post_metadata, temporary_data_dir
from .test_content_length import Response


URL = "https://www.hbomax.com/no/en/show/e6e7bad9-d48d-4434-b334-7c651ffc4bdf"
MOVIE_URL = "https://www.hbomax.com/no/en/movie/48674b82-9076-4080-a40c-379efad5eb89"


def page():
    show = {
        "hbomaxId": "e6e7bad9-d48d-4434-b334-7c651ffc4bdf",
        "title": {"full": "Example Show"},
        "seasons": [{"seasonId": "season-1", "seasonNumber": 1, "episodes": [
            {"episodeNumber": 2, "episodeUrl": "/no/en/show/e6e7bad9-d48d-4434-b334-7c651ffc4bdf/s1/e2-id",
             "title": {"full": "Second"}, "summary": {"full": "A summary"},
             "images": {"default": "https://image.example/2.jpg"},
             "offeringDates": {"startDate": "2025-01-01T00:00:00Z", "endDate": "2032-01-01T00:00:00Z"}},
            {"episodeNumber": 1, "episodeUrl": "/no/en/show/e6e7bad9-d48d-4434-b334-7c651ffc4bdf/s1/e1-id",
             "title": {"short": "First"}, "offeringDates": {"startDate": "2025-01-01T00:00:00Z"}},
            {"episodeNumber": 3, "episodeUrl": "/no/en/show/e6e7bad9-d48d-4434-b334-7c651ffc4bdf/s1/e3-id",
             "title": {"full": "Later"}, "offeringDates": {"startDate": "2035-01-01T00:00:00Z"}},
        ]}],
    }
    return ("<script id='__NEXT_DATA__' type='application/json'>" +
            json.dumps({"props": {"pageProps": {"mappedData": {"idref": show}}}}) + "</script>").encode()


class HboMaxTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(temporary_data_dir())

    def test_recognizes_show_and_episode_addresses(self):
        self.assertEqual(hbomax.show_id(URL), "e6e7bad9-d48d-4434-b334-7c651ffc4bdf")
        self.assertEqual(hbomax.show_id("https://www.hbomax.com/show/abc"), "abc")
        self.assertEqual(hbomax.show_id("https://www.hbomax.com/show/abc/s1/e1-title/id"), "abc")
        self.assertEqual(hbomax.show_id(URL + "/s1/e1-id"), "e6e7bad9-d48d-4434-b334-7c651ffc4bdf")
        self.assertIsNone(hbomax.show_id("https://example.com/no/en/show/abc"))

    def test_recognizes_hbo_movie_addresses(self):
        self.assertEqual(hbomax.movie_id(MOVIE_URL), "48674b82-9076-4080-a40c-379efad5eb89")
        self.assertIsNone(hbomax.movie_id("https://example.com/no/en/movie/abc"))

    def test_detects_collections_and_events_without_treating_them_as_shows(self):
        for route, url in (("sport", "https://www.hbomax.com/no/en/sport/2026-12-27/id"),
                           ("channel", "https://www.hbomax.com/no/en/channel/dc"),
                           ("movies", "https://www.hbomax.com/no/en/movies")):
            with self.subTest(route=route):
                self.assertEqual(hbomax.content_route(url), route)
                with self.assertRaisesRegex(hbomax.FeedError, "individual shows or movies"):
                    hbomax.HBOMaxSource({}).read(url, None, True)

    def test_catalog_builds_episode_posts_in_order_and_skips_unreleased(self):
        show, posts = hbomax.catalog(page(), URL)
        self.assertEqual(show["title"]["full"], "Example Show")
        self.assertEqual([post["episode"] for post in posts], [[1, 1], [1, 2]])
        self.assertEqual(posts[1]["sequence_url"], URL + "/s1")
        self.assertEqual(posts[1]["description"], "A summary")
        self.assertTrue(all(post["hbomax"] for post in posts))

    def test_catalog_reads_the_current_nonlocalized_page_shape(self):
        source = json.loads(page().decode().split(">", 1)[1].split("</script>", 1)[0])
        show = source["props"]["pageProps"]["mappedData"]["idref"]
        schema = {"@type": "TVSeries", "name": "Example Show"}
        data = {"props": {"pageProps": {"mappedData": {"idref8": json.dumps(schema), "idref17": show["seasons"]}}}}
        body = ("<script id='__NEXT_DATA__' type='application/json'>" + json.dumps(data) + "</script>").encode()
        parsed, posts = hbomax.catalog(body, "https://www.hbomax.com/show/e6e7bad9-d48d-4434-b334-7c651ffc4bdf")
        self.assertEqual(parsed["title"]["full"], "Example Show")
        self.assertEqual(parsed["seasons"][0]["seasonNumber"], 1)
        self.assertEqual(posts[1]["sequence_url"], "https://www.hbomax.com/show/e6e7bad9-d48d-4434-b334-7c651ffc4bdf/s1")

    def test_episode_page_supplies_runtime_to_subscription_post(self):
        _, posts = hbomax.catalog(page(), URL)
        post = posts[0]
        url = post["url"]
        for runtime, expected in (("54m", 54), ("1h 4m", 64), (None, None)):
            with self.subTest(runtime=runtime):
                data = {"props": {"pageProps": {"contentDetails": {"runtime": runtime}}}}
                body = ("<p>Episode description</p>" + "<!--" + " " * 1_000_000 + "-->"
                        + '<script id="__NEXT_DATA__">' + json.dumps(data) + "</script>").encode()
                response = Response(body, "text/html; charset=utf-8", url)
                with patch.object(server.source_utils, "open_url", return_value=response):
                    metadata = fetch_post_metadata(url)
                with patch.dict(server.cache, {url: metadata}):
                    result = server.sub_post({"source": "hbomax"}, post)
                self.assertEqual(result["estimated_minutes"], expected)
                self.assertEqual(result["media"], "video")

    def test_subscription_source_recognizes_hbomax(self):
        with patch.object(server.hbomax, "fetch", return_value={"items": []}) as fetch:
            self.assertEqual(server.read_source(URL, None, False), ("hbomax", {"items": []}))
        fetch.assert_called_once_with(URL)

    def test_unlocalized_show_retries_in_norway_after_404(self):
        url = URL.replace("/no/en", "")
        missing = HTTPError(url, 404, "Not Found", None, None)
        with patch.object(hbomax, "read_page", side_effect=[missing, (URL, page())]) as read:
            source, feed = server.read_source(url, None, False)
        self.assertEqual(source, "hbomax")
        self.assertEqual([call.args[0] for call in read.call_args_list], [url, URL])
        self.assertEqual(feed["site"], URL)
        self.assertEqual(feed["feed_url"], url)
        self.assertEqual(feed["items"][0]["sequence_url"], URL + "/s1")

    def test_movie_page_becomes_one_movie_post(self):
        mid = hbomax.movie_id(MOVIE_URL)
        payload = {"props": {"pageProps": {"mappedData": {"idref": {
            "hbomaxId": mid, "title": {"full": "Example Film"},
            "summary": {"full": "A description."}, "images": {"default": "https://image.example/movie.jpg"},
            "offeringDates": {"startDate": "2025-01-01T00:00:00Z", "endDate": "2032-01-01T00:00:00Z"},
        }}}}}
        body = ("<script id='__NEXT_DATA__' type='application/json'>" + json.dumps(payload) + "</script>").encode()
        with patch.object(hbomax, "read_page", return_value=(MOVIE_URL, body)):
            feed = hbomax.HBOMaxSource({}).read(MOVIE_URL, None, True)
        self.assertEqual(feed["title"], "Example Film")
        self.assertEqual(len(feed["items"]), 1)
        self.assertEqual(feed["items"][0]["title"], "Example Film")
        self.assertEqual(feed["items"][0]["description"], "A description.")
