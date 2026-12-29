"""Shared HTTP, feed, and HTML listing helpers for subscription sources.

A subscription can be given as the feed itself or as a page that has one, such as a subreddit,
a blog, or a Mastodon profile. Many sites have a feed without
linking to it, so discover() also tries the usual addresses, such as /feed and /rss.xml. Pages with no
feed at all are read by pages.py instead.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Mapping
from typing import Any
import json
import math
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse
import outbound

USER_AGENT = outbound.USER_AGENT
FETCH_TIMEOUT = 10
MAX_FEED_BYTES = 20_000_000  # some blogs put every whole post in their feed
MAX_ITEMS_PER_FEED = 50
MAX_WATCH_PAGE_BYTES = 4_000_000
FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/feed+xml", "application/rdf+xml")
# Where feeds usually are when a page doesn't link to one, tried under the page and then the site
USUAL_FEEDS = ("feed", "rss.xml", "feed.xml", "index.xml", "atom.xml", "rss")


class Source(ABC):
    """A kind of subscription: how to read its posts, and how to tell a subscription is one."""

    name: str
    # Whether posts have their own pages to read details from (see server.refresh).
    pages: bool = True

    def __init__(self, data_files: Mapping[str, Path]) -> None:
        self.data_files = data_files

    @abstractmethod
    def read(self, url: str, prior: dict[str, Any] | None, force: bool) -> dict[str, Any] | None:
        """Read the subscription’s posts, or return None if unchanged.

        Prior is the saved subscription, or None to read from scratch. Force requests a read
        even when the subscription was read recently.
        """

    def claims(self, url: str) -> bool:
        """Whether a new subscription is this kind by its address or its server's login."""
        return False

    def saved_as(self, old: dict[str, Any]) -> bool:
        """Whether a subscription saved before sources were recorded is this kind."""
        return False


def saved_urls(prior: dict[str, Any] | None) -> set[str]:
    """The addresses of the posts saved about a subscription."""
    return {p["url"] for p in (prior or {}).get("items", [])}


class FeedError(Exception):
    pass


class NoFeed(FeedError):
    """The page has no feed, so pages.py can read its posts from the page itself."""


def open_url(url: str, accept: str, headers: dict[str, str] | None = None) -> outbound.Response:
    """urlopen with our User-Agent. YouTube gets a cookie that skips its EU consent page."""
    h = {"User-Agent": USER_AGENT, "Accept": accept, **(headers or {})}
    if urlparse(url).netloc.lower().endswith("youtube.com"):
        h["Cookie"] = "SOCS=CAI"
    return outbound.urlopen(urllib.request.Request(url, headers=h), timeout=FETCH_TIMEOUT)


def known_feed_url(url: str) -> str | None:
    """Feed URLs that can be worked out from the address alone, without fetching anything."""
    p = urlparse(url)
    host = p.netloc.lower().removeprefix("www.").removeprefix("m.").removeprefix("old.")
    if host == "reddit.com" and re.match(r"^/(r|user|u)/[^/]+/?$", p.path):
        return f"https://www.reddit.com{p.path.rstrip('/')}/.rss"
    return None


class MetaParser(HTMLParser):
    """A page's title, icon, <meta> tags, first <time datetime>, first <video> and <audio> files, JSON-LD data and
    the start of its text."""

    MAX_TEXT = 20_000

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.icon: str | None = None
        self.time: str | None = None
        self.video: str | None = None  # the src of the first <video>, or of a <source> in it
        self.audio: str | None = None  # the same for <audio>
        self._in_media: str | None = None  # "video" or "audio" while inside one
        self.json_ld: list[str] = []
        self._in: str | None = None  # "title", "json_ld", "script" or "style" while inside one
        self.title = ""
        self.text: list[str] = []  # the page's visible text, up to MAX_TEXT characters
        self._text_length = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").lower()
            if key and "content" in a and key not in self.meta:
                self.meta[key] = a["content"].strip()
        elif tag == "link" and "icon" in a.get("rel", "").lower() and not self.icon:
            self.icon = a.get("href")
        elif tag == "title":
            self._in = "title"
        elif tag == "script" and a.get("type", "").lower() == "application/ld+json":
            self._in = "json_ld"
            self.json_ld.append("")
        elif tag in ("script", "style"):
            self._in = tag
        elif tag == "time" and a.get("datetime") and not self.time:
            self.time = a["datetime"]
        elif tag in ("video", "audio"):
            self._in_media = tag
            if not getattr(self, tag):
                setattr(self, tag, a.get("src") or None)
        elif tag == "source" and self._in_media and not getattr(self, self._in_media):
            setattr(self, self._in_media, a.get("src") or None)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("title", "script", "style"):
            self._in = None
        elif tag == self._in_media:
            self._in_media = None

    def handle_data(self, data: str) -> None:
        if self._in == "title":
            self.title += data
        elif self._in == "json_ld":
            self.json_ld[-1] += data
        elif self._in is None and self._text_length < self.MAX_TEXT:
            self.text.append(data)
            self._text_length += len(data)


