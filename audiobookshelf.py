"""Subscriptions to audiobooks on an Audiobookshelf server: a book's chapters, as feed posts.

A subscription is a book's page on the server, such as https://abs.example/item/…, or a series' page,
such as https://abs.example/library/…/series/…, for every book in the series. Each book is a sequence in
the feed, like a season of a TV show, and each of its chapters is a post (each audio file, for a book
without chapters). The login for each server is kept in audiobookshelf.json in the data directory:

    {"https://abs.example": {"username": "me", "password": "…"}}

or, with an API key made in Audiobookshelf's settings, {"https://abs.example": {"token": "…"}}.
The server's address includes its base path, if it has one, such as https://example.com/audiobookshelf.
"""

import base64
import calendar
import hashlib
import html
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.parse import quote, urlencode, urlparse

import outbound
from feeds import FETCH_TIMEOUT, FeedError
from source import Source

MAX_BYTES = 50_000_000
MAX_BOOKS = 500  # in a series
STREAM_TIMEOUT = 60
USER_AGENT = "ContentFeed/1.0"
PAGE = re.compile(r"^(.*?)/(?:item/([\w-]+)|library/([\w-]+)/series/([\w-]+))/?$")

tokens: dict[str, str] = {}  # server -> access token from logging in, kept in memory only


def parse(url: str) -> tuple[str, str | None, str | None, str | None] | None:
    """(server, book id, library id, series id) for a book's or series' page, or None for any other address."""
    p = urlparse(url)
    m = PAGE.match(p.path)
    if not m or p.scheme not in ("http", "https"):
        return None
    return f"{p.scheme.lower()}://{p.netloc.lower()}{m.group(1).rstrip('/')}", m.group(2), m.group(3), m.group(4)


def server_of(url: str) -> str | None:
    found = parse(url)
    return found[0] if found else None


def relay_key(server: str) -> str:
    return hashlib.sha256(server.encode()).hexdigest()[:12]


def login_for(url: str, logins: dict) -> dict | None:
    """The login from audiobookshelf.json for the server url is on, or None."""
    server = server_of(url)
    if server is None:
        return None
    return next((v for k, v in logins.items() if k.rstrip("/").lower() == server and isinstance(v, dict)), None)


def read_logins(path: Path) -> tuple[dict, str | None]:
    """The logins in audiobookshelf.json, and what's wrong with the file if it can't be used."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, f"there's no {path}"
    except (OSError, UnicodeDecodeError) as e:
        return {}, f"couldn't read {path}: {getattr(e, 'strerror', None) or e}"
    try:
        logins = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError as e:
        return {}, f"{path} isn't valid JSON: {e.msg.lower()} at line {e.lineno}, column {e.colno}"
    if not isinstance(logins, dict):
        return {}, f"{path} should hold an object of server addresses, not a {type(logins).__name__}"
    return logins, None if logins else f"{path} has no logins"


def missing_login(url: str, logins: dict, problem: str | None, path: Path) -> str:
    server = server_of(url) or url
    example = json.dumps({server: {"username": "…", "password": "…"}}, ensure_ascii=False)
    why = problem or f"{path} has logins only for {', '.join(sorted(logins))}"
    return (f"{server} is an Audiobookshelf server, but there's no login for it: {why}. Add one like {example}, "
            'or {"token": "…"} with an API key')


def open_url(server: str, path: str, token: str | None = None, body: dict | None = None,
             headers: dict | None = None, timeout: float = FETCH_TIMEOUT):
    h = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    if token:
        h["Authorization"] = f"Bearer {token}"
    if body is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(server + path, json.dumps(body).encode() if body is not None else None, h)
    return outbound.urlopen(req, timeout=timeout)


def request(server: str, path: str, token: str | None = None, body: dict | None = None):
    with open_url(server, path, token, body) as r:
        return json.loads(r.read(MAX_BYTES))


def is_audiobookshelf(url: str) -> bool:
    """Whether url is a book or series page on an Audiobookshelf server, for a helpful error without a login."""
    server = server_of(url)
    try:
        return bool(server) and request(server, "/status").get("app") == "audiobookshelf"
    except (OSError, ValueError, AttributeError):
        return False


def log_in(server: str, login: dict) -> str:
    if login.get("token"):
        tokens[server] = login["token"]
        return tokens[server]
    try:
        user = request(server, "/login", body={"username": login.get("username", ""),
                                               "password": login.get("password", "")})["user"]
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise FeedError(f"Audiobookshelf at {server} didn't accept the password for user "
                            f"\"{login.get('username', '')}\" in audiobookshelf.json") from e
        raise
    tokens[server] = user.get("accessToken") or user["token"]
    return tokens[server]


def as_user(server: str, login: dict, call):
    """call(token), logging in first, and again if the token has expired."""
    for attempt in range(2):
        token = tokens.get(server) or log_in(server, login)
        try:
            return call(token)
        except urllib.error.HTTPError as e:
            if e.code != 401 or attempt or login.get("token"):
                raise
            tokens.pop(server, None)


def get(server: str, login: dict, path: str, body: dict | None = None):
    return as_user(server, login, lambda token: request(server, path, token, body))


def stream(server: str, login: dict, path: str, headers: dict):
    """Open an audio file or cover as the user; the caller closes it."""
    return as_user(server, login, lambda token: open_url(server, path, token, headers=headers, timeout=STREAM_TIMEOUT))


def number(value) -> float:
    """A series sequence, such as "2" or "1.5", as a number; 0 if it isn't one."""
    try:
        n = float(value)
        return int(n) if n.is_integer() else n
    except (TypeError, ValueError):
        return 0


