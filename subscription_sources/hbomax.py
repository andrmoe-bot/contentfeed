"""Subscriptions to HBO Max shows, read from their public show pages.

The page's server-rendered data contains the show, seasons and episode catalogue, so no HBO Max
account or playback access is needed. The page format is owned by HBO Max and can change.
"""

import json
import re
import time
import urllib.error
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

from content_length import duration_minutes
from source_utils import MAX_WATCH_PAGE_BYTES, FeedError, open_url
from outbound import Response
from .source import Source

SITE = "https://www.hbomax.com"
PAGE_ID = re.compile(r"^/(?:[^/]+/[^/]+/)?(?:show|series)/([\w-]+)(?:/|$)", re.I)
MOVIE_ID = re.compile(r"^/(?:[^/]+/[^/]+/)?movie/([\w-]+)(?:/|$)", re.I)
CONTENT_ROUTE = re.compile(r"^/(?:[^/]+/[^/]+/)?(show|series|movie|sport|channel|movies)(?:/|$)", re.I)


def show_id(url: str) -> str | None:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or p.netloc.lower().removeprefix("www.") not in ("hbomax.com", "max.com"):
        return None
    match = PAGE_ID.match(p.path)
    return match.group(1) if match else None


def movie_id(url: str) -> str | None:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or p.netloc.lower().removeprefix("www.") not in ("hbomax.com", "max.com"):
        return None
    match = MOVIE_ID.match(p.path)
    return match.group(1) if match else None


def content_route(url: str) -> str | None:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or p.netloc.lower().removeprefix("www.") not in ("hbomax.com", "max.com"):
        return None
    match = CONTENT_ROUTE.match(p.path)
    return match.group(1).lower() if match else None


