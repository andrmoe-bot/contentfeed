import contextlib
import copy
import json
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest.mock import patch

import ranking
import server
from .support import run_startup, match_percent, mock_page_jobs, temporary_data_dir
from .test_ranking import OLD_POINTS


class PostPageTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(temporary_data_dir())
        for name in ('subscriptions', 'cache', 'viewed', 'colors', 'not_next_up', 'ranked_cache'):
            stack.enter_context(patch.object(server, name, {}))
        stack.enter_context(patch.object(server, 'pending', set()))
        stack.enter_context(patch.object(server, 'state_version', 0))
        stack.enter_context(mock_page_jobs())
        stack.enter_context(patch.object(server, 'schedule_subscription'))
        stack.enter_context(patch.object(ranking, 'TERMS', dict(ranking.DEFAULT_TERMS, **OLD_POINTS)))
        # One mode, on whatever the calendar holds, whose settings are ranking.TERMS.
        stack.enter_context(patch.object(server, "modes", [{"name": "Normal", "when": dict.fromkeys(server.SITUATIONS, True),
                                                      "terms": ranking.TERMS}]))
        self.sub = 'https://example.com/feed'
        server.FEEDS_FILE.write_text(self.sub)
        self.posts = [dict(url=f'https://example.com/{i}', title=f'Part {i}',
                           published=i * 86400, estimated_minutes=10, media=None, sequence='example', episode=[i]) for i in (3, 2, 1)]
        server.subscriptions[self.sub] = {'title': 'Example', 'items': self.posts}
        self.url = self.posts[1]['url']

    def add_unrelated_post(self):
        server.subscriptions[self.sub]['items'] = self.posts + [
            dict(url='https://example.com/other', title='Unrelated', published=1, estimated_minutes=20, media=None)
        ]

    def page(self, url=None, limit=300, **kwargs):
        return server.feed('score', limit, post_url=url or self.url, **kwargs)

    def urls(self, items):
        return [p['url'] for p in items]

    def test_subscription_feed_is_scoped_before_limiting(self):
        other = 'https://other.example/feed'
        server.FEEDS_FILE.write_text(self.sub + '\n' + other)
        server.subscriptions[other] = {'title': 'Other', 'items': [dict(self.posts[0], url='https://other.example/post')]}
        page = server.feed('score', 2, subscription_url=self.sub)
        self.assertEqual(page['total'], 3)
        self.assertEqual(len(page['items']), 2)
        self.assertTrue(all(p['sub'] == self.sub for p in page['items']))
        full = server.feed('score', 300, subscription_url=self.sub)
        self.assertEqual(set(self.urls(full['items'])), set(self.urls(self.posts)))
        self.assertEqual(server.viewed, {})

    def test_scores_share_recent_history_across_pages_and_search(self):
        self.add_unrelated_post()
        other = 'https://other.example/feed'
        opened = dict(self.posts[0], url='https://other.example/post', title='Recently opened')
        server.FEEDS_FILE.write_text(f'[Science]\n{self.sub}\n{other}\n')
        server.subscriptions[other] = {'title': 'Other', 'items': [opened]}
        server.viewed[opened['url']] = time.time()
        terms = dict(ranking.TERMS, sequence_penalty=0, similar_penalty=-40,
                     similar_folder_percent=25, above_similarity_penalty=0)

        main = next(p for p in server.feed('score', terms=terms)['items'] if p['url'] == self.url)
        self.assertEqual(main['score'], -10)
        self.assertEqual([m['url'] for m in main['recent_matches']], [opened['url']])
        page = self.page(terms=terms)
        subscription = server.feed('score', terms=terms, subscription_url=self.sub)
        search = server.feed('score', terms=terms, search='Part 2')
        for card in (page['item'], next(p for p in page['sequences'][0]['items'] if p['url'] == self.url),
                     next(p for p in subscription['items'] if p['url'] == self.url), search['items'][0]):
            self.assertEqual(card['score'], main['score'])
            self.assertEqual(card['reasons'], main['reasons'])

        terms['above_similarity_penalty'] = -10
        main = next(p for p in server.feed('score', terms=terms)['items'] if p['url'] == self.url)
        self.assertLess(main['score'], -10)
        self.assertEqual(self.page(terms=terms)['item']['score'], -10)

    def test_subscription_feed_missing_and_empty(self):
        self.assertEqual(server.feed('score', 300, subscription_url='missing'),
                         {'error': 'Subscription not found'})
        server.subscriptions[self.sub]['items'] = []
        page = server.feed('score', 300, subscription_url=self.sub)
        self.assertEqual(page['total'], 0)
        self.assertEqual(page['items'], [])

    def test_search_filters_before_limit_and_keeps_caches_separate(self):
        self.posts[2]['description'] = 'Rare Needle'
        result = server.feed('score', 1, search='rare NEEDLE')
        self.assertEqual(result['total'], 1)
        self.assertEqual(self.urls(result['items']), [self.posts[2]['url']])
        self.assertEqual(self.page(search='rare NEEDLE')['item']['url'], self.url)
        self.assertEqual(server.feed('score', 1, search='rare NEEDLE')['total'], 1)
        self.assertEqual(server.feed('score', 1)['total'], 3)
        self.assertEqual(server.feed('score', 1, search='absent')['total'], 0)
        self.assertEqual(server.feed('score', 1, subscription_url=self.sub, search='needle')['total'], 1)

    def test_post_search_keeps_target_and_filters_related_posts(self):
        self.add_unrelated_post()
        page = self.page(search='Part 1', limit=1)
        self.assertEqual(page['item']['url'], self.url)
        self.assertEqual(self.urls(page['sequences'][0]['items']), [self.posts[2]['url']])
        self.assertEqual(page['similar']['total'], 1)
        self.assertEqual(self.urls(page['similar']['items']), [self.posts[2]['url']])

    def test_subscription_stats_cover_all_posts_and_current_view_state(self):
        server.viewed[self.posts[0]['url']] = 200
        server.colors[self.posts[0]['url']] = 'green'
        server.colors[self.posts[1]['url']] = 'white'
        server.colors[self.posts[2]['url']] = 'white'
        stats = server.subscription_status()[0]
        self.assertEqual((stats['opened'], stats['unseen']), (1, 2))
        self.assertEqual(stats['color_counts'], {'green': 1, 'white': 2, 'red': 0})
        self.assertEqual(stats['last_viewed'], 200)
        self.assertNotIn('skipped', stats)
        server.viewed[self.posts[1]['url']] = 400
        stats = server.subscription_status()[0]
        self.assertEqual((stats['opened'], stats['unseen']), (2, 1))
        self.assertEqual(stats['last_viewed'], 400)
        server.subscriptions[self.sub]['items'] = []
        stats = server.subscription_status()[0]
        self.assertEqual(stats['unseen'], 0)
        self.assertIsNone(stats['last_viewed'])

    def test_next_up_follows_chapter_order_for_a_single_book(self):
        first, opened, following = reversed(self.posts)
        for chapter in self.posts:
            chapter['published'] = 100
        server.subscriptions[self.sub]['items'] = [first, opened, following]
        server.viewed[opened['url']] = 200

        page = server.feed('score', 300, subscription_url=self.sub)
        self.assertEqual(self.urls(page['next_up']), [following['url']])
        self.assertIn({'label': 'next up after “Part 2”', 'points': 30}, page['next_up'][0]['reasons'])

    def test_subscription_next_up_view_across_sequence(self):
        s1 = [dict(url=f'https://example.com/s1/{i}', sequence='S1', episode=[1, i],
                   title=f'Show 1 Ep {i}', published=i * 100) for i in (3, 2, 1)]
        s2 = [dict(url=f'https://example.com/s2/{i}', sequence='S2', episode=[1, i],
                   title=f'Show 2 Ep {i}', published=i * 100) for i in (2, 1)]
        server.subscriptions[self.sub]['items'] = s1 + s2

        page = server.feed('score', 300, subscription_url=self.sub)
        self.assertEqual(page['next_up'], [])

        server.viewed[s1[2]['url']] = 100  # Ep 1
        server.viewed[s2[1]['url']] = 110  # Ep 1
        server.ranked_cache.clear()

        page = server.feed('score', 300, subscription_url=self.sub)
        self.assertEqual(set(self.urls(page['next_up'])), {s1[1]['url'], s2[0]['url']})
        for p in page['next_up']:
            self.assertTrue(any('next up' in r['label'] for r in p['reasons']))

        limited = server.feed('score', 1, subscription_url=self.sub)
        self.assertEqual(len(limited['items']), 1)
        self.assertEqual(set(self.urls(limited['next_up'])), {s1[1]['url'], s2[0]['url']})

        searched = server.feed('score', 10, subscription_url=self.sub, search='Show 1')
        self.assertEqual(self.urls(searched['next_up']), [s1[1]['url']])

        server.colors[s1[1]['url']] = 'red'  # a tag only adds points; it's still next up
        server.ranked_cache.clear()
        page = server.feed('score', 300, subscription_url=self.sub)
        self.assertEqual(set(self.urls(page['next_up'])), {s1[1]['url'], s2[0]['url']})

        # Words after a URL, such as the "latest" tag older versions had, are ignored.
        server.FEEDS_FILE.write_text(self.sub + ' latest')
        server.ranked_cache.clear()
        page = server.feed('score', 300, subscription_url=self.sub)
        self.assertEqual(set(self.urls(page['next_up'])), {s1[1]['url'], s2[0]['url']})

    def test_not_next_up_lasts_until_you_open_another_post(self):
        s1 = [dict(url=f'https://example.com/s1/{i}', sequence='S1', episode=[1, i],
                   title=f'Show 1 Ep {i}', published=i * 100) for i in (3, 2, 1)]
        server.subscriptions[self.sub]['items'] = s1
        next_up = lambda: self.urls(server.feed('score', 300, subscription_url=self.sub)['next_up'])
        server.viewed[s1[2]['url']] = 100  # Ep 1
        self.assertEqual(next_up(), [s1[1]['url']])
        self.assertEqual(server.not_next_up_api({"url": "https://example.com/missing"})[1], 404)
        with patch.object(server.time, 'time', return_value=200):
            self.assertEqual(server.not_next_up_api({"url": s1[1]["url"]})[1], 200)
        self.assertEqual(next_up(), [])
        self.assertEqual(json.loads(server.STATE_FILE.read_text())['items'][s1[1]['url']], {'not_next_up': 200})
        server.not_next_up.clear()
        run_startup(read_state=True)
        self.assertEqual(server.not_next_up, {s1[1]['url']: 200})
        server.viewed[s1[2]['url']] = 300  # Ep 1 again: Ep 2 is next up again
        server.ranked_cache.clear()
        self.assertEqual(next_up(), [s1[1]['url']])

    def test_explicit_sequence_order_and_similarity(self):
        with patch.object(server.time, 'time', return_value=server.time.time()):
            self.check_explicit_sequence_order_and_similarity()

    def check_explicit_sequence_order_and_similarity(self):
        self.add_unrelated_post()
        page = self.page()
        self.assertEqual(page['item']['url'], self.url)
        self.assertEqual(self.urls(page['sequences'][0]['items']), self.urls(self.posts[::-1]))
        self.assertEqual(page['sequences'][0]['total'], 3)
        self.assertNotIn(self.url, self.urls(page['similar']['items']))
        self.assertEqual(page['similar']['total'], 3)
        for p in page['similar']['items']:
            self.assertEqual(p['related_percent'], match_percent(page['item'], p, ranking.TERMS, server.time.time()))
        self.assertEqual(server.viewed, {})  # Browsing the page does not open its source.

    def test_overlapping_playlists_keep_imported_order(self):
        self.add_unrelated_post()
        for p in self.posts:
            p.pop("sequence")
            p['youtube'] = p['url'].rsplit('/', 1)[-1]
        server.subscriptions[self.sub]['youtube_playlists'] = [
            dict(id='PLone', videos=['2', '1', '3', 'missing']),
            dict(id='PLtwo', videos=['3', '2', 'another-missing']),
        ]
        page = self.page()
        self.assertEqual(len(page['sequences']), 2)
        self.assertEqual(self.urls(page['sequences'][0]['items']), [self.url, self.posts[2]['url'], self.posts[0]['url']])
        self.assertEqual(self.urls(page['sequences'][1]['items']), [self.posts[0]['url'], self.url])
        self.assertIn('PLone', page['sequences'][0]['url'])

    def test_explicit_episode_sequence_and_no_sequence(self):
        self.add_unrelated_post()
        for i, p in enumerate(self.posts):
            p.update(sequence='show', episode=[1, 3 - i])
        page = self.page()
        self.assertEqual(self.urls(page['sequences'][0]['items']), self.urls(self.posts[::-1]))
        self.posts[1]['no_sequence'] = True
        server.ranked_cache.clear()
        self.assertEqual(self.page()['sequences'], [])

    def test_nonsequence_youtube_posts_do_not_use_numbered_titles(self):
        for p in self.posts:
            p.pop('sequence')
            p['youtube'] = p['url']
        self.assertEqual(self.page()['sequences'], [])

    def test_similar_posts_use_current_weights_and_exclude_other_subscriptions(self):
        other_sub = 'https://other.example/feed'
        server.FEEDS_FILE.write_text(self.sub + '\n' + other_sub)
        server.subscriptions[other_sub] = {'title': 'Other', 'items': [dict(self.posts[0], url='https://other.example/post')]}
        self.posts[0]['estimated_minutes'] = 20
        terms = dict(ranking.TERMS, similar_base_percent=0, similar_sequence_percent=0, similar_age_weight=0, similar_length_weight=1)
        page = self.page(terms=terms)
        self.assertEqual(self.urls(page['similar']['items']), [self.posts[2]['url'], self.posts[0]['url']])
        self.assertEqual([p['related_percent'] for p in page['similar']['items']], [100, 50])
        terms['similar_length_weight'] = 0
        self.assertEqual(self.page(terms=terms)['similar'], {'items': [], 'total': 0})

    def test_limits_do_not_hide_target_or_memberships(self):
        self.add_unrelated_post()
        page = self.page(url=self.posts[2]['url'], limit=1)
        self.assertEqual(page['item']['url'], self.posts[2]['url'])
        self.assertEqual(len(page['sequences'][0]['items']), 1)
        self.assertEqual(page['sequences'][0]['total'], 3)
        self.assertEqual(len(page['similar']['items']), 1)
        self.assertEqual(page['similar']['total'], 3)
        self.assertEqual(len(self.page(limit=3)['sequences'][0]['items']), 3)

    def test_scores_and_view_state_do_not_change_cached_main_feed(self):
        self.add_unrelated_post()
        before = copy.deepcopy(server.feed('score'))
        page = self.page()
        self.assertEqual(page['item']['score'], ranking.TERMS['sequence_penalty'])
        self.assertEqual(server.feed('score'), before)
        server.viewed_api({'url': self.url})[0]['ok']
        page = self.page()
        self.assertIsNotNone(page['item']['last_viewed'])
        for group in page['sequences']:
            own = next(p for p in group['items'] if p['url'] == self.url)
            self.assertEqual(own['last_viewed'], page['item']['last_viewed'])
            self.assertEqual(own['score'], page['item']['score'])

    def test_legacy_standalone_links_are_ignored(self):
        url = 'https://example.com/saved'
        legacy = server.FEEDS_FILE.parent / 'links.txt'
        legacy.write_text(url + '\n')
        server.cache[url] = dict(self.posts[0], url=url)
        page = server.feed('score')
        self.assertEqual(set(self.urls(page['items'])), set(self.urls(self.posts)))
        self.assertTrue(all(post['sub'] == self.sub for post in page['items']))
        self.assertEqual(self.page(url=url)['error'], 'Post not found')
        self.assertFalse(server.viewed_api({'url': url})[0]['ok'])
        self.assertEqual(legacy.read_text(), url + '\n')

    def test_enrichment_happens_only_when_requested(self):
        with patch.object(server, 'enrich_posts') as enrich:
            self.page()
            enrich.assert_not_called()
            self.page(enrich=True)
            self.assertEqual(enrich.call_args.args[0][0]['url'], self.url)

    def test_http_routes_validation_and_etag(self):
        self.add_unrelated_post()
        httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.ranker = 'score'
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f'http://127.0.0.1:{httpd.server_port}'
        query = '/api/post?' + urllib.parse.urlencode({'url': self.url, 'limit': 1})
        with urllib.request.urlopen(base + query) as response:
            tag = response.headers['ETag']
            page = json.load(response)
        self.assertEqual(page['item']['url'], self.url)
        self.assertEqual(len(page['sequences'][0]['items']), 1)
        request = urllib.request.Request(base + query, headers={'If-None-Match': tag})
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        self.assertEqual(error.exception.code, 304)
        for path, code in [('/api/post', 400), ('/api/post?url=missing', 404),
                           ('/api/post?url=x&ranker=missing', 400), ('/api/post?url=x&terms={}', 400)]:
            with self.subTest(path=path), self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(base + path)
            self.assertEqual(error.exception.code, code)
        with urllib.request.urlopen(base + '/post?' + urllib.parse.urlencode({'url': self.url})) as response:
            self.assertEqual(response.status, 200)
            self.assertIn('<script src="/feed.js"></script>', response.read().decode())
        with urllib.request.urlopen(base + '/feed.js') as response:
            self.assertIn('Post & related', response.read().decode())
        sub_query = '/api/subscription?' + urllib.parse.urlencode({'url': self.sub, 'view': 'next-up'})
        with urllib.request.urlopen(base + sub_query) as response:
            page = json.load(response)
        self.assertIn('next_up', page)
        self.assertEqual(page['sequences'][0]['posts'], len(self.posts))
        self.assertEqual(page['items'], page['next_up'])
        with urllib.request.urlopen(base + '/subscription/next-up?' + urllib.parse.urlencode({'url': self.sub})) as response:
            self.assertEqual(response.status, 200)
            self.assertIn('<script src="/feed.js"></script>', response.read().decode())
