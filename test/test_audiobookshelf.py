import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, call, patch

from subscription_sources import audiobookshelf as abs_
import ranking
import sequences
import server
from .support import temporary_data_dir

SERVER = "https://abs.example/audiobookshelf"
KEY = abs_.relay_key(SERVER)


def read_books(url):
    reader = abs_.AudiobookshelfSource({"AUDIOBOOKSHELF_FILE": server.AUDIOBOOKSHELF_FILE})
    with patch.object(abs_, "read_logins", return_value=({abs_.server_of(url): {"token": "t"}}, None)):
        return reader.read(url, None, True)


def book_posts(server_url, book, series_id=None):
    if series_id is None:
        url = f"{server_url}/item/{book['id']}"
        with patch.object(abs_, "get", return_value=book):
            return read_books(url)["items"]
    url = f"{server_url}/library/test/series/{series_id}"
    with patch.object(abs_, "get", side_effect=[{"results": [{"id": book["id"]}]}, {"libraryItems": [book]}]):
        return read_books(url)["items"]


def book(ident, title, chapters=(), files=((1, 60.0),), sequence="1", **meta):
    return {
        "id": ident, "mediaType": "book", "addedAt": 1_700_000_000_000,
        "media": {
            "coverPath": f"/metadata/items/{ident}/cover.jpg",
            "metadata": {"title": title, "description": "<p>A <b>good</b> book.</p>",
                         "series": [{"id": "saga", "name": "Saga", "sequence": sequence}], **meta},
            "chapters": [{"id": i, "start": a, "end": b, "title": t} for i, (a, b, t) in enumerate(chapters)],
            "audioFiles": [{"index": i + 1, "ino": str(ino), "duration": d, "metadata": {"filename": f"Part {i + 1}.mp3"}}
                           for i, (ino, d) in enumerate(files)],
        },
    }


class AddressTests(unittest.TestCase):
    def test_book_and_series_pages_keep_the_base_path(self):
        self.assertEqual(abs_.parse(SERVER + "/item/abc-1"), (SERVER, "abc-1", None, None))
        self.assertEqual(abs_.parse("https://ABS.example/library/lib/series/saga/"),
                         ("https://abs.example", None, "lib", "saga"))
        self.assertIsNone(abs_.parse("https://abs.example/library/lib"))

    def test_login_matches_the_server_with_its_base_path(self):
        logins = {"https://abs.example": {"token": "x"}, SERVER + "/": {"token": "y"}}
        self.assertEqual(abs_.login_for(SERVER + "/item/a", logins), {"token": "y"})
        self.assertIsNone(abs_.login_for("https://other.example/item/a", logins))


