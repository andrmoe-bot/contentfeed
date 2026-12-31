"""The subscription page's Sequences view: its sequences, in order, with how much of each you've opened."""
import unittest
from unittest.mock import patch

import sequences
import server
from .support import subscription_feed, run_startup, temporary_data_dir


def ep(url, season, number, **extra):
    return {"url": url, "title": f"S{season}E{number}", "sequence": f"s{season}", "episode": [season, number],
            "sequence_title": f"Season {season}", "sequence_url": f"https://tv.example/s{season}",
            "estimated_minutes": 30, "published": 100 * season + number, **extra}


class SequenceSummaryTests(unittest.TestCase):
    def test_dedicated_page_returns_only_the_selected_sequence_in_part_order(self):
        sub = {"items": [ep("b1", 2, 1), ep("a2", 1, 2), ep("a1", 1, 1)]}
        page = subscription_feed(sub, sequence_id="sequence:s1", limit=1)
        self.assertEqual(page["title"], "Season 1")
        self.assertEqual(page["source_url"], "https://tv.example/s1")
        self.assertEqual(page["total"], 2)
        self.assertEqual([p["url"] for p in page["items"]], ["a1"])
        filtered = subscription_feed(sub, sequence_id="sequence:s1", search="S1E2")
        self.assertEqual([p["url"] for p in filtered["items"]], ["a2"])
        self.assertEqual(subscription_feed(sub, sequence_id="sequence:missing"), {"error": "Sequence not found"})

    def test_dedicated_page_can_open_excluded_sequences(self):
        sub = {"items": [ep("a1", 1, 1)],
               "youtube_playlists": [{"id": "empty", "videos": []}]}
        empty = subscription_feed(sub, sequence_id="playlist:empty")
        self.assertEqual((empty["total"], empty["items"]), (0, []))

    def summary(self, items, viewed=None, *, excluded=False, **sub):
        subs = {"sub": {"title": "Show", "items": items, **sub}}
        with patch.object(server, "subscriptions", subs), patch.object(server, "viewed", viewed or {}), \
                patch.object(server, "not_next_up", {}):
            return server.sequence_summary("sub", excluded=excluded)

    def test_seasons_in_order_with_counts_and_next_up(self):
        items = [ep("b2", 2, 2), ep("b1", 2, 1), ep("a2", 1, 2), ep("a1", 1, 1)]
        first, second = self.summary(items, viewed={"a1": 50})
        self.assertEqual((first["title"], first["url"], first["first"]), ("Season 1", "https://tv.example/s1", "a1"))
        self.assertEqual((first["posts"], first["opened"], first["minutes"]), (2, 1, 60))
        self.assertEqual(first["next_up"], {"url": "a2", "title": "S1E2"})
        self.assertEqual((second["title"], second["opened"], second["next_up"]), ("Season 2", 0, None))

    def test_playlists_come_first_then_explicit_sequences(self):
        items = [{"url": "v1", "youtube": "y1", "title": "Video", "published": 5},
                 ep("t2", 1, 2), ep("t1", 1, 1)]
        found = self.summary(items, youtube_playlists=[{"id": "PL", "title": "Builds", "videos": ["y1"]}])
        self.assertEqual([(s["id"], s["title"]) for s in found], [("playlist:PL", "Builds"), ("sequence:s1", "Season 1")])

    def test_containing_sequences_are_listed_only_as_excluded(self):
        items = [{"url": v, "youtube": v, "title": v} for v in ("d", "c", "b", "a")]
        playlists = [
            {"id": "middle", "videos": ["c", "a", "b"]},
            {"id": "all", "videos": ["missing", "a", "b", "c", "d"]},
            {"id": "small", "videos": ["a", "b"]},
            {"id": "equal", "videos": ["b", "a"]},
            {"id": "overlap", "videos": ["a", "unavailable"]},
        ]
        sub = {"items": items, "youtube_playlists": playlists}
        self.assertEqual([s["id"] for s in self.summary(**sub)],
                         ["playlist:small", "playlist:equal", "playlist:overlap"])
        excluded = self.summary(**sub, viewed={"a": 1}, excluded=True)
        self.assertEqual([(s["id"], s["first"], s["posts"], s["opened"], s["next_up"]) for s in excluded],
                         [("playlist:middle", "c", 3, 1, None), ("playlist:all", "a", 4, 1, None)])
        self.assertEqual([s["title"] for s in excluded[0]["contained"]],
                         ["YouTube playlist · small", "YouTube playlist · equal"])
        self.assertEqual([s["url"] for s in excluded[1]["contained"]],
                         [sequences.PLAYLIST_URL + pid for pid in ("middle", "small", "equal")])
        result = subscription_feed(sub, post_url="b")
        self.assertEqual([s["id"] for s in result["sequences"]],
                         ["https://example.test/feed:playlist:small", "https://example.test/feed:playlist:equal"])
        self.assertEqual([g["kind"] for g in sequences.groups(sub)], ["playlist", "playlist", "playlist", "loose"])

    def test_containment_applies_across_sequence_types(self):
        items = [ep(v, 1, i, youtube=v) for i, v in enumerate(("a", "b", "c"), 1)]
        items.append({"url": "other", "title": "Unrelated"})
        for videos, included, excluded in [
            (["a", "b"], "playlist:PL", "sequence:s1"),
            (["a", "b", "c", "d"], "sequence:s1", "playlist:PL"),
        ]:
            with self.subTest(videos=videos):
                sub = {"youtube_playlists": [{"id": "PL", "videos": videos}]}
                self.assertEqual([s["id"] for s in self.summary(items, **sub)], [included])
                self.assertEqual([s["id"] for s in self.summary(items, excluded=True, **sub)], [excluded])

    def test_only_empty_and_unmatched_playlists_are_excluded(self):
        items = [{"url": v, "youtube": v, "title": v} for v in ("b", "a")]
        sub = {"youtube_playlists": [{"id": "all", "videos": ["a", "b", "extra"]},
                                     {"id": "empty", "videos": []},
                                     {"id": "unmatched", "videos": ["unknown"]}]}
        self.assertEqual([s["id"] for s in self.summary(items, **sub)], ["playlist:all"])
        excluded = self.summary(items, excluded=True, **sub)
        self.assertEqual([(s["id"], s["coverage"], s["posts"], s["first"]) for s in excluded],
                         [("playlist:empty", "empty", 0, None),
                          ("playlist:unmatched", "empty", 0, None)])
        self.assertEqual(excluded[0]["contained"], [])

    def test_explicit_sequence_covering_every_post_is_active(self):
        items = [ep("a2", 1, 2), ep("a1", 1, 1)]
        self.assertEqual([s["id"] for s in self.summary(items)], ["sequence:s1"])
        self.assertEqual(self.summary(items, excluded=True), [])
        self.assertEqual(sequences.memberships({"items": items}), {"a1": ["sequence:s1"], "a2": ["sequence:s1"]})

    def test_thumbnail_is_the_first_part_s_picture_or_another_s(self):
        first, second = self.summary([ep("a2", 1, 2, image="/a2.jpg"), ep("a1", 1, 1, image="/a1.jpg"),
                                      ep("b2", 2, 2, image="/b2.jpg"), ep("b1", 2, 1)])
        self.assertEqual((first["image"], second["image"]), ("/a1.jpg", "/b2.jpg"))
        self.assertIsNone(self.summary([ep("c1", 3, 1), {"url": "other"}])[0]["image"])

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
