"""YouTube subscriptions, playlist history, and watch-page metadata."""

import json
import re
import time
import urllib.request
from collections.abc import Callable, Iterator
from typing import Any, TypeVar
from urllib.parse import parse_qs, urlencode, urlparse

import outbound
from content_length import duration_minutes

from . import feeds
from .source import Source

YOUTUBE_HOST = "www.youtube.com"
FEED_URL = f"https://{YOUTUBE_HOST}/feeds/videos.xml"


def youtube_id(url: str) -> str | None:
    p = urlparse(url)
    host = p.netloc.lower().removeprefix("www.").removeprefix("m.")
    if host == "youtu.be":
        return p.path.lstrip("/").split("/")[0] or None
    if host == "youtube.com":
        if p.path == "/watch":
            return parse_qs(p.query).get("v", [None])[0]
        m = re.match(r"^/(shorts|embed|live)/([\w-]+)", p.path)
        if m:
            return m.group(2)
    return None


def channel_feed_on_page(text: str) -> str | None:
    """A channel ID embedded on a page with no feed link."""
    match = re.search(r"feeds/videos\.xml\?channel_id=(UC[\w-]+)", text) or re.search(
        r'"(?:externalId|channelId)":"(UC[\w-]+)"', text
    )
    return f"{FEED_URL}?channel_id={match[1]}" if match else None


def discover(url: str) -> str:
    """Find the Atom feed behind a YouTube subscription URL."""
    parsed = urlparse(url)
    if parsed.path == "/feeds/videos.xml":
        return url
    match = re.match(r"^/channel/(UC[\w-]+)", parsed.path)
    if match:
        return f"{FEED_URL}?channel_id={match[1]}"
    query = parse_qs(parsed.query)
    if parsed.path == "/playlist" and "list" in query:
        return f"{FEED_URL}?" + urlencode({"playlist_id": query["list"][0]})
    return feeds.discover(url, page_feed=channel_feed_on_page)


class YouTubeSource(Source):
    name = "youtube"

    def claims(self, url: str) -> bool:
        return urlparse(url).hostname in ("youtube.com", YOUTUBE_HOST, "m.youtube.com", "youtu.be")

    def read(self, url: str, prior: dict[str, Any] | None, force: bool) -> dict[str, Any] | None:
        if prior and prior.get("feed_url"):
            return feeds.refresh(prior, force)
        return feeds.fetch(discover(url))

    def saved_as(self, old: dict[str, Any]) -> bool:
        return bool(youtube_playlist_id(old.get("feed_url") or ""))


# Older YouTube videos. A channel's feed lists only its latest 15 videos, so the rest are read from the
# playlist page's inline data and its "load more" requests: YouTube's own, undocumented page data,
# which needs no key but may change. It gives upload dates only as "3 years ago", so dates are approximate.

AGO_UNITS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 7 * 86400, "month": 30 * 86400, "year": 365 * 86400}
YT_DATA = re.compile(r"var ytInitialData = (\{.*?\});</script>", re.S)
YT_VERSION = re.compile(r'"INNERTUBE_CLIENT_VERSION":"([^"]+)"')


def _feed_query(feed_url: str) -> dict[str, list[str]]:
    p = urlparse(feed_url)
    if p.netloc.lower().removeprefix("www.") != "youtube.com" or p.path != "/feeds/videos.xml":
        return {}
    return parse_qs(p.query)


def youtube_channel_id(feed_url: str) -> str | None:
    channel = _feed_query(feed_url).get("channel_id", [""])[0]
    return channel if channel.startswith("UC") else None


def youtube_playlist_id(feed_url: str) -> str | None:
    """The playlist holding everything a YouTube feed covers: a channel's uploads ("UU..."), or the playlist."""
    channel = youtube_channel_id(feed_url)
    if channel:
        return "UU" + channel[2:]
    q = _feed_query(feed_url)
    return q.get("playlist_id", [None])[0]


def find_all(obj: object, key: str) -> Iterator[Any]:
    """Every value stored under key, anywhere in nested JSON."""
    if isinstance(obj, dict):
        if key in obj:
            yield obj[key]
        for v in obj.values():
            yield from find_all(v, key)
    elif isinstance(obj, list):
        for v in obj:
            yield from find_all(v, key)


