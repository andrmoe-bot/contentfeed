"""Sequences within a subscription: which posts are parts of the same sequence, and in what order.

Sequences come from imported playlists or explicit sequence and episode metadata.
Sequences with no subscription posts, every subscription post, or all parts of a smaller sequence are excluded.
"""

from typing import Any, TypedDict

PLAYLIST_URL = "https://www.youtube.com/playlist?list="


class SequenceReference(TypedDict):
    title: str | None
    url: str | None
    first: str | None


class SequenceGroup(TypedDict):
    kind: str
    id: str | None
    title: str | None
    url: str | None
    posts: list[dict[str, Any]]
    prev: dict[str, dict[str, Any]]
    contained: list[SequenceReference]
    coverage: str | None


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
    return {"kind": kind, "id": ident, "title": title, "url": url, "posts": posts, "contained": [], "coverage": None,
            "prev": {p["url"]: posts[i + 1] for i, p in enumerate(posts[:-1])}}


def groups(subscription: dict[str, Any], *, excluded: bool = False,
           include_full: bool = False) -> list[SequenceGroup]:
    """Return sequences in reverse part order. The active view also has posts in feed order
    when they belong to no active sequence. Include full sequences for episode-based progression."""
    items: list[dict[str, Any]] = subscription.get("items", [])
    by_video = {p["youtube"]: p for p in items if p.get("youtube")}
    playlists = subscription.get("youtube_playlists", [])
    candidates: list[tuple[SequenceGroup, set[str]]] = []
    for playlist in playlists:
        videos = playlist["videos"]
        # Compare complete playlists even when some videos are outside the saved feed.
        members = {by_video[v]["url"] if v in by_video else f"https://www.youtube.com/watch?v={v}"
                   for v in videos}
        ordered = [by_video[v] for v in videos if v in by_video]
        pid = playlist["id"]
        group = _chained("playlist", pid, playlist.get("title") or f"YouTube playlist · {pid}",
                         PLAYLIST_URL + pid, list(reversed(ordered)))
        candidates.append((group, members))
    by_sequence: dict[str, list[dict[str, Any]]] = {}
    for p in items:
        if p.get("sequence") and not p.get("no_sequence"):
            by_sequence.setdefault(p["sequence"], []).append(p)
    for ident, posts in by_sequence.items():
        posts.sort(key=lambda p: p.get("episode", []), reverse=True)  # last episode first; stable otherwise
        title = posts[0].get("sequence_title") or subscription.get("title") or "Sequence"
        group = _chained("sequence", str(ident), title, posts[0].get("sequence_url"), posts)
        members = {p["url"] for p in posts}
        candidates.append((group, members))

    out = []
    post_urls = {p["url"] for p in items}
    for group, members in candidates:
        contained = [other for other, other_members in candidates if other_members and other_members < members]
        coverage = None
        if not group["posts"]:
            coverage = "empty"
        elif post_urls <= members:
            coverage = "all"
        if excluded and (coverage or contained):
            group["coverage"] = coverage
            group["contained"] = [
                {"title": other["title"], "url": other["url"],
                 "first": other["posts"][-1]["url"] if other["posts"] else None}
                for other in contained
            ]
            out.append(group)
        elif not excluded and not contained and (coverage is None or (include_full and coverage == "all")):
            out.append(group)
    if not excluded:
        assigned = {p["url"] for group in out for p in group["posts"]}
        loose: dict[str, list[dict[str, Any]]] = {"feed": [], "youtube": [], "no_sequence": []}
        for p in items:
            if p["url"] not in assigned:
                key = "no_sequence" if p.get("no_sequence") else "youtube" if p.get("youtube") else "feed"
                loose[key].append(p)
        for posts in loose.values():
            if posts:
                out.append({"kind": "loose", "id": None, "title": None, "url": None, "posts": posts,
                            "prev": {}, "contained": [], "coverage": None})
    return out


def of_post(subscription: dict[str, Any], url: str) -> list[PostSequence]:
    """The sequences the post at url is in, each {"id", "title", "url", "posts"}, with its posts first part first."""
    found: list[PostSequence] = []
    for group in groups(subscription):
        if group["kind"] == "loose" or not any(p["url"] == url for p in group["posts"]):
            continue
        found.append({"id": f"{group['kind']}:{group['id']}", "title": group["title"], "url": group["url"],
                      "posts": list(reversed(group["posts"]))})
    return found


def listing(subscription: dict[str, Any]) -> dict[str, list[SequenceEntry]]:
    """{a post's url: the sequences it's in}, for posts in any sequence, each {"id", "title", "url", "first"}: the id
    as of_post gives it, the sequence's name, its page (a playlist, a season or a book), if it has one, and the url
    of its first part, whose page lists the sequence."""
    out: dict[str, list[SequenceEntry]] = {}
    for group in groups(subscription):
        if group["kind"] == "loose":
            continue
        entry: SequenceEntry = {"id": f"{group['kind']}:{group['id']}", "title": group["title"], "url": group["url"],
                                "first": group["posts"][-1]["url"]}
        for p in group["posts"]:
            out.setdefault(p["url"], []).append(entry)
    return out


def memberships(subscription: dict[str, Any]) -> dict[str, list[str]]:
    """{a post's url: the ids of the sequences it's in}, with the same ids as of_post, for posts in any sequence."""
    return {url: [entry["id"] for entry in entries] for url, entries in listing(subscription).items()}
