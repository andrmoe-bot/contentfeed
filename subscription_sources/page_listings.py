"""Read links and recording metadata from HTML listings."""

import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

from feeds import is_audio_url

SKIPPED_TAGS = {"nav", "header", "footer"}

MONTH_NAMES = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
DATES = [  # (pattern, order of year, month and day in it)
    (re.compile(r"\b(\d{4})[-/](\d{2})[-/](\d{2})\b"), "ymd"),
    (re.compile(rf"\b{MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I), "mdy"),
    (re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+{MONTH},?\s+(\d{{4}})\b", re.I), "dmy"),
]

# Link text that isn't a title
GENERIC = {"read more", "learn more", "continue reading", "read", "more", "read the post", "read article", "view", "see more"}
# What holds a link and the text that goes with it, such as an audio file's row in a table
ROWS = {"tr", "li", "article"}
CELLS = {"td", "th", "p", "div", "span", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd"}
# A cell that is just a date, as archives write them: 1924/06/26, 1924-06, or 1920
CELL_DATE = re.compile(r"(\d{4})(?:[-/.](\d{1,2}))?(?:[-/.](\d{1,2}))?")
# A length written in brackets, as in "(4 min.)", "(13 min 42 sec)", "(Total program 36 min)", "(25 secs)" or "(7 m",
# also where the closing bracket is missing at the end
LENGTH = re.compile(r"\([^()]*?\b(?:(\d+)\s*m(?:in(?:ute)?s?)?\.?\s*)?(?:(\d+)\s*sec(?:ond)?s?\.?)?\s*(?:\)|$)", re.I)
SHORT_TITLE = 120


class Links(HTMLParser):
    """The page's links outside <nav>, <header> and <footer>, in order, with each one's text, headings,
    picture and <time datetime>, and the table row or list item it's in, as its cells' texts. An <audio>
    file counts as a link too."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[dict[str, Any]] = []
        self.skipping = 0
        self.open: dict[str, Any] | None = None
        self.heading = 0
        self.rows: list[dict[str, Any]] = []  # the rows the parser is in, innermost last
        self.in_audio = False

    def link(self, href: str) -> dict[str, Any]:
        row = self.rows[-1] if self.rows else None
        return {"href": href, "text": [], "headings": [], "image": None, "time": None, "row": row}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag in ROWS:
            self.rows.append({"cells": [""]})
        elif (tag in CELLS or tag in ("a", "br")) and self.rows:
            self.rows[-1]["cells"].append("")
        if tag == "audio":
            self.in_audio = True
        if tag in SKIPPED_TAGS:
            self.skipping += 1
        elif tag == "a" and a.get("href") and not self.skipping:
            self.open = self.link(a["href"])
            self.links.append(self.open)
            self.heading = 0
        elif tag in ("audio", "source") and self.in_audio and a.get("src") and not self.skipping:
            self.links.append(self.link(a["src"]))
        elif self.open:
            if tag == "img" and not self.open["image"]:
                self.open["image"] = a.get("src") or (a.get("srcset") or "").split(" ")[0] or None
            elif tag == "time" and a.get("datetime"):
                self.open["time"] = a["datetime"]
            elif re.fullmatch(r"h[1-6]", tag):
                self.heading += 1
                self.open["headings"].append("")
            if tag in ("p", "div", "br", "span", "li", "time") or re.fullmatch(r"h[1-6]", tag):
                self.open["text"].append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ROWS and self.rows:
            self.rows.pop()
        elif (tag in CELLS or tag == "a") and self.rows:
            self.rows[-1]["cells"].append("")
        if tag == "audio":
            self.in_audio = False
        if tag in SKIPPED_TAGS:
            self.skipping = max(0, self.skipping - 1)
        elif tag == "a":
            self.open = None
        elif re.fullmatch(r"h[1-6]", tag):
            self.heading = max(0, self.heading - 1)
            if self.open:
                self.open["text"].append(" ")

    def handle_data(self, data: str) -> None:
        if self.rows and not self.skipping and not self.in_audio:  # not "Your browser can't play this"
            self.rows[-1]["cells"][-1] += data
        if self.open:
            self.open["text"].append(data)
            if self.heading and self.open["headings"]:
                self.open["headings"][-1] += data


def text_date(text: str) -> float | None:
    """The first date written in the text, such as "March 5, 2026", "5 Mar 2026" or "2026-03-05"."""
    found = []
    for pattern, order in DATES:
        for m in pattern.finditer(text or ""):
            parts = dict(zip(order, m.groups()))
            month = parts["m"] if parts["m"].isdigit() else MONTH_NAMES.index(parts["m"][:3].lower()) + 1
            try:
                day = datetime(int(parts["y"]), int(month), int(parts["d"]), 12, tzinfo=timezone.utc)
            except ValueError:  # such as 2026-13-45
                continue
            found.append((m.start(), day.timestamp()))
            break  # later matches of this pattern come after this one
    return min(found)[1] if found else None


def cell_date(text: str) -> float | None:
    """The date in a cell that holds only a date, such as 1924/06/26 or 1920 (as its first day)."""
    m = CELL_DATE.fullmatch(text.strip())
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2) or 1), int(m.group(3) or 1), tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def audio_card(url: str, links: list[dict[str, Any]]) -> dict[str, Any]:
    """An audio file's post, from the row its link is in: titled with the row's longest text, with all of
    that text as the description when the title had to be shortened, dated by a cell that is a date and
    with a length written as "(4 min.)"."""
    link_texts = {" ".join("".join(l["text"]).split()) for l in links}
    cells = [" ".join(c.split()) for l in links if l["row"] for c in l["row"]["cells"]]
    cells = [c for c in cells if c and c not in link_texts]
    text = max(cells, key=len, default="") or max(link_texts, key=len, default="")
    if text.lower().strip(" .…→›»") in GENERIC | {"download", "download audio file", "listen", "play", "audio"}:
        text = ""
    title = text
    if len(title) > SHORT_TITLE:
        end = title.find(". ", 20, SHORT_TITLE)
        title = title[:end + 1] if end > 0 else title[:SHORT_TITLE].rsplit(" ", 1)[0] + "…"
    name = urlparse(url).path.rstrip("/")
    name = next((p for p in reversed(name.split("/")) if is_audio_url("/" + p)), name.rsplit("/", 1)[-1])
    length = next((m for m in LENGTH.finditer(text) if m.group(1) or m.group(2)), None)
    return {
        "url": url,
        "title": title or name,
        "description": text if title != text else "",
        "image": None,
        "audio": url,
        "published": next((d for d in map(cell_date, cells) if d is not None), None) or text_date(" ".join(cells)),
        "estimated_minutes": int(length.group(1) or 0) + int(length.group(2) or 0) / 60 if length else None,
    }
