import unittest
from unittest.mock import patch

import audiobookshelf as abs_
import series
import server

SERVER = "https://abs.example/audiobookshelf"
KEY = abs_.relay_key(SERVER)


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
        posts = abs_.posts(SERVER, b, "saga")
        self.assertEqual([p["title"] for p in posts], ["First · Opening", "First · Middle", "First · Ending"])
        self.assertEqual(posts[1]["audio"], f"/audiobookshelf/{KEY}/b1/7#t=20.000,45.000")
        self.assertEqual(posts[1]["url"], SERVER + "/item/b1#chapter=2")
        self.assertEqual(posts[1]["estimated_minutes"], 25 / 60)
        self.assertEqual((posts[1]["series"], posts[1]["series_title"], posts[1]["episode"]), ("b1", "Saga #1 · First", [1, 2]))
        self.assertEqual(posts[1]["series_url"], SERVER + "/item/b1")
        self.assertEqual(posts[0]["published"], 1293840000)
        self.assertEqual(posts[0]["description"], "A good book.")
        self.assertEqual(posts[0]["image"], f"/audiobookshelf/{KEY}/b1/cover")

    def test_chapters_across_files_play_from_the_file_they_start_in(self):
        b = book("b2", "Second", [(0, 25, "One"), (25, 50, "Two")], files=((3, 30.0), (4, 30.0)))
        one, two = abs_.posts(SERVER, b)
        self.assertEqual(one["audio"], f"/audiobookshelf/{KEY}/b2/3#t=0.000,25.000")
        self.assertEqual(two["audio"], f"/audiobookshelf/{KEY}/b2/3#t=25.000,30.000")  # stops at the file's end

    def test_a_book_without_chapters_has_a_post_per_file(self):
        posts = abs_.posts(SERVER, book("b3", "Third", files=((5, 30.0), (6, 40.0))))
        self.assertEqual([p["title"] for p in posts], ["Third · Part 1", "Third · Part 2"])
        self.assertEqual(posts[1]["audio"], f"/audiobookshelf/{KEY}/b3/6#t=0.000,40.000")
        self.assertEqual(posts[1]["published"], 1_700_000_000)  # when it was added, with no date known

    def test_a_book_without_a_cover_has_no_picture(self):
        b = book("b4", "Fourth")
        b["media"]["coverPath"] = None
        self.assertIsNone(abs_.posts(SERVER, b)[0]["image"])

    def test_each_book_is_a_series_and_books_go_in_series_order(self):
        first = book("b1", "First", [(0, 10, "A"), (10, 20, "B")], sequence="1")
        second = book("b2", "Second", [(0, 10, "A"), (10, 20, "B")], sequence="1.5")
        items = abs_.posts(SERVER, second, "saga") + abs_.posts(SERVER, first, "saga")
        groups = series.groups({"title": "Saga", "items": items})
        self.assertEqual(sorted(g["title"] for g in groups), ["Saga #1 · First", "Saga #1.5 · Second"])
        b1 = next(g for g in groups if g["id"] == "b1")
        self.assertEqual(b1["prev"], {SERVER + "/item/b1#chapter=2": items[2]})
        self.assertEqual(items[0]["episode"], [1.5, 1])


class FetchTests(unittest.TestCase):
    def test_series_reads_every_book_with_its_chapters(self):
        calls = []

        def get(server_url, login, path, body=None):
            calls.append((path, body))
            if path.startswith("/api/libraries/"):
                return {"results": [{"id": "b1"}, {"id": "b2"}]}
            return {"libraryItems": [book("b1", "First", [(0, 60, "All")]), book("b2", "Second", sequence="2")]}

        with patch.object(abs_, "get", get):
            result = abs_.fetch("https://abs.example/library/lib/series/saga", {"token": "t"})
        self.assertEqual(calls[0][0], "/api/libraries/lib/items?filter=series.c2FnYQ%3D%3D&sort=sequence&limit=500")
        self.assertEqual(calls[1], ("/api/items/batch/get", {"libraryItemIds": ["b1", "b2"]}))
        self.assertEqual(result["title"], "Saga")
        self.assertEqual([p["series"] for p in result["items"]], ["b1", "b2"])
        self.assertTrue(result["complete"])

    def test_login_with_password_uses_the_access_token(self):
        abs_.tokens.clear()
        with patch.object(abs_, "request", return_value={"user": {"accessToken": "fresh", "token": "old"}}) as request:
            self.assertEqual(abs_.log_in(SERVER, {"username": "me", "password": "pw"}), "fresh")
        request.assert_called_once_with(SERVER, "/login", body={"username": "me", "password": "pw"})


class RelayTests(unittest.TestCase):
    def setUp(self):
        posts = abs_.posts(SERVER, book("b1", "First", [(0, 60, "All")], files=((7, 60.0),)))
        patches = [patch.object(server, "subscriptions", {"sub": {"items": posts}}),
                   patch.object(server.audiobookshelf, "read_logins", return_value=({SERVER: {"token": "t"}}, None))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_relays_only_files_and_covers_of_posts_in_the_feed(self):
        self.assertEqual(server.audiobookshelf_relay_target(KEY, "b1", "7"), (SERVER, {"token": "t"}, "/api/items/b1/file/7"))
        self.assertEqual(server.audiobookshelf_relay_target(KEY, "b1", "cover")[2], "/api/items/b1/cover?width=640")
        self.assertIsNone(server.audiobookshelf_relay_target(KEY, "b1", "8"))
        self.assertIsNone(server.audiobookshelf_relay_target(KEY, "b9", "7"))
        self.assertIsNone(server.audiobookshelf_relay_target("0" * 12, "b1", "7"))
        self.assertTrue(server.ABS_RELAY.fullmatch(f"/audiobookshelf/{KEY}/b1/7"))

    def test_source_and_details(self):
        post = server.subscriptions["sub"]["items"][0]
        self.assertEqual(server.known_source(SERVER + "/item/b1", {"items": [post]}), "audiobookshelf")
        self.assertFalse(server.missing_details({**post, "estimated_minutes": None}))


if __name__ == "__main__":
    unittest.main()