class ChapterPostTests(unittest.TestCase):
    def test_each_chapter_of_one_file_is_a_post_playing_its_part(self):
        b = book("b1", "First", [(0, 20, "Opening"), (20, 45, "Middle"), (45, 60, "Ending")], files=((7, 60.0),),
                 publishedYear="2011")
        posts = book_posts(SERVER, b, "saga")
        self.assertEqual([p["title"] for p in posts], ["First · Opening", "First · Middle", "First · Ending"])
        self.assertEqual(posts[1]["audio"], f"/audiobookshelf/{KEY}/b1/7#t=20.000,45.000")
        self.assertEqual(posts[1]["url"], SERVER + "/item/b1#chapter=2")
        self.assertEqual(posts[1]["estimated_minutes"], 25 / 60)
        self.assertEqual((posts[1]["sequence"], posts[1]["sequence_title"], posts[1]["episode"]), ("b1", "#1 · First", [1, 2]))
        self.assertEqual(posts[1]["sequence_url"], SERVER + "/item/b1")
        self.assertEqual(posts[0]["published"], 1293840000)
        self.assertEqual(posts[0]["description"], "A good book.")
        self.assertEqual(posts[0]["image"], f"/audiobookshelf/{KEY}/b1/cover")

    def test_chapters_across_files_play_from_the_file_they_start_in(self):
        b = book("b2", "Second", [(0, 25, "One"), (25, 50, "Two")], files=((3, 30.0), (4, 30.0)))
        one, two = book_posts(SERVER, b)
        self.assertEqual(one["audio"], f"/audiobookshelf/{KEY}/b2/3#t=0.000,25.000")
        self.assertEqual(two["audio"], f"/audiobookshelf/{KEY}/b2/3#t=25.000,30.000")  # stops at the file's end

    def test_a_book_without_chapters_has_a_post_per_file(self):
        posts = book_posts(SERVER, book("b3", "Third", files=((5, 30.0), (6, 40.0))))
        self.assertEqual([p["title"] for p in posts], ["Third · Part 1", "Third · Part 2"])
        self.assertEqual(posts[1]["audio"], f"/audiobookshelf/{KEY}/b3/6#t=0.000,40.000")
        self.assertEqual(posts[1]["published"], 1_700_000_000)  # when it was added, with no date known

    def test_a_book_without_a_cover_has_no_picture(self):
        b = book("b4", "Fourth")
        b["media"]["coverPath"] = None
        self.assertIsNone(book_posts(SERVER, b)[0]["image"])

    def test_each_book_is_a_sequence_and_books_go_in_sequence_order(self):
        first = book("b1", "First", [(0, 10, "A"), (10, 20, "B")], sequence="1")
        second = book("b2", "Second", [(0, 10, "A"), (10, 20, "B")], sequence="1.5")
        items = book_posts(SERVER, second, "saga") + book_posts(SERVER, first, "saga")
        groups = sequences.groups({"title": "Saga", "items": items})
        self.assertEqual(sorted(g["title"] for g in groups), ["#1 · First", "#1.5 · Second"])
        b1 = next(g for g in groups if g["id"] == "b1")
        self.assertEqual(b1["prev"], {SERVER + "/item/b1#chapter=2": items[2]})
        self.assertEqual(items[0]["episode"], [1.5, 1])