class LinkFinder(HTMLParser):
    """Collects <link rel="alternate" type="...rss/atom..."> feed links from a page."""

    def __init__(self) -> None:
        super().__init__()
        self.feeds: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "link" and "alternate" in a.get("rel", "").lower() and a.get("type", "").lower() in FEED_TYPES:
            self.feeds.append(a.get("href", ""))


def fetch(url: str, etag: str | None = None, modified: str | None = None) -> dict[str, Any] | None:
    """Fetch and parse a feed. Returns None if unchanged since etag/modified (HTTP 304)."""
    headers = {}
    if etag:
        headers["If-None-Match"] = etag
    if modified:
        headers["If-Modified-Since"] = modified
    try:
        with open_url(url, "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5", headers) as r:
            body = r.read(MAX_FEED_BYTES)
            final_url = r.geturl()
            resp_etag, resp_modified = r.headers.get("ETag"), r.headers.get("Last-Modified")
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return None
        raise FeedError(f"HTTP {e.code} from {url}") from e
    except OSError as e:
        raise FeedError(f"couldn't fetch {url}: {e}") from e
    feed = parse(body, final_url)
    feed.update(feed_url=final_url, etag=resp_etag, modified=resp_modified)
    return feed


def usual_feed(page_url: str) -> str | None:
    """A feed at one of the usual addresses under the page, or else under the site, that has posts."""
    base = page_url.split("?")[0].split("#")[0].rstrip("/") + "/"
    for candidate in dict.fromkeys([base + name for name in USUAL_FEEDS] + [urljoin(base, "/" + name) for name in USUAL_FEEDS]):
        try:
            with open_url(candidate, "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5") as r:
                if parse(r.read(MAX_FEED_BYTES), r.geturl())["items"]:
                    return r.geturl()
        except (OSError, FeedError):  # not there, or not a feed
            pass
    return None


