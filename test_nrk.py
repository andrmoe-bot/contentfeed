import unittest

import nrk


class NrkSeasonTests(unittest.TestCase):
    def episode(self, season, number):
        return nrk.post("skam", str(season), {"prfId": f"MSUB{season}{number}", "titles": {"title": f"E{number}"}},
                        [season, number], "Skam")

    def test_each_season_is_a_series(self):
        a, b, c = self.episode(1, 1), self.episode(1, 2), self.episode(2, 1)
        self.assertEqual((a["series"], b["series"], c["series"]), ("skam:1", "skam:1", "skam:2"))
        self.assertEqual((a["series_title"], c["series_title"]), ("Skam · Sesong 1", "Skam · Sesong 2"))
        self.assertEqual(c["episode"], [2, 1])
        self.assertEqual(c["series_url"], "https://tv.nrk.no/serie/skam/sesong/2")

    def test_dated_episodes_have_no_series(self):
        post = nrk.post("dagsrevyen", "202410", {"prfId": "NNFA1"}, None, "Dagsrevyen")
        self.assertTrue(post["no_series"])
        self.assertNotIn("series", post)


if __name__ == "__main__":
    unittest.main()
