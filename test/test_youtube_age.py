import unittest

import source_utils
from subscription_sources import youtube
import ranking
from .test_ranking import item


class YoutubeAgeTests(unittest.TestCase):
    def test_playlist_age_contributes_to_score_without_accessibility_label(self):
        now = 2_000_000_000
        for text, days in [('3 years ago', 1095), ('13d ago', 13), ('2mo ago', 60)]:
            with self.subTest(text=text):
                data = {'lockupViewModel': {
                    'contentId': 'video', 'contentType': 'LOCKUP_CONTENT_TYPE_VIDEO',
                    'metadata': {'title': {'content': 'Video'}, 'metadataParts': [
                        {'text': {'content': '100 views'}, 'accessibilityLabel': '100 views'},
                        {'text': {'content': text}},
                    ]},
                }}
                videos, _ = youtube.videos_on_page(data)
                published = youtube.parse_ago(videos[0]['ago'], now)
                self.assertEqual(published, now - days * 86400)
                post = dict(item('video', 'feed', date=published), date_approx=True)
                terms = dict(ranking.DEFAULT_TERMS, age_per_year=-1, new_sub_bonus=0)
                self.assertIn((f'age {ranking.hours_label(days * 24)}', ranking.points(-days / 365)),
                              ranking.score(post, now, terms))

    def test_accessibility_age_takes_precedence(self):
        data = {'lockupViewModel': {
            'contentId': 'video', 'contentType': 'LOCKUP_CONTENT_TYPE_VIDEO',
            'metadata': {'metadataParts': [{'text': {'content': '3y ago'},
                                           'accessibilityLabel': '3 years ago'}]},
        }}
        self.assertEqual(youtube.videos_on_page(data)[0][0]['ago'], '3 years ago')

    def test_missing_age_stays_unknown(self):
        self.assertIsNone(youtube.parse_ago('100 views', 2_000_000_000))


class OlderVideosTests(unittest.TestCase):
    def test_a_live_stream_without_a_length_is_left_out(self):
        import io
        import json
        from unittest.mock import patch

        def lockup(vid, duration):
            return {'lockupViewModel': {
                'contentId': vid, 'contentType': 'LOCKUP_CONTENT_TYPE_VIDEO',
                'contentImage': {'thumbnailViewModel': {'overlays': [{'text': duration}] if duration else []}},
                'metadata': {'title': {'content': vid}, 'metadataParts': [{'text': {'content': '10 years ago'}}]},
            }}
        data = {'contents': [lockup('video', '12:00'), lockup('stream', None)]}
        page = f'"INNERTUBE_CLIENT_VERSION":"2.0"var ytInitialData = {json.dumps(data)};</script>'
        with patch.object(source_utils, 'open_url', return_value=io.BytesIO(page.encode())):
            items = youtube.older_videos('https://www.youtube.com/feeds/videos.xml?channel_id=UCabc')
        self.assertEqual([it['youtube'] for it in items], ['video'])

    def test_all_pages_are_read_until_one_leads_back(self):
        import io
        import json
        from unittest.mock import patch

        def page(vid, token):
            return {'contents': [{'lockupViewModel': {
                'contentId': vid, 'contentType': 'LOCKUP_CONTENT_TYPE_VIDEO',
                'contentImage': {'thumbnailViewModel': {'overlays': [{'text': '12:00'}]}},
                'metadata': {'title': {'content': vid}, 'metadataParts': [{'text': {'content': '10 years ago'}}]},
            }}], 'next': {'continuationCommand': {'token': token}}}
        first = f'"INNERTUBE_CLIENT_VERSION":"2.0"var ytInitialData = {json.dumps(page("v0", "t1"))};</script>'
        # Each page leads to the next, with no count to stop at, until YouTube sends a token again
        more = {'t1': page('v1', 't2'), 't2': page('v2', 't1')}
        def browse(req, timeout):
            return io.BytesIO(json.dumps(more[json.loads(req.data)['continuation']]).encode())
        with patch.object(source_utils, 'open_url', return_value=io.BytesIO(first.encode())), \
             patch.object(source_utils.outbound, 'urlopen', side_effect=browse) as opened:
            items = youtube.older_videos('https://www.youtube.com/feeds/videos.xml?channel_id=UCabc')
        self.assertEqual([it['youtube'] for it in items], ['v0', 'v1', 'v2'])
        self.assertEqual(opened.call_count, 2)
