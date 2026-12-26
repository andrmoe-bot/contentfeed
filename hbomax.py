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
from urllib.parse import urljoin, urlparse

from content_length import duration_minutes
from feeds import MAX_WATCH_PAGE_BYTES, FeedError, open_url

SITE = "https://www.hbomax.com"
PAGE_ID = re.compile(r"^/(?:[^/]+/[^/]+/)?(?:show|series)/([\w-]+)(?:/|$)", re.I)


def show_id(url: str) -> str | None:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or p.netloc.lower().removeprefix("www.") not in ("hbomax.com", "max.com"):
        return None
    match = PAGE_ID.match(p.path)
    return match.group(1) if match else None


class PageData(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_data = False
        self.parts = []
        self.data = None

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "__NEXT_DATA__":
            self.in_data = True

    def handle_endtag(self, tag):
        if tag == "script" and self.in_data:
            self.in_data = False
            try:
                self.data = json.loads("".join(self.parts))
            except ValueError:
                self.data = None

    def handle_data(self, data):
        if self.in_data:
            self.parts.append(data)


def catalog(body: bytes, url: str) -> tuple[dict, list[dict]]:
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
                "series": f"{sid}:{sn}",
                "episode": [sn, en],
                "series_url": f"{parsed_url.scheme}://{parsed_url.netloc}/{show_path}/s{sn}",
                "series_title": f"Season {sn}",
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


def fetch(url: str) -> dict:
    sid = show_id(url)
    try:
        with open_url(url, "text/html") as response:
            final_url = response.geturl()
            body = response.read(MAX_WATCH_PAGE_BYTES + 1)
        if len(body) > MAX_WATCH_PAGE_BYTES:
            raise FeedError("HBO Max's show page is too large to read")
        show, items = catalog(body, final_url)
    except FeedError:
        raise
    except (urllib.error.URLError, OSError, ValueError, TypeError, KeyError) as e:
        raise FeedError(f"couldn't read HBO Max's show {sid}: {e}") from e
    return {
        "title": ((show.get("title") or {}).get("full") or (show.get("title") or {}).get("short") or sid),
        "site": url,
        "icon": f"{SITE}/favicon.ico",
        "items": items,
        "fetched": time.time(),
        "feed_url": url,
        "complete": True,
    }