def local(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def child(el: ET.Element, name: str) -> ET.Element | None:
    return next((c for c in el if local(c.tag) == name), None)


def text_of(el: ET.Element, *names: str) -> str:
    for name in names:
        c = child(el, name)
        if c is not None and (c.text or "").strip():
            return (c.text or "").strip()
    return ""


class TextAndImage(HTMLParser):
    """Plain text of an HTML fragment, plus its first image."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.image: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "img" and not self.image:
            self.image = dict(attrs).get("src")
        if tag in BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


BLOCK_TAGS = {"p", "br", "div", "li", "ul", "ol", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "td"}


def html_to_text(fragment: str) -> tuple[str, str | None]:
    p = TextAndImage()
    p.feed(fragment)
    return " ".join("".join(p.parts).split()), p.image


def parse_date(value: str) -> float | None:
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)  # RSS: RFC 822
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(value.strip())  # Atom: ISO 8601
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def item_link(entry: ET.Element) -> str:
    for c in entry:
        if local(c.tag) == "link":
            if c.get("href") and c.get("rel", "alternate") == "alternate":
                return c.get("href", "")  # Atom
            if (c.text or "").strip():
                return (c.text or "").strip()  # RSS
    guid = child(entry, "guid")
    if guid is not None and guid.get("isPermaLink", "true") == "true" and (guid.text or "").startswith("http"):
        return (guid.text or "").strip()
    return ""


# Audio files, by their extension: also where the file's name is followed by an id, as in /talk.mp3/f5f4914e-…
AUDIO_FILE = re.compile(r"\.(mp3|m4a|aac|oga|ogg|opus|wav|flac)(/[^/]*)?$", re.I)


def is_audio_url(url: str) -> bool:
    return bool(AUDIO_FILE.search(urlparse(url).path))


def youtube_id(url: str) -> str | None:
    p = urlparse(url)
    host = p.netloc.lower().removeprefix("www.").removeprefix("m.")
    if host == "youtu.be":
        return p.path.lstrip("/").split("/")[0] or None
    if host == "youtube.com":
        if p.path == "/watch":
            return parse_qs(p.query).get("v", [None])[0]
        m = re.match(r"^/(shorts|embed|live)/([\w-]+)", p.path)
        if m:
            return m.group(2)
    return None


def parse(body: bytes, base_url: str, limit: int | None = MAX_ITEMS_PER_FEED) -> dict[str, Any]:
    """Parse RSS 2.0, RSS 1.0 (RDF) or Atom into {title, site, items}, with the newest limit items (None: all)."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        raise FeedError(f"not a valid feed ({e})") from e
    if local(root.tag) not in ("rss", "feed", "RDF"):
        raise FeedError(f"not an RSS or Atom feed (root element <{local(root.tag)}>)")
    channel = child(root, "channel") if local(root.tag) != "feed" else root
    channel = channel if channel is not None else root
    site = item_link(channel) or base_url
    # A podcast's cover, for episodes without their own picture: <itunes:image href> or <image><url>
    cover = next((el.get("href") or text_of(el, "url") for el in channel
                  if local(el.tag) == "image" and (el.get("href") or text_of(el, "url"))), None)

    items = []
    for entry in root.iter():
        if local(entry.tag) not in ("item", "entry"):
            continue
        link = item_link(entry)
        link = urljoin(base_url, link) if link else ""  # not the feed's own address
        # Look for the episode's audio file in an enclosure or media:content.
        audio = None
        for el in entry.iter():
            name, url, kind = local(el.tag), el.get("url") or "", el.get("type", "")
            if name in ("enclosure", "content") and url and (
                    kind.startswith("audio/") or el.get("medium") == "audio" or (not kind and is_audio_url(url))):
                audio = urljoin(base_url, url)
                break
        if not link.startswith("http") and audio and audio.startswith("http"):
            link = audio  # an episode with no page of its own
        if not link.startswith("http"):
            continue
        raw = ""
        media_group = child(entry, "group")  # YouTube puts the description in media:group
        if media_group is not None:
            raw = text_of(media_group, "description")
        raw = raw or text_of(entry, "summary", "description", "encoded", "content")
        description, inline_image = html_to_text(raw)
        # A length is read only from the post's full text: a summary's reading time, about a minute, would
        # be a guess that ranks the post first. Without it, the post's own page is fetched for its length.
        full_text = text_of(entry, "encoded", "content")
        title = html_to_text(text_of(entry, "title"))[0]
        if not title:  # e.g. Mastodon posts have no title; use the start of the text
            title, description = description[:120], (description if len(description) > 120 else "")
        # Prefer an explicit feed image to artwork in the description or the podcast's cover.
        image = None
        for el in entry.iter():
            name, kind = local(el.tag), el.get("type", "")
            if name == "thumbnail" and el.get("url"):  # media:thumbnail
                image = el.get("url")
                break
            if name == "content" and el.get("url") and (el.get("medium") == "image" or kind.startswith("image/")):
                image = el.get("url")  # media:content
                break
            if name == "enclosure" and kind.startswith("image/"):
                image = el.get("url")
                break
            if name == "image" and el.get("href"):  # itunes:image
                image = el.get("href")
                break
        image = image or inline_image or (cover if audio else None)
        video = text_of(entry, "videoId") or youtube_id(link)
        post = {
            "url": link,
            "title": (title or link)[:300],
            "description": description[:500],
            "image": urljoin(link, image) if image else None,
            "youtube": video or None,
            "estimated_minutes": (duration_minutes(text_of(entry, "duration"))
                                  or next((d for el in entry.iter()
                                           if (d := duration_minutes(el.get("duration"))) is not None), None)
                                  or (reading_minutes(html_to_text(full_text)[0])
                                      if full_text and not video and not audio else None)),
            "published": parse_date(text_of(entry, "published", "pubDate", "date", "updated", "issued")),
        }
        if audio and not video:
            post["audio"] = audio
        items.append(post)
    items.sort(key=lambda it: it["published"] or 0, reverse=True)
    title = html_to_text(text_of(channel, "title"))[0]
    return {
        "title": title or urlparse(base_url).netloc,
        "site": site,
        "icon": urljoin(site, "/favicon.ico"),
        "items": items[:limit],
        "fetched": time.time(),
    }


def discover(url: str, *, page_feed: Callable[[str], str | None] | None = None) -> str:
    """Return the feed URL for a subscription: the URL itself if it is a feed, or the feed a page links to."""
    known = known_feed_url(url)
    if known:
        return known
    try:
        with open_url(url, "text/html, application/rss+xml, application/atom+xml, */*;q=0.5") as r:
            body = r.read(MAX_FEED_BYTES)
            final_url = r.geturl()
    except urllib.error.HTTPError as e:
        usual = usual_feed(url) if e.code in (401, 403, 429) else None  # sites that turn away robots may allow their feed
        if usual:
            return usual
        raise FeedError(f"HTTP {e.code} from {url}") from e
    except OSError as e:
        raise FeedError(f"couldn't fetch {url}: {e}") from e
    try:
        parse(body, final_url)
        return final_url
    except FeedError:
        pass  # not a feed itself; look for one on the page
    text = body.decode("utf-8", errors="replace")
    finder = LinkFinder()
    finder.feed(text)
    if finder.feeds:
        return urljoin(final_url, finder.feeds[0])
    if page_feed and (found := page_feed(text)):
        return found
    usual = usual_feed(final_url)
    if usual:
        return usual
    raise NoFeed(f"no RSS or Atom feed found at {url}")


def refresh(prior: dict[str, Any], force: bool) -> dict[str, Any] | None:
    """Fetch the previously discovered feed, checking its validators on a regular refresh."""
    if force:
        return fetch(prior["feed_url"])
    return fetch(prior["feed_url"], prior.get("etag"), prior.get("modified"))


# Links and metadata from HTML listings.
SKIPPED_TAGS = {"nav", "header", "footer"}

MONTH_NAMES = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
DATES = [  # (pattern, order of year, month and day in it)
    (re.compile(r"\b(\d{4})[-/](\d{2})[-/](\d{2})\b"), "ymd"),
    (re.compile(rf"\b{MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I), "mdy"),
    (re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+{MONTH},?\s+(\d{{4}})\b", re.I), "dmy"),
]

# Link text that isn't a title
GENERIC = {"read more", "learn more", "continue reading", "read", "more", "read the post", "read article", "view", "see more"}
# What holds a link and the text that goes with it, such as an audio file's row in a table
ROWS = {"tr", "li", "article"}
CELLS = {"td", "th", "p", "div", "span", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd"}
# A cell that is just a date, as archives write them: 1924/06/26, 1924-06, or 1920
CELL_DATE = re.compile(r"(\d{4})(?:[-/.](\d{1,2}))?(?:[-/.](\d{1,2}))?")
# A length written in brackets, as in "(4 min.)", "(13 min 42 sec)", "(Total program 36 min)", "(25 secs)" or "(7 m",
# also where the closing bracket is missing at the end
LENGTH = re.compile(r"\([^()]*?\b(?:(\d+)\s*m(?:in(?:ute)?s?)?\.?\s*)?(?:(\d+)\s*sec(?:ond)?s?\.?)?\s*(?:\)|$)", re.I)
SHORT_TITLE = 120


class Links(HTMLParser):
    """The page's links outside <nav>, <header> and <footer>, in order, with each one's text, headings,
    picture and <time datetime>, and the table row or list item it's in, as its cells' texts. An <audio>
    file counts as a link too."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[dict[str, Any]] = []
        self.skipping = 0
        self.open: dict[str, Any] | None = None
        self.heading = 0
        self.rows: list[dict[str, Any]] = []  # the rows the parser is in, innermost last
        self.in_audio = False

    def link(self, href: str) -> dict[str, Any]:
        row = self.rows[-1] if self.rows else None
        return {"href": href, "text": [], "headings": [], "image": None, "time": None, "row": row}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag in ROWS:
            self.rows.append({"cells": [""]})
        elif (tag in CELLS or tag in ("a", "br")) and self.rows:
            self.rows[-1]["cells"].append("")
        if tag == "audio":
            self.in_audio = True
        if tag in SKIPPED_TAGS:
            self.skipping += 1
        elif tag == "a" and a.get("href") and not self.skipping:
            self.open = self.link(a["href"])
            self.links.append(self.open)
            self.heading = 0
        elif tag in ("audio", "source") and self.in_audio and a.get("src") and not self.skipping:
            self.links.append(self.link(a["src"]))
        elif self.open:
            if tag == "img" and not self.open["image"]:
                self.open["image"] = a.get("src") or (a.get("srcset") or "").split(" ")[0] or None
            elif tag == "time" and a.get("datetime"):
                self.open["time"] = a["datetime"]
            elif re.fullmatch(r"h[1-6]", tag):
                self.heading += 1
                self.open["headings"].append("")
            if tag in ("p", "div", "br", "span", "li", "time") or re.fullmatch(r"h[1-6]", tag):
                self.open["text"].append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ROWS and self.rows:
            self.rows.pop()
        elif (tag in CELLS or tag == "a") and self.rows:
            self.rows[-1]["cells"].append("")
        if tag == "audio":
            self.in_audio = False
        if tag in SKIPPED_TAGS:
            self.skipping = max(0, self.skipping - 1)
        elif tag == "a":
            self.open = None
        elif re.fullmatch(r"h[1-6]", tag):
            self.heading = max(0, self.heading - 1)
            if self.open:
                self.open["text"].append(" ")

    def handle_data(self, data: str) -> None:
        if self.rows and not self.skipping and not self.in_audio:  # not "Your browser can't play this"
            self.rows[-1]["cells"][-1] += data
        if self.open:
            self.open["text"].append(data)
            if self.heading and self.open["headings"]:
                self.open["headings"][-1] += data


def text_date(text: str) -> float | None:
    """The first date written in the text, such as "March 5, 2026", "5 Mar 2026" or "2026-03-05"."""
    found = []
    for pattern, order in DATES:
        for m in pattern.finditer(text or ""):
            parts = dict(zip(order, m.groups()))
            month = parts["m"] if parts["m"].isdigit() else MONTH_NAMES.index(parts["m"][:3].lower()) + 1
            try:
                day = datetime(int(parts["y"]), int(month), int(parts["d"]), 12, tzinfo=timezone.utc)
            except ValueError:  # such as 2026-13-45
                continue
            found.append((m.start(), day.timestamp()))
            break  # later matches of this pattern come after this one
    return min(found)[1] if found else None


def cell_date(text: str) -> float | None:
    """The date in a cell that holds only a date, such as 1924/06/26 or 1920 (as its first day)."""
    m = CELL_DATE.fullmatch(text.strip())
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2) or 1), int(m.group(3) or 1), tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def audio_card(url: str, links: list[dict[str, Any]]) -> dict[str, Any]:
    """An audio file's post, from the row its link is in: titled with the row's longest text, with all of
    that text as the description when the title had to be shortened, dated by a cell that is a date and
    with a length written as "(4 min.)"."""
    link_texts = {" ".join("".join(l["text"]).split()) for l in links}
    cells = [" ".join(c.split()) for l in links if l["row"] for c in l["row"]["cells"]]
    cells = [c for c in cells if c and c not in link_texts]
    text = max(cells, key=len, default="") or max(link_texts, key=len, default="")
    if text.lower().strip(" .…→›»") in GENERIC | {"download", "download audio file", "listen", "play", "audio"}:
        text = ""
    title = text
    if len(title) > SHORT_TITLE:
        end = title.find(". ", 20, SHORT_TITLE)
        title = title[:end + 1] if end > 0 else title[:SHORT_TITLE].rsplit(" ", 1)[0] + "…"
    name = urlparse(url).path.rstrip("/")
    name = next((p for p in reversed(name.split("/")) if is_audio_url("/" + p)), name.rsplit("/", 1)[-1])
    length = next((m for m in LENGTH.finditer(text) if m.group(1) or m.group(2)), None)
    return {
        "url": url,
        "title": title or name,
        "description": text if title != text else "",
        "image": None,
        "audio": url,
        "published": next((d for d in map(cell_date, cells) if d is not None), None) or text_date(" ".join(cells)),
        "estimated_minutes": int(length.group(1) or 0) + int(length.group(2) or 0) / 60 if length else None,
    }


# Content duration estimates, stored in minutes.
def duration_minutes(value: object) -> float | None:
    """Parse seconds, HH:MM:SS / MM:SS, or an ISO 8601 day/time duration."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        text = str(value).strip()
        if text.startswith('P'):
            match = re.fullmatch(r'P(?:(\d+(?:\.\d+)?)D)?(?:T(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?)?', text)
            if not match or not any(match.groups()):
                return None
            days, hours, minutes, seconds = (float(n or 0) for n in match.groups())
            seconds += days * 86400 + hours * 3600 + minutes * 60
        elif ':' in text:
            parts = text.split(':')
            if len(parts) not in (2, 3):
                return None
            seconds = 0
            for part in parts:
                seconds = seconds * 60 + float(part)
        else:
            seconds = float(text)
        return seconds / 60 if math.isfinite(seconds) and seconds > 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def reading_minutes(text: str) -> float | None:
    words = len(re.findall(r'\b\w+\b', text))
    return max(1, words / 200) if words else None


def page_minutes(parser: MetaParser, video: bool = False) -> float | None:
    for key in ('duration', 'lengthseconds', 'video:duration', 'og:video:duration'):
        duration = duration_minutes(parser.meta.get(key))
        if duration is not None:
            return duration

    def durations(obj: object) -> Iterator[object]:
        if isinstance(obj, dict):
            if 'duration' in obj:
                yield obj['duration']
            for value in obj.values():
                yield from durations(value)
        elif isinstance(obj, list):
            for value in obj:
                yield from durations(value)

    for block in parser.json_ld:
        try:
            for value in durations(json.loads(block)):
                duration = duration_minutes(value)
                if duration is not None:
                    return duration
        except (ValueError, TypeError):
            pass
    if not video and not parser.video:
        return reading_minutes(' '.join(parser.text))
    return None


# MPEG audio bitrates in kbit/s by (MPEG-1?, layer), and sample rates by version
_BITRATES = {
    (True, 1): (32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (True, 2): (32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (True, 3): (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (False, 1): (32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (False, 2): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (False, 3): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_SAMPLE_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def mp3_minutes(head: bytes, total_bytes: int) -> float | None:
    """An MP3 file's length from its first bytes and its size: the frame count in its Xing, Info or VBRI
    header where it has one, or else its size at its first frame's bitrate. None if head has no frame."""
    start = 0
    if head[:3] == b'ID3' and len(head) >= 10:
        start = 10 + (head[6] << 21 | head[7] << 14 | head[8] << 7 | head[9]) + (10 if head[5] & 0x10 else 0)
    for i in range(start, len(head) - 4):
        if head[i] != 0xFF or head[i + 1] & 0xE0 != 0xE0:
            continue
        version, layer = head[i + 1] >> 3 & 3, 4 - (head[i + 1] >> 1 & 3)
        bitrate_index, rate_index = head[i + 2] >> 4, head[i + 2] >> 2 & 3
        if version == 1 or layer == 4 or bitrate_index in (0, 15) or rate_index == 3:
            continue  # not a frame header, or a free-format one
        mpeg1, mono = version == 3, head[i + 3] >> 6 == 3
        bitrate = _BITRATES[mpeg1, layer][bitrate_index - 1] * 1000
        sample_rate = _SAMPLE_RATES[version][rate_index]
        samples = 384 if layer == 1 else 1152 if layer == 2 or mpeg1 else 576
        side_info = (17 if mono else 32) if mpeg1 else (9 if mono else 17)
        xing = i + 4 + side_info
        frames = None
        if head[xing:xing + 4] in (b'Xing', b'Info') and head[xing + 7] & 1:
            frames = int.from_bytes(head[xing + 8:xing + 12], 'big')
        elif head[i + 36:i + 40] == b'VBRI':
            frames = int.from_bytes(head[i + 50:i + 54], 'big')
        seconds = frames * samples / sample_rate if frames else (total_bytes - i) * 8 / bitrate
        return duration_minutes(seconds)
    return None


def mp4_minutes(read: Callable[[int, int], bytes]) -> float | None:
    """An MP4 or QuickTime file's length from its movie header, where read(start, length) gives that many
    of the file's bytes from start (fewer at its end). The boxes before the header are skipped by their
    sizes, so the file is read in a few small pieces even when its header comes after its video data.
    None if it isn't such a file or has no header."""
    start = 0
    for _ in range(8):  # ftyp, free, mdat, … come before moov in only a few boxes
        head = read(start, 16)
        if len(head) < 8:
            return None
        size, kind = int.from_bytes(head[:4], 'big'), head[4:8]
        header = 8
        if size == 1 and len(head) == 16:
            size, header = int.from_bytes(head[8:16], 'big'), 16
        if not re.fullmatch(rb'[a-z0-9 ]{4}', kind) or (size < header and size != 0):
            return None
        if kind == b'moov':
            box = read(start + header, 128)  # mvhd comes first in moov
            at = box.find(b'mvhd')
            if at < 4:
                return None
            v = box[at + 4:at + 5]
            fields = box[at + 16:at + 24] if v == b'\0' else box[at + 24:at + 36] if v == b'\1' else b''
            if len(fields) < 8:
                return None
            scale, duration = int.from_bytes(fields[:4], 'big'), int.from_bytes(fields[4:], 'big')
            return duration_minutes(duration / scale) if scale and duration != (1 << 8 * (len(fields) - 4)) - 1 else None
        if size == 0:  # the box runs to the file's end
            return None
        start += size
    return None
