"""Folders: sections of feeds.txt, and a flat similarity between posts of different subscriptions in the same folder."""

import copy
import random
import unittest
from fractions import Fraction
from unittest.mock import patch

import ranking
import server
from .support import apply_recent_matches, match_percent, compare_match
from .test_ranking import NOW, TERMS_ON, brute_force, item
from .test_above_similarity import reference_similarity
from .test_server import ServerCase


def post(url, sub, folder=None, date=NOW, age=None, **extra):
    it = item(url, sub, age=age, date=date)
    it["folder"] = folder
    it.update(extra)
    return it


def measures_on(terms):
    return bool(terms["similar_base_percent"] or terms["similar_sequence_percent"]
                or terms["similar_age_weight"] or terms["similar_length_weight"])


def folder_reference(items, terms):
    """Rescore every remaining item against every placed item, then pick the best. Similarity within
    a subscription and through a folder are separate reasons, each rounded on its own."""
    base = ranking.rank("score", items, NOW, dict(terms, above_similarity_penalty=0))
    positions = {it["url"]: i for i, it in enumerate(items)}
    remaining, out = copy.deepcopy(base), []
    amount = Fraction(str(terms["above_similarity_penalty"]))
    within_on = measures_on(terms)
    alike = round(terms["similar_folder_percent"])
    while remaining:
        candidates = []
        for it in remaining:
            within = [reference_similarity(it, other, terms) for other in out
                      if other.get("sub") == it.get("sub")] if within_on and it.get("sub") else []
            folder = [other for other in out if it.get("folder") and other.get("folder") == it["folder"]
                      and other.get("sub") != it.get("sub")] if alike else []
            within_cents = round(amount * sum(within))
            folder_cents = round(amount * alike * len(folder))
            cents = round(it["score"] * 100) + within_cents + folder_cents
            key = (cents, it["last_viewed"] is None, it["date"], -positions[it["url"]])
            candidates.append((key, it, within, folder, within_cents, folder_cents))
        key, chosen, within, folder, within_cents, folder_cents = max(candidates, key=lambda entry: entry[0])
        remaining.remove(chosen)
        if sum(within) and amount:
            matches = sum(p > 0 for p in within)
            chosen["reasons"].append({"label": f"similarity to {matches} post{'s' if matches != 1 else ''} above, "
                                               f"{sum(within)}% total", "points": ranking.points(within_cents / 100)})
        if folder and amount:
            chosen["reasons"].append({"label": f"same folder “{chosen['folder']}” as {len(folder)} "
                                               f"post{'s' if len(folder) != 1 else ''} above, {alike * len(folder)}% total",
                                      "points": ranking.points(folder_cents / 100)})
        chosen["score"] = ranking.points(key[0] / 100)
        out.append(chosen)
    return out


def summary(ranked):
    return [(it["url"], it["score"], [(r["label"], r["points"]) for r in it["reasons"]]) for it in ranked]


