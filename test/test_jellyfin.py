import hashlib
import unittest
from unittest.mock import patch

from subscription_sources import jellyfin
import server
from .support import run_startup, temporary_data_dir


def jellyfin_post(address, item):
    reader = jellyfin.JellyfinSource({"JELLYFIN_FILE": server.JELLYFIN_FILE})
    with patch.object(jellyfin, "read_logins", return_value=({address: {"username": "reader"}}, None)), \
            patch.object(jellyfin, "request", return_value={}), \
            patch.object(jellyfin, "get", return_value={"Items": [item]}), \
            patch.object(jellyfin.outbound, "urlopen", side_effect=OSError):
        return reader.read(address, None, True)["items"][0]


class JellyfinPublishedTests(unittest.TestCase):
    def published(self, **fields):
        return jellyfin_post("http://jf.example", {"Id": "a" * 32, "Type": "Movie", "Name": "M", **fields})["published"]

    def test_release_date_comes_before_date_added(self):
        self.assertEqual(self.published(PremiereDate="1999-03-31T00:00:00.0000000Z",
                                        DateCreated="2026-12-01T20:56:11.0000000Z", ProductionYear=1999), 922838400)

    def test_year_when_there_is_no_release_date(self):
        self.assertEqual(self.published(DateCreated="2026-12-01T20:56:11.0000000Z", ProductionYear=1999), 915148800)

    def test_date_added_only_when_nothing_else_is_known(self):
        self.assertEqual(self.published(DateCreated="2024-01-15T20:56:11.0000000Z"), 1705352171)
        self.assertIsNone(self.published())


class JellyfinImageRelayTests(unittest.TestCase):
    def test_post_uses_same_origin_preview_url_and_keeps_source_for_relay(self):
        server_url = "http://jellyfin.home.arpa:8096"
        item_id = "bc0498e3af0438a454a6f639c66bd0f9"
        item = {
            "Id": item_id,
            "Type": "Episode",
            "Name": "Pitter Patter",
            "SeriesName": "The Singing Detective",
            "IndexNumber": 5,
            "ParentIndexNumber": 1,
            "ImageTags": {"Primary": "image-tag"},
        }

        post = jellyfin_post(server_url, item)

        key = hashlib.sha256(server_url.encode()).hexdigest()[:12]
        self.assertEqual(post["image"], f"/jellyfin/{key}/images/{item_id}")
        self.assertEqual(post["_jellyfin_image"],
                         f"{server_url}/Items/{item_id}/Images/Primary?maxWidth=640&tag=image-tag")

    def test_image_target_resolves_only_known_posts_on_matching_server(self):
        server_url = "http://jellyfin.home.arpa:8096"
        item_id = "bc0498e3af0438a454a6f639c66bd0f9"
        post = {
            "url": f"{server_url}/web/#/details?id={item_id}&serverId=server",
            "jellyfin": True,
            "image": "/jellyfin/key/images/" + item_id,
            "_jellyfin_image": f"{server_url}/Items/{item_id}/Images/Primary?maxWidth=640&tag=image-tag",
        }
        posts = {"feed": {"items": [post]}}
        key = hashlib.sha256(server_url.encode()).hexdigest()[:12]
        handler = server.Handler.__new__(server.Handler)
        with patch.object(server, "subscriptions", posts), \
                patch.object(server.jellyfin, "read_logins", return_value=({}, None)), \
                patch.object(server.jellyfin, "login_for", return_value={"username": "feed"}), \
                patch.object(handler, "_open_jellyfin", return_value=None) as open_image, \
                patch.object(handler, "_not_found") as not_found:
            for server_key in (key, "0" * 12):
                handler.path = f"/jellyfin/{server_key}/images/{item_id}"
                handler.do_GET()
        open_image.assert_called_once_with(
            server_url, {"username": "feed"}, f"/Items/{item_id}/Images/Primary?maxWidth=640&tag=image-tag", {})
        not_found.assert_called_once_with()

    def test_cached_direct_image_is_migrated_to_same_origin_route(self):
        server_url = "http://jellyfin.home.arpa:8096"
        item_id = "bc0498e3af0438a454a6f639c66bd0f9"
        source = f"{server_url}/Items/{item_id}/Images/Primary?maxWidth=640&tag=old-tag"
        subscriptions = {"feed": {"items": [{
            "url": f"{server_url}/web/#/details?id={item_id}",
            "jellyfin": True,
            "image": source,
        }]}}
        with temporary_data_dir(), patch.object(server, "subscriptions", subscriptions), \
                patch.object(server, "save_json", wraps=server.save_json) as save:
            run_startup()
            self.assertTrue(any(call.args[0] == server.FEED_CACHE_FILE for call in save.call_args_list))

        post = subscriptions["feed"]["items"][0]
        key = hashlib.sha256(server_url.encode()).hexdigest()[:12]
        self.assertEqual(post["image"], f"/jellyfin/{key}/images/{item_id}")
        self.assertEqual(post["_jellyfin_image"], source)


class JellyfinSeasonTests(unittest.TestCase):
    def episode(self, season, number, **extra):
        return jellyfin_post("http://jf.example", {
            "Id": f"{season}{number}".ljust(32, "0"), "Type": "Episode", "Name": f"E{number}", "SeriesId": "show",
            "SeriesName": "Show", "ParentIndexNumber": season, "IndexNumber": number, **extra})

    def test_each_season_is_a_sequence(self):
        a, b = self.episode(1, 1, SeasonId="s1", SeasonName="Season 1"), self.episode(1, 2, SeasonId="s1")
        c = self.episode(2, 1, SeasonId="s2", SeasonName="Season 2")
        self.assertEqual((a["sequence"], b["sequence"], c["sequence"]), ("s1", "s1", "s2"))
        self.assertEqual((a["sequence_title"], c["sequence_title"]), ("Show · Season 1", "Show · Season 2"))
        self.assertEqual(c["sequence_url"], "http://jf.example/web/#/details?id=s2&serverId=")

    def test_season_without_an_id_goes_by_its_number(self):
        self.assertEqual(self.episode(3, 1)["sequence"], "show:3")
        self.assertEqual(self.episode(3, 1)["sequence_title"], "Show · Season 3")
        self.assertNotIn("sequence_url", self.episode(3, 1))

    def test_next_season_is_not_next_up_after_a_finale(self):
        import sequences
        posts = [self.episode(1, 1, SeasonId="s1"), self.episode(1, 2, SeasonId="s1"), self.episode(2, 1, SeasonId="s2")]
        groups = sequences.groups({"title": "Server", "items": posts})
        self.assertEqual(sorted(g["title"] for g in groups), ["Show · Season 1", "Show · Season 2"])
        season1 = next(g for g in groups if g["id"] == "s1")
        self.assertEqual(season1["prev"], {posts[1]["url"]: posts[0]})
