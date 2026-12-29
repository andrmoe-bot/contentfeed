import copy
import math
import random
import unittest
from fractions import Fraction
from unittest.mock import patch

import ranking
from .support import apply_recent_matches, match_percent, compare_match


NOW = 2_000_000
# These tests were written with both similarity penalties and page-load fetching on; they're off by default.
# They also keep the opened, next-up, sequence and deadline points from before those defaults were lowered.
OLD_POINTS = dict(seen_bonus=-30, next_up_bonus=30, sequence_penalty=-30, task_deadline_bonus=200)
TERMS_ON = dict(ranking.DEFAULT_TERMS, similar_penalty=-40, above_similarity_penalty=-15, **OLD_POINTS)


def item(url, sub=None, age=None, date=NOW):
    sub = sub or f"feed:{url}"
    return {"url": url, "title": url, "sub": sub, "date": date,
            "last_viewed": None if age is None else NOW - age * 3600,
            "feed": sub, "color": None}


def brute_force(items, terms):
    """The original all-pairs algorithm, with tag similarity removed: the strongest match wins,
    and total/matches sum the strength over every match for the penalty."""
    recent = [it for it in items if it["last_viewed"] is not None]
    for it in items:
        best = None
        total = 0
        matches = 0
        if terms["similar_penalty"] and (terms["similar_base_percent"] or terms["similar_sequence_percent"] or terms["similar_age_weight"] or terms["similar_length_weight"]):
            for other in recent:
                percent, why = compare_match(it, other, terms, NOW)
                hours = max(0, math.ceil((NOW - other["last_viewed"]) / 3600))
                strength = percent * (1 / max(1, hours))
                if strength:
                    total += strength
                    matches += 1
                    if not best or strength > best["strength"] or (strength == best["strength"] and why == "itself"):
                        best = {"title": other["title"], "url": other["url"], "hours": hours, "percent": percent,
                                "strength": strength, "why": why}
        if best and round(terms["similar_penalty"] * total / 100, 2):
            best["total"] = total
            best["matches"] = matches
            it["similar"] = best
        else:
            it["similar"] = None


class ViewedPenaltyTests(unittest.TestCase):
    def test_next_up_and_seen_points_apply_independently(self):
        for bonus in (0, 30, 50):
            with self.subTest(bonus=bonus):
                post = item('episode', 'feed', age=48)
                post.update(next_after='previous episode')
                terms = dict(TERMS_ON, next_up_bonus=bonus)
                reasons = ranking.score(post, NOW, terms)
                seen = [(label, points) for label, points in reasons if label.startswith('opened')]
                self.assertEqual(len(seen), 1)
                self.assertEqual(seen[0][1], -30)
                self.assertEqual(sum(points for _, points in reasons), bonus - 30)
                post['last_viewed'] = None
                self.assertEqual(sum(points for _, points in ranking.score(post, NOW, terms)), bonus)


class TagTests(unittest.TestCase):
    def test_each_tag_only_adds_its_points(self):
        defaults = {"green": 1, "white": -5, "red": -100}
        for tag, points in defaults.items():
            for age in (None, 48):
                with self.subTest(tag=tag, age=age):
                    plain = item('post', 'feed', age=age)
                    tagged = dict(plain, color=tag)
                    reasons = ranking.score(tagged, NOW, TERMS_ON)
                    self.assertEqual(reasons, ranking.score(plain, NOW, TERMS_ON)
                                     + [(f"tagged “{ranking.TAGS[tag]}”", points)])
                    terms = dict(TERMS_ON, **{f"{tag}_points": 7})
                    self.assertEqual(ranking.score(tagged, NOW, terms)[-1][1], 7)
                    terms[f"{tag}_points"] = 0
                    self.assertEqual(ranking.score(tagged, NOW, terms), ranking.score(plain, NOW, terms))

    def test_tasks_get_tag_points_too(self):
        task = dict(item('task'), calendar_kind='task', color='red')
        self.assertEqual(ranking.score(task, NOW, TERMS_ON)[-1], ("tagged “don't show again”", -100))


