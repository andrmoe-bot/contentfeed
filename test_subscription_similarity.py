"""Subscription baseline, shared scoring paths, and independent ranking oracle."""
import random
import unittest

import ranking
from test_ranking import NOW, item, TERMS_ON
from test_above_similarity import greedy_reference


class SubscriptionSimilarityTests(unittest.TestCase):
    def pair(self, days=15):
        """A post 30 days old and one `days` old."""
        return item('first', 'feed', date=NOW - 30 * 86400), item('second', 'feed', date=NOW - days * 86400)

    def test_default_base_is_half_and_components_fill_the_remainder(self):
        self.assertEqual(ranking.DEFAULT_TERMS['similar_base_percent'], 50)
        for days, expected in [(30, 100), (24, 90), (15, 75), (0, 50), (300, 55)]:
            with self.subTest(days=days):
                self.assertEqual(ranking.similarity(*self.pair(days), ranking.DEFAULT_TERMS, NOW)[0], expected)

    def test_zero_restores_component_only_and_full_base_ignores_components(self):
        first, second = self.pair(18)
        for base, expected in [(0, 60), (25, 70), (50, 80), (100, 100)]:
            terms = dict(TERMS_ON, similar_base_percent=base)
            self.assertEqual(ranking.similarity(first, second, terms, NOW)[0], expected)

    def test_base_does_not_match_other_subscriptions_or_independent_links(self):
        first, second = self.pair()
        for sub in ['other', None]:
            second['sub'] = sub
            self.assertEqual(ranking.similarity(first, second, ranking.DEFAULT_TERMS, NOW)[0], 0)
        first['sub'] = None
        self.assertEqual(ranking.similarity(first, first, ranking.DEFAULT_TERMS, NOW)[0], 100)

    def test_base_alone_works_without_available_components(self):
        terms = dict(TERMS_ON, similar_publish_weight=0,
                       similar_length_weight=0)
        first, second = self.pair(365)
        first['last_viewed'] = NOW - 12 * 3600
        ranking.similar_to_recent([first, second], NOW, terms)
        self.assertEqual(second['similar']['percent'], 50)
        self.assertEqual(second['similar']['strength'], 25)
        self.assertEqual(first['similar']['percent'], 100)
        disabled = dict(terms, similar_base_percent=0, similar_series_percent=0)
        ranking.similar_to_recent([first, second], NOW, disabled)
        self.assertIsNone(first['similar'])
        self.assertIsNone(second['similar'])

    def test_above_penalty_counts_base_without_age_similarity(self):
        first, second = self.pair(0)
        ranked = ranking.rank('score', [first, second], NOW, TERMS_ON)
        self.assertEqual([p['score'] for p in ranked], [0, -7.5])
        self.assertIn('50% total', ranked[1]['reasons'][-1]['label'])
        explained = ranking.explain_similarities(ranked, ranked, TERMS_ON, NOW)
        match = explained[1]['above_matches'][0]
        self.assertEqual(match['base_percent'], 50)
        self.assertEqual(match['percent'], 50)
        self.assertEqual(match['components'][0]['percent'], 0)

    def test_invalid_percentages_are_rejected(self):
        for value in [-1, 100.01, True, '50', float('nan'), float('inf')]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                ranking.check_terms(dict(TERMS_ON, similar_base_percent=value))
        for value in [0, 12.5, 50, 100]:
            self.assertEqual(ranking.check_terms(dict(TERMS_ON,
                             similar_base_percent=value))['similar_base_percent'], value)

    def test_random_rankings_match_independent_rational_reference(self):
        for seed in range(20):
            rng = random.Random(seed)
            posts = [dict(item(str(i), rng.choice(['a', 'b', None]),
                               date=NOW - rng.randrange(365) * 86400,
                               age=rng.choice([None, 0, 12, 23, 30])),
                          title=rng.choice(['CPU design', 'CPU 12', 'Bread 12', 'the']),
                          estimated_minutes=rng.choice([None, 5, 10, 20])) for i in range(14)]
            terms = dict(TERMS_ON, similar_base_percent=rng.choice([0, 12.5, 50, 100]),
                           similar_publish_weight=rng.choice([0, 1, 2]),
                           similar_length_weight=rng.choice([0, 1, 2]))
            with self.subTest(seed=seed):
                self.assertEqual(ranking.rank('score', posts, NOW, terms), greedy_reference(posts, terms))


if __name__ == '__main__':
    unittest.main()
