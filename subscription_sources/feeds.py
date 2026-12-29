"""RSS and Atom subscription source."""

from typing import Any

import feeds

from .source import Source


class FeedSource(Source):
    name = "feed"

    def read(self, url: str, prior: dict[str, Any] | None, force: bool) -> dict[str, Any] | None:
        if prior is None:
            return feeds.fetch(feeds.discover(url))
        return feeds.refresh(prior, force)

    def saved_as(self, old: dict[str, Any]) -> bool:
        return bool(old.get("feed_url"))
