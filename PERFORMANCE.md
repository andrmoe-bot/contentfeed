Ranking performance: similarity to posts above
=============================================

Measured locally with Python 3.11.2, 50 subscriptions and 10,000 items (200 per subscription),
using the median of five measured runs after a warm-up. The seeded fixture contains varied
lengths, some unknown lengths, colored posts and 100 recently viewed items (except the
no-views case). No network, HTTP serialization or background enrichment time is included.

| Scenario | Previous full ranking | New full ranking | New first 300 | Page / previous |
|---|---:|---:|---:|---:|
| Publish time, dates over a year | 239.5 ms | 657.1 ms | 143.7 ms | 0.60× |
| Publish time, dates within a week | 318.4 ms | 1704.0 ms | 246.2 ms | 0.77× |
| Publish time + length | 344.9 ms | 1940.0 ms | 259.4 ms | 0.75× |
| Length only | 329.9 ms | 1475.3 ms | 211.1 ms | 0.64× |
| Publish time, no recent views | 156.7 ms | 639.4 ms | 93.8 ms | 0.60× |
| Above-feed penalty disabled | 204.9 ms | 105.7 ms | 113.3 ms | 0.55× |

The previous server always ranked all items before returning a page. The new server returns
an exact ranking prefix and caches the iterator so “Show more” resumes it. Initial page
ranking was 23–45% faster in these fixtures. These are measurements on this machine, not
portable timing assertions.

The complete ranking has a real regression: comparing similarities costs more than counting
posts. A full pass can visit each same-subscription pair, O(sum of subscription sizes squared),
while memory remains O(items). The new default page avoids computing the unrequested tail.
A page-load metadata search may need a longer prefix when its highest eligible incomplete
posts rank below the visible page. When none are eligible, it does not scan the tail.

Each selection updates only its own subscription's remaining items; a group heap allows a
less-similar candidate to overtake the previous leader. Only group leaders enter the global
heap. Publish-only comparisons outside the date window are skipped; no pair matrix or
per-pair explanation strings are allocated. Recent-view explanations are built only for the
winning match, and the existing cached domain avoids reparsing each URL for media type.

Regression tests compare the result against an independent exhaustive greedy reference,
including randomized mixtures of weights, scores, missing lengths and ties. At the requested
scale, the publish-only fixture makes 144,000 numeric comparisons instead of roughly 50
million cross-subscription comparisons. The mixed-similarity first page makes fewer than
60,000 comparisons instead of eagerly processing about 1 million within-subscription pairs.
Tests also verify exact incremental order, stable prior pages, concurrent extensions,
metadata searches beyond the visible prefix, cache reuse and invalidation, and migration of
the old repeat setting.

To reproduce against the commit immediately before this change:

```sh
git show 2313eb1:ranking.py > /tmp/contentfeed-ranking-before-above.py
python3 benchmark_ranking.py --baseline /tmp/contentfeed-ranking-before-above.py --runs 5
```

Use `--items`, `--subs` and `--runs` to change the fixture size or repetition count. The
benchmark also runs without a baseline file and uses only the standard library.

The benchmark now reports a baseline's first-page time when its module supports resumable
rankings. A baseline without that feature still uses its old eager full-ranking path.

Folders
-------

Measured with 27,000 items in 94 subscriptions (production's size) and 188 recently viewed items, reading the
first 10 posts (the most the feed shows with a post limit of 10), median of interleaved runs:

| Setup | Publish time, recent views | Publish time, no views |
|---|---:|---:|
| `main` before folders (30 interleaved runs) | 1.110 s | 0.538 s |
| No folders (same runs) | 1.108 s | 0.541 s |

With folders, from one set of 7 runs each:

| Setup | Publish time, recent views | Publish time, no views |
|---|---:|---:|
| No folders | 1.215 s | 0.633 s |
| 10 folders | 1.219 s | 0.675 s |
| One folder for all 94 | 1.188 s | 0.649 s |

Without a subscription in a folder, no folder code runs beyond a few checks. A post's folder match to what you opened
recently depends only on its subscription, so it's summed once per subscription rather than once per post: before
that, one folder for everything added 1.2 s per page. Feed spreading moves a whole subscription per folder match, one
heap push for each other subscription in the folder, so ranking the whole feed with one folder for everything takes
13.7 s instead of 10.5 s; 10 folders take the same time as none. A page never ranks the whole feed.

`benchmark_ranking.py` now turns both similarity penalties on, since they're off by default and the benchmark measured
nothing of them without that, and takes `--folders N` to put the subscriptions in N folders.
