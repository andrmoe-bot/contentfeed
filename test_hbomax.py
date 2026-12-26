import json
import unittest
from unittest.mock import patch

import hbomax
import server


URL = "https://www.hbomax.com/no/en/show/e6e7bad9-d48d-4434-b334-7c651ffc4bdf"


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
    def test_recognizes_show_and_episode_addresses(self):
        self.assertEqual(hbomax.show_id(URL), "e6e7bad9-d48d-4434-b334-7c651ffc4bdf")
        self.assertEqual(hbomax.show_id("https://www.hbomax.com/show/abc"), "abc")
        self.assertEqual(hbomax.show_id("https://www.hbomax.com/show/abc/s1/e1-title/id"), "abc")
        self.assertEqual(hbomax.show_id(URL + "/s1/e1-id"), "e6e7bad9-d48d-4434-b334-7c651ffc4bdf")
        self.assertIsNone(hbomax.show_id("https://example.com/no/en/show/abc"))

    def test_catalog_builds_episode_posts_in_order_and_skips_unreleased(self):
        show, posts = hbomax.catalog(page(), URL)
        self.assertEqual(show["title"]["full"], "Example Show")
        self.assertEqual([post["episode"] for post in posts], [[1, 1], [1, 2]])
        self.assertEqual(posts[1]["series_url"], URL + "/s1")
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
        self.assertEqual(posts[1]["series_url"], "https://www.hbomax.com/show/e6e7bad9-d48d-4434-b334-7c651ffc4bdf/s1")

    def test_subscription_source_recognizes_hbomax(self):
        with patch.object(server.hbomax, "fetch", return_value={"items": []}) as fetch:
            self.assertEqual(server.read_source(URL, None, False), ("hbomax", {"items": []}))
        fetch.assert_called_once_with(URL)


if __name__ == "__main__":
    unittest.main()
