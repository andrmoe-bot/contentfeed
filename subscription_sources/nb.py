"""National Library of Norway (Nasjonalbiblioteket) newspaper searches and item metadata.

An item is at https://www.nb.no/items/<id>,
or its lasting address https://urn.nb.no/URN:NBN:…

nb.no's item pages are built by JavaScript, so their HTML has no title or other details. Instead, these
are read from the item's IIIF manifest on NB's open API (api.nb.no), which needs no login: its title,
date, description and, for radio and other recordings, its length and kind ("media": "audio" for a
radio programme or other sound recording, "video" for a film). Recordings aren't given a file to play:
NB streams them only to its own site.
"""

import json
import re
import time
from datetime import datetime, timezone
from html import unescape
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

from .feeds import MAX_FEED_BYTES, MAX_ITEMS_PER_FEED, FeedError, open_url
from .source import Source

MANIFEST = "https://api.nb.no/catalog/v3/iiif/{}/manifest"
CATALOG = "https://api.nb.no/catalog/v1/items"
SITE = "https://www.nb.no"
ICON = f"{SITE}/favicon.ico"
SITE_NAME = "Nasjonalbiblioteket"
ITEM = re.compile(r"^/items/([^/?#]+)")
URN = re.compile(r"^/(URN:NBN:[^/?#]+)", re.I)
CONTENT_TYPES = {"Sound": "audio", "Video": "video"}  # an annotation body's IIIF type, as media types
DATE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$")  # as the manifest writes it, 21.04.1947


def item_id(url: str) -> str | None:
    """The item's id, or its URN, from a link to it on nb.no; None for other links."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    m = ITEM.match(parsed.path) if host in ("www.nb.no", "nb.no") else URN.match(parsed.path) if host == "urn.nb.no" else None
    return unquote(m.group(1)) if m else None


def first(value: dict[str, list[str]] | None) -> str:
    """The first text of a IIIF language map, such as {"no": ["…"]}."""
    texts = next(iter((value or {}).values()), None) or [""]
    return texts[0] or ""


def details(url: str) -> dict[str, str | float | None]:
    """The item's title, description, date ("published", None when NB gives only a year or none), length
    in minutes ("estimated_minutes", None when it has none) and kind ("media")."""
    item = item_id(url)
    if item is None:
        raise FeedError(f"not an item on nb.no: {url}")
    with open_url(MANIFEST.format(quote(item, safe=":")), "application/json") as r:
        manifest: dict[str, Any] = json.loads(r.read(2_000_000))
    meta = {first(m.get("label")): first(m.get("value")) for m in manifest.get("metadata", [])}
    seconds = sum(c.get("duration") or 0 for c in manifest.get("items", []))
    summary = " ".join(unescape(first(manifest.get("summary"))).split()).strip(" -")
    # NB gives a day, month and year. Use noon UTC and leave partial or invalid dates unknown.
    published = None
    if match := DATE.match(meta.get("Dato", "").strip()):
        day, month, year = map(int, match.groups())
        try:
            published = datetime(year, month, day, 12, tzinfo=timezone.utc).timestamp()
        except ValueError:
            pass
    # Audio and video are marked in canvas annotations. Books, newspapers and pictures have no media kind.
    bodies = (
        annotation.get("body")
        for canvas in manifest.get("items", [])
        for page in canvas.get("items", [])
        for annotation in page.get("items", [])
    )
    media = next((
        CONTENT_TYPES[recording["type"]]
        for body in bodies
        for recording in (body if isinstance(body, list) else [body])
        if isinstance(recording, dict) and recording.get("type") in CONTENT_TYPES
    ), None)
    return {
        "title": first(manifest.get("label")) or meta.get("Tittel") or url,
        "description": summary,
        "published": published,
        "estimated_minutes": seconds / 60 if seconds else None,
        "site": SITE_NAME,
        "media": media,
    }


class NBSource(Source):
    """Subscribe to a newspaper series through its NB search URL."""

    name = "nb"

    def claims(self, url: str) -> bool:
        parsed = urlparse(url)
        return parsed.hostname in ("www.nb.no", "nb.no") and parsed.path.rstrip("/") == "/search"

    def read(self, url: str, prior: dict[str, Any] | None, force: bool) -> dict[str, Any]:
        query = parse_qs(urlparse(url).query, keep_blank_values=True)
        series_values = query.get("series.exact", [])
        if (query.keys() != {"mediatype", "series.exact"} or query["mediatype"] != ["aviser"]
                or len(series_values) != 1 or not series_values[0].strip()):
            raise FeedError("NB subscriptions require a newspaper search with one exact series")
        series = series_values[0].strip()
        quoted_series = series.replace("\\", "\\\\").replace('"', '\\"')
        params = urlencode([
            ("filter", "mediatype:aviser"),
            ("filter", f'series:"{quoted_series}"'),
            ("sort", "date,desc"),
            ("size", str(MAX_ITEMS_PER_FEED)),
        ])
        with open_url(f"{CATALOG}?{params}", "application/json") as response:
            result = json.loads(response.read(MAX_FEED_BYTES))

        items = []
        for hit in result.get("_embedded", {}).get("items", []):
            metadata = hit.get("metadata") or {}
            if not hit.get("id") or not any(
                name.strip().casefold() == series.casefold() for name in metadata.get("series", [])
            ):
                continue
            issued = (metadata.get("originInfo") or {}).get("issued", "")
            published = None
            if re.fullmatch(r"[0-9]{8}", issued):
                try:
                    published = datetime.strptime(issued, "%Y%m%d").replace(hour=12, tzinfo=timezone.utc).timestamp()
                except ValueError:
                    pass
            items.append({
                "url": f"{SITE}/items/{quote(hit['id'], safe='')}",
                "title": (metadata.get("title") or "").strip() or series,
                "published": published,
                "media": "article",
            })
        return {"title": series, "site": SITE, "icon": ICON, "items": items, "fetched": time.time()}
