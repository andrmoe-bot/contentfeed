"""National Library of Norway (Nasjonalbiblioteket) catalogue searches and item metadata.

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

from source_utils import MAX_FEED_BYTES, FeedError, open_url
from .source import Source

MANIFEST = "https://api.nb.no/catalog/v3/iiif/{}/manifest"
CATALOG = "https://api.nb.no/catalog/v1/items"
CATALOG_PAGE_SIZE = 100
CATALOG_PAGE_LIMIT = 51  # NB accepts zero-based page indexes through 50.
CATALOG_ID_DIGITS = "0123456789abcdef"
SITE = "https://www.nb.no"
ICON = f"{SITE}/favicon.ico"
SITE_NAME = "Nasjonalbiblioteket"
ITEM = re.compile(r"^/items/([^/?#]+)")
URN = re.compile(r"^/(URN:NBN:[^/?#]+)", re.I)
CONTENT_TYPES = {"Sound": "audio", "Video": "video"}  # an annotation body's IIIF type, as media types
CATALOG_MEDIA = {"aviser": "article", "bøker": "article", "tidsskrift": "article", "film": "video", "radio": "audio"}
SEARCH_FILTERS = {"series.exact": "series", "title.exact": "title"}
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


def fetch_post_metadata(url: str) -> dict[str, str | float | None] | None:
    """Read an NB item's metadata, or return None for URLs the catalogue does not handle."""
    if item_id(url) is None:
        return None
    try:
        return {**details(url), "icon": ICON}
    except Exception as e:
        return {"error": str(e)[:200]}


def catalog_page(params: list[tuple[str, str]], page: int) -> dict[str, Any]:
    query = urlencode([*params, ("page", str(page))])
    with open_url(f"{CATALOG}?{query}", "application/json") as response:
        result: dict[str, Any] = json.loads(response.read(MAX_FEED_BYTES))
    return result


def catalog_hits(params: list[tuple[str, str]], prefix: str = "") -> dict[str, dict[str, Any]]:
    filters = [*params, ("filter", f"sesamid:{prefix}*")] if prefix else params
    result = catalog_page(filters, 0)
    pages = result["page"]["totalPages"]
    total = result["page"]["totalElements"]
    hits: dict[str, dict[str, Any]] = {}
    if pages > CATALOG_PAGE_LIMIT:
        # Split the search into disjoint catalogue ID prefixes to stay inside NB's paging window.
        if len(prefix) == 32:
            raise FeedError("NB catalogue search exceeds the paging limit for a single item ID")
        for digit in CATALOG_ID_DIGITS:
            hits.update(catalog_hits(params, prefix + digit))
    else:
        for page in range(max(1, pages)):
            if page:
                result = catalog_page(filters, page)
            for hit in result.get("_embedded", {}).get("items", []):
                hits[hit["id"]] = hit
    if len(hits) != total:
        raise FeedError(f"NB catalogue search returned {len(hits)} of {total} items")
    return hits


class NBSource(Source):
    """Subscribe to all results from an NB catalogue search URL."""

    name = "nb"

    def claims(self, url: str) -> bool:
        parsed = urlparse(url)
        return parsed.hostname in ("www.nb.no", "nb.no") and parsed.path.rstrip("/") == "/search"

    def read(self, url: str, prior: dict[str, Any] | None, force: bool) -> dict[str, Any]:
        query = parse_qs(urlparse(url).query, keep_blank_values=True)
        if query.keys() - {"mediatype", "q", *SEARCH_FILTERS}:
            raise FeedError("NB subscriptions support mediatype, q, series.exact and title.exact")
        if any(len(values) != 1 or not values[0].strip() for values in query.values()):
            raise FeedError("NB subscription search parameters must each have one non-empty value")
        media_type = query.get("mediatype", [""])[0]
        if media_type not in CATALOG_MEDIA:
            raise FeedError("NB subscriptions support newspapers, books, magazines, films and radio")
        search = query.get("q", [""])[0].strip()
        exact = {field: query[key][0].strip() for key, field in SEARCH_FILTERS.items() if key in query}
        title = " / ".join([*exact.values(), *([search] if search else [])]) or f"{SITE_NAME} ({media_type})"
        params = [
            ("filter", f"mediatype:{media_type}"),
            ("sort", "date,desc"),
            ("sort", "otherid,asc"),
            ("size", str(CATALOG_PAGE_SIZE)),
        ]
        if search:
            params.append(("q", search))
        for field, value in exact.items():
            quoted = value.replace("\\", "\\\\").replace('"', '\\"')
            params.append(("filter", f'{field}:"{quoted}"'))
        items = []
        for item_id, hit in catalog_hits(params).items():
            metadata = hit.get("metadata") or {}
            titles = [metadata.get("title") or "", *(entry.get("title") or "" for entry in metadata.get("titleInfos", []))]
            values = {"title": titles, "series": metadata.get("series", [])}
            if any(not any(name.strip().casefold() == term.casefold() for name in values[field])
                   for field, term in exact.items()):
                continue
            issued = (metadata.get("originInfo") or {}).get("issued", "")
            published = None
            if re.fullmatch(r"[0-9]{8}", issued):
                try:
                    published = datetime.strptime(issued, "%Y%m%d").replace(hour=12, tzinfo=timezone.utc).timestamp()
                except ValueError:
                    pass
            items.append({
                "url": f"{SITE}/items/{quote(item_id, safe='')}",
                "title": titles[0].strip() or title,
                "published": published,
                "media": CATALOG_MEDIA[media_type],
            })
        items.sort(key=lambda item: item["published"] or 0, reverse=True)
        return {"title": title, "site": SITE, "icon": ICON, "items": items, "fetched": time.time()}
