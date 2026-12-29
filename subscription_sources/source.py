"""The shared interface for subscription sources."""

from abc import ABC, abstractmethod
from collections.abc import Mapping
from pathlib import Path
from typing import Any


class Source(ABC):
    """A kind of subscription: how to read its posts, and how to tell a subscription is one."""

    name: str
    # Whether posts have their own pages to read details from (see server.refresh).
    pages: bool = True

    def __init__(self, data_files: Mapping[str, Path]) -> None:
        self.data_files = data_files

    @abstractmethod
    def read(self, url: str, prior: dict[str, Any] | None, force: bool) -> dict[str, Any] | None:
        """Read posts like source_utils.fetch(), or return None if unchanged.

        Prior is the saved subscription, or None to read from scratch. Force requests a read
        even when the subscription was read recently.
        """

    def claims(self, url: str) -> bool:
        """Whether a new subscription is this kind by its address or its server's login."""
        return False

    def saved_as(self, old: dict[str, Any]) -> bool:
        """Whether a subscription saved before sources were recorded is this kind."""
        return False


def saved_urls(prior: dict[str, Any] | None) -> set[str]:
    """The addresses of the posts saved about a subscription."""
    return {p["url"] for p in (prior or {}).get("items", [])}
