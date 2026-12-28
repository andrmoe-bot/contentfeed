import io
import unittest
from email.message import Message
from unittest import mock

import content_length
import server

from content_length import duration_minutes, page_minutes
from subscription_sources.feeds import MetaParser, parse
from subscription_sources.youtube import youtube_minutes
import ranking
from .support import run_startup, fetch_post_metadata, temporary_data_dir
from .test_ranking import item, NOW


class ContentLengthTests(unittest.TestCase):
    def test_youtube_player_runtime(self):
        self.assertEqual(youtube_minutes('<script>{"videoDetails":{"lengthSeconds":"750"}}</script>'), 12.5)
        self.assertEqual(youtube_minutes('{"approxDurationMs":"90000"}'), 1.5)
        self.assertIsNone(youtube_minutes('{"isLive":true}'))

    def test_duration_units(self):
        for value, minutes in [('PT1H30M', 90), ('P1DT30M', 1470), ('1:30', 1.5), (120, 2)]:
            self.assertEqual(duration_minutes(value), minutes)
        for value in [None, '', 'live', float('nan'), float('inf'), -10, True]:
            self.assertIsNone(duration_minutes(value))

    def test_page_estimates(self):
        parser = MetaParser()
        parser.feed('<script>ignored words</script><article>' + 'word ' * 400 + '</article>')
        self.assertEqual(page_minutes(parser), 2)
        self.assertIsNone(page_minutes(parser, video=True))
        parser.feed('<script type="application/ld+json">{"@type":"VideoObject","duration":"PT5M"}</script>')
        self.assertEqual(page_minutes(parser, video=True), 5)

    def test_feed_uses_full_text_before_truncating(self):
        body = ('<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><item>'
                '<title>A</title><link>https://example.com/a</link><description>A summary.</description><content:encoded>'
                + 'word ' * 600 + '</content:encoded></item></channel></rss>')
        post = parse(body.encode(), 'https://example.com')['items'][0]
        self.assertEqual((post['estimated_minutes'], post['description']), (3, 'A summary.'))
        atom = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><link href="https://example.com/a"/>'
                '<summary>A summary.</summary><content type="html">' + 'word ' * 400 + '</content></entry></feed>')
        self.assertEqual(parse(atom.encode(), 'https://example.com')['items'][0]['estimated_minutes'], 2)

    def test_a_feeds_summary_gives_no_length(self):
        # its reading time, about a minute, would be a guess: the post's page is fetched for its length
        for summary in ('<description>Article URL: https://a.example/x</description>',
                        '<description>' + 'word ' * 600 + '</description>'):
            body = f'<rss><channel><item><link>https://example.com/a</link>{summary}</item></channel></rss>'
            self.assertIsNone(parse(body.encode(), 'https://example.com')['items'][0]['estimated_minutes'])

    def test_signed_length_changes_order_and_explains_score(self):
        short, long, unknown = item('short'), item('long'), item('unknown')
        short['estimated_minutes'], long['estimated_minutes'] = 2, 10
        for weight, first in [(2, 'long'), (-2, 'unknown')]:
            terms = dict(ranking.DEFAULT_TERMS, length_per_minute=weight)
            ranking.check_terms(terms)
            ranked = ranking.rank('score', [short, long, unknown], NOW, terms)
            self.assertEqual(ranked[0]['url'], first)
            result = next(it for it in ranked if it['url'] == 'long')
            self.assertEqual(result['score'], 10 * weight)
            self.assertEqual(result['reasons'], [{'label': 'estimated 10 minutes, 10 minutes from target 0', 'points': 10 * weight}])
        self.assertEqual(ranking.DEFAULT_TERMS['length_per_minute'], 0)
        self.assertTrue(all(it['score'] == 0 for it in ranking.rank('score', [short, long, unknown], NOW)))

    def test_weighted_distance_from_target(self):
        posts = [dict(item(str(minutes)), estimated_minutes=minutes) for minutes in (5, 10, 15, 20)]
        for weight in (-2, 2):
            terms = dict(ranking.DEFAULT_TERMS, length_per_minute=weight, length_target_minutes=10)
            ranking.check_terms(terms)
            ranked = ranking.rank('score', posts, NOW, terms)
            scores = {post['url']: post['score'] for post in ranked}
            self.assertEqual(scores, {'5': 5 * weight, '10': 0, '15': 5 * weight, '20': 10 * weight})
            self.assertEqual(ranked[0]['url'], '10' if weight < 0 else '20')
            for invalid in (None, 0, -1, True, float('nan'), float('inf')):
                self.assertEqual(ranking.score(dict(item('unknown'), estimated_minutes=invalid), NOW, terms), [])
        for invalid in (-1, True, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                ranking.check_terms(dict(terms, length_target_minutes=invalid))

    def test_watch_page_continues_after_date_to_find_runtime(self):
        import io
        from unittest.mock import patch
        from subscription_sources import feeds
        body = b'<meta itemprop="datePublished" content="2020-01-01">'
        body += b' ' * 256000 + b'{"lengthSeconds":"120"}'
        subs = {"feed": {"items": [{"url": "https://www.youtube.com/watch?v=abc", "youtube": "abc"}]}}
        with patch.object(feeds, 'open_url', return_value=io.BytesIO(body)), \
                patch.object(server, "subscriptions", subs), patch.object(server, "pending", set()), \
                patch.object(server, "batches", []), patch.object(server, "save_json"):
            server.update_video_metadata("abc")
        result = subs["feed"]["items"][0]
        self.assertEqual(result['estimated_minutes'], 2)
        self.assertEqual(result['published'], feeds.parse_date('2020-01-01'))


def mp4_box(kind, body=b""):
    return (8 + len(body)).to_bytes(4, "big") + kind + body


def mp4_file(seconds, scale=1000, moov_last=False, version=0):
    """An MP4 file's boxes: ftyp, a movie header giving its length, and some video data before or after it."""
    if version == 0:
        mvhd = bytes(12) + scale.to_bytes(4, "big") + (seconds * scale).to_bytes(4, "big")
    else:
        mvhd = b"\1" + bytes(19) + scale.to_bytes(4, "big") + (seconds * scale).to_bytes(8, "big")
    boxes = [mp4_box(b"moov", mp4_box(b"mvhd", mvhd + bytes(80))), mp4_box(b"mdat", bytes(5000))]
    return mp4_box(b"ftyp", b"isom" + bytes(4)) + b"".join(reversed(boxes) if moov_last else boxes)


class VideoFileLengthTests(unittest.TestCase):
    def reader(self, data):
        self.reads = []
        def read(start, length):
            self.reads.append((start, length))
            return data[start:start + length]
        return read

    def test_length_from_the_movie_header(self):
        self.assertAlmostEqual(content_length.mp4_minutes(self.reader(mp4_file(13800))), 230)
        self.assertAlmostEqual(content_length.mp4_minutes(self.reader(mp4_file(90, version=1))), 1.5)

    def test_a_header_after_the_video_data_is_reached_by_skipping_it(self):
        self.assertAlmostEqual(content_length.mp4_minutes(self.reader(mp4_file(600, moov_last=True))), 10)
        self.assertTrue(all(length <= 128 for _, length in self.reads))  # the video data is never read

    def test_not_an_mp4(self):
        self.assertIsNone(content_length.mp4_minutes(self.reader(b"<!DOCTYPE html><html>" + bytes(200))))
        self.assertIsNone(content_length.mp4_minutes(self.reader(b"")))
        self.assertIsNone(content_length.mp4_minutes(self.reader(mp4_box(b"ftyp", b"isom") + mp4_box(b"mdat", bytes(50)))))


class Response(io.BytesIO):
    def __init__(self, data, content_type, url, status=200):
        super().__init__(data)
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        self.status, self.url = status, url

    def geturl(self):
        return self.url


class VideoPageLengthTests(unittest.TestCase):
    PAGE = "https://www.stortinget.no/videoarkiv/?meid=1"
    FILE = "https://cdn.example/assets/meeting_1080p.mp4"

    def fetch(self, html, file):
        def open_url(url, accept, headers=None):
            if url == self.PAGE:
                return Response(html.encode(), "text/html; charset=utf-8", url)
            start, end = map(int, headers["Range"].removeprefix("bytes=").split("-"))
            return Response(file[start:end + 1], "video/mp4", url, 206)
        with mock.patch.object(server.feeds, "open_url", side_effect=open_url):
            return fetch_post_metadata(self.PAGE)

    def test_a_page_with_an_mp4_but_no_length_gives_the_files_length(self):
        # as stortinget.no's video archive: an og:video file, and only a few words of text
        html = f'<meta name="og:video" content="{self.FILE}"><title>Storting</title><p>Opptak av stortingsmøte</p>'
        result = self.fetch(html, mp4_file(13800))
        self.assertAlmostEqual(result["estimated_minutes"], 230)
        self.assertEqual(result["media"], "video")

    def test_a_player_to_embed_is_not_read_and_the_text_still_counts(self):
        html = '<meta property="og:video" content="https://player.example/embed/1"><p>' + "word " * 1000 + "</p>"
        result = self.fetch(html, b"")
        self.assertEqual(result["estimated_minutes"], 5)
        self.assertIsNone(result["media"])

    def test_a_file_that_cant_be_read_leaves_the_length_empty(self):
        # not the time to read the page's text: a guess that would rank the post first
        for html in (f'<meta property="og:video" content="{self.FILE}"><p>' + "word " * 1000 + "</p>",
                     f'<video src="{self.FILE}"></video><p>Opptak av stortingsmøte</p>'):
            self.assertIsNone(self.fetch(html, b"")["estimated_minutes"])

class SummaryLengthMigrationTests(unittest.TestCase):
    def test_a_feeds_summary_length_is_dropped_once(self):
        posts = [{"url": "a", "estimated_minutes": 1}, {"url": "b", "estimated_minutes": 7},
                 {"url": "c", "youtube": "y", "estimated_minutes": 1}, {"url": "d", "audio": "d.mp3", "estimated_minutes": 1}]
        subs = {"https://nasa.example/feed": {"source": "feed", "items": posts},
                "https://site.example/": {"source": "page", "items": [{"url": "e", "estimated_minutes": 1}]}}
        with temporary_data_dir(), mock.patch.object(server, "subscriptions", subs):
            run_startup()
            with mock.patch.object(server, "save_json", wraps=server.save_json) as save:
                run_startup()
            self.assertFalse(any(call.args[0] == server.FEED_CACHE_FILE for call in save.call_args_list))
        self.assertEqual([p.get("estimated_minutes") for p in posts], [None, 7, 1, 1])
        self.assertEqual(subs["https://site.example/"]["items"][0]["estimated_minutes"], 1)
