"""Subscriptions to a file of links you upload, such as a collection someone has put together: each link
in the file is a post.

The file is kept in the data directory's lists/ folder, and feeds.txt has it as list:<file name>. It is
either:

- a plain list: one link per line, optionally followed by its title (`https://example.com/a  Some title`),
  with lines starting with # as comments. A post's other details (description, picture, date and length)
  are read from its page; or
- an RSS or Atom file, for a list that carries each link's details itself: its title, date, description
  and length (itunes:duration), as in a podcast's feed.

Uploading a file with the same name again replaces the list, and links no longer in it leave the feed.
"""

import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .feeds import FeedError, parse, youtube_id
from .source import Source

PREFIX = "list:"
MAX_BYTES = 16_000_000
# A file's name as kept: letters (also æøå and the like), digits, and - _ . between them, ending in an extension
NAME = re.compile(r"[^\W_][\w.-]{0,98}\.[A-Za-z0-9]{1,8}")


def file_name(name: str) -> str | None:
    """The name to keep an uploaded file under: its own, without folders, with spaces as dashes and other
    characters left out, and .txt added when it has no extension. None if nothing usable is left."""
    name = re.split(r"[\\/]", name.strip())[-1]
    name = re.sub(r"[^\w.-]", "", re.sub(r"\s+", "-", name)).strip(".-_")
    if name and not re.search(r"\.[A-Za-z0-9]{1,8}$", name):
        name += ".txt"
    return name if NAME.fullmatch(name) else None


def name_of(url: str) -> str | None:
    """The file name in a list: subscription, or None if url isn't one."""
    if not url.startswith(PREFIX):
        return None
    name = url[len(PREFIX):]
    return name if NAME.fullmatch(name) else None


def is_feed(text: str) -> bool:
    return text.lstrip("﻿ \t\r\n").startswith("<")


def plain_posts(text: str) -> list[dict[str, Any]]:
    """The links in a plain list, in file order, each once, with the title after the link if it has one."""
    posts: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        url, title = (line.split(None, 1) + ["", ""])[:2]
        if urlparse(url).scheme not in ("http", "https") or not urlparse(url).netloc or url in posts:
            continue
        posts[url] = {"url": url, "title": " ".join(title.split())[:300] or url, "description": "",
                      "image": None, "youtube": youtube_id(url), "published": None}
    return list(posts.values())


def read(text: str, name: str) -> dict[str, Any]:
    """The subscription a list file makes, like feeds.fetch(): all its links, as the whole list ("complete"),
    so links taken out of the file leave the feed."""
    if is_feed(text):
        feed = parse(text.encode("utf-8"), f"/lists/{name}", limit=None)
        items, title = feed["items"], feed["title"]
        icon = feed["icon"] if feed["site"].startswith("http") else None  # the site the list's <link> names
    else:
        items, title, icon = plain_posts(text), "", None
    if not items:
        raise FeedError("no links in the file: put one link per line, starting with http:// or https://, "
                        "or upload an RSS or Atom file")
    return {
        "title": title or Path(name).stem.replace("-", " ").replace("_", " "),
        "site": f"/lists/{name}",
        "icon": icon,
        "items": items,
        "complete": True,
        "fetched": time.time(),
    }


def fetch(path: Path) -> dict[str, Any]:
    try:
        data = path.read_bytes()
    except FileNotFoundError as e:
        raise FeedError(f"the list file {path.name} is gone from {path.parent}; upload it again") from e
    return read(data.decode("utf-8-sig", errors="replace"), path.name)


class LinkListSource(Source):
    name = "list"

    def read(self, url: str, prior: dict[str, Any] | None, force: bool) -> dict[str, Any]:
        name = name_of(url)
        if name is None:
            raise FeedError(f"invalid link list URL: {url}")
        return fetch(self.data_files["LISTS_DIR"] / name)

    def claims(self, url: str) -> bool:
        return bool(name_of(url))
