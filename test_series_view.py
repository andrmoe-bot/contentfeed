"""The subscription page's Series view: its series, in order, with how much of each you've opened."""
import unittest
from unittest.mock import patch

import server


def ep(url, season, number, **extra):
    return {"url": url, "title": f"S{season}E{number}", "series": f"s{season}", "episode": [season, number],
            "series_title": f"Season {season}", "series_url": f"https://tv.example/s{season}",
            "estimated_minutes": 30, "published": 100 * season + number, **extra}


class SeriesSummaryTests(unittest.TestCase):
    def summary(self, items, viewed=None, **sub):
        subs = {"sub": {"title": "Show", "items": items, **sub}}
        with patch.object(server, "subscriptions", subs), patch.object(server, "viewed", viewed or {}), \
                patch.object(server, "not_next_up", {}):
            return server.series_summary("sub")

    def test_seasons_in_order_with_counts_and_next_up(self):
        items = [ep("b2", 2, 2), ep("b1", 2, 1), ep("a2", 1, 2), ep("a1", 1, 1)]
        first, second = self.summary(items, viewed={"a1": 50})
        self.assertEqual((first["title"], first["url"], first["first"]), ("Season 1", "https://tv.example/s1", "a1"))
        self.assertEqual((first["posts"], first["opened"], first["minutes"]), (2, 1, 60))
        self.assertEqual(first["next_up"], {"url": "a2", "title": "S1E2"})
        self.assertEqual((second["title"], second["opened"], second["next_up"]), ("Season 2", 0, None))

    def test_playlists_come_first_then_title_series(self):
        items = [{"url": "v1", "youtube": "y1", "title": "Video", "published": 5},
                 {"url": "t2", "title": "CPU part 2", "published": 2}, {"url": "t1", "title": "CPU part 1", "published": 1}]
        found = self.summary(items, youtube_playlists=[{"id": "PL", "title": "Builds", "videos": ["y1"]}])
        self.assertEqual([(s["id"], s["title"]) for s in found], [("playlist:PL", "Builds"), ("titles:t1", "CPU part 1")])

    def test_no_series(self):
        self.assertEqual(self.summary([{"url": "x", "title": "Bread", "published": 1}]), [])


if __name__ == "__main__":
    unittest.main()