class FolderSimilarityTests(unittest.TestCase):
    def test_similarity_is_flat_across_subscriptions_in_a_folder(self):
        terms = dict(ranking.DEFAULT_TERMS)
        a = post("a", "nasa", "space")
        b = post("b", "esa", "space", date=NOW - 400 * 86400)
        c = post("c", "hn", "tech")
        self.assertEqual(compare_match(a, b, terms, NOW), (25, "space"))
        self.assertEqual(match_percent(a, c, terms, NOW), 0)
        self.assertEqual(match_percent(a, b, dict(terms, similar_folder_percent=0), NOW), 0)
        # Within a subscription, the folder changes nothing.
        same = post("d", "nasa", "space", date=NOW - 400 * 86400)
        self.assertEqual(compare_match(a, same, terms, NOW), compare_match(post('a', 'nasa'), post('d', 'nasa', date=NOW - 400 * 86400), terms, NOW))
        # Links and tasks never have a folder.
        link = post("e", None)
        self.assertEqual(match_percent(a, link, terms, NOW), 0)

    def test_spreading_shifts_other_subscriptions_in_the_folder(self):
        terms = dict(TERMS_ON, above_similarity_penalty=-20, similar_folder_percent=50)
        items = [post("nasa-1", "nasa", "space", date=NOW - 10), post("nasa-2", "nasa", "space", date=NOW - 400 * 86400),
                 post("esa-1", "esa", "space", date=NOW - 20), post("hn-1", "hn", date=NOW - 30)]
        ranked = ranking.rank("score", items, NOW, terms)
        self.assertEqual([it["url"] for it in ranked], ["nasa-1", "hn-1", "esa-1", "nasa-2"])
        esa = ranked[2]
        self.assertEqual(esa["score"], -10)
        self.assertEqual(esa["reasons"][-1], {"label": "same folder “space” as 1 post above, 50% total", "points": -10})
        nasa = ranked[3]
        self.assertEqual([r["label"] for r in nasa["reasons"]],
                         ["similarity to 1 post above, 50% total", "same folder “space” as 1 post above, 50% total"])
        self.assertEqual(nasa["score"], -20)
        self.assertEqual(summary(ranked), summary(folder_reference(items, terms)))

    def test_randomized_against_exhaustive_reference(self):
        rng = random.Random(4242)
        for case in range(150):
            subs = [f"s{i}" for i in range(rng.randint(1, 6))]
            folders = [None, "a", "b"][:rng.randint(1, 3)]
            folder_of = {s: rng.choice(folders) for s in subs}
            items = []
            for i in range(rng.randint(1, 18)):
                sub = rng.choice(subs + [None]) if rng.random() < 0.9 else None
                it = post(f"u{i}", sub, folder_of.get(sub) if sub else None,
                          date=NOW - rng.choice([0, 1, 5, 20, 40]) * 86400 - rng.randrange(3),
                          age=rng.choice([None, None, None, 2, 30]),
                          estimated_minutes=rng.choice([None, 5, 10, 30]),
                          sequence_ids=rng.choice([[], ["x"]]))
                it["color"] = rng.choice([None, None, "green", "white"])
                items.append(it)
            terms = dict(TERMS_ON, above_similarity_penalty=rng.choice([-15, -7.3, -1, 4]),
                         similar_folder_percent=rng.choice([0, 10, 25, 33, 100]),
                         similar_base_percent=rng.choice([0, 50]), similar_sequence_percent=rng.choice([0, 75]),
                         similar_age_weight=rng.choice([0, 1]), similar_length_weight=rng.choice([0, 1]))
            with self.subTest(case=case):
                self.assertEqual(summary(ranking.rank("score", items, NOW, terms)),
                                 summary(folder_reference(items, terms)))
                lazy = ranking.rank("score", items, NOW, terms, lazy=True)
                self.assertEqual(summary(lazy.read(len(items))), summary(folder_reference(items, terms)))

    def test_without_folders_the_folder_code_never_runs(self):
        rng = random.Random(7)
        items = [post(f"u{i}", f"s{i % 5}", date=NOW - rng.random() * 90 * 86400) for i in range(60)]
        for terms in (TERMS_ON, dict(TERMS_ON, similar_base_percent=0, similar_sequence_percent=0,
                                     similar_age_weight=0, similar_length_weight=0)):
            off = ranking.rank("score", items, NOW, dict(terms, similar_folder_percent=0))
            with patch.object(ranking, "recent_folder_index", side_effect=AssertionError("indexed folders")):
                on = ranking.rank("score", items, NOW, dict(terms, similar_folder_percent=0))
            self.assertEqual(summary(off), summary(on))
            # With the setting on but no folders, the ranking is the same and spreading has no folders to group.
            self.assertEqual(summary(ranking.rank("score", items, NOW, terms)), summary(off))
        # With every measure off and no folders, it's a plain sort, as before folders existed.
        plain = dict(TERMS_ON, similar_base_percent=0, similar_sequence_percent=0,
                     similar_age_weight=0, similar_length_weight=0)
        with patch.object(ranking, "spread_by_similarity", side_effect=AssertionError("spread")):
            ranking.rank("score", items, NOW, plain)

    def test_recently_opened_post_in_the_folder(self):
        terms = dict(TERMS_ON, similar_penalty=-40, similar_folder_percent=25)
        opened = post("esa-1", "esa", "space", age=12)
        other = post("nasa-1", "nasa", "space", date=NOW - 400 * 86400)
        elsewhere = post("hn-1", "hn", date=NOW - 400 * 86400)
        apply_recent_matches([opened, other, elsewhere], NOW, terms)
        self.assertEqual(other["similar"]["percent"], 25)
        self.assertAlmostEqual(other["similar"]["strength"], 25 / 12)
        self.assertEqual(other["similar"]["why"], "same folder “space”")
        self.assertIsNone(elsewhere["similar"])
        self.assertEqual(opened["similar"]["why"], "itself")

    def test_recent_matches_against_all_pairs(self):
        rng = random.Random(99)
        for case in range(100):
            subs = [f"s{i}" for i in range(rng.randint(1, 6))]
            folder_of = {sub: rng.choice([None, "a", "b"]) for sub in subs}
            items = []
            for i in range(rng.randint(1, 25)):
                sub = rng.choice(subs + [None])
                items.append(post(f"u{i}", sub, folder_of.get(sub), date=NOW - rng.choice([0, 3, 40]) * 86400,
                                  age=rng.choice([None, None, 1, 6, 30]), estimated_minutes=rng.choice([None, 10, 20])))
            terms = dict(TERMS_ON, similar_folder_percent=rng.choice([0, 25, 60]),
                         similar_length_weight=rng.choice([0, 1]))
            expected = copy.deepcopy(items)
            brute_force(expected, terms)
            apply_recent_matches(items, NOW, terms)
            with self.subTest(case=case):
                for got, want in zip(items, expected):
                    if want["similar"] is None:
                        self.assertIsNone(got["similar"])
                        continue
                    self.assertEqual(got["similar"]["matches"], want["similar"]["matches"])
                    self.assertAlmostEqual(got["similar"]["total"], want["similar"]["total"])
                    self.assertEqual(got["similar"]["strength"], want["similar"]["strength"])
                    self.assertEqual(got["similar"]["percent"], want["similar"]["percent"])

    def test_folder_alone_matches_only_across_subscriptions(self):
        terms = dict(TERMS_ON, similar_penalty=-40, similar_base_percent=0, similar_sequence_percent=0,
                     similar_age_weight=0, similar_length_weight=0, similar_folder_percent=25)
        opened = post("esa-1", "esa", "space", age=12)
        sibling = post("esa-2", "esa", "space")
        other = post("nasa-1", "nasa", "space")
        apply_recent_matches([opened, sibling, other], NOW, terms)
        self.assertIsNone(opened["similar"])
        self.assertIsNone(sibling["similar"])
        self.assertEqual(other["similar"]["percent"], 25)

    def test_explanations_list_folder_matches(self):
        terms = dict(TERMS_ON, above_similarity_penalty=-20, similar_folder_percent=50, similar_penalty=-40)
        items = [post("nasa-1", "nasa", "space", age=3), post("esa-1", "esa", "space", date=NOW - 5)]
        ranked = ranking.rank("score", items, NOW, terms)
        explained = ranking.explain_similarities(ranked, ranked, terms, NOW)
        esa = next(it for it in explained if it["url"] == "esa-1")
        self.assertEqual([m["url"] for m in esa["recent_matches"]], ["nasa-1"])
        self.assertEqual(esa["recent_matches"][0]["folder"], "space")

    def test_explanations_for_folder_matches_above(self):
        terms = dict(TERMS_ON, above_similarity_penalty=-20, similar_folder_percent=50)
        items = [post("nasa-1", "nasa", "space", date=NOW - 1), post("esa-1", "esa", "space", date=NOW - 5)]
        ranked = ranking.rank("score", items, NOW, terms)
        explained = ranking.explain_similarities(ranked, ranked, terms, NOW)
        match = explained[1]["above_folder_matches"]
        self.assertEqual(len(match), 1)
        self.assertEqual((match[0]["url"], match[0]["percent"], match[0]["base_percent"], match[0]["folder"]),
                         ("nasa-1", 50, 50, "space"))

    def test_percent_is_limited_like_the_other_bases(self):
        self.assertEqual(ranking.TERM_LIMITS["similar_folder_percent"], {"min": 0, "max": 100, "integer": False})


