"""Sequences within a subscription: which posts are parts of the same sequence, and in what order.

YouTube sequences are imported channel playlists, in playlist order. Jellyfin and NRK TV posts carry their
sequence and episode numbers: each season of a show is a sequence of its own. Other posts form sequences by their titles (see ranking.title_sequence).
YouTube videos in no playlist, and posts marked no_sequence such as NRK TV's news, aren't in a sequence.
"""

from typing import Any, TypedDict

import ranking

PLAYLIST_URL = "https://www.youtube.com/playlist?list="


class SequenceGroup(TypedDict):
    kind: str
    id: str | None
    title: str | None
    url: str | None
    posts: list[dict[str, Any]]
    prev: dict[str, dict[str, Any]]


class PostSequence(TypedDict):
    id: str
    title: str | None
    url: str | None
    posts: list[dict[str, Any]]


class SequenceEntry(TypedDict):
    id: str
    title: str | None
    url: str | None
    first: str


def _chained(kind: str, ident: str, title: str, url: str | None, posts: list[dict[str, Any]]) -> SequenceGroup:
    """A group whose parts follow each other in list order, last part first."""
    return {"kind": kind, "id": ident, "title": title, "url": url, "posts": posts,
            "prev": {p["url"]: posts[i + 1] for i, p in enumerate(posts[:-1])}}


def _playlist_groups(subscription: dict[str, Any], by_video: dict[str, dict[str, Any]],
                     *, excluded: bool) -> list[SequenceGroup]:
    playlists = subscription.get("youtube_playlists", [])
    # Compare complete memberships, including videos outside the saved feed history.
    memberships = [set(playlist["videos"]) for playlist in playlists]
    out = []
    for playlist, members in zip(playlists, memberships):
        contains_sequence = any(other and other < members for other in memberships)
        if contains_sequence != excluded:
            continue
        ordered = [by_video[v] for v in playlist["videos"] if v in by_video]
        if ordered:
            pid = playlist["id"]
            out.append(_chained("playlist", pid, playlist.get("title") or f"YouTube playlist · {pid}",
                                PLAYLIST_URL + pid, list(reversed(ordered))))
    return out


def groups(subscription: dict[str, Any], *, excluded: bool = False) -> list[SequenceGroup]:
    """A subscription's posts in groups, each {"kind", "id", "title", "url", "posts", "prev"}: its posts
    last part first (or newest first), and prev, which maps a post's url to the part before it. kind is
    "playlist", "sequence" (Jellyfin and NRK TV episode order), "titles" (other posts; prev comes from
    their titles, so it holds several sequences or none) or "loose" (posts in no sequence; prev is empty)."""
    items: list[dict[str, Any]] = subscription.get("items", [])
    by_video = {p["youtube"]: p for p in items if p.get("youtube")}
    out = _playlist_groups(subscription, by_video, excluded=excluded)
    if excluded:
        return out
    # Explicit seasons and title chains are disjoint by construction.
    assigned = {p["youtube"] for group in out for p in group["posts"]}
    by_sequence: dict[str, list[dict[str, Any]]] = {}
    titled, loose_videos, unnumbered = [], [], []
    for p in items:
        if p.get("youtube"):
            if p["youtube"] not in assigned:
                loose_videos.append(p)
        elif p.get("no_sequence"):
            unnumbered.append(p)
        elif p.get("sequence"):
            by_sequence.setdefault(p["sequence"], []).append(p)
        else:
            titled.append(p)
    for ident, posts in by_sequence.items():
        posts.sort(key=lambda p: p.get("episode", []), reverse=True)  # last episode first; stable otherwise
        title = posts[0].get("sequence_title") or subscription.get("title") or "Sequence"
        out.append(_chained("sequence", str(ident), title, posts[0].get("sequence_url"), posts))
    if titled:
        # Map each title-numbered post to the nearest predecessor in feed order.
        numbers = [ranking.title_numbers(p.get("title") or "") for p in titled]
        previous = {}
        for i, p in enumerate(titled):
            if not numbers[i]:
                continue
            near = sorted(range(max(0, i - ranking.SEQUENCE_NEAR), min(len(titled), i + ranking.SEQUENCE_NEAR + 1)), key=lambda j: abs(j - i))
            for j in near:
                before, after = numbers[j], numbers[i]
                # Whether numbers after come right after before: all the same but one, which is 1 higher.
                if (len(before) == len(after) and sum(a != b for a, b in zip(before, after)) == 1
                        and sum(after) == sum(before) + 1):
                    previous[p["url"]] = titled[j]
                    break
        out.append({"kind": "titles", "id": None, "title": None, "url": None, "posts": titled, "prev": previous})
    for posts in (loose_videos, unnumbered):
        if posts:
            out.append({"kind": "loose", "id": None, "title": None, "url": None, "posts": posts, "prev": {}})
    return out