class AgeTests(unittest.TestCase):
    def test_default_is_disabled(self):
        self.assertEqual(ranking.DEFAULT_TERMS['age_per_year'], 0)
        ranked = ranking.rank('score', [item('old', date=NOW - 10 * 86400)], NOW)
        self.assertEqual(ranked[0]['score'], 0)
        self.assertEqual(ranked[0]['reasons'], [])

    def test_signed_age_changes_order_and_explains_score(self):
        for sub in [None, 'feed']:
            for weight, first in [(2, 'old'), (-2, 'new')]:
                with self.subTest(sub=sub, weight=weight):
                    terms = dict(TERMS_ON, similar_base_percent=0, similar_sequence_percent=0, age_per_year=weight,
                                   above_similarity_penalty=0)
                    ranking.check_terms(terms)
                    ranked = ranking.rank('score', [item('old', sub, date=NOW - 36 * 3600),
                                                    item('new', sub)], NOW, terms)
                    self.assertEqual(ranked[0]['url'], first)
                    old = next(it for it in ranked if it['url'] == 'old')
                    self.assertEqual(old['score'], ranking.points(1.5 / 365 * weight))
                    self.assertEqual(old['reasons'], [{'label': 'age 1 day 12 hours',
                                                       'points': ranking.points(1.5 / 365 * weight)}])

    def test_one_year_uses_configured_points(self):
        terms = dict(TERMS_ON, age_per_year=-12)
        ranked = ranking.rank('score', [item('old', date=NOW - 365 * 86400)], NOW, terms)
        self.assertEqual(ranked[0]['score'], -12)

    def test_all_scoring_terms_accept_both_signs(self):
        for key in ranking.SIGNED:
            for value in [-12, 12]:
                with self.subTest(key=key, value=value):
                    self.assertEqual(ranking.check_terms(dict(TERMS_ON, **{key: value}))[key], value)

    def test_sequence_and_recent_similarity_add_signed_points(self):
        for value in [-12, 12]:
            post = dict(item('post', 'feed'), sequence_first='First')
            terms = dict(TERMS_ON, sequence_penalty=value)
            self.assertEqual(sum(p for _, p in ranking.score(post, NOW, terms)), value)
            post = item('seen', 'feed', age=0)
            terms = dict(TERMS_ON, seen_bonus=0, similar_penalty=value)
            ranked = ranking.rank('score', [post], NOW, terms)
            self.assertEqual(ranked[0]['score'], value)

    def test_whole_hours_and_future_dates(self):
        terms = dict(TERMS_ON, similar_base_percent=0, similar_sequence_percent=0, age_per_year=-365 / 7)
        for seconds, expected in [(-86400, 0), (3599, 0), (3600, -0.01),
                                  (7199, -0.01), (86400, -0.14),
                                  (302400, -0.5), (604800, -1), (907200, -1.5)]:
            with self.subTest(seconds=seconds):
                ranked = ranking.rank('score', [item('post', date=NOW - seconds)], NOW, terms)
                self.assertEqual(ranked[0]['score'], expected)


