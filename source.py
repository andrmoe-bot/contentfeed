"""The shared interface for subscription sources."""

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from pathlib import Path


class Source(ABC):
    """A kind of subscription: how to read its posts, and how to tell a subscription is one."""

    name: str
    # Whether posts have their own pages to read details from (see fetch_metadata).
    pages: bool = True

    def __init__(self, data_files: Mapping[str, str | Path],
                 resolve_path: Callable[[str], Path] | None = None):
        self.data_files = data_files
        self.resolve_path = resolve_path

    def data_path(self, name: str) -> Path:
        file = self.data_files[name]
        if self.resolve_path is not None:
            return self.resolve_path(name)
        return Path(file)

    @abstractmethod
    def read(self, url: str, prior: dict | None, force: bool) -> dict | None:
        """Read posts like feeds.fetch(), or return None if unchanged.

        Prior is the saved subscription, or None to read from scratch. Force requests a read
        even when the subscription was read recently.
        """

    def claims(self, url: str) -> bool:
        """Whether a new subscription is this kind by its address or its server's login."""
        return False

    def saved_as(self, old: dict) -> bool:
        """Whether a subscription saved before sources were recorded is this kind."""
        return False


def saved_urls(prior: dict | None) -> set[str]:
    """The addresses of the posts saved about a subscription."""
    return {p["url"] for p in (prior or {}).get("items", [])}