def parse_ago(text: str, now: float) -> float | None:
    m = re.search(r"\b(\d+)\s*(second|minute|hour|day|week|month|year|sec|min|mo|s|m|h|d|w|y)s?\s+ago\b",
                  text or "", re.IGNORECASE)
    if not m:
        return None
    unit = m.group(2).lower()
    unit = {"sec": "second", "s": "second", "min": "minute", "m": "minute",
            "h": "hour", "d": "day", "w": "week", "mo": "month", "y": "year"}.get(unit, unit)
    return now - int(m.group(1)) * AGO_UNITS[unit]


def videos_on_page(data: object) -> tuple[list[dict[str, Any]], str | None]:
    """The videos in a playlist page or continuation response, and the token for the next batch."""
    videos = []
    for lockup in find_all(data, "lockupViewModel"):
        vid = lockup.get("contentId")
        if lockup.get("contentType") != "LOCKUP_CONTENT_TYPE_VIDEO" or not vid:
            continue
        meta = lockup.get("metadata", {})
        title_data: dict[str, Any] = next(find_all(meta, "title"), {})
        title = title_data.get("content", "")
        parts = [part for row in find_all(meta, "metadataParts") for part in row]
        labels = [part.get("accessibilityLabel", "") for part in parts]
        labels += [part.get("text", {}).get("content", "") for part in parts]
        duration = next((d for text in find_all(lockup.get("contentImage", {}), "text")
                         if isinstance(text, str) and ':' in text
                         and (d := duration_minutes(text)) is not None), None)
        videos.append({"id": vid, "title": title, "ago": next((l for l in labels if parse_ago(l, 0) is not None), ""),
                       "estimated_minutes": duration})
    for video in find_all(data, "playlistVideoRenderer"):
        if video.get("videoId"):
            title = video.get("title", {})
            videos.append({"id": video["videoId"],
                           "title": title.get("simpleText") or "".join(r.get("text", "") for r in title.get("runs", [])),
                           "ago": "", "estimated_minutes": duration_minutes(video.get("lengthText", {}).get("simpleText", ""))})
    token = next((c["token"] for c in find_all(data, "continuationCommand") if isinstance(c, dict) and "token" in c), None)
    return videos, token


_Entry = TypeVar("_Entry")


