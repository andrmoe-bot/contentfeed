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
from collections.abc import Callable
from typing import Any, TypeVar
import calendar
import hashlib
import html
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlencode, urlparse

import outbound
from source_utils import FETCH_TIMEOUT, FeedError
from .source import Source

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


def login_for(url: str, logins: dict[str, Any]) -> dict[str, Any] | None:
    """The login from audiobookshelf.json for the server url is on, or None."""
    server = server_of(url)
    if server is None:
        return None
    return next((v for k, v in logins.items() if k.rstrip("/").lower() == server and isinstance(v, dict)), None)


def read_logins(path: Path) -> tuple[dict[str, Any], str | None]:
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


def missing_login(url: str, logins: dict[str, Any], problem: str | None, path: Path) -> str:
    server = server_of(url) or url
    example = json.dumps({server: {"username": "…", "password": "…"}}, ensure_ascii=False)
    why = problem or f"{path} has logins only for {', '.join(sorted(logins))}"
    return (f"{server} is an Audiobookshelf server, but there's no login for it: {why}. Add one like {example}, "
            'or {"token": "…"} with an API key')


def open_url(server: str, path: str, token: str | None = None, body: dict[str, Any] | None = None,
             headers: dict[str, str] | None = None, timeout: float = FETCH_TIMEOUT) -> outbound.Response:
    h = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    if token:
        h["Authorization"] = f"Bearer {token}"
    if body is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(server + path, json.dumps(body).encode() if body is not None else None, h)
    return outbound.urlopen(req, timeout=timeout)


def request(server: str, path: str, token: str | None = None,
            body: dict[str, Any] | None = None) -> dict[str, Any]:
    with open_url(server, path, token, body) as r:
        data: dict[str, Any] = json.loads(r.read(MAX_BYTES))
        return data


_Result = TypeVar("_Result")


def as_user(server: str, login: dict[str, Any], call: Callable[[str], _Result]) -> _Result:
    """call(token), logging in first, and again if the token has expired."""
    for attempt in range(2):
        token = tokens.get(server)
        if not token:
            token = login.get("token")
            if not token:
                try:
                    user = request(server, "/login", body={"username": login.get("username", ""),
                                                           "password": login.get("password", "")})["user"]
                except urllib.error.HTTPError as e:
                    if e.code == 401:
                        raise FeedError(f"Audiobookshelf at {server} didn't accept the password for user "
                                        f"\"{login.get('username', '')}\" in audiobookshelf.json") from e
                    raise
                token = user.get("accessToken") or user["token"]
            tokens[server] = token
        try:
            return call(token)
        except urllib.error.HTTPError as e:
            if e.code != 401 or attempt or login.get("token"):
                raise
            tokens.pop(server, None)
    raise AssertionError("authentication retry loop exited unexpectedly")


