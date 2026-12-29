"""Persistence and validation for normalized similarity settings."""

import contextlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import unittest
from unittest.mock import patch

import ranking
import server
from .support import run_startup, mock_page_jobs, temporary_data_dir


def normal(settings=None):
    """The settings in effect in the Normal mode: in the server, or in settings as saved or served."""
    if settings is None:
        return server.mode_terms('Normal')
    return next(m["terms"] for m in settings["modes"] if m["name"] == "Normal")


class SimilaritySettingsTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(temporary_data_dir())
        self.path = server.SETTINGS_FILE
        for target, key, value in [(server, 'state_version', 0),
                                   (ranking, 'TERMS', dict(ranking.DEFAULT_TERMS))]:
            patcher = patch.object(target, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # One mode, on whatever the calendar holds, whose settings are ranking.TERMS.
        patcher = patch.object(server, 'modes', [{'name': 'Normal', 'when': dict.fromkeys(server.SITUATIONS, True),
                                                  'terms': ranking.TERMS}])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_missing_subscription_base_gets_default_and_saved_value_round_trips(self):
        terms = dict(ranking.DEFAULT_TERMS)
        del terms['similar_base_percent']
        self.path.write_text(json.dumps({'terms': terms}))
        run_startup(read_settings=True)
        self.assertEqual(normal()['similar_base_percent'], 50)
        for base in [0, 12.5, 50, 100]:
            self.assertIsNone(server.settings_api({'terms': dict(normal(), similar_base_percent=base)})[0]['error'])
            run_startup(read_settings=True)
            self.assertEqual(normal()['similar_base_percent'], base)

    def test_relative_weights_round_trip_including_zero_and_fractional_values(self):
        for publish, length in [(1, 1), (0.25, 0.75), (0, 1), (1, 0), (0, 0)]:
            with self.subTest(publish=publish, length=length):
                terms = dict(ranking.DEFAULT_TERMS, similar_age_weight=publish,
                               similar_length_weight=length)
                self.assertIsNone(server.settings_api({'terms': terms})[0]['error'])
                self.assertEqual(normal(json.loads(self.path.read_text())), terms)
                run_startup(read_settings=True)
                self.assertEqual(normal(server.settings()), terms)

    def test_older_settings_keep_new_defaults_and_existing_preferences(self):
        terms = dict(ranking.DEFAULT_TERMS, similar_hours=7, similar_penalty=60)
        del terms['similar_age_weight']
        del terms['similar_length_weight']
        terms['similar_title_weight'] = 2  # settings that no longer exist are dropped
        terms['similar_days'] = 30
        self.path.write_text(json.dumps({'terms': terms}))
        run_startup(read_settings=True)
        self.assertEqual(normal()['similar_hours'], 7)
        self.assertEqual(normal()['similar_penalty'], 60)
        self.assertEqual(normal()['similar_age_weight'], 1)
        self.assertEqual(normal()['similar_length_weight'], 0)
        self.assertNotIn('similar_title_weight', normal())
        self.assertNotIn('similar_days', normal())

    def test_saved_series_settings_migrate_and_round_trip(self):
        self.path.write_text(json.dumps({
            "version": 6,
            "modes": [{"name": "Normal", "terms": {"series_penalty": -12, "similar_series_percent": 84}}],
        }))
        run_startup(read_settings=True)
        terms = normal()
        self.assertEqual((terms["sequence_penalty"], terms["similar_sequence_percent"]), (-12, 84))
        self.assertIsNone(server.settings_api({'terms': terms, 'mode': 'Normal'})[0]['error'])
        self.assertEqual(normal(json.loads(self.path.read_text())), terms)
        self.assertNotIn("series_penalty", terms)
        self.assertNotIn("similar_series_percent", terms)

    def test_legacy_sequence_term_names_are_accepted_in_complete_updates(self):
        terms = dict(ranking.DEFAULT_TERMS)
        del terms["sequence_penalty"]
        del terms["similar_sequence_percent"]
        self.assertIsNone(server.settings_api({'terms': dict(terms, series_penalty=-8, similar_series_percent=60), 'mode': 'Normal'})[0]['error'])
        self.assertEqual((normal()["sequence_penalty"], normal()["similar_sequence_percent"]), (-8, 60))

    def test_invalid_weights_leave_saved_and_active_settings_unchanged(self):
        original = dict(ranking.DEFAULT_TERMS)
        self.assertIsNone(server.settings_api({'terms': original})[0]['error'])
        saved = self.path.read_text()
        version = server.state_version
        for key in ['similar_age_weight', 'similar_length_weight']:
            self.assertIsNotNone(server.settings_api({'terms': dict(original, **{key: -1})})[0]['error'])
            self.assertEqual(normal(), original)
            self.assertEqual(self.path.read_text(), saved)
            self.assertEqual(server.state_version, version)

    def test_running_settings_and_preview_endpoints(self):
        sub = 'https://example.com/feed'
        now = time.time()
        posts = [
            {'url': 'https://example.com/anchor', 'title': 'Building a CPU part 1', 'sequence': 'cpu', 'episode': [1],
             'published': now - 10 * 86400, 'estimated_minutes': 10, 'media': None},
            {'url': 'https://example.com/candidate', 'title': 'Building a CPU part 2', 'sequence': 'cpu', 'episode': [2],
             'published': now - 30 * 86400, 'estimated_minutes': 40, 'media': None},
            {'url': 'https://example.com/other', 'title': 'Unrelated',
             'published': now - 60 * 86400, 'estimated_minutes': 15, 'media': None},
        ]
        with contextlib.ExitStack() as stack:
            server.FEEDS_FILE.write_text(sub)
            for name in ['cache', 'viewed', 'colors', 'ranked_cache']:
                stack.enter_context(patch.object(server, name, {}))
            server.viewed[posts[0]['url']] = now
            stack.enter_context(patch.object(server, 'subscriptions', {sub: {'title': 'Example', 'items': posts}}))
            stack.enter_context(patch.object(server, 'pending', set()))
            stack.enter_context(mock_page_jobs())
            stack.enter_context(patch.object(server, 'schedule_subscription'))
            httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
            httpd.ranker = 'score'
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f'http://127.0.0.1:{httpd.server_port}'

            def request(path, terms=None):
                data = json.dumps({'terms': terms}).encode() if terms is not None else None
                req = urllib.request.Request(base + path, data=data,
                                             headers={'Content-Type': 'application/json'})
                with urllib.request.urlopen(req, timeout=5) as response:
                    return json.load(response)

            def candidate(query=''):
                return next(it for it in request('/api/feed' + query)['items']
                            if it['url'] == posts[1]['url'])

            try:
                defaults = request('/api/settings')['defaults']
                self.assertEqual(defaults['similar_age_weight'], 1)
                self.assertEqual(defaults['similar_length_weight'], 0)
                self.assertNotIn('event_bonus', defaults)  # events aren't feed items, so no event terms
                self.assertNotIn('enrich_count', defaults)  # details are fetched for every page
                self.assertEqual(defaults['task_bonus'], 0)
                self.assertEqual(defaults['event_lead_minutes'], 0)
                self.assertEqual(defaults['task_deadline_bonus'], 20)
                self.assertEqual((defaults['next_up_bonus'], defaults['sequence_penalty'], defaults['seen_bonus']), (0, 0, -3))
                for key in ('similar_penalty', 'above_similarity_penalty', 'task_priority_bonus'):
                    self.assertEqual(defaults[key], 0, key)  # off unless you turn them on
                self.assertIsNone(candidate()['similar'])
                on = dict(defaults, similar_penalty=-40)
                self.assertTrue(request('/api/settings', on)['ok'])
                # Parts 1 and 2 are a sequence: 75% sequence base + 25% × 33% age (10 and 30 days old)
                self.assertEqual(candidate()['similar']['percent'], 83)
                equal = dict(on, similar_sequence_percent=50, similar_length_weight=1)
                self.assertTrue(request('/api/settings', equal)['ok'])
                self.assertEqual(candidate()['similar']['percent'], 65)
                preview = dict(equal, similar_age_weight=0)
                query = '?terms=' + urllib.parse.quote(json.dumps(preview))
                self.assertEqual(candidate(query)['similar']['percent'], 62)
                # Previewing changes neither the saved settings nor the next normal result.
                self.assertEqual(normal(request('/api/settings')), equal)
                self.assertEqual(candidate()['similar']['percent'], 65)
                self.assertEqual(normal(request('/api/settings')), equal)
                invalid = dict(equal, similar_length_weight=-1)
                with self.assertRaises(urllib.error.HTTPError) as error:
                    request('/api/settings', invalid)
                self.assertEqual(error.exception.code, 400)
                self.assertEqual(normal(request('/api/settings')), equal)
                off = dict(equal, similar_base_percent=0, similar_sequence_percent=0, similar_age_weight=0, similar_length_weight=0)
                self.assertTrue(request('/api/settings', off)['ok'])
                self.assertTrue(all(it['similar'] is None for it in request('/api/feed')['items']))
                with urllib.request.urlopen(base + '/', timeout=5) as response:
                    html = response.read().decode()
                self.assertIn(f'ContentFeed · v{server.VERSION}', html)
                self.assertNotIn('{{VERSION}}', html)
                if server.COMMIT:
                    self.assertIn(f'v{server.VERSION} ({server.COMMIT})', html)
                    self.assertRegex(server.VERSION, r'^\d+\.\d+\.\d+$')  # major.minor.commits
                self.assertIn('<script src="/settings.js"></script>', html)
                with urllib.request.urlopen(base + '/settings.js', timeout=5) as response:
                    self.assertEqual(response.headers['Content-Type'], 'text/javascript; charset=utf-8')
                    html = response.read().decode()  # the score panel's settings
                for key in ranking.DEFAULT_TERMS:  # every setting is in the panel, once
                    self.assertEqual(html.count(f'key: "{key}"'), 1, key)
                for gone in ('similar_title_weight', 'event_bonus', 'past_event_penalty', 'event_urgency_bonus'):
                    self.assertNotIn(gone, html)
                with urllib.request.urlopen(base + '/subscriptions', timeout=5) as response:
                    self.assertIn(f'ContentFeed · v{server.VERSION}', response.read().decode())
                with urllib.request.urlopen(base + '/post?url=' + urllib.parse.quote(posts[0]['url']), timeout=5) as response:
                    self.assertIn(f'ContentFeed · v{server.VERSION}', response.read().decode())
            finally:
                httpd.shutdown()
                thread.join(timeout=5)
                httpd.server_close()


    def test_old_repeat_amount_migrates_to_above_similarity_penalty(self):
        for amount in [0, 0.5, 75]:
            terms = dict(ranking.DEFAULT_TERMS, repeat_per_post=amount)
            del terms['above_similarity_penalty']
            self.path.write_text(json.dumps({'terms': terms}))
            run_startup(read_settings=True)
            self.assertEqual(normal()['above_similarity_penalty'], amount)
            self.assertNotIn('repeat_per_post', normal(server.settings()))

    def test_explicit_new_penalty_wins_over_legacy_amount(self):
        terms = dict(ranking.DEFAULT_TERMS, repeat_per_post=100, above_similarity_penalty=3)
        self.path.write_text(json.dumps({'terms': terms}))
        run_startup(read_settings=True)
        self.assertEqual(normal()['above_similarity_penalty'], 3)
