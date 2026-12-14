import json
import unittest
from unittest.mock import patch

import linklists
import nb
import ranking
import server
from feeds import FeedError
from test_server import ServerCase

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>
<title>Radio 1947</title><link>https://www.nb.no</link>
<item><title>Proklamasjon</title><link>https://www.nb.no/items/URN:NBN:no-nb_dra_1996-06714P</link>
<pubDate>Mon, 21 Apr 1947 12:00:00 +0000</pubDate><description>Fra Christiansborg</description>
<itunes:duration>00:18:35</itunes:duration></item>
</channel></rss>"""


class FileNameTests(unittest.TestCase):
    def test_names_are_kept_without_folders_or_odd_characters(self):
        self.assertEqual(linklists.file_name("C:\\Users\\a\\Radio 1947 (talar).txt"), "Radio-1947-talar.txt")
        self.assertEqual(linklists.file_name("../../etc/passwd"), "passwd.txt")
        self.assertEqual(linklists.file_name("hørespel.xml"), "hørespel.xml")
        self.assertIsNone(linklists.file_name("..."))
        self.assertIsNone(linklists.name_of("list:../feeds.txt"))
        self.assertEqual(linklists.name_of("list:radio.xml"), "radio.xml")


class ReadTests(unittest.TestCase):
    def test_a_plain_list_is_its_links_with_their_titles(self):
        sub = linklists.read("# comment\nhttps://a.example/1  First one\n\nnot a link\nhttps://a.example/2\n"
                             "https://a.example/1 again\nhttps://www.youtube.com/watch?v=dQw4w9WgXcQ\n", "my-list.txt")
        self.assertEqual(sub["title"], "my list")
        self.assertTrue(sub["complete"])
        self.assertEqual([(p["url"], p["title"]) for p in sub["items"]][:2],
                         [("https://a.example/1", "First one"), ("https://a.example/2", "https://a.example/2")])
        self.assertEqual(sub["items"][2]["youtube"], "dQw4w9WgXcQ")

    def test_an_rss_file_gives_each_links_details(self):
        sub = linklists.read(RSS, "radio.xml")
        self.assertEqual(sub["title"], "Radio 1947")
        post, = sub["items"]
        self.assertEqual(post["title"], "Proklamasjon")
        self.assertAlmostEqual(post["estimated_minutes"], 18 + 35 / 60)
        self.assertLess(post["published"], 0)  # before 1970

    def test_more_than_a_feeds_usual_fifty_posts_are_kept(self):
        items = "".join(f"<item><title>{i}</title><link>https://a.example/{i}</link></item>" for i in range(120))
        self.assertEqual(len(linklists.read(f"<rss><channel>{items}</channel></rss>", "x.xml")["items"]), 120)

    def test_a_file_without_links_is_an_error(self):
        with self.assertRaises(FeedError):
            linklists.read("just some words\n", "x.txt")


class UploadTests(ServerCase):
    def setUp(self):
        super().setUp()
        lists = server.FEEDS_FILE.parent / "lists"
        self.stack.enter_context(patch.object(server, "LISTS_DIR", lists))
        self.stack.enter_context(patch.object(server, "schedule_older", return_value=None))

    def test_uploading_subscribes_and_reuploading_replaces_the_list(self):
        error, url = server.upload_list("My links.txt", b"https://a.example/1 One\nhttps://a.example/2 Two\n")
        self.assertIsNone(error)
        self.assertEqual(url, "list:My-links.txt")
        self.assertIn(url, server.read_entries(server.FEEDS_FILE))
        self.assertEqual({p["url"] for p in server.subscriptions[url]["items"]}, {"https://a.example/1", "https://a.example/2"})
        status = next(s for s in server.subscription_status() if s["url"] == url)
        self.assertEqual((status["href"], status["source"]), ("/lists/My-links.txt", "list"))

        self.assertIsNone(server.upload_list("My links.txt", b"https://a.example/2 Two\n")[0])
        self.assertEqual([p["url"] for p in server.subscriptions[url]["items"]], ["https://a.example/2"])
        self.assertEqual(server.read_entries(server.FEEDS_FILE).count(url), 1)

    def test_a_file_that_isnt_a_list_is_not_kept(self):
        error, _ = server.upload_list("notes.txt", b"nothing here")
        self.assertIn("no links", error)
        self.assertFalse((server.LISTS_DIR / "notes.txt").exists())
        self.assertNotIn("list:notes.txt", server.read_entries(server.FEEDS_FILE))

    def test_unsubscribing_removes_the_file(self):
        _, url = server.upload_list("radio.xml", RSS.encode())
        self.assertTrue(server.unsubscribe(url))
        self.assertFalse((server.LISTS_DIR / "radio.xml").exists())

    def test_a_list_in_links_txt_is_ignored(self):
        server.LINKS_FILE.write_text("list:radio.xml\nhttps://a.example/\n")
        self.assertEqual(server.read_entries(), ["https://a.example/"])

    def test_plain_list_posts_get_their_pages_details(self):
        _, url = server.upload_list("l.txt", b"https://a.example/1\nhttps://a.example/2 My title\n")
        for u in ("https://a.example/1", "https://a.example/2"):
            server.cache[u] = {"url": u, "title": "Page title", "description": "About it", "published": 1_500_000,
                               "estimated_minutes": 7, "fetched": 2, "length_version": 1}
        items = {p["url"]: p for p in server.feed("score", subscription_url=url)["items"]}
        first, second = items["https://a.example/1"], items["https://a.example/2"]
        self.assertEqual((first["title"], first["description"], first["date"]), ("Page title", "About it", 1_500_000))
        self.assertEqual(second["title"], "My title")  # the list's own title wins
        self.assertEqual(second["estimated_minutes"], 7)


    def test_a_feed_list_of_radio_programmes_waits_for_their_kind(self):
        # A list as an RSS file gives each NB item its title, date and length, but not whether it's a
        # recording: until the National Library says, its type is missing, like a missing length.
        nb_url = "https://www.nb.no/items/URN:NBN:no-nb_dra_1994-12998P"
        rss = f"""<?xml version="1.0"?><rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
