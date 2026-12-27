"""Links to the National Library of Norway (Nasjonalbiblioteket): an item at https://www.nb.no/items/<id>,
or its lasting address https://urn.nb.no/URN:NBN:…

nb.no's item pages are built by JavaScript, so their HTML has no title or other details. Instead, these
are read from the item's IIIF manifest on NB's open API (api.nb.no), which needs no login: its title,
date, description and, for radio and other recordings, its length and kind ("media": "audio" for a
radio programme or other sound recording, "video" for a film). Recordings aren't given a file to play:
NB streams them only to its own site.
"""

import json
import re
from datetime import datetime, timezone
from html import unescape
from typing import Any
from urllib.parse import quote, unquote, urlparse

from subscription_sources.feeds import FeedError, open_url

MANIFEST = "https://api.nb.no/catalog/v3/iiif/{}/manifest"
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


def date(text: str) -> float | None:
    m = DATE.match(text.strip())
    if not m:
        return None
    day, month, year = map(int, m.groups())
    try:
        return datetime(year, month, day, 12, tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def media(manifest: dict[str, Any]) -> str | None:
    """"audio" or "video" when the item's canvases hold a recording of that kind, else None (a book, a
    newspaper or a picture)."""
    for canvas in manifest.get("items", []):
        for page in canvas.get("items", []):
            for annotation in page.get("items", []):
                body = annotation.get("body")
                for b in body if isinstance(body, list) else [body]:
                    if isinstance(b, dict) and b.get("type") in CONTENT_TYPES:
                        return CONTENT_TYPES[b["type"]]
    return None


def details(url: str) -> dict[str, str | float | None]:
    """The item's title, description, date ("published", None when NB gives only a year or none), length
    in minutes ("estimated_minutes", None when it has none) and kind ("media", see media)."""
    item = item_id(url)
    if item is None:
        raise FeedError(f"not an item on nb.no: {url}")
    with open_url(MANIFEST.format(quote(item, safe=":")), "application/json") as r:
        manifest: dict[str, Any] = json.loads(r.read(2_000_000))
    meta = {first(m.get("label")): first(m.get("value")) for m in manifest.get("metadata", [])}
    seconds = sum(c.get("duration") or 0 for c in manifest.get("items", []))
    summary = " ".join(unescape(first(manifest.get("summary"))).split()).strip(" -")
    return {
        "title": first(manifest.get("label")) or meta.get("Tittel") or url,
        "description": summary,
        "published": date(meta.get("Dato", "")),
        "estimated_minutes": seconds / 60 if seconds else None,
        "site": "Nasjonalbiblioteket",
        "media": media(manifest),
    }


def fetch_metadata(url: str) -> dict[str, str | float | None] | None:
    """Read item details through the NB API. Return None for URLs it does not handle."""
    if not item_id(url):
        return None
    try:
        return dict(details(url), icon="https://www.nb.no/favicon.ico")
    except Exception as e:
        return {"error": str(e)[:200]}