def of_post(subscription: dict[str, Any], url: str) -> list[PostSequence]:
    """The sequences the post at url is in, each {"id", "title", "url", "posts"}, with its posts first part first."""
    found: list[PostSequence] = []
    for group in groups(subscription):
        if group["kind"] == "loose" or not any(p["url"] == url for p in group["posts"]):
            continue
        if group["kind"] == "titles":
            # Find every part of the sequence by following predecessor links in both directions.
            prev = group["prev"]
            members = {url}
            while True:
                expanded = (members | {p for p, before in prev.items() if before["url"] in members}
                            | {before["url"] for p, before in prev.items() if p in members})
                if expanded == members:
                    break
                members = expanded
            if len(members) < 2:
                continue
            ordered = sorted((p for p in group["posts"] if p["url"] in members),
                             key=lambda p: (ranking.title_numbers(p.get("title") or ""), p.get("published") or 0))
            found.append({"id": "titles:" + min(members), "title": ordered[0].get("title") or "Sequence",
                          "url": None, "posts": ordered})
        else:
            found.append({"id": f"{group['kind']}:{group['id']}", "title": group["title"], "url": group["url"],
                          "posts": list(reversed(group["posts"]))})
    return found


def listing(subscription: dict[str, Any], *, excluded: bool = False) -> dict[str, list[SequenceEntry]]:
    """{a post's url: the sequences it's in}, for posts in any sequence, each {"id", "title", "url", "first"}: the id
    as of_post gives it, the sequence's name, its page (a playlist, a season or a book), if it has one, and the url
    of its first part, whose page lists the sequence."""
    out: dict[str, list[SequenceEntry]] = {}
    for group in groups(subscription, excluded=excluded):
        if group["kind"] == "loose":
            continue
        if group["kind"] == "titles":
            # Each set of posts that follow each other is a sequence, named by its smallest url.
            root: dict[str, str] = {}
            def find(url: str) -> str:
                while url in root:
                    url = root[url]
                return url
            for url, before in group["prev"].items():
                a, b = find(url), find(before["url"])
                if a != b:
                    root[max(a, b)] = min(a, b)
            by_url = {p["url"]: p for p in group["posts"]}
            members: dict[str, list[dict[str, Any]]] = {}
            for url in group["prev"].keys() | {before["url"] for before in group["prev"].values()}:
                members.setdefault(find(url), []).append(by_url[url])
            for name, posts in members.items():
                first = min(posts, key=lambda p: (p["url"] in group["prev"], ranking.title_numbers(p.get("title") or ""),
                                                  p.get("published") or 0))
                entry: SequenceEntry = {"id": "titles:" + name, "title": first.get("title") or "Sequence", "url": None, "first": first["url"]}
                for p in posts:
                    out.setdefault(p["url"], []).append(entry)
        else:
            entry = {"id": f"{group['kind']}:{group['id']}", "title": group["title"], "url": group["url"],
                     "first": group["posts"][-1]["url"]}
            for p in group["posts"]:
                out.setdefault(p["url"], []).append(entry)
    return out


def memberships(subscription: dict[str, Any]) -> dict[str, list[str]]:
    """{a post's url: the ids of the sequences it's in}, with the same ids as of_post, for posts in any sequence."""
    return {url: [entry["id"] for entry in entries] for url, entries in listing(subscription).items()}