def channel_playlists(feed_url: str) -> list[dict[str, Any]]:
    """Import public playlists as {"id", "title", "videos": ordered video IDs}; uploads aren't a sequence."""
    playlist = youtube_playlist_id(feed_url)
    if not playlist:
        return []
    channel = youtube_channel_id(feed_url)

    def browse(url: str, parse: Callable[[Any], tuple[list[_Entry], str | None]]) -> list[_Entry]:
        try:
            with feeds.open_url(url, "text/html") as r:
                page = r.read(feeds.MAX_FEED_BYTES * 2).decode("utf-8", errors="replace")
            data, version = YT_DATA.search(page), YT_VERSION.search(page)
            if not data or not version:
                raise feeds.FeedError("couldn't import playlists: YouTube's page has changed")
            entries, token = parse(json.loads(data.group(1)))
            seen = set()
            while token and token not in seen:
                seen.add(token)
                body = {"context": {"client": {"clientName": "WEB", "clientVersion": version.group(1), "hl": "en"}},
                        "continuation": token}
                req = urllib.request.Request(
                    "https://www.youtube.com/youtubei/v1/browse?prettyPrint=false", data=json.dumps(body).encode(),
                    headers={"User-Agent": feeds.USER_AGENT, "Content-Type": "application/json", "Cookie": "SOCS=CAI"})
                with outbound.urlopen(req, timeout=feeds.FETCH_TIMEOUT) as r:
                    more, token = parse(json.loads(r.read(feeds.MAX_FEED_BYTES)))
                entries.extend(more)
            return entries
        except (OSError, ValueError) as e:
            raise feeds.FeedError(f"couldn't import playlists: {e}") from e

    def playlist_ids(data: object) -> tuple[list[str], str | None]:
        ids = [v["contentId"] for v in find_all(data, "lockupViewModel")
               if v.get("contentType") == "LOCKUP_CONTENT_TYPE_PLAYLIST" and v.get("contentId")]
        for key in ("gridPlaylistRenderer", "playlistRenderer"):
            ids.extend(v["playlistId"] for v in find_all(data, key) if v.get("playlistId"))
        token = next((c["token"] for c in find_all(data, "continuationCommand") if "token" in c), None)
        return ids, token

    ids = browse(f"https://www.youtube.com/channel/{channel}/playlists?hl=en", playlist_ids) if channel else [playlist]
    result = []
    for pid in dict.fromkeys(ids):
        if channel and pid == playlist:
            continue
        title: str | None = None

        def playlist_page(data: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
            nonlocal title  # the playlist's name, from its first page
            title = title or data.get("metadata", {}).get("playlistMetadataRenderer", {}).get("title")
            return videos_on_page(data)

        videos = browse(f"https://www.youtube.com/playlist?list={pid}&hl=en", playlist_page)
        result.append({"id": pid, "title": title, "videos": list(dict.fromkeys(v["id"] for v in videos))})
    return result


def older_videos(feed_url: str) -> list[dict[str, Any]]:
    """All videos of a YouTube channel or playlist feed, newest first, as feed items with approximate dates.
    How many is limited by the subscriptions' daily limit (see server.DAILY_CHANGE_LIMIT), not here."""
    playlist = youtube_playlist_id(feed_url)
    if not playlist:
        return []
    try:
        with feeds.open_url(f"https://www.youtube.com/playlist?list={playlist}&hl=en", "text/html") as r:
            page = r.read(feeds.MAX_FEED_BYTES * 2).decode("utf-8", errors="replace")
        data, version = YT_DATA.search(page), YT_VERSION.search(page)
        if not data or not version:
            raise feeds.FeedError("couldn't load older videos: YouTube's playlist page has changed")
        videos, token = videos_on_page(json.loads(data.group(1)))
        seen_tokens = set()
        while token and token not in seen_tokens:  # a page that leads back to one before would never end
            seen_tokens.add(token)
            body = {"context": {"client": {"clientName": "WEB", "clientVersion": version.group(1), "hl": "en"}}, "continuation": token}
            req = urllib.request.Request(
                "https://www.youtube.com/youtubei/v1/browse?prettyPrint=false", data=json.dumps(body).encode(),
                headers={"User-Agent": feeds.USER_AGENT, "Content-Type": "application/json", "Cookie": "SOCS=CAI"})
            with outbound.urlopen(req, timeout=feeds.FETCH_TIMEOUT) as r:
                more, token = videos_on_page(json.loads(r.read(feeds.MAX_FEED_BYTES)))
            if not more:
                break
            videos += more
    except (OSError, ValueError) as e:  # network errors, HTTP errors, bad JSON
        raise feeds.FeedError(f"couldn't load older videos: {e}") from e
    now = time.time()
    items, date = [], now
    for v in videos:
        if not v["estimated_minutes"]:  # a live stream that hasn't ended, such as a channel's standing "Live Stream"
            continue
        # Keep the playlist's order even where several videos share an "ago", such as "3 years ago".
        date = min(parse_ago(v["ago"], now) or date, date - 1)
        items.append({
            "url": f"https://www.youtube.com/watch?v={v['id']}",
            "title": v["title"][:300] or v["id"],
            "description": "",
            "image": video_thumbnail(v["id"]),
            "youtube": v["id"],
            "estimated_minutes": v.get("estimated_minutes"),
            "published": date,
            "date_approx": True,
        })
    return items


def youtube_minutes(html: str) -> float | None:
    """YouTube exposes runtime in player data even without duration meta tags."""
    match = re.search(r'"lengthSeconds"\s*:\s*"?(\d+)', html)
    if not match:
        match = re.search(r'"approxDurationMs"\s*:\s*"?(\d+)', html)
        return duration_minutes(float(match[1]) / 1000) if match else None
    return duration_minutes(match[1])


YT_DATE = re.compile(rb'itemprop="datePublished" content="([^"]+)"')


def youtube_metadata(video: str) -> dict[str, float]:
    """Read the exact publication date and runtime from a YouTube watch page."""
    metadata: dict[str, float] = {}
    try:
        with feeds.open_url(f"https://{YOUTUBE_HOST}/watch?v={video}&hl=en", "text/html") as r:
            page = b""
            while len(page) < feeds.MAX_WATCH_PAGE_BYTES:
                chunk = r.read(min(256_000, feeds.MAX_WATCH_PAGE_BYTES - len(page)))
                if not chunk:
                    break
                page += chunk
                if match := YT_DATE.search(page):
                    if date := feeds.parse_date(match.group(1).decode()):
                        metadata["published"] = date
                if minutes := youtube_minutes(page.decode("utf-8", errors="replace")):
                    metadata["estimated_minutes"] = minutes
                # Don't stop at the date: runtime may be in a later chunk.
                if len(metadata) == 2:
                    break
    except OSError:
        pass
    return metadata


def video_thumbnail(video_id: str) -> str:
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
