"""The subscription page's Sequences view: its sequences, in order, with how much of each you've opened."""
import unittest
from unittest.mock import patch

import server
from .support import run_startup, temporary_data_dir


def ep(url, season, number, **extra):
    return {"url": url, "title": f"S{season}E{number}", "sequence": f"s{season}", "episode": [season, number],
            "sequence_title": f"Season {season}", "sequence_url": f"https://tv.example/s{season}",
            "estimated_minutes": 30, "published": 100 * season + number, **extra}


class SequenceSummaryTests(unittest.TestCase):
    def summary(self, items, viewed=None, **sub):
        subs = {"sub": {"title": "Show", "items": items, **sub}}
        with patch.object(server, "subscriptions", subs), patch.object(server, "viewed", viewed or {}), \
                patch.object(server, "not_next_up", {}):
            return server.sequence_summary("sub")

    def test_seasons_in_order_with_counts_and_next_up(self):
        items = [ep("b2", 2, 2), ep("b1", 2, 1), ep("a2", 1, 2), ep("a1", 1, 1)]
        first, second = self.summary(items, viewed={"a1": 50})
        self.assertEqual((first["title"], first["url"], first["first"]), ("Season 1", "https://tv.example/s1", "a1"))
        self.assertEqual((first["posts"], first["opened"], first["minutes"]), (2, 1, 60))
        self.assertEqual(first["next_up"], {"url": "a2", "title": "S1E2"})
        self.assertEqual((second["title"], second["opened"], second["next_up"]), ("Season 2", 0, None))

    def test_playlists_come_first_then_title_sequences(self):
        items = [{"url": "v1", "youtube": "y1", "title": "Video", "published": 5},
                 {"url": "t2", "title": "CPU part 2", "published": 2}, {"url": "t1", "title": "CPU part 1", "published": 1}]
        found = self.summary(items, youtube_playlists=[{"id": "PL", "title": "Builds", "videos": ["y1"]}])
        self.assertEqual([(s["id"], s["title"]) for s in found], [("playlist:PL", "Builds"), ("titles:t1", "CPU part 1")])

    def test_thumbnail_is_the_first_part_s_picture_or_another_s(self):
        first, second = self.summary([ep("a2", 1, 2, image="/a2.jpg"), ep("a1", 1, 1, image="/a1.jpg"),
                                      ep("b2", 2, 2, image="/b2.jpg"), ep("b1", 2, 1)])
        self.assertEqual((first["image"], second["image"]), ("/a1.jpg", "/b2.jpg"))
        self.assertIsNone(self.summary([ep("c1", 3, 1)])[0]["image"])

    def test_playlists_imported_without_names_are_imported_again(self):
        subs = {"named": {"playlists_loaded": 1, "older_loaded": 1, "youtube_playlists": [{"id": "P", "title": None}]},
                "old": {"playlists_loaded": 1, "older_loaded": 1, "youtube_playlists": [{"id": "P", "videos": []}]}}
        with temporary_data_dir(), patch.object(server, "subscriptions", subs):
            run_startup()
            with patch.object(server, "save_json", wraps=server.save_json) as save:
                run_startup()
            self.assertFalse(any(call.args[0] == server.FEED_CACHE_FILE for call in save.call_args_list))
        self.assertEqual(subs["named"]["playlists_loaded"], 1)
        self.assertNotIn("playlists_loaded", subs["old"])
        self.assertEqual(subs["old"]["older_loaded"], 1)

    def test_cached_series_migrate_without_changing_order(self):
        first = {"url": "a1", "title": "Episode 1", "series": "s1", "episode": [1, 1]}
        second = {"url": "a2", "title": "Episode 2", "series": "old", "sequence": "s1", "episode": [1, 2],
                  "series_title": "Season 1", "series_url": "https://tv.example/s1"}
        loose = {"url": "news", "title": "News 2", "no_series": True}
        items = [second, first, loose]
        with temporary_data_dir(), patch.object(server, "subscriptions", {"sub": {"items": items}}):
            run_startup()
            with patch.object(server, "save_json", wraps=server.save_json) as save:
                run_startup()
            self.assertFalse(any(call.args[0] == server.FEED_CACHE_FILE for call in save.call_args_list))
        self.assertEqual(loose, {"url": "news", "title": "News 2", "no_sequence": True})
        self.assertEqual([(group["title"], group["url"], group["first"], group["posts"])
                          for group in self.summary(items)],
                         [("Season 1", "https://tv.example/s1", "a1", 2)])

    def test_no_sequence(self):
        self.assertEqual(self.summary([{"url": "x", "title": "Bread", "published": 1}]), [])