class SimilarityTests(unittest.TestCase):
    def test_index_matches_brute_force(self):
        rng = random.Random(42)
        items = [item(str(i), rng.choice([None, "a", "b", "c"]),
                      rng.choice([None, -1, 0, 1, 12, 23, 24, 48]),
                      NOW - rng.randrange(100) * 86400) for i in range(200)]
        for it in items:
            it["estimated_minutes"] = rng.choice([None, 0.5, 10, 20, 120])
        cases = [(40, 1, 0), (40, 1, 1), (40, 0, 1), (40, 0, 0), (40, 2, 3), (0, 1, 1)]
        for penalty, publish, length in cases:
            with self.subTest(penalty=penalty, publish=publish, length=length):
                w = dict(TERMS_ON, similar_base_percent=0, similar_sequence_percent=0,
                         similar_penalty=penalty,
                         similar_age_weight=publish, similar_length_weight=length)
                expected, actual = copy.deepcopy(items), copy.deepcopy(items)
                brute_force(expected, w)
                apply_recent_matches(actual, NOW, w)
                self.assertEqual(actual, expected)

    def test_reciprocal_decay_and_cutoff(self):
        w = dict(TERMS_ON, similar_base_percent=0, similar_sequence_percent=0, seen_bonus=0)
        for age, expected in [(0, -40), (0.5, -40), (1, -40), (1.01, -20),
                              (24, -1.67), (7999, -0.01), (8001, 0)]:
            with self.subTest(age=age):
                it = item("self", age=age)
                apply_recent_matches([it], NOW, w)
                self.assertEqual(sum(p for _, p in ranking.score(it, NOW, w)), expected)

    def test_matches_are_summed_before_rounding_to_zero(self):
        terms = dict(TERMS_ON, seen_bonus=0, above_similarity_penalty=0)
        candidate = item("candidate", "a")
        matches = [item(str(i), "a", age=10_000) for i in range(2)]
        for count, expected in [(1, 0), (2, -0.01)]:
            with self.subTest(count=count):
                ranked = ranking.rank("score", [candidate, *matches[:count]], NOW, terms)
                result = next(post for post in ranked if post["url"] == "candidate")
                self.assertEqual(result["score"], expected)
                if not expected:
                    self.assertIsNone(result["similar"])
                    self.assertEqual(result["reasons"], [])

    def test_recent_weaker_similarity_can_win(self):
        candidate = item("candidate", "a", date=NOW - 15 * 86400)
        old = item("old", "a", age=23, date=NOW - 15 * 86400)
        fresh = item("fresh", "a", age=0, date=NOW - 30 * 86400)
        apply_recent_matches([candidate, old, fresh], NOW, TERMS_ON)
        self.assertEqual(candidate["similar"]["title"], "fresh")
        self.assertEqual(candidate["similar"]["strength"], 75)

    def test_self_wins_ties(self):
        first, second = item("first", "a", 0), item("second", "a", 0)
        apply_recent_matches([first, second], NOW, TERMS_ON)
        self.assertEqual(first["similar"]["why"], "itself")
        self.assertEqual(second["similar"]["why"], "itself")

    def test_only_same_subscription_is_compared_at_scale(self):
        items = [item(str(i), str(i // 200)) for i in range(12000)]
        for i in range(100):
            items[i * 113]["last_viewed"] = NOW
        original = ranking.SimilarityMetric.percent
        calls = 0
        def counted(metric, *args):
            nonlocal calls
            calls += 1
            return original(metric, *args)
        with patch.object(ranking.SimilarityMetric, "percent", counted):
            apply_recent_matches(items, NOW, TERMS_ON)
        self.assertEqual(calls, 19_900)  # 20,000 same-sub candidates, including 100 self matches


class NormalizedSimilarityTests(unittest.TestCase):
    def terms(self, publish=1, length=1, **kwargs):
        return dict(TERMS_ON, similar_base_percent=0, similar_sequence_percent=0, similar_age_weight=publish,
                    similar_length_weight=length, **kwargs)

    def pair(self, days=15, first=10, second=20):
        """A post 30 days old and one `days` old: their age similarity is days ÷ 30 up to 30 days."""
        return (dict(item("a", "feed", date=NOW - 30 * 86400), estimated_minutes=first),
                dict(item("b", "feed", date=NOW - days * 86400), estimated_minutes=second))

    def test_weighted_addition_is_normalized(self):
        # Age similarity is 50%, duration similarity is 25%.
        first, second = self.pair(first=10, second=40)
        for publish, length, expected in [(1, 1, 38), (3, 1, 44), (1, 3, 31),
                                           (1, 0, 50), (0, 1, 25), (0.5, 1.5, 31)]:
            with self.subTest(publish=publish, length=length):
                self.assertEqual(match_percent(first, second, self.terms(publish, length), NOW), expected)
        # The agreed 15- and 30-day-old, 10/20-minute example is exactly 50%.
        self.assertEqual(match_percent(*self.pair(), self.terms(), NOW), 50)

    def test_self_is_always_100_percent(self):
        for publish, length in [(1, 1), (5, 2), (0, 1), (1, 0), (0, 0)]:
            for minutes in [None, 0, -1, float('nan'), 10, 300]:
                with self.subTest(publish=publish, length=length, minutes=minutes):
                    it = dict(item("self"), estimated_minutes=minutes)
                    self.assertEqual(compare_match(it, it, self.terms(publish, length), NOW), (100, "itself"))

    def test_identical_components_are_100_for_any_nonzero_weights(self):
        first, second = self.pair(days=30, first=10, second=10)
        for publish, length in [(1, 1), (3, 7), (0, 1), (1, 0), (1e-8, 1e7)]:
            self.assertEqual(match_percent(first, second, self.terms(publish, length), NOW), 100)

    def test_unknown_or_invalid_lengths_omit_the_length_weight(self):
        invalid = [None, 0, -10, True, False, '10', float('nan'), float('inf'), -float('inf')]
        for value in invalid:
            for first, second in [(value, 10), (10, value), (value, value)]:
                with self.subTest(first=first, second=second):
                    a, b = self.pair(first=first, second=second)
                    percent, why = compare_match(a, b, self.terms(1, 9), NOW)
                    self.assertEqual(percent, 50)
                    self.assertIn('length unknown', why)
                    self.assertEqual(match_percent(a, b, self.terms(0, 1), NOW), 0)

    def test_age_uses_age_ratio_like_length(self):
        for days, age_similarity in [(30, 100), (15, 50), (3, 10), (0, 0), (60, 50), (300, 10)]:
            first, second = self.pair(days=days, first=10, second=10)
            self.assertEqual(match_percent(first, second, self.terms(1, 0), NOW), age_similarity)
            self.assertEqual(match_percent(first, second, self.terms(), NOW),
                             round((age_similarity + 100) / 2))
        # Only the ratio counts, not the gap: 1 and 2 days old match like 100 and 200 days old.
        young = self.pair(days=1)[1], dict(item("c", "feed", date=NOW - 2 * 86400), estimated_minutes=20)
        old = (dict(item("d", "feed", date=NOW - 100 * 86400), estimated_minutes=20),
               dict(item("e", "feed", date=NOW - 200 * 86400), estimated_minutes=20))
        self.assertEqual(match_percent(*young, self.terms(1, 0), NOW), 50)
        self.assertEqual(match_percent(*old, self.terms(1, 0), NOW), 50)
        # Posts published now, or in the future, are age 0: alike to each other, not to older ones.
        now_a, now_b = item("f", "feed"), item("g", "feed", date=NOW + 3600)
        self.assertEqual(match_percent(now_a, now_b, self.terms(1, 0), NOW), 100)
        self.assertEqual(match_percent(now_a, old[0], self.terms(1, 0), NOW), 0)

    def test_length_only_uses_duration_ratio(self):
        for first, second, expected in [(10, 10, 100), (10, 20, 50), (10, 60, 17),
                                        (0.25, 0.5, 50), (1e-9, 1e9, 0)]:
            self.assertEqual(match_percent(*self.pair(first=first, second=second), self.terms(0, 1), NOW), expected)

    def test_same_length_does_not_match_unrelated_subscriptions(self):
        first, second = self.pair(days=30, first=10, second=10)
        first['sub'], second['sub'] = 'a', 'b'
        self.assertEqual(match_percent(first, second, self.terms(), NOW), 0)

    def test_both_zero_disables_penalty_including_self(self):
        it = dict(item('opened', 'feed', age=0), estimated_minutes=10, similar={'stale': True})
        terms = self.terms(0, 0, seen_bonus=0)
        with patch.object(ranking.SimilarityMetric, 'percent') as compare:
            ranked = ranking.rank('score', [it], NOW, terms)
        compare.assert_not_called()
        self.assertEqual(ranked[0]['score'], 0)
        self.assertIsNone(ranked[0]['similar'])

    def test_random_pairs_are_symmetric_bounded_and_scale_invariant(self):
        rng = random.Random(567)
        for _ in range(1000):
            days = rng.choice([0, 1, 15, 30, 60])
            first, second = rng.randint(1, 1000), rng.randint(1, 1000)
            publish, length = rng.choice([(1, 0), (0, 1), (1, 1), (2, 3)])
            a, b = self.pair(days, first, second)
            actual = match_percent(a, b, self.terms(publish, length), NOW)
            expected = round(100 * (publish * Fraction(min(days, 30), max(days, 30))
                                   + length * Fraction(min(first, second), max(first, second))) / (publish + length))
            self.assertEqual(actual, expected)
            self.assertEqual(actual, match_percent(b, a, self.terms(publish, length), NOW))
            self.assertEqual(actual, match_percent(a, b, self.terms(10 * publish, 10 * length), NOW))
            self.assertTrue(0 <= actual <= 100)

    def test_default_weights_blend_base_and_publish_time(self):
        self.assertEqual(ranking.DEFAULT_TERMS['similar_length_weight'], 0)
        for days, expected in [(30, 100), (21, 85), (15, 75), (0, 50), (60, 75)]:
            self.assertEqual(match_percent(*self.pair(days, 1, 1000), TERMS_ON, NOW), expected)

    def test_component_weights_are_validated(self):
        for key in ['similar_age_weight', 'similar_length_weight']:
            for invalid in [-1, True, '1', float('nan'), float('inf'), ranking.LIMIT + 1]:
                with self.subTest(key=key, value=invalid), self.assertRaises(ValueError):
                    ranking.check_terms(dict(TERMS_ON, similar_base_percent=0, similar_sequence_percent=0, **{key: invalid}))
            for valid in [0, 0.5, ranking.LIMIT]:
                self.assertEqual(ranking.check_terms(dict(TERMS_ON, similar_base_percent=0, similar_sequence_percent=0, **{key: valid}))[key], valid)

    def test_recency_decay_is_applied_after_combining_components(self):
        first, second = self.pair(days=15)
        second['last_viewed'] = NOW - 12 * 3600
        terms = self.terms(seen_bonus=0, above_similarity_penalty=0)
        ranked = ranking.rank('score', [first, second], NOW, terms)
        candidate = next(it for it in ranked if it['url'] == first['url'])
        self.assertEqual(candidate['similar']['percent'], 50)
        self.assertAlmostEqual(candidate['similar']['strength'], 50 / 12)
        self.assertEqual(candidate['score'], -1.67)
        reason = candidate['reasons'][0]['label']
        self.assertIn('age 50%', reason)
        self.assertIn('length 50%', reason)
        self.assertIn('normalized', reason)
        self.assertIn('8.33% penalty remaining', reason)

    def test_strongest_combined_match_wins_after_recency_decay(self):
        candidate = dict(item('candidate', 'feed', date=NOW - 15 * 86400), estimated_minutes=10)
        near = dict(item('near', 'feed', age=1, date=NOW - 15 * 86400), estimated_minutes=100)
        far = dict(item('far', 'feed', age=2, date=NOW - 30 * 86400), estimated_minutes=10)
        apply_recent_matches([candidate, near, far], NOW, self.terms())
        self.assertEqual(candidate['similar']['title'], 'near')
        self.assertEqual(candidate['similar']['percent'], 55)
        self.assertEqual(candidate['similar']['strength'], 55)

    def test_penalty_sums_all_matches_not_just_the_strongest(self):
        terms = dict(TERMS_ON, similar_base_percent=0, similar_sequence_percent=0, seen_bonus=0, above_similarity_penalty=0)
        candidate = item('candidate', 'a', date=NOW - 15 * 86400)
        fresh = item('fresh', 'a', age=0, date=NOW - 30 * 86400)
        older = item('older', 'a', age=6, date=NOW - 30 * 86400)
        ranked = ranking.rank('score', [candidate, fresh, older], NOW, terms)
        cand = next(it for it in ranked if it['url'] == 'candidate')
        # Both matches are 50% similar (15 and 30 days old); fresh counts fully, older at one sixth.
        self.assertEqual(cand['similar']['matches'], 2)
        self.assertAlmostEqual(cand['similar']['total'], 50 + 50 / 6)
        self.assertEqual(cand['similar']['strength'], 50)  # still the strongest single match
        self.assertEqual(cand['score'], -23.33)
        self.assertIn('2 matches, 58.33% combined', cand['reasons'][0]['label'])

    def test_length_similarity_changes_feed_order(self):
        anchor = dict(item('anchor', 'feed', age=0), estimated_minutes=10)
        same = dict(item('same', 'feed', date=NOW - 30 * 86400), estimated_minutes=10)
        different = dict(item('different', 'feed', date=NOW - 30 * 86400), estimated_minutes=100)
        ranked = ranking.rank('score', [anchor, same, different], NOW,
                              self.terms(seen_bonus=0, above_similarity_penalty=0))
        self.assertEqual([(it['url'], it['score']) for it in ranked],
                         [('different', -2), ('same', -20), ('anchor', -40)])
