"""RSS and Atom subscription source."""

from typing import Any

import source_utils
from source_utils import Source



class FeedSource(Source):
    name = "feed"

    def read(self, url: str, prior: dict[str, Any] | None, force: bool) -> dict[str, Any] | None:
        if prior is None:
            return source_utils.fetch(source_utils.discover(url))
        return source_utils.refresh(prior, force)

    def saved_as(self, old: dict[str, Any]) -> bool:
        return bool(old.get("feed_url"))