class PageData(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_data = False
        self.parts: list[str] = []
        self.data: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script" and dict(attrs).get("id") == "__NEXT_DATA__":
            self.in_data = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self.in_data:
            self.in_data = False
            try:
                self.data = json.loads("".join(self.parts))
            except ValueError:
                self.data = None

    def handle_data(self, data: str) -> None:
        if self.in_data:
            self.parts.append(data)


def is_episode_page(url: str) -> bool:
    if not show_id(url):
        return False
    match = PAGE_ID.match(urlparse(url).path)
    return bool(match and re.match(r"s[0-9]+/e[0-9]+(?:[-/]|$)", match.string[match.end():], re.I))


def episode_minutes(html: str) -> float | None:
    parser = PageData()
    parser.feed(html)
    details = (parser.data or {}).get("props", {}).get("pageProps", {}).get("contentDetails") or {}
    runtime = details.get("runtime")
    if not isinstance(runtime, str):
        return None
    match = re.fullmatch(r"(?:(\d+)\s*h\s*)?(?:(\d+)\s*m(?:in)?)?", runtime.strip(), re.I)
    if match and any(match.groups()):
        hours, minutes = (int(part or 0) for part in match.groups())
        return float(hours * 60 + minutes) or None
    return duration_minutes(runtime) if runtime.startswith("PT") else None


def read_episode_runtime(url: str, response: Response, charset: str) -> tuple[str, float | None] | None:
    """Read runtime from episode HTML, including when the URL redirects to an episode."""
    if not (is_episode_page(url) or is_episode_page(response.geturl())):
        return None
    html = response.read(MAX_WATCH_PAGE_BYTES).decode(charset, errors="replace")
    return html, episode_minutes(html)


def catalog(body: bytes, url: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    parser = PageData()
    parser.feed(body.decode("utf-8", "replace"))
    page = (parser.data or {}).get("props", {}).get("pageProps", {})
    mapped = page.get("mappedData", {})
    sid = show_id(url)
    show = next((v for v in mapped.values() if isinstance(v, dict) and
                 (v.get("hbomaxId") == sid or v.get("seriesId") == sid) and isinstance(v.get("seasons"), list)), None)
    if show is None:
        seasons = next((v for v in mapped.values() if isinstance(v, list) and v and isinstance(v[0], dict)
                        and "seasonId" in v[0] and "episodes" in v[0]), None)
        schema = None
        for value in mapped.values():
            if not isinstance(value, str) or not value.lstrip().startswith("{"):
                continue
            try:
                parsed = json.loads(value)
            except ValueError:
                continue
            if isinstance(parsed, dict) and parsed.get("@type") == "TVSeries":
                schema = parsed
                break
        if seasons is not None and schema is not None:
            show = {"hbomaxId": sid, "title": {"full": schema.get("name", sid)}, "seasons": seasons}
    if show is None:
        raise FeedError("HBO Max's show page didn't include its episode list")
    parsed_url = urlparse(url)
    parts = parsed_url.path.strip("/").split("/")
    show_index = next((i for i, part in enumerate(parts) if part in ("show", "series")), 0)
    show_path = "/".join(parts[:show_index + 2])
    now = datetime.now(timezone.utc)
    posts = []
    for season in show["seasons"]:
        sn = season.get("seasonNumber")
        if not isinstance(sn, int):
            continue
        for ep in season.get("episodes", []):
            en = ep.get("episodeNumber")
            ep_url = ep.get("episodeUrl")
            if not isinstance(en, int) or not ep_url:
                continue
            dates = ep.get("offeringDates") or {}
            published = parse_date(dates.get("startDate"))
            end = parse_date(dates.get("endDate"))
            if published and published > now or end and end <= now:
                continue
            title = (ep.get("title") or {}).get("full") or (ep.get("title") or {}).get("short") or f"Episode {en}"
            images = ep.get("images") or {}
            post = {
                "url": urljoin(SITE, ep_url),
                "title": f"S{sn}E{en} · {title}"[:300],
                "description": ((ep.get("summary") or {}).get("full") or (ep.get("summary") or {}).get("short") or "")[:500],
                "image": images.get("default") or images.get("cover-artwork") or images.get("centered-background-small"),
                "youtube": None,
                "estimated_minutes": duration_minutes(ep.get("duration")),
                "published": published.timestamp() if published else None,
                "sequence": f"{sid}:{sn}",
                "episode": [sn, en],
                "sequence_url": f"{parsed_url.scheme}://{parsed_url.netloc}/{show_path}/s{sn}",
                "sequence_title": f"Season {sn}",
                "hbomax": True,
            }
            posts.append(post)
    posts.sort(key=lambda p: p["episode"])
    return show, posts


def parse_date(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None
    except (ValueError, AttributeError):
        return None


def read_page(url: str) -> tuple[str, bytes]:
    with open_url(url, "text/html") as response:
        return response.geturl(), response.read(MAX_WATCH_PAGE_BYTES + 1)


def fetch(url: str) -> dict[str, Any]:
    sid = show_id(url)
    if movie_id(url):
        return fetch_movie(url)
    if sid is None:
        route = content_route(url)
        if route in ("sport", "channel", "movies"):
            raise FeedError(f"HBO Max {route} pages aren't individual shows or movies; subscribe to a show or movie page")
        raise FeedError("HBO Max page isn't an individual show or movie")
    try:
        try:
            final_url, body = read_page(url)
        except urllib.error.HTTPError as error:
            # A bare show or series link may need the Norwegian site path with English selected.
            path = urlparse(url).path
            if error.code != 404 or not path.lower().startswith(("/show/", "/series/")):
                raise
            final_url, body = read_page(f"{SITE}/no/en{path}")
        if len(body) > MAX_WATCH_PAGE_BYTES:
            raise FeedError("HBO Max's show page is too large to read")
        show, items = catalog(body, final_url)
        known = {tuple(post["episode"]) for post in items}
        season_numbers = {season.get("seasonNumber") for season in show["seasons"]
                          if isinstance(season.get("seasonNumber"), int)}
        # Keep the show path from the redirected URL and replace any existing season suffix.
        parsed_url = urlparse(final_url)
        parts = parsed_url.path.strip("/").split("/")
        show_index = next((i for i, part in enumerate(parts) if part in ("show", "series")), 0)
        show_path = "/".join(parts[:show_index + 2])
        for number in sorted(season_numbers):
            if any(episode[0] == number for episode in known):
                continue
            season_page = f"{parsed_url.scheme}://{parsed_url.netloc}/{show_path}/s{number}"
            season_final_url, season_body = read_page(season_page)
            if len(season_body) > MAX_WATCH_PAGE_BYTES:
                raise FeedError("HBO Max's season page is too large to read")
            _, season_items = catalog(season_body, season_final_url)
            items.extend(post for post in season_items if tuple(post["episode"]) not in known)
            known.update(tuple(post["episode"]) for post in season_items)
        items.sort(key=lambda post: post["episode"])
    except FeedError:
        raise
    except (urllib.error.URLError, OSError, ValueError, TypeError, KeyError) as e:
        raise FeedError(f"couldn't read HBO Max's show {sid}: {e}") from e
    return {
        "title": ((show.get("title") or {}).get("full") or (show.get("title") or {}).get("short") or sid),
        "site": final_url,
        "icon": f"{SITE}/favicon.ico",
        "items": items,
        "fetched": time.time(),
        "feed_url": url,
        "complete": True,
    }


def fetch_movie(url: str) -> dict[str, Any]:
    mid = movie_id(url)
    try:
        final_url, body = read_page(url)
        if len(body) > MAX_WATCH_PAGE_BYTES:
            raise FeedError("HBO Max's movie page is too large to read")
        parser = PageData()
        parser.feed(body.decode("utf-8", "replace"))
        mapped = (parser.data or {}).get("props", {}).get("pageProps", {}).get("mappedData", {})
        movie = next((value for value in mapped.values() if isinstance(value, dict)
                      and value.get("hbomaxId") == mid and "offeringDates" in value), None)
        if movie is None:
            raise FeedError("HBO Max's movie page didn't include its movie details")
        dates = movie.get("offeringDates") or {}
        start, end = parse_date(dates.get("startDate")), parse_date(dates.get("endDate"))
        now = datetime.now(timezone.utc)
        items = []
        if not (start and start > now or end and end <= now):
            title = (movie.get("title") or {}).get("full") or (movie.get("title") or {}).get("short") or mid or url
            images = movie.get("images") or {}
            summary = movie.get("summary") or {}
            items.append({
                "url": final_url,
                "title": title[:300],
                "description": (summary.get("full") or summary.get("short") or "")[:500],
                "image": images.get("default") or images.get("cover-artwork") or images.get("centered-background-small"),
                "youtube": None,
                "estimated_minutes": None,
                "published": start.timestamp() if start else None,
                "hbomax": True,
            })
    except FeedError:
        raise
    except (urllib.error.URLError, OSError, ValueError, TypeError, KeyError) as e:
        raise FeedError(f"couldn't read HBO Max's movie {mid}: {e}") from e
    return {"title": (movie.get("title") or {}).get("full") or mid, "site": url, "icon": f"{SITE}/favicon.ico",
            "items": items, "fetched": time.time(), "feed_url": url, "complete": True}


class HBOMaxSource(Source):
    name = "hbomax"

    def read(self, url: str, prior: dict[str, Any] | None, force: bool) -> dict[str, Any]:
        return fetch(url)

    def claims(self, url: str) -> bool:
        return bool(content_route(url))

    def saved_as(self, old: dict[str, Any]) -> bool:
        return any(p.get("hbomax") for p in old.get("items", []))