<channel><title>Land og folk</title><item><title>Fred på jordi</title><link>{nb_url}</link>
<pubDate>Thu, 22 Dec 1966 12:00:00 GMT</pubDate><itunes:duration>12:52</itunes:duration></item></channel></rss>"""
        _, url = server.upload_list("radio.xml", rss.encode())
        server.cache.pop(nb_url, None)  # never fetched: the list gave everything else
        status = next(s for s in server.subscription_status() if s["url"] == url)
        self.assertEqual(status["missing_details"], 1)
        self.assertEqual([(t["type"], t["count"]) for t in status["media_types"]], [(None, 1)])
        result = server.feed("score", subscription_url=url)
        self.assertEqual([p["url"] for p in result["incomplete"]], [nb_url])
        self.assertEqual(server.details_job({"url": nb_url, "estimated_minutes": 13, "published": 1}, server.cache), (nb_url, 0))
        self.assertNotIn(nb_url, [p["url"] for p in server.feed("score")["items"]])  # not in the main feed meanwhile

        server.cache[nb_url] = {"url": nb_url, "media": "audio", "fetched": 2, "length_version": 1}
        server.save_json(server.CACHE_FILE, server.cache)  # as fetching it does, which ranks the feed again
        status = next(s for s in server.subscription_status() if s["url"] == url)
        self.assertEqual((status["missing_details"], status["media_types"][0]["type"]), (0, "audio"))
        self.assertIn(nb_url, [p["url"] for p in server.feed("score")["items"]])

    def test_an_item_that_isnt_a_recording_is_an_article_once_nb_says_so(self):
        nb_url = "https://www.nb.no/items/URN:NBN:no-nb_digibok_1"
        _, url = server.upload_list("books.txt", f"{nb_url} A book\n".encode())
        server.cache[nb_url] = {"url": nb_url, "media": None, "estimated_minutes": 300, "published": 1,
                                "fetched": 2, "length_version": 1}
        status = next(s for s in server.subscription_status() if s["url"] == url)
        self.assertEqual((status["missing_details"], status["media_types"][0]["type"]), (0, "article"))


class NbTests(unittest.TestCase):
    def test_item_ids_from_its_links(self):
        self.assertEqual(nb.item_id("https://www.nb.no/items/URN:NBN:no-nb_dra_1996-06714P"), "URN:NBN:no-nb_dra_1996-06714P")
        self.assertEqual(nb.item_id("https://urn.nb.no/URN:NBN:no-nb_dra_1996-06714P"), "URN:NBN:no-nb_dra_1996-06714P")
        self.assertEqual(nb.item_id("https://www.nb.no/items/00037d08026e8ed9ee506cc24e06bc0b?page=0"),
                         "00037d08026e8ed9ee506cc24e06bc0b")
        self.assertIsNone(nb.item_id("https://www.nb.no/search"))
        self.assertIsNone(nb.item_id("https://example.com/items/x"))

    def test_details_come_from_the_manifest(self):
        manifest = {"label": {"no": ["Proklamasjon"]}, "summary": {"no": ["-\nDansk reporter\nskildrer"]},
                    "metadata": [{"label": {"no": ["Dato"]}, "value": {"no": ["21.04.1947"]}}],
                    "items": [{"duration": 1115, "items": [{"items": [
                        {"body": {"id": "https://wow.nb.no/vod/x/playlist.m3u8", "type": "Sound"}}]}]}]}

        class Response:
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def read(self, n): return json.dumps(manifest).encode()

        with patch.object(nb, "open_url", return_value=Response()) as opened:
            item = server.fetch_metadata("https://www.nb.no/items/URN:NBN:no-nb_dra_1996-06714P")
        self.assertIn("/iiif/URN:NBN:no-nb_dra_1996-06714P/manifest", opened.call_args[0][0])
        self.assertEqual((item["title"], item["description"]), ("Proklamasjon", "Dansk reporter skildrer"))
        self.assertAlmostEqual(item["estimated_minutes"], 1115 / 60)
        self.assertLess(item["published"], 0)
        self.assertEqual(item["media"], "audio")  # a radio programme, though it has no file to play here
        self.assertNotIn("audio", item)
        self.assertEqual(ranking.media_type(item), "audio")

    def test_kind_of_item(self):
        def manifest(kind):
            return {"items": [{"items": [{"items": [{"body": {"id": "x", "type": kind}}]}]}]}
        self.assertEqual(nb.media(manifest("Sound")), "audio")
        self.assertEqual(nb.media(manifest("Video")), "video")
        self.assertIsNone(nb.media(manifest("Image")))  # a scanned book or newspaper
        self.assertIsNone(nb.media({}))

    def test_a_list_post_takes_the_kind_from_its_page(self):
        post = server.with_page_details({"url": "https://www.nb.no/items/x", "title": "Radio"},
                                        {"title": "Radio", "media": "audio"})
        self.assertEqual(ranking.media_type(post), "audio")

    def test_items_saved_before_their_kind_are_read_again(self):
        url, saved = "https://www.nb.no/items/x", {"url": "https://www.nb.no/items/x", "title": "Radio"}
        with patch.dict(server.cache, {url: saved, "https://example.com/": {"url": "https://example.com/"}}), \
                patch.object(server, "save_json"), patch.object(server, "submit_once") as submitted:
            self.assertEqual(server.reread_nb_items(), 1)
            self.assertEqual(submitted.call_args[0][:2], (server.refresh_nb_media, url))
            with patch.object(nb, "details", side_effect=OSError("down")):
                server.refresh_nb_media(url)
            self.assertEqual(server.cache[url], saved)  # kept as it was when NB doesn't answer
            with patch.object(nb, "details", return_value={"media": "audio"}):
                server.refresh_nb_media(url)
            self.assertEqual(server.cache[url], {**saved, "media": "audio"})


if __name__ == "__main__":
    unittest.main()