class PublishedTests(unittest.TestCase):
    def date(self, **meta):
        post = book_posts(SERVER, book("b", "Old", **meta))[0]
        return post["published"], post.get("date_approx", False)

    def test_dates_and_years_of_our_era(self):
        self.assertEqual(self.date(publishedDate="2011-05-03"), (1304380800, False))
        self.assertEqual(self.date(publishedYear="1867"), (-3250368000, False))
        self.assertEqual(self.date(publishedYear="1999 (reprint)"), (915148800, False))
        self.assertEqual(self.date(publishedYear="c. 1650"), (-10098172800, True))

    def test_years_before_our_era_count_back_from_1_bc(self):
        # 1 BC is the year before AD 1, and a leap year, as in the proleptic Gregorian calendar.
        self.assertEqual(self.date(publishedYear="1 BC")[0], self.date(publishedYear="1")[0] - 366 * 86400)
        self.assertEqual(self.date(publishedYear="1")[0], -62135596800)  # 0001-01-01
        bc_399 = self.date(publishedYear="399 BC")[0]
        self.assertEqual(self.date(publishedYear="c. 399 BC"), (bc_399, True))
        self.assertEqual(self.date(publishedYear="399 BCE"), (bc_399, False))
        self.assertEqual(self.date(publishedYear="-399"), (bc_399, False))
        # Counted day by day: each year from 399 BC (astronomical -398) to 1 BC (0) before 1 January AD 1
        leap = lambda y: y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)
        days = sum(366 if leap(y) else 365 for y in range(-398, 1))
        self.assertEqual(bc_399, self.date(publishedYear="1")[0] - days * 86400)

    def test_a_range_is_approximate_and_counts_as_its_last_year(self):
        self.assertEqual(self.date(publishedYear="c. 475–221 BC"), (self.date(publishedYear="221 BC")[0], True))
        self.assertEqual(self.date(publishedYear="475 BC - 221 BC"), (self.date(publishedYear="221 BC")[0], True))
        self.assertEqual(self.date(publishedYear="1840-1850"), (self.date(publishedYear="1850")[0], True))

    def test_what_is_no_year_falls_back_to_when_it_was_added(self):
        for value in ("0", "-0", "221–475 BC", "380 BC AD", "unknown", ""):
            self.assertEqual(self.date(publishedYear=value), (1_700_000_000, False), value)

    def test_an_approximate_year_marks_the_posts_date_as_approximate(self):
        old, new = (book_posts(SERVER, book("b", "Old", publishedYear=year))[0] for year in ("c. 375 BC", "1867"))
        self.assertTrue(old["date_approx"])
        self.assertNotIn("date_approx", new)
        self.assertFalse(server.missing_details(old))  # nothing could make an ancient book's date exact

    def test_an_ancient_age_is_counted_in_calendar_years(self):
        now = self.date(publishedYear="2026")[0]
        self.assertEqual(ranking.hours_label(int((now - self.date(publishedYear="399 BC")[0]) // 3600)), "2424 years")
        self.assertEqual(ranking.hours_label(3 * 365 * 24), "3 years")  # as YouTube's "3 years ago" is read


class FetchTests(unittest.TestCase):
    def test_series_reads_every_book_with_its_chapters(self):
        calls = []

        def get(server_url, login, path, body=None):
            calls.append((path, body))
            if path.startswith("/api/libraries/"):
                return {"results": [{"id": "b1"}, {"id": "b2"}]}
            return {"libraryItems": [book("b1", "First", [(0, 60, "All")]), book("b2", "Second", sequence="2")]}

        with patch.object(abs_, "get", get):
            result = read_books("https://abs.example/library/lib/series/saga")
        self.assertEqual(calls[0][0], "/api/libraries/lib/items?filter=series.c2FnYQ%3D%3D&sort=sequence&limit=500")
        self.assertEqual(calls[1], ("/api/items/batch/get", {"libraryItemIds": ["b1", "b2"]}))
        self.assertEqual(result["title"], "Saga")
        self.assertEqual([p["sequence"] for p in result["items"]], ["b1", "b2"])
        self.assertTrue(result["complete"])

    def test_login_with_password_uses_the_access_token(self):
        abs_.tokens.clear()
        with patch.object(abs_, "request", return_value={"user": {"accessToken": "fresh", "token": "old"}}) as request:
            self.assertEqual(abs_.as_user(SERVER, {"username": "me", "password": "pw"}, lambda token: token), "fresh")
        request.assert_called_once_with(SERVER, "/login", body={"username": "me", "password": "pw"})


class RelayTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(temporary_data_dir())
        posts = book_posts(SERVER, book("b1", "First", [(0, 60, "All")], files=((7, 60.0),)))
        patches = [patch.object(server, "subscriptions", {"sub": {"items": posts}}),
                   patch.object(server.audiobookshelf, "read_logins", return_value=({SERVER: {"token": "t"}}, None))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_relays_only_files_and_covers_of_posts_in_the_feed(self):
        handler = server.Handler.__new__(server.Handler)
        handler.headers = {}
        with patch.object(abs_, "tokens", {}), patch.object(abs_, "open_url", return_value=MagicMock()) as open_file, \
                patch.object(handler, "_stream"), patch.object(handler, "_not_found") as not_found:
            for key, book_id, part in ((KEY, "b1", "7"), (KEY, "b1", "cover"), (KEY, "b1", "8"),
                                       (KEY, "b9", "7"), ("0" * 12, "b1", "7")):
                handler.path = f"/audiobookshelf/{key}/{book_id}/{part}"
                handler.do_GET()
        self.assertEqual(open_file.call_args_list, [
            call(SERVER, "/api/items/b1/file/7", "t", headers={}, timeout=abs_.STREAM_TIMEOUT),
            call(SERVER, "/api/items/b1/cover?width=640", "t", headers={}, timeout=abs_.STREAM_TIMEOUT),
        ])
        self.assertEqual(not_found.call_count, 3)
        self.assertTrue(server.ABS_RELAY.fullmatch(f"/audiobookshelf/{KEY}/b1/7"))

    def test_source_and_details(self):
        post = server.subscriptions["sub"]["items"][0]
        self.assertEqual(server.known_source(SERVER + "/item/b1", {"items": [post]}), "audiobookshelf")
        self.assertFalse(server.missing_details({**post, "estimated_minutes": None}))
