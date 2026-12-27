import unittest

import nrk


class NrkSeasonTests(unittest.TestCase):
    def episode(self, season, number):
        return nrk.post("skam", str(season), {"prfId": f"MSUB{season}{number}", "titles": {"title": f"E{number}"}},
                        [season, number])

    def test_each_season_is_a_sequence(self):
        a, b, c = self.episode(1, 1), self.episode(1, 2), self.episode(2, 1)
        self.assertEqual((a["sequence"], b["sequence"], c["sequence"]), ("skam:1", "skam:1", "skam:2"))
        self.assertEqual((a["sequence_title"], c["sequence_title"]), ("Sesong 1", "Sesong 2"))
        self.assertEqual(c["episode"], [2, 1])
        self.assertEqual(c["sequence_url"], "https://tv.nrk.no/serie/skam/sesong/2")

    def test_dated_episodes_have_no_sequence(self):
        post = nrk.post("dagsrevyen", "202410", {"prfId": "NNFA1"}, None)
        self.assertTrue(post["no_sequence"])
        self.assertNotIn("sequence", post)


if __name__ == "__main__":
    unittest.main()