NASA, ESA, HN, XKCD = ("https://nasa.example/feed", "https://esa.example/feed",
                       "https://hn.example/feed", "https://xkcd.example/feed")


class FolderFileTests(ServerCase):
    """Folders as [Name] sections of feeds.txt, and the APIs that change them."""

    def write(self, *lines):
        server.FEEDS_FILE.write_text("\n".join(lines) + "\n")

    def lines(self):
        return server.FEEDS_FILE.read_text().splitlines()

    def test_sections_make_folders(self):
        self.write("# My subscriptions", HN, "", "[ Space  news ]", NASA + " science", "# agencies", ESA,
                   "", "[Comics]", "", "[Space  news]", XKCD, "[]", "not a [heading]")
        folders, of = server.read_folders()
        self.assertEqual(folders, ["Space news", "Comics"])
        self.assertEqual(of, {NASA: "Space news", ESA: "Space news", XKCD: "Space news"})
        # Folder lines aren't subscriptions, and words after a URL are ignored.
        self.assertEqual(server.read_entries(), [HN, NASA, ESA, XKCD])

    def test_add_folder(self):
        self.write(HN, "", "")
        self.assertIsNone(server.folders_api({'add': '  Space [news] '})[0]['error'])
        self.assertEqual(self.lines(), [HN, "", "[Space news]"])
        self.assertEqual(server.folders_api({'add': 'space NEWS'})[0]['error'], "There's already a folder called space NEWS.")
        self.assertEqual(server.folders_api({'add': ' [ ] '})[0]['error'], "A folder needs a name.")
        server.FEEDS_FILE.write_text("")
        self.assertIsNone(server.folders_api({'add': 'Comics'})[0]['error'])
        self.assertEqual(self.lines(), ["[Comics]"])

    def test_move_a_subscription(self):
        self.write(HN, NASA, "", "[Space]", ESA, "", "[Comics]", XKCD)
        self.assertIsNone(server.subscription_folder_api({'url': NASA, 'folder': 'Space'})[0]['error'])
        self.assertEqual(self.lines(), [HN, "", "[Space]", ESA, NASA, "", "[Comics]", XKCD])
        self.assertIsNone(server.subscription_folder_api({'url': XKCD, 'folder': None})[0]['error'])
        self.assertEqual(self.lines(), [HN, XKCD, "", "[Space]", ESA, NASA, "", "[Comics]"])
        # A new folder is made at the end; the name's case follows an existing folder's.
        self.assertIsNone(server.subscription_folder_api({'url': HN, 'folder': 'Tech'})[0]['error'])
        self.assertIsNone(server.subscription_folder_api({'url': XKCD, 'folder': 'space'})[0]['error'])
        self.assertEqual(self.lines(), ["", "[Space]", ESA, NASA, XKCD, "", "[Comics]", "", "[Tech]", HN])
        self.assertEqual(server.subscription_folder_api({'url': 'https://gone.example/feed', 'folder': 'Space'})[0]['error'],
                         "That subscription is no longer in feeds.txt.")

    def test_new_subscriptions_go_above_the_first_folder(self):
        self.write("# list", HN, "", "[Space]", NASA)
        with patch.object(server, "run_now"), patch.object(server, "schedule_older"):
            self.assertIsNone(server.subscribe(ESA))
        self.assertEqual(self.lines(), ["# list", HN, ESA, "", "[Space]", NASA])

    def test_rename_folder(self):
        self.write("[Space]", NASA, "[Comics]", XKCD, "[Space]", ESA)
        self.assertIsNone(server.folders_api({'rename': 'Space', 'to': 'Outer  space'})[0]['error'])
        self.assertEqual(self.lines(), ["[Outer space]", NASA, "[Comics]", XKCD, "[Outer space]", ESA])
        self.assertEqual(server.folders_api({'rename': 'Comics', 'to': 'outer SPACE'})[0]['error'], "There's already a folder called outer SPACE.")
        self.assertEqual(server.folders_api({'rename': 'Nope', 'to': 'x'})[0]['error'], "There's no folder called Nope.")
        self.assertIsNone(server.folders_api({'rename': 'Comics', 'to': 'comics'})[0]['error'])  # only its case
        self.assertEqual(server.read_folders()[0], ["Outer space", "comics"])

    def test_remove_folder_keeps_its_subscriptions(self):
        self.write(HN, "", "[Space]", NASA, "# agencies", ESA, "", "[Comics]", XKCD)
        self.assertIsNone(server.folders_api({'remove': 'Space'})[0]['error'])
        self.assertEqual(self.lines(), [HN, NASA, "# agencies", ESA, "", "[Comics]", XKCD])
        self.assertEqual(server.read_folders(), (["Comics"], {XKCD: "Comics"}))
        self.assertEqual(server.folders_api({'remove': 'Space'})[0]['error'], "There's no folder called Space.")

    def test_apis_report_folders(self):
        self.write(self.url, "", "[Space]", "", "[Comics]")
        body, status = server.folders_api({"add": "Tech"})
        self.assertEqual((status, body["folders"]), (200, ["Space", "Comics", "Tech"]))
        body, status = server.subscription_folder_api({"url": self.url, "folder": "Comics"})
        self.assertEqual(status, 200)
        self.assertEqual([(s["url"], s["folder"]) for s in body["subscriptions"]], [(self.url, "Comics")])
        body, status = server.folders_api({"remove": "Nope"})
        self.assertEqual((status, body["error"]), (400, "There's no folder called Nope."))
        body, status = server.subscription_folder_api({"url": self.url, "folder": ""})
        self.assertIsNone(body["subscriptions"][0]["folder"])
        self.assertEqual(server.folders_api({})[1], 400)

    def test_posts_get_their_folder_and_moving_reranks(self):
        self.write("[Space]", self.url)
        items = server.feed("score")["items"]
        self.assertEqual([it["folder"] for it in items], ["Space"])
        self.write("[Comics]", self.url)  # the same subscriptions, in another folder
        self.assertEqual([it["folder"] for it in server.feed("score")["items"]], ["Comics"])
