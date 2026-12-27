"""Reproducible ranking benchmark; no network or personal data.

python3 benchmark_ranking.py --baseline /tmp/old-ranking.py
Use `git show <old-commit>:ranking.py > /tmp/old-ranking.py` for a baseline.
"""

import argparse
import gc
import importlib.util
import random
import statistics
import time
from types import ModuleType
from typing import Any

import ranking

NOW = 2_000_000_000


def fixture(count: int = 10_000, subscriptions: int = 50, span_days: int = 365,
            recent: bool = True, folders: int = 0) -> list[dict[str, Any]]:
    """folders: put the subscriptions in this many folders, round robin; 0 for none."""
    rng = random.Random(831)
    items: list[dict[str, Any]] = []
    for i in range(count):
        sub = f'sub-{i % subscriptions}'
        folder = f'f{i % subscriptions % folders}' if folders else None
        items.append({
            'url': f'https://example.com/{i}', 'domain': 'example.com', 'title': f'Post {i}', 'sub': sub,
            'feed': sub, 'tags': [],
            'folder': folder,
            'date': NOW - rng.random() * span_days * 86400,
            'last_viewed': NOW - rng.randrange(24) * 3600 if recent and i < 2 * subscriptions else None,
            'color': rng.choices(['white', 'green', 'red'], weights=[97, 2, 1])[0],
            'estimated_minutes': rng.choice([None, 5, 10, 20, 30, 60, 120]),
        })
    return items


def terms(module: ModuleType, mode: str) -> dict[str, float]:
    # Both similarity penalties are off by default; the benchmark is about them, so turn them on.
    values = dict(module.DEFAULT_TERMS, green_bonus_points=20, length_per_minute=-0.1,
                  similar_penalty=-40, above_similarity_penalty=-15)
    values['similar_length_weight'] = 1 if mode in ('mixed', 'length') else 0
    values['similar_age_weight'] = 0 if mode == 'length' else 1
    if mode == 'disabled':
        values['above_similarity_penalty' if 'above_similarity_penalty' in values else 'repeat_per_post'] = 0
    return values


def measure(module: ModuleType, items: list[dict[str, Any]], mode: str, runs: int,
            first_page: bool = False) -> float:
    settings = terms(module, mode)
    module.rank('score', items, NOW, settings)  # warm caches/imports
    samples = []
    for _ in range(runs):
        gc.collect()
        start = time.perf_counter()
        if first_page:
            ranked = module.rank('score', items, NOW, settings, lazy=True)
            result = ranked.read(300)
        else:
            result = module.rank('score', items, NOW, settings)
        samples.append(time.perf_counter() - start)
        expected = min(300, len(items)) if first_page else len(items)
        assert len(result) == expected
        assert len({it['url'] for it in result}) == expected
    return statistics.median(samples)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline')
    parser.add_argument('--items', type=int, default=10_000)
    parser.add_argument('--subs', type=int, default=50)
    parser.add_argument('--runs', type=int, default=5)
    parser.add_argument('--folders', type=int, default=0, help='put the subscriptions in this many folders')
    parser.add_argument('--cases', nargs='+', help='run only named cases, such as publish mixed length')
    args = parser.parse_args()
    baseline = None
    if args.baseline:
        spec = importlib.util.spec_from_file_location('baseline_ranking', args.baseline)
        if spec is None or spec.loader is None:
            parser.error(f"cannot load baseline {args.baseline}")
        baseline = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(baseline)
    folders = f', {args.folders} folder{"s" if args.folders != 1 else ""}' if args.folders else ''
    print(f'{args.items} items, {args.subs} subscriptions{folders}, median of {args.runs} runs (seconds)')
    print('case                  old full  old page  new full  new page  page/old')
    for mode, span, recent in [('publish', 365, True), ('publish-dense', 7, True),
                               ('mixed', 365, True), ('length', 365, True),
                               ('publish-no-views', 365, False), ('disabled', 365, True)]:
        if args.cases and mode not in args.cases:
            continue
        items = fixture(args.items, args.subs, span, recent, args.folders)
        seconds = measure(ranking, items, mode, args.runs)
        page = measure(ranking, items, mode, args.runs, first_page=True)
        if baseline:
            old = measure(baseline, items, mode, args.runs)
            old_page = measure(baseline, items, mode, args.runs, first_page=True) if hasattr(baseline, 'RankedItems') else old
            print(f'{mode:22s} {old:8.4f}  {old_page:8.4f}  {seconds:8.4f}  {page:8.4f}  {page / old_page:8.2f}x')
        else:
            print(f'{mode:22s} {"—":>8s}  {"—":>8s}  {seconds:8.4f}  {page:8.4f}')


if __name__ == '__main__':
    main()