# A year as Audiobookshelf's publishedYear may hold it for an old book: "1867", "c. 375 BC", "380 BCE", "-375"
# (also 375 BC), or a range such as "c. 475–221 BC", where an era written only after the second year is both's.
ERA = r"(?:\s*(?P<{0}>BCE?|AD|CE)\b\.?)?"
YEAR = re.compile(r"(?P<circa>(?:c|ca|circa)\.?\s*)?(?P<first>-?\d{1,4})" + ERA.format("era1")
                  + r"(?:\s*[-–—]\s*(?P<last>\d{1,4})" + ERA.format("era2") + ")?", re.IGNORECASE)
GREGORIAN_CYCLE = 146097 * 86400  # seconds in 400 years of the Gregorian calendar, which then repeats


def start_of_year(year: int) -> float:
    """Unix time of 1 January of a year of the proleptic Gregorian calendar, counted astronomically:
    0 is 1 BC and -398 is 399 BC."""
    cycles = 0 if year >= 1 else (1 - year) // 400 + 1
    return calendar.timegm((year + 400 * cycles, 1, 1, 0, 0, 0)) - cycles * GREGORIAN_CYCLE


def year_of(text: str) -> tuple[int, bool] | None:
    """The year text gives, counted astronomically (see start_of_year), and whether it's approximate:
    marked "c.", or a range, which counts as its last year, when the book was finished. A year
    followed by something else, such as "1999 (reprint)", is that year. None for no year."""
    m = YEAR.fullmatch(text.strip())
    if not m:
        m = re.match(r"\s*(\d{4})\b", text)
        return (int(m.group(1)), False) if m else None

    def bc(number: str, era: str | None) -> int | None:
        n = int(number)
        if number.startswith("-"):
            return None if era or n == 0 else 1 + n  # -375 is 375 BC, as historians write it
        if era and era.upper().startswith("BC"):
            return None if n == 0 else 1 - n
        return None if n == 0 else n

    era2 = m["era2"]
    last = bc(m["last"], era2) if m["last"] else None
    first = bc(m["first"], m["era1"] or (era2 if m["last"] and not m["first"].startswith("-") else None))
    if first is None or (m["last"] and (last is None or first > last)):
        return None
    return (last if m["last"] else first), bool(m["circa"] or m["last"])


def published(book: dict) -> tuple[float | None, bool]:
    """When the book came out: its date, or its year, or only if neither is known, when it was added; and
    whether that is approximate, as a year such as "c. 375 BC" or "475–221 BC" is (see year_of)."""
    meta = book.get("media", {}).get("metadata", {})
    m = re.match(r"(\d{4})-(\d\d)(?:-(\d\d))?", str(meta.get("publishedDate") or ""))
    if m:
        return calendar.timegm((int(m.group(1)), int(m.group(2)), int(m.group(3) or 1), 0, 0, 0)), False
    for value in (meta.get("publishedDate"), meta.get("publishedYear")):
        found = year_of(str(value or ""))
        if found:
            return start_of_year(found[0]), found[1]
    return (book["addedAt"] / 1000 if book.get("addedAt") else None), False


def tracks(book: dict) -> list[dict]:
    """The book's audio files in playing order, each with "ino", "start" and "end" in seconds of the book."""
    files = sorted((f for f in book.get("media", {}).get("audioFiles", []) if not f.get("exclude") and not f.get("invalid")),
                   key=lambda f: f.get("index") or 0)
    out, start = [], 0.0
    for f in files:
        end = start + (f.get("duration") or 0)
        out.append({"ino": str(f["ino"]), "start": start, "end": end,
                    "title": re.sub(r"\.\w+$", "", (f.get("metadata") or {}).get("filename") or "")})
        start = end
    return out


def chapters(book: dict, files: list[dict]) -> list[dict]:
    """{"title", "start", "end"} for each chapter, or for each audio file of a book without chapters."""
    marked = [{"title": c.get("title") or f"Chapter {i + 1}", "start": c.get("start") or 0, "end": c.get("end") or 0}
              for i, c in enumerate(book.get("media", {}).get("chapters") or [])]
    if marked:
        return marked
    return [{"title": f["title"] or f"Part {i + 1}", "start": f["start"], "end": f["end"]} for i, f in enumerate(files)]


