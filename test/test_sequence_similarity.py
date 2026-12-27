"""Posts in the same sequence start from the sequence base similarity."""

import copy
import random
import unittest

import ranking
import sequences
from .test_above_similarity import reference_similarity, greedy_reference
from .test_ranking import item, brute_force, NOW


def post(url, sub='feed', sequence_ids=(), **extra):
    return dict(item(url, sub), sequence_ids=list(sequence_ids), **extra)


class SequenceSimilarityTests(unittest.TestCase):
    def terms(self, base=50, sequence_base=75, **extra):
        return dict(ranking.DEFAULT_TERMS, similar_base_percent=base, similar_sequence_percent=sequence_base, **extra)

    def test_default_sequence_base(self):
        self.assertEqual(ranking.DEFAULT_TERMS['similar_sequence_percent'], 75)

    def test_same_sequence_uses_sequence_base(self):
        first = post('a', sequence_ids=['playlist:x'], date=NOW - 15 * 86400)
        second = post('b', sequence_ids=['playlist:y', 'playlist:x'], date=NOW - 30 * 86400)
        other = post('c', sequence_ids=['playlist:y'], date=NOW - 30 * 86400)
        # 15 and 30 days old: 50% age similarity fills the remainder
        self.assertEqual(ranking.similarity(first, second, self.terms(), NOW)[0], 88)
        self.assertEqual(ranking.similarity(first, other, self.terms(), NOW)[0], 75)
        self.assertIn('same sequence', ranking.similarity(first, second, self.terms(), NOW)[1])
        self.assertIn('same subscription', ranking.similarity(first, other, self.terms(), NOW)[1])

    def test_sequence_base_never_lowers_the_subscription_base(self):
        first = post('a', sequence_ids=['s'], date=NOW - 15 * 86400)
        second = post('b', sequence_ids=['s'], date=NOW - 30 * 86400)
        terms = self.terms(base=50, sequence_base=20)
        self.assertEqual(ranking.similarity(first, second, terms, NOW)[0], 75)
        self.assertIn('same subscription', ranking.similarity(first, second, terms, NOW)[1])
        match = ranking.similarity_breakdown(first, second, terms, NOW)
        self.assertEqual((match['base_percent'], match['same_sequence']), (50, False))

    def test_breakdown_reports_the_sequence_base(self):
        match = ranking.similarity_breakdown(post('a', sequence_ids=['s']), post('b', sequence_ids=['s']), self.terms(), NOW)
        self.assertEqual((match['base_percent'], match['same_sequence']), (75, True))

    def test_other_subscriptions_still_do_not_match(self):
        first, second = post('a', 'one', ['s']), post('b', 'two', ['s'])
        self.assertEqual(ranking.similarity(first, second, self.terms(), NOW), (0, 'different subscriptions'))

    def test_sequence_base_alone_enables_similarity(self):
        terms = self.terms(base=0, sequence_base=100, similar_age_weight=0, above_similarity_penalty=-10)
        posts = [post('a', sequence_ids=['s']), post('b', sequence_ids=['s']), post('c')]
        result = {it['url']: it for it in ranking.rank('score', posts, NOW, terms)}
        self.assertEqual(result['b']['score'], -10)
        self.assertEqual(result['c']['score'], 0)

    def test_randomized_sequence_match_independent_reference(self):
        rng = random.Random(41)
        for seed in range(40):
            posts = [post(str(i), rng.choice(['a', 'b']), rng.sample(['s', 't', 'u'], rng.randrange(3)),
                          date=NOW - rng.randrange(60) * 86400, estimated_minutes=rng.choice([None, 5, 10]),
                          title=rng.choice(['Part 1', 'Part 2', 'Bread', None]))
                     for i in range(10)]
            for p in posts:
                if rng.random() < 0.3:
                    p['last_viewed'] = NOW - rng.randrange(24) * 3600
            terms = self.terms(base=rng.choice([0, 25, 50]), sequence_base=rng.choice([0, 40, 75, 100]),
                               similar_age_weight=rng.choice([0, 1]), similar_length_weight=rng.choice([0, 1]))
            with self.subTest(seed=seed):
                for first in posts:
                    for second in posts:
                        self.assertEqual(ranking.similarity(first, second, terms, NOW)[0],
                                         reference_similarity(first, second, terms))
                self.assertEqual(ranking.rank('score', posts, NOW, terms), greedy_reference(posts, terms))
                expected, actual = copy.deepcopy(posts), copy.deepcopy(posts)
                brute_force(expected, terms)
                ranking.similar_to_recent(actual, NOW, terms)
                self.assertEqual(actual, expected)


