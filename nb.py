"""Links to the National Library of Norway (Nasjonalbiblioteket): an item at https://www.nb.no/items/<id>,
or its lasting address https://urn.nb.no/URN:NBN:…

nb.no's item pages are built by JavaScript, so their HTML has no title or other details. Instead, these
are read from the item's IIIF manifest on NB's open API (api.nb.no), which needs no login: its title,
date, description and, for radio and other recordings, its length.
"""

import json
import re
from datetime import datetime, timezone
from html import unescape
from urllib.parse import quote, unquote, urlparse

from feeds import FeedError, open_url

MANIFEST = "https://api.nb.no/catalog/v3/iiif/{}/manifest"
ITEM = re.compile(r"^/items/([^/?#]+)")
URN = re.compile(r"^/(URN:NBN:[^/?#]+)", re.I)
DATE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$")  # as the manifest writes it, 21.04.1947


def item_id(url: str) -> str | None:
    """The item's id, or its URN, from a link to it on nb.no; None for other links."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    m = ITEM.match(parsed.path) if host in ("www.nb.no", "nb.no") else URN.match(parsed.path) if host == "urn.nb.no" else None
    return unquote(m.group(1)) if m else None


def first(value: dict | None) -> str:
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


def details(url: str) -> dict:
    """The item's title, description, date ("published", None when NB gives only a year or none) and length
    in minutes ("estimated_minutes", None when it has none)."""
    item = item_id(url)
    if item is None:
        raise FeedError(f"not an item on nb.no: {url}")
    with open_url(MANIFEST.format(quote(item, safe=":")), "application/json") as r:
        manifest = json.loads(r.read(2_000_000))
    meta = {first(m.get("label")): first(m.get("value")) for m in manifest.get("metadata", [])}
    seconds = sum(c.get("duration") or 0 for c in manifest.get("items", []))
    summary = " ".join(unescape(first(manifest.get("summary"))).split()).strip(" -")
    return {
        "title": first(manifest.get("label")) or meta.get("Tittel") or url,
        "description": summary,
        "published": date(meta.get("Dato", "")),
        "estimated_minutes": seconds / 60 if seconds else None,
        "site": "Nasjonalbiblioteket",
    }