def audio(server: str, book_id: str, files: list[dict], start: float, end: float) -> str | None:
    """Where the browser plays a chapter: the relayed file it starts in, from its start to its end
    there. A chapter that runs on into the next file stops at the end of the first."""
    f = next((f for f in files if f["start"] <= start < f["end"]), None)
    if f is None:
        return None
    a, b = start - f["start"], min(end, f["end"]) - f["start"]
    return f"/audiobookshelf/{relay_key(server)}/{book_id}/{f['ino']}#t={a:.3f},{b:.3f}"


def plain(text: str) -> str:
    """A description without its HTML."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def posts(server: str, book: dict, series_id: str | None = None) -> list[dict]:
    """A post for each chapter of the book; in a series' subscription, ordered by the book's place in it."""
    meta = book.get("media", {}).get("metadata", {})
    title = meta.get("title") or "Book"
    place = next((s for s in meta.get("series") or [] if s.get("id") == series_id), None) if series_id else None
    sequence = number(place.get("sequence")) if place else 0
    # The series' name is the subscription's, so the book is just its place in it and its title.
    book_title = f"#{place['sequence']} · {title}" if place and place.get("sequence") else title
    files = tracks(book)
    date, approximate = published(book)
    out = []
    for i, c in enumerate(chapters(book, files)):
        out.append({
            "url": f"{server}/item/{quote(book['id'])}#chapter={i + 1}",
            "title": f"{title} · {c['title']}"[:300],
            "description": plain(meta.get("description"))[:500],
            "image": f"/audiobookshelf/{relay_key(server)}/{book['id']}/cover" if book["media"].get("coverPath") else None,
            "youtube": None,
            "published": date,
            "audiobookshelf": True,
            "audio": audio(server, book["id"], files, c["start"], c["end"]),
            "estimated_minutes": max(c["end"] - c["start"], 0) / 60 or None,
            # Each book is a sequence of its own, like a season of a show; its chapters follow each other.
            "sequence": book["id"],
            "sequence_title": book_title[:300],
            "sequence_url": f"{server}/item/{quote(book['id'])}",
            "episode": [sequence, i + 1],
            **({"date_approx": True} if approximate else {}),
        })
    return out


def books(server: str, login: dict, library: str, series_id: str) -> list[dict]:
    """Every book in the series, with its chapters and audio files."""
    found = get(server, login, f"/api/libraries/{quote(library)}/items?" + urlencode({
        "filter": "series." + base64.b64encode(series_id.encode()).decode(), "sort": "sequence", "limit": MAX_BOOKS}))
    ids = [b["id"] for b in found.get("results", [])]
    if not ids:
        return []
    return get(server, login, "/api/items/batch/get", {"libraryItemIds": ids}).get("libraryItems", [])


def fetch(url: str, login: dict) -> dict:
    """The chapters of the book, or of every book in the series, url is the page of, like feeds.fetch()."""
    server, book_id, library, series_id = parse(url)
    try:
        if book_id:
            found = [get(server, login, f"/api/items/{quote(book_id)}?expanded=1")]
            name = found[0].get("media", {}).get("metadata", {}).get("title") or "Book"
        else:
            found = books(server, login, library, series_id)
            name = next((s.get("name") for b in found for s in b.get("media", {}).get("metadata", {}).get("series") or []
                         if s.get("id") == series_id and s.get("name")), "Series")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise FeedError(f"Audiobookshelf at {server} has no {'book' if book_id else 'series'} there") from e
        raise FeedError(f"HTTP {e.code} from Audiobookshelf at {server}") from e
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise FeedError(f"couldn't read Audiobookshelf at {server}: {e}") from e
    items = [p for b in found if b.get("mediaType", "book") == "book" for p in posts(server, b, series_id)]
    return {
        "title": name,
        "site": url,
        "icon": server + "/favicon.ico",
        "items": items,
        "fetched": time.time(),
        "feed_url": url,
        "complete": True,  # every chapter there is: ones missing from it were removed from the server
    }


class AudiobookshelfSource(Source):
    name = "audiobookshelf"
    pages = False

    def __init__(self, login_file: Callable[[], Path]):
        self.login_file = login_file

    def read(self, url: str, prior: dict | None, force: bool) -> dict:
        path = self.login_file()
        logins, problem = read_logins(path)
        login = login_for(url, logins)
        if login is None:
            raise FeedError(missing_login(url, logins, problem, path))
        return fetch(url, login)

    def claims(self, url: str) -> bool:
        logins, _ = read_logins(self.login_file())
        return login_for(url, logins) is not None

    def saved_as(self, old: dict) -> bool:
        return any(p.get("audiobookshelf") for p in old.get("items", []))