class MembershipTests(unittest.TestCase):
    def test_title_sequence_and_loose_posts(self):
        posts = [{'url': u, 'title': t} for u, t in
                 [('e', 'CPU part 3'), ('d', 'Bread'), ('c', 'CPU part 2'), ('b', 'GPU 1 of 2'),
                  ('a', 'CPU part 1')]]
        found = sequences.memberships({'items': posts})
        self.assertEqual(found, {'a': ['titles:a'], 'c': ['titles:a'], 'e': ['titles:a']})
        self.assertEqual({s['id'] for s in sequences.of_post({'items': posts}, 'c')}, {'titles:a'})

    def test_playlists_and_episodes(self):
        sub = {'items': [{'url': 'v1', 'youtube': 'y1'}, {'url': 'v2', 'youtube': 'y2'}, {'url': 'v3', 'youtube': 'y3'}],
               'youtube_playlists': [{'id': 'p', 'videos': ['y1', 'y2']}, {'id': 'q', 'videos': ['y2']}]}
        self.assertEqual(sequences.memberships(sub), {'v1': ['playlist:p'], 'v2': ['playlist:p', 'playlist:q']})
        shows = {'items': [{'url': 'e1', 'sequence': 7, 'episode': [1, 1]}, {'url': 'e2', 'sequence': 7, 'episode': [1, 2]},
                           {'url': 'n', 'no_sequence': True}]}
        self.assertEqual(sequences.memberships(shows), {'e1': ['sequence:7'], 'e2': ['sequence:7']})


class ListingTests(unittest.TestCase):
    """What a card's footer names: each sequence a post is in, with its page or its first part."""

    def test_title_sequence_are_named_by_their_first_part(self):
        posts = [{'url': u, 'title': t} for u, t in [('e', 'CPU part 3'), ('c', 'CPU part 2'), ('z', 'CPU part 1')]]
        entry = {'id': 'titles:c', 'title': 'CPU part 1', 'url': None, 'first': 'z'}
        self.assertEqual(sequences.listing({'items': posts}), {'e': [entry], 'c': [entry], 'z': [entry]})

    def test_playlists_link_to_youtube_by_name(self):
        sub = {'items': [{'url': 'v1', 'youtube': 'y1'}, {'url': 'v2', 'youtube': 'y2'}],
               'youtube_playlists': [{'id': 'p', 'title': 'Builds', 'videos': ['y1', 'y2']}]}
        self.assertEqual(sequences.listing(sub)['v2'], [{'id': 'playlist:p', 'title': 'Builds',
                                                      'url': sequences.PLAYLIST_URL + 'p', 'first': 'v1'}])

    def test_seasons_and_books_link_to_their_page(self):
        posts = [{'url': f'e{i}', 'sequence': 's2', 'episode': [2, i], 'sequence_title': 'Show · Season 2',
                  'sequence_url': 'https://tv.example/s2'} for i in (2, 1)]
        self.assertEqual(sequences.listing({'title': 'Show', 'items': posts})['e2'],
                         [{'id': 'sequence:s2', 'title': 'Show · Season 2', 'url': 'https://tv.example/s2', 'first': 'e1'}])


if __name__ == '__main__':
    unittest.main()
