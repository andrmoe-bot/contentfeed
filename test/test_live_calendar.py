import contextlib
import time
import unittest
from xml.etree import ElementTree as ET
from email.message import Message
from unittest.mock import patch

from subscription_sources import caldav
import ranking
import server
from .support import mock_page_jobs, temporary_data_dir

CAL = "https://radicale.example/me/home/"


class CalendarVersionTests(unittest.TestCase):
    def response(self, props):
        return (f'<D:multistatus xmlns:D="DAV:" xmlns:CS="{caldav.CS}"><D:response><D:propstat><D:prop>{props}'
                '</D:prop></D:propstat></D:response></D:multistatus>').encode(), CAL, Message()

    def test_version_is_the_sync_token_or_else_the_ctag(self):
        for props, expected in [("<D:sync-token>http://radicale.org/ns/sync/abc</D:sync-token><CS:getctag>\"1\"</CS:getctag>",
                                 "http://radicale.org/ns/sync/abc"),
                                ("<CS:getctag>\"42\"</CS:getctag>", "\"42\""), ("", None)]:
            saved = {CAL: {"version": expected, "fetched": time.time()}}
            with self.subTest(props=props), patch.object(caldav, "_request", return_value=self.response(props)) as request, \
                    patch.object(server, "subscriptions", saved), patch.object(server, "calendar_checks", {}), \
                    patch.object(caldav, "read_logins", return_value=({}, None)), patch.object(server, "run_now") as refresh:
                server.check_calendar(CAL)
            refresh.assert_not_called()
            self.assertEqual(request.call_args.args[1], "PROPFIND")
            self.assertEqual(request.call_args.kwargs, {"timeout": caldav.CHECK_TIMEOUT, "paced": False})


class LiveCalendarTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(temporary_data_dir())
        for name in ("subscriptions", "cache", "viewed", "colors", "ranked_cache",
                     "calendar_checks"):
            self.stack.enter_context(patch.object(server, name, {}))
        self.stack.enter_context(patch.object(server, "pending", set()))
        self.stack.enter_context(patch.object(server, "state_version", 0))
        self.stack.enter_context(patch.object(ranking, "TERMS", dict(ranking.DEFAULT_TERMS, event_lead_minutes=30)))
        # Meeting, on during busy events, and Normal, on otherwise, both with the settings ranking.TERMS.
        self.stack.enter_context(patch.object(server, "modes", [
            {"name": "Meeting", "when": dict.fromkeys(server.SITUATIONS, False) | {"busy": True}, "terms": ranking.TERMS},
            {"name": "Normal", "when": dict.fromkeys(server.SITUATIONS, True) | {"busy": False}, "terms": ranking.TERMS}]))
        self.stack.enter_context(mock_page_jobs())
        self.stack.enter_context(patch.object(server, "schedule_subscription", return_value=None))
        self.stack.enter_context(patch.object(server.caldav, "read_logins", return_value=({}, None)))
        server.FEEDS_FILE.write_text(CAL + "\n")
        self.version = "v1"
        self.events = [self.dinner(10)]
        server.subscriptions[CAL] = {"title": "Home", "source": "caldav", "version": "v1", "items": [],
                                     "events": list(self.events), "fetched": time.time()}
        self.reads = 0
        self.stack.enter_context(patch.object(server.caldav, "_propfind", side_effect=self.properties))
        self.stack.enter_context(patch.object(server.caldav, "fetch", side_effect=self.read))

    def dinner(self, minutes, url="#dinner"):
        start = time.time() + minutes * 60
        return {"url": CAL + url, "title": "Dinner", "published": start, "calendar_kind": "event",
                "calendar_start": start, "deadline": start + 3600}

    def current(self):
        if isinstance(self.version, Exception):
            raise self.version
        return self.version

    def properties(self, *args, **kwargs):
        root = ET.Element(f"{{{caldav.DAV}}}multistatus")
        version = self.current()
        if version is not None:
            ET.SubElement(root, f"{{{caldav.DAV}}}sync-token").text = version
        return root

    def read(self, url, login=None):
        self.reads += 1
        return {"title": "Home", "site": CAL, "icon": None, "complete": True, "items": [],
                "events": list(self.events), "version": self.current()}

    def age_checks(self, seconds):
        for state in server.calendar_checks.values():
            state["checked"] -= seconds

    def meeting(self, result):
        """Whether the dinner has turned Meeting on: within its lead time, or taking place."""
        return result["mode"]["name"] == "Meeting"

    def test_unchanged_calendar_is_not_read_again(self):
        self.assertTrue(self.meeting(server.feed("score")))
        self.assertEqual(self.reads, 0)

    def test_a_change_reaches_the_next_feed_request(self):
        self.assertTrue(self.meeting(server.feed("score")))
        self.version, self.events = "v2", [self.dinner(120)]  # dinner moved two hours later
        self.age_checks(server.CALENDAR_CHECK_GAP)
        result = server.feed("score")
        self.assertEqual(self.reads, 1)
        self.assertFalse(self.meeting(result))
        self.assertEqual(server.subscriptions[CAL]["version"], "v2")
        self.version, self.events = "v3", []  # deleted
        self.age_checks(server.CALENDAR_CHECK_GAP)
        self.assertIsNone(server.feed("score")["mode"]["until"])

    def test_the_mode_names_the_event_that_turned_it_on(self):
        # Dinner starts in ten minutes: within its lead time, so Meeting is on until it ends.
        result = server.feed("score")
        self.assertEqual((result["mode"]["name"], result["mode"]["event"]), ("Meeting", "Dinner"))
        self.assertAlmostEqual(result["mode"]["until"], self.events[0]["deadline"], places=3)

    def test_calendars_read_with_an_older_parser_are_read_again(self):
        server.subscriptions["https://example.com/feed"] = {"title": "Feed", "source": "feed", "items": []}
        current = "https://radicale.example/me/work/"
        server.subscriptions[current] = {"title": "Work", "source": "caldav", "items": [], "events": [],
                                         "parser": server.icalendar_parser.PARSER_VERSION}
        self.assertEqual(server.reread_outdated_calendars(), 1)  # CAL was read before parser versions
        server.schedule_subscription.assert_called_once_with(CAL, force=True)

    def test_requests_within_the_gap_reuse_the_check(self):
        with patch.object(server.caldav, "_propfind", side_effect=self.properties) as version:
            server.feed("score")
            server.feed("score")
        self.assertEqual(version.call_count, 1)

    def test_unreachable_calendar_keeps_its_events_and_says_so(self):
        self.version = caldav.CalDAVError("couldn't fetch calendar: timed out")
        result = server.feed("score")
        self.assertTrue(self.meeting(result))  # the events from the last read are still in use
        self.assertEqual([c["title"] for c in result["calendars_unreachable"]], ["Home"])
        with patch.object(server.caldav, "_propfind", side_effect=AssertionError("checked too soon")):
            self.age_checks(server.CALENDAR_CHECK_GAP)
            server.feed("score")  # waits CALENDAR_RETRY before trying again
        self.version, self.events = "v2", []
        self.age_checks(server.CALENDAR_RETRY)
        result = server.feed("score")
        self.assertEqual(result["calendars_unreachable"], [])
        self.assertFalse(self.meeting(result))

    def test_calendar_without_a_version_is_read_again_after_a_minute(self):
        self.version = None
        server.subscriptions[CAL]["version"] = None
        server.feed("score")
        self.assertEqual(self.reads, 0)
        server.subscriptions[CAL]["fetched"] -= server.CALENDAR_UNVERSIONED
        self.age_checks(server.CALENDAR_CHECK_GAP)
        server.feed("score")
        self.assertEqual(self.reads, 1)

    def test_shared_ics_links_are_left_to_the_timer(self):
        del server.subscriptions[CAL]["version"]  # an .ics read reports no version field
        with patch.object(server.caldav, "_propfind", side_effect=AssertionError("not a collection")):
            server.feed("score")
