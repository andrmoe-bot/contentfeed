"""The FDR Presidential Library's Utterances of FDR audio archive."""

import time
from typing import Any
from urllib.parse import urldefrag, urljoin, urlsplit

from feeds import MAX_FEED_BYTES, FeedError, MetaParser, html_to_text, is_audio_url, open_url

from .pages import Links, audio_card
from .source import Source, saved_urls


class FDRSource(Source):
    name = "fdr"

    def claims(self, url: str) -> bool:
        address = urlsplit(url)
        return (address.scheme in ("http", "https")
                and address.hostname in ("fdrlibrary.org", "www.fdrlibrary.org")
                and address.path.rstrip("/") == "/utterancesfdr")

    def read(self, url: str, prior: dict[str, Any] | None, force: bool) -> dict[str, Any]:
        try:
            with open_url(url, "text/html") as response:
                final_url = response.geturl()
                charset = response.headers.get_content_charset() or "utf-8"
                html = response.read(MAX_FEED_BYTES).decode(charset, errors="replace")
        except OSError as e:
            raise FeedError(f"couldn't fetch the FDR audio archive at {url}: {e}") from e

        listing = Links()
        listing.feed(html)
        recordings: dict[str, list[dict[str, Any]]] = {}
        for link in listing.links:
            address, _ = urldefrag(urljoin(final_url, link["href"]))
            if link["row"] and urlsplit(address).scheme in ("http", "https") and is_audio_url(address):
                recordings.setdefault(address, []).append(link)
        if not recordings:
            raise FeedError(f"no recordings found in the FDR audio archive at {url}")

        known = saved_urls(prior)
        meta = MetaParser()
        meta.feed(html)
        title = html_to_text(meta.title.strip() or meta.meta.get("og:site_name") or "")[0]
        return {
            "title": title or "Utterances of FDR",
            "site": final_url,
            "icon": urljoin(final_url, meta.icon or "/favicon.ico"),
            "items": [{"youtube": None, **audio_card(address, links, final_url)}
                      for address, links in recordings.items() if address not in known],
            "fetched": time.time(),
            "feed_url": final_url,
            "page": True,
        }