def get(server: str, login: dict[str, Any], path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    return as_user(server, login, lambda token: request(server, path, token, body))


# A year as Audiobookshelf's publishedYear may hold it for an old book: "1867", "c. 375 BC", "380 BCE", "-375"
# (also 375 BC), or a range such as "c. 475–221 BC", where an era written only after the second year is both's.
ERA = r"(?:\s*(?P<{0}>BCE?|AD|CE)\b\.?)?"
YEAR = re.compile(r"(?P<circa>(?:c|ca|circa)\.?\s*)?(?P<first>-?\d{1,4})" + ERA.format("era1")
                  + r"(?:\s*[-–—]\s*(?P<last>\d{1,4})" + ERA.format("era2") + ")?", re.IGNORECASE)
GREGORIAN_CYCLE = 146097 * 86400  # seconds in 400 years of the Gregorian calendar, which then repeats


def posts(server: str, book: dict[str, Any], series_id: str | None = None) -> list[dict[str, Any]]:
    """A post for each chapter of the book; in a series' subscription, ordered by the book's place in it."""
    meta = book.get("media", {}).get("metadata", {})
    title = meta.get("title") or "Book"
    place = next((s for s in meta.get("series") or [] if s.get("id") == series_id), None) if series_id else None
    # A series sequence, such as "2" or "1.5", as a number. Use 0 if it isn't one.
    try:
        n = float(place.get("sequence")) if place else 0.0
        sequence = int(n) if n.is_integer() else n
    except (TypeError, ValueError):
        sequence = 0
    # The series' name is the subscription's, so the book is just its place in it and its title.
    book_title = f"#{place['sequence']} · {title}" if place and place.get("sequence") else title
    # Sum the lengths in playback order to place each audio file on the book's timeline.
    ordered = sorted((f for f in book.get("media", {}).get("audioFiles", [])
                      if not f.get("exclude") and not f.get("invalid")), key=lambda f: f.get("index") or 0)
    files: list[dict[str, Any]] = []
    start = 0.0
    for f in ordered:
        end = start + (f.get("duration") or 0)
        files.append({"ino": str(f["ino"]), "start": start, "end": end,
                      "title": re.sub(r"\.\w+$", "", (f.get("metadata") or {}).get("filename") or "")})
        start = end
    # Prefer the publication date, then the year, then the date the book was added.
    date = None
    approximate = False
    exact = re.match(r"(\d{4})-(\d\d)(?:-(\d\d))?", str(meta.get("publishedDate") or ""))
    if exact:
        date = calendar.timegm((int(exact[1]), int(exact[2]), int(exact[3] or 1), 0, 0, 0))
    else:
        def astronomical_year(number: str, era: str | None) -> int | None:
            n = int(number)
            if number.startswith("-"):
                return None if era or n == 0 else 1 + n  # -375 means 375 BC
            if era and era.upper().startswith("BC"):
                return None if n == 0 else 1 - n
            return None if n == 0 else n

        for value in (meta.get("publishedDate"), meta.get("publishedYear")):
            text = str(value or "")
            match = YEAR.fullmatch(text.strip())
            if match:
                era2 = match["era2"]
                last = astronomical_year(match["last"], era2) if match["last"] else None
                first = astronomical_year(
                    match["first"], match["era1"] or (era2 if match["last"] and not match["first"].startswith("-") else None))
                if first is None or (match["last"] and (last is None or first > last)):
                    continue
                # A range ends when the book was finished, and both ranges and "c." dates are approximate.
                year = last if last is not None else first
                approximate = bool(match["circa"] or match["last"])
            elif prefix := re.match(r"\s*(\d{4})\b", text):
                year = int(prefix[1])  # a year followed by text such as "1999 (reprint)"
            else:
                continue
            # Convert January 1 in the proleptic Gregorian calendar. Astronomical year 0 is 1 BC.
            cycles = 0 if year >= 1 else (1 - year) // 400 + 1
            date = calendar.timegm((year + 400 * cycles, 1, 1, 0, 0, 0)) - cycles * GREGORIAN_CYCLE
            break
    if date is None and book.get("addedAt"):
        date = book["addedAt"] / 1000
    # A description without its HTML.
    description = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", meta.get("description") or ""))).strip()
    out = []
    # Titles and start and end times for the chapters, or for each audio file if there are no chapters.
    chapters: list[dict[str, Any]] = [
        {"title": c.get("title") or f"Chapter {i + 1}", "start": c.get("start") or 0, "end": c.get("end") or 0}
        for i, c in enumerate(book.get("media", {}).get("chapters") or [])
    ]
    if not chapters:
        chapters = [
            {"title": f["title"] or f"Part {i + 1}", "start": f["start"], "end": f["end"]}
            for i, f in enumerate(files)
        ]
    for i, c in enumerate(chapters):
        # Play the relayed file the chapter starts in, through the end of the chapter or file.
        f = next((f for f in files if f["start"] <= c["start"] < f["end"]), None)
        audio = None
        if f is not None:
            start = c["start"] - f["start"]
            end = min(c["end"], f["end"]) - f["start"]
            audio = f"/audiobookshelf/{relay_key(server)}/{book['id']}/{f['ino']}#t={start:.3f},{end:.3f}"
        out.append({
            "url": f"{server}/item/{quote(book['id'])}#chapter={i + 1}",
            "title": f"{title} · {c['title']}"[:300],
            "description": description[:500],
            "image": f"/audiobookshelf/{relay_key(server)}/{book['id']}/cover" if book["media"].get("coverPath") else None,
            "youtube": None,
            "published": date,
            "audiobookshelf": True,
            "audio": audio,
            "estimated_minutes": max(c["end"] - c["start"], 0) / 60 or None,
            # Each book is a sequence of its own, like a season of a show; its chapters follow each other.
            "sequence": book["id"],
            "sequence_title": book_title[:300],
            "sequence_url": f"{server}/item/{quote(book['id'])}",
            "episode": [sequence, i + 1],
            **({"date_approx": True} if approximate else {}),
        })
    return out


def fetch(url: str, login: dict[str, Any]) -> dict[str, Any]:
    """The chapters of the book, or of every book in the series, url is the page of, like source_utils.fetch()."""
    target = parse(url)
    if target is None:
        raise FeedError(f"invalid Audiobookshelf URL: {url}")
    server, book_id, library, series_id = target
    try:
        if book_id:
            found = [get(server, login, f"/api/items/{quote(book_id)}?expanded=1")]
            name = found[0].get("media", {}).get("metadata", {}).get("title") or "Book"
        else:
            if library is None or series_id is None:
                raise FeedError(f"Audiobookshelf URL has no series ID: {url}")
            # Read the series in sequence order, then fetch each book's chapters and audio files in one batch.
            listing = get(server, login, f"/api/libraries/{quote(library)}/items?" + urlencode({
                "filter": "series." + base64.b64encode(series_id.encode()).decode(), "sort": "sequence", "limit": MAX_BOOKS}))
            ids = [b["id"] for b in listing.get("results", [])]
            found = get(server, login, "/api/items/batch/get", {"libraryItemIds": ids}).get("libraryItems", []) if ids else []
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

    def read(self, url: str, prior: dict[str, Any] | None, force: bool) -> dict[str, Any]:
        path = self.data_files["AUDIOBOOKSHELF_FILE"]
        logins, problem = read_logins(path)
        login = login_for(url, logins)
        if login is None:
            raise FeedError(missing_login(url, logins, problem, path))
        return fetch(url, login)

    def claims(self, url: str) -> bool:
        logins, _ = read_logins(self.data_files["AUDIOBOOKSHELF_FILE"])
        return login_for(url, logins) is not None

    def saved_as(self, old: dict[str, Any]) -> bool:
        return any(p.get("audiobookshelf") for p in old.get("items", []))
