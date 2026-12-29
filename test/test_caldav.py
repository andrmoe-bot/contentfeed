import unittest
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
import tempfile
from unittest.mock import patch
from xml.sax.saxutils import escape

from subscription_sources import caldav
import icalendar_parser


NOW = datetime(2026, 11, 16, 12, tzinfo=timezone.utc).timestamp()


def read_calendar(url, login=None):
    source = caldav.CalDAVSource({"CALDAV_FILE": Path("caldav.json")})
    with patch.object(caldav, "read_logins", return_value=({url: login} if login else {}, None)):
        return source.read(url, None, True)


def calendar_data(*components):
    return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + "\r\n".join(components)
            + "\r\nEND:VCALENDAR\r\n").encode()


def event(summary="Event", properties="DTSTART:20261117T120000Z\r\n"):
    return ("BEGIN:VEVENT\r\nUID:event-id\r\n" + properties
            + f"SUMMARY:{summary}\r\nEND:VEVENT")


def starts(properties, now=None):
    """The calendar_start of each instance of one event with these properties (DTSTART, RRULE…)."""
    data = calendar_data("BEGIN:VEVENT\r\nUID:e\r\n" + properties + "SUMMARY:E\r\nEND:VEVENT")
    with patch.object(icalendar_parser.clock_time, "time", return_value=NOW if now is None else now):
        return [it["calendar_start"] for it in icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/")]


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc).timestamp()


def todo(uid, summary, properties=""):
    return (f"BEGIN:VTODO\r\nUID:{uid}\r\nSUMMARY:{summary}\r\n" + properties
            + "END:VTODO")


class CalendarParserTests(unittest.TestCase):
    def test_unfolds_lines_and_unescapes_text(self):
        body = calendar_data("BEGIN:VEVENT\r\nUID:x\r\nDTSTART:20261117T120000Z\r\n"
                             "SUMMARY:Folded title \r\n continued\\, with\\nnewline\r\nEND:VEVENT")
        item = icalendar_parser.parse_calendar_items(body.decode(), "https://calendar.test/cal/")[0]
        self.assertEqual(item["title"], "Folded title continued, with\nnewline")

    def test_utc_all_day_named_and_floating_times(self):
        """Dates and floating times have no time zone, so they're in the server's local time."""
        self.assertEqual(starts("DTSTART:20261117T120000Z\r\n"), [NOW + 86400])
        self.assertEqual(starts("DTSTART;VALUE=DATE:20261117\r\n"), [datetime(2026, 11, 17).timestamp()])
        self.assertEqual(starts("DTSTART:20261117T120000\r\n"), [datetime(2026, 11, 17, 12).timestamp()])
        self.assertEqual(starts("DTSTART;TZID=America/New_York:20261117T120000\r\n"), [utc(2026, 11, 17, 17)])
        self.assertEqual(starts("DTSTART:not-a-date\r\n"), [None])

    def test_outlook_windows_time_zone_names(self):
        self.assertEqual(starts("DTSTART;TZID=W. Europe Standard Time:20261117T120000\r\n"), [utc(2026, 11, 17, 11)])

    def test_time_zone_defined_in_the_calendar(self):
        data = calendar_data(
            "BEGIN:VTIMEZONE\r\nTZID:Custom Plus Two\r\nBEGIN:STANDARD\r\nDTSTART:19700101T000000\r\n"
            "TZOFFSETFROM:+0200\r\nTZOFFSETTO:+0200\r\nEND:STANDARD\r\nEND:VTIMEZONE",
            event("Custom", "DTSTART;TZID=Custom Plus Two:20261117T120000\r\n"))
        item = icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/")[0]
        self.assertEqual(item["calendar_start"], utc(2026, 11, 17, 10))

    def test_duration_gives_the_end(self):
        data = calendar_data(event("Lunch", "DTSTART:20261117T110000Z\r\nDURATION:PT1H30M\r\n"),
                             todo("t", "Task", "DTSTART:20261117T080000Z\r\nDURATION:PT2H\r\n"))
        lunch, task = icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/")
        self.assertEqual(lunch["deadline"], utc(2026, 11, 17, 12, 30))
        self.assertEqual(task["deadline"], utc(2026, 11, 17, 10))

    def test_quoted_parameter_values_can_hold_colons(self):
        """Thunderbird puts an HTML copy of the description in a quoted data: URL parameter."""
        body = calendar_data("BEGIN:VEVENT\r\nUID:x\r\nDTSTART:20261117T120000Z\r\nSUMMARY:Middag\r\n"
                             'DESCRIPTION;ALTREP="data:text/html,Lag%20mat%3Cbr%3EPuss%20tenner":Lag mat\\nPuss tenner\r\n'
                             "END:VEVENT")
        item = icalendar_parser.parse_calendar_items(body.decode(), "https://calendar.test/cal/")[0]
        self.assertEqual(item["description"], "Lag mat\nPuss tenner")

    def test_item_urls_are_unchanged_for_floating_times(self):
        """Urls key what's been viewed and skipped, so an instance's id still reads floating times and
        dates as UTC, as before the library."""
        data = calendar_data(todo("t", "Task", "DUE;VALUE=DATE:20261120\r\n"),
                             event("Float", "DTSTART:20261117T120000\r\n"))
        task, event_item = icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/")
        self.assertTrue(task["url"].endswith(f"#item=t-{int(utc(2026, 11, 20))}"))
        self.assertTrue(event_item["url"].endswith(f"#item=event-id-{int(utc(2026, 11, 17, 12))}"))

    def test_calendar_reads_record_the_parser_version(self):
        url = "https://c.test/a.ics"
        headers = Message()
        headers["Content-Type"] = "text/calendar"
        with patch.object(caldav, "_request", return_value=(calendar_data(event()), url, headers)):
            result = read_calendar(url)
        self.assertEqual(result["parser"], icalendar_parser.PARSER_VERSION)

    def test_unreadable_resource_raises_a_parse_error(self):
        with self.assertRaises(icalendar_parser.ICalendarError):
            icalendar_parser.parse_calendar_items("BEGIN:VCALENDAR\r\nnonsense", "https://c.test/")

    def test_weekly_byday_keeps_dtstart_even_when_it_is_not_selected(self):
        # (With COUNT, recurring_ical_events counts such a start on top of COUNT rather than as its first.)
        self.assertEqual(starts("DTSTART:20261111T120000Z\r\nRRULE:FREQ=WEEKLY;BYDAY=MO,FR;UNTIL=20261117T000000Z\r\n",
                                now=utc(2026, 11, 10, 12)),  # a Wednesday
                         [utc(2026, 11, 11, 12), utc(2026, 11, 13, 12), utc(2026, 11, 16, 12)])

    def test_daily_byday_filters_nonworking_days_and_counts_instances(self):
        self.assertEqual(starts("DTSTART:20261116T120000Z\r\nRRULE:FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR;COUNT=7\r\n"),
                         [utc(2026, 11, d, 12) for d in (16, 17, 18, 19, 20, 23, 24)])

    def test_weekly_byday_count_and_daily_recurrence(self):
        self.assertEqual(starts("DTSTART:20261111T120000Z\r\nRRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR;COUNT=5\r\n"),
                         [utc(2026, 11, 16, 12), utc(2026, 11, 18, 12), utc(2026, 11, 20, 12)])
        self.assertEqual(starts("DTSTART:20261114T120000Z\r\nRRULE:FREQ=DAILY;COUNT=5\r\n"),
                         [NOW - 86400, NOW, NOW + 86400, NOW + 2 * 86400])

    def test_weekly_timezone_recurrence_keeps_local_time_across_dst(self):
        occurrences = starts("DTSTART;TZID=Europe/Oslo:20260322T090000\r\nRRULE:FREQ=WEEKLY;COUNT=4\r\n",
                             now=utc(2026, 3, 20, 12))
        self.assertEqual([datetime.fromtimestamp(t, timezone.utc).hour for t in occurrences], [8, 7, 7, 7])

    def test_events_tasks_statuses_and_deadlines(self):
        body = calendar_data(
            event("A\\, B", "DTSTART;VALUE=DATE:20261117\r\nDTEND;VALUE=DATE:20261118\r\n"),
            todo("due", "Task", "DUE:20261120T120000Z\r\n"),
            todo("none", "No deadline", "CREATED:20261115T120000Z\r\n"),
            todo("done", "Completed", "STATUS:COMPLETED\r\n"),
            todo("done-property", "Completed property", "COMPLETED:20261115T120000Z\r\n"),
            todo("cancelled", "Cancelled", "STATUS:CANCELLED\r\n"),
            "BEGIN:VEVENT\r\nUID:cancelled-event\r\nSTATUS:CANCELLED\r\nEND:VEVENT",
        )
        items = icalendar_parser.parse_calendar_items(body.decode(), "https://calendar.test/cal/")
        self.assertEqual([it["title"] for it in items], ["A, B", "Task", "No deadline"])
        self.assertIsNotNone(items[0]["deadline"])
        self.assertEqual(items[1]["calendar_kind"], "task")
        self.assertEqual(items[1]["deadline"], datetime(2026, 11, 20, 12, tzinfo=timezone.utc).timestamp())
        self.assertIsNone(items[2]["deadline"])

    def test_task_priority_is_1_to_9_and_0_or_junk_means_none(self):
        body = calendar_data(*(todo(f"t{i}", f"T{i}", prop) for i, prop in enumerate(
            ("PRIORITY:1\r\n", "PRIORITY:9\r\n", "PRIORITY:0\r\n", "PRIORITY:high\r\n", ""))))
        items = icalendar_parser.parse_calendar_items(body.decode(), "https://calendar.test/cal/")
        self.assertEqual([it["priority"] for it in items], [1, 9, None, None, None])

    def test_monthly_recurrence_and_exdate_have_distinct_instance_urls(self):
        start = datetime(2026, 10, 16, 12, tzinfo=timezone.utc)
        exdate = datetime(2026, 11, 16, 12, tzinfo=timezone.utc)
        data = calendar_data("BEGIN:VEVENT\r\nUID:monthly\r\nDTSTART:20261016T120000Z\r\n"
                             "RRULE:FREQ=MONTHLY;COUNT=4\r\n"
                             "EXDATE:20261116T120000Z\r\nSUMMARY:Monthly\r\nEND:VEVENT")
        with patch.object(icalendar_parser.clock_time, "time", return_value=NOW):
            items = icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/event.ics")
        starts = [it["calendar_start"] for it in items]
        self.assertEqual(starts, [datetime(2026, 12, 16, 12, tzinfo=timezone.utc).timestamp(),
                                  datetime(2027, 1, 16, 12, tzinfo=timezone.utc).timestamp()])
        self.assertNotIn(exdate.timestamp(), starts)
        self.assertEqual(len({it["url"] for it in items}), len(items))
        self.assertIn("item=monthly-", items[0]["url"])

    def test_monthly_recurrence_skips_invalid_day_of_month(self):
        data = calendar_data("BEGIN:VEVENT\r\nUID:month-end\r\nDTSTART:20260131T120000Z\r\n"
                             "RRULE:FREQ=MONTHLY;COUNT=4\r\nSUMMARY:Month end\r\nEND:VEVENT")
        now = datetime(2026, 2, 15, 12, tzinfo=timezone.utc).timestamp()
        with patch.object(icalendar_parser.clock_time, "time", return_value=now):
            items = icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/")
        self.assertEqual([it["calendar_start"] for it in items], [
            datetime(2026, 3, 31, 12, tzinfo=timezone.utc).timestamp(),
        ])

    def test_monthly_ordinal_weekdays(self):
        data = calendar_data(
            "BEGIN:VEVENT\r\nUID:first-monday\r\nDTSTART:20261102T120000Z\r\n"
            "RRULE:FREQ=MONTHLY;BYDAY=1MO;COUNT=4\r\nSUMMARY:First Monday\r\nEND:VEVENT",
            "BEGIN:VEVENT\r\nUID:last-friday\r\nDTSTART:20261030T120000Z\r\n"
            "RRULE:FREQ=MONTHLY;BYDAY=-1FR;COUNT=3\r\nSUMMARY:Last Friday\r\nEND:VEVENT",
        )
        with patch.object(icalendar_parser.clock_time, "time", return_value=NOW):
            items = icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/")
        by_title = {title: [it["calendar_start"] for it in items if it["title"] == title]
                    for title in ("First Monday", "Last Friday")}
        self.assertEqual(by_title["First Monday"], [
            datetime(2026, 12, 7, 12, tzinfo=timezone.utc).timestamp(),
            datetime(2027, 1, 4, 12, tzinfo=timezone.utc).timestamp(),
            datetime(2027, 2, 1, 12, tzinfo=timezone.utc).timestamp(),
        ])
        self.assertEqual(by_title["Last Friday"], [
            datetime(2026, 11, 27, 12, tzinfo=timezone.utc).timestamp(),
            datetime(2026, 12, 25, 12, tzinfo=timezone.utc).timestamp(),
        ])

    def test_yearly_leap_day_recurrence_does_not_shift_to_february_28(self):
        data = calendar_data("BEGIN:VEVENT\r\nUID:leap-day\r\nDTSTART:20240229T120000Z\r\n"
                             "RRULE:FREQ=YEARLY;COUNT=4\r\nSUMMARY:Leap day\r\nEND:VEVENT")
        now = datetime(2027, 1, 1, 12, tzinfo=timezone.utc).timestamp()
        with patch.object(icalendar_parser.clock_time, "time", return_value=now):
            items = icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/")
        self.assertEqual(items, [])

    def test_rdate_and_multivalue_exdate_expand_and_exclude_instances(self):
        data = calendar_data("BEGIN:VEVENT\r\nUID:rdate\r\nDTSTART:20261115T120000Z\r\n"
                             "RDATE:20261117T120000Z,20261118T120000Z,20261119T120000Z\r\n"
                             "EXDATE:20261118T120000Z,20261119T120000Z\r\nSUMMARY:Extra dates\r\nEND:VEVENT")
        with patch.object(icalendar_parser.clock_time, "time", return_value=NOW):
            items = icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/")
        self.assertEqual([it["calendar_start"] for it in items], [
            datetime(2026, 11, 15, 12, tzinfo=timezone.utc).timestamp(),
            datetime(2026, 11, 17, 12, tzinfo=timezone.utc).timestamp(),
        ])

    def test_recurrence_override_replaces_original_occurrence(self):
        data = calendar_data(
            "BEGIN:VEVENT\r\nUID:meeting\r\nDTSTART:20261116T120000Z\r\nRRULE:FREQ=WEEKLY;COUNT=3\r\n"
            "SUMMARY:Weekly\r\nEND:VEVENT",
            "BEGIN:VEVENT\r\nUID:meeting\r\nRECURRENCE-ID:20261123T120000Z\r\n"
            "DTSTART:20261123T140000Z\r\nSUMMARY:Rescheduled\r\nEND:VEVENT",
        )
        with patch.object(icalendar_parser.clock_time, "time", return_value=NOW):
            items = icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/")
        starts = {it["title"]: it["calendar_start"] for it in items}
        self.assertEqual(starts["Rescheduled"], datetime(2026, 11, 23, 14, tzinfo=timezone.utc).timestamp())
        self.assertEqual(sum(it["calendar_start"] == datetime(2026, 11, 23, 12, tzinfo=timezone.utc).timestamp()
                             for it in items), 0)

    def test_cancelled_recurrence_override_suppresses_the_master_instance(self):
        data = calendar_data(
            "BEGIN:VEVENT\r\nUID:meeting\r\nDTSTART:20261116T120000Z\r\nRRULE:FREQ=WEEKLY;COUNT=3\r\n"
            "SUMMARY:Weekly\r\nEND:VEVENT",
            "BEGIN:VEVENT\r\nUID:meeting\r\nRECURRENCE-ID:20261123T120000Z\r\n"
            "STATUS:CANCELLED\r\nEND:VEVENT",
        )
        with patch.object(icalendar_parser.clock_time, "time", return_value=NOW):
            items = icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/")
        self.assertEqual([it["calendar_start"] for it in items], [
            datetime(2026, 11, 16, 12, tzinfo=timezone.utc).timestamp(),
            datetime(2026, 11, 30, 12, tzinfo=timezone.utc).timestamp(),
        ])

    def test_edited_instance_is_dropped_once_its_series_no_longer_has_it(self):
        """Ending a series sooner, or excluding the date, leaves the edited instance stored in the
        resource; it must not stay behind as an event."""
        override = ("BEGIN:VEVENT\r\nUID:meeting\r\nRECURRENCE-ID:20261130T120000Z\r\n"
                    "DTSTART:20261130T140000Z\r\nSUMMARY:Rescheduled\r\nEND:VEVENT")
        for rule, kept in [("RRULE:FREQ=WEEKLY", True), ("RRULE:FREQ=WEEKLY;COUNT=4", True),
                           ("RRULE:FREQ=WEEKLY;UNTIL=20261124T000000Z", False),
                           ("RRULE:FREQ=WEEKLY;COUNT=2", False),
                           ("RRULE:FREQ=WEEKLY\r\nEXDATE:20261130T120000Z", False),
                           ("RRULE:FREQ=DAILY;INTERVAL=3", False)]:
            with self.subTest(rule=rule):
                data = calendar_data("BEGIN:VEVENT\r\nUID:meeting\r\nDTSTART:20261116T120000Z\r\n" + rule
                                     + "\r\nSUMMARY:Weekly\r\nEND:VEVENT", override)
                with patch.object(icalendar_parser.clock_time, "time", return_value=NOW):
                    items = icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/")
                self.assertEqual(any(it["title"] == "Rescheduled" for it in items), kept)
                self.assertFalse(any(it["calendar_start"] == datetime(2026, 11, 30, 12, tzinfo=timezone.utc).timestamp()
                                     for it in items))

    def test_edited_instance_of_a_local_time_series_is_kept(self):
        data = calendar_data(
            "BEGIN:VEVENT\r\nUID:gym\r\nDTSTART;TZID=Europe/Oslo:20261116T180000\r\nRRULE:FREQ=DAILY\r\n"
            "SUMMARY:Gym\r\nEND:VEVENT",
            "BEGIN:VEVENT\r\nUID:gym\r\nRECURRENCE-ID;TZID=Europe/Oslo:20261120T180000\r\n"
            "DTSTART;TZID=Europe/Oslo:20261120T190000\r\nSUMMARY:Gym later\r\nEND:VEVENT")
        with patch.object(icalendar_parser.clock_time, "time", return_value=NOW):
            items = icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/")
        self.assertIn("Gym later", [it["title"] for it in items])

    def test_recurring_tasks_shift_due_date_from_dtstart(self):
        data = calendar_data(todo("daily-task", "Daily task",
            "DTSTART:20261116T080000Z\r\nDUE:20261116T160000Z\r\nRRULE:FREQ=DAILY;COUNT=3\r\n"))
        with patch.object(icalendar_parser.clock_time, "time", return_value=NOW):
            items = icalendar_parser.parse_calendar_items(data.decode(), "https://calendar.test/cal/")
        self.assertEqual([it["deadline"] for it in items], [
            datetime(2026, 11, 16, 16, tzinfo=timezone.utc).timestamp(),
            datetime(2026, 11, 17, 16, tzinfo=timezone.utc).timestamp(),
            datetime(2026, 11, 18, 16, tzinfo=timezone.utc).timestamp(),
        ])

class CalendarFetchTests(unittest.TestCase):
    def test_shared_ics_is_fetched_directly(self):
        headers = Message()
        headers["Content-Type"] = "text/calendar"
        body = calendar_data(event())
        with patch.object(caldav, "_request", return_value=(body, "https://example.test/a.ics", headers)) as request:
            result = read_calendar("https://example.test/a.ics")
        self.assertEqual([it["title"] for it in result["events"]], ["Event"])
        self.assertEqual(result["items"], [])  # events aren't posts
        request.assert_called_once()

    def test_rejects_truncated_ics_files(self):
        headers = Message()
        headers["Content-Type"] = "text/calendar"
        with patch.object(caldav, "_request", return_value=(b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n", "https://example.test/a.ics", headers)):
            with self.assertRaises(caldav.CalDAVError):
                read_calendar("https://example.test/a.ics")

    def test_empty_calendar_is_a_valid_subscription(self):
        collection = "https://example.test/empty/"
        propfind = f'''<D:multistatus xmlns:D="{caldav.DAV}" xmlns:C="{caldav.CAL}">
          <D:response><D:propstat><D:prop><D:resourcetype><D:collection/><C:calendar/></D:resourcetype>
          </D:prop></D:propstat></D:response></D:multistatus>'''.encode()
        empty = f'<D:multistatus xmlns:D="{caldav.DAV}"/>'.encode()
        with patch.object(caldav, "_request", side_effect=[
                (propfind, collection, Message()), (empty, collection, Message()), (empty, collection, Message())]):
            result = read_calendar(collection)
        self.assertEqual(result["items"], [])
        self.assertEqual(result["events"], [])
        self.assertTrue(result["complete"])

    def test_caldav_uses_separate_event_and_task_reports(self):
        collection = "https://example.test/user/calendar/"
        propfind = f'''<D:multistatus xmlns:D="{caldav.DAV}" xmlns:C="{caldav.CAL}">
          <D:response><D:href>/user/calendar/</D:href><D:propstat><D:prop>
            <D:displayname>Work</D:displayname><D:sync-token>http://radicale.org/ns/sync/1</D:sync-token><D:resourcetype><D:collection/><C:calendar/></D:resourcetype>
          </D:prop></D:propstat></D:response></D:multistatus>'''.encode()
        event_text = calendar_data(event()).decode()
        task_text = calendar_data(todo("task", "Task", "DUE:20261118T120000Z\r\n")).decode()

        def report(data, href):
            return f'''<D:multistatus xmlns:D="{caldav.DAV}" xmlns:C="{caldav.CAL}">
              <D:response><D:href>{href}</D:href><D:propstat><D:prop>
                <C:calendar-data>{escape(data)}</C:calendar-data>
              </D:prop></D:propstat></D:response>
              <D:response><D:href>/user/calendar/broken.ics</D:href><D:propstat><D:prop>
                <C:calendar-data>BEGIN:VCALENDAR&#13;&#10;nonsense</C:calendar-data>
              </D:prop></D:propstat></D:response></D:multistatus>'''.encode()

        responses = [
            (propfind, collection, Message()),
            (report(event_text, "/user/calendar/event.ics"), collection, Message()),
            (report(task_text, "/user/calendar/task.ics"), collection, Message()),
        ]
        login = {"username": "reader", "password": "secret"}
        with patch.object(caldav, "_request", side_effect=responses) as request:
            result = read_calendar(collection, login)
        self.assertEqual(result["title"], "Work")
        self.assertEqual(result["version"], "http://radicale.org/ns/sync/1")
        self.assertEqual([it["calendar_kind"] for it in result["items"]], ["task"])
        self.assertEqual([it["calendar_kind"] for it in result["events"]], ["event"])
        self.assertEqual([call.args[1] for call in request.call_args_list], ["PROPFIND", "REPORT", "REPORT"])
        self.assertIn(b'name="VEVENT"', request.call_args_list[1].args[2])
        self.assertIn(b'name="VTODO"', request.call_args_list[2].args[2])
        self.assertTrue(all(call.args[4] == "Basic cmVhZGVyOnNlY3JldA==" for call in request.call_args_list))

    def test_auth_comes_from_login_and_credentials_in_url_are_rejected(self):
        clean, auth = caldav._url_and_auth("https://example.test/cal/", {"username": "alice", "password": "p@ss"})
        self.assertEqual(clean, "https://example.test/cal/")
        self.assertEqual(auth, "Basic YWxpY2U6cEBzcw==")
        ipv6, _ = caldav._url_and_auth("https://[::1]:5232/calendar/")
        self.assertEqual(ipv6, "https://[::1]:5232/calendar/")
        with self.assertRaises(caldav.CredentialsInURL):
            caldav._url_and_auth("https://alice:secret@example.test/calendar/")
        with self.assertRaises(caldav.CalDAVError):
            caldav._url_and_auth("https://example.test:bad/calendar/")

    def test_calendar_credentials_are_scoped_to_exact_collection_and_stay_in_server_file(self):
        url = "https://calendar.example/work/"
        login = {"username": "reader", "password": "secret"}
        self.assertEqual(caldav.login_for("HTTPS://CALENDAR.EXAMPLE/work/", {url: login}), login)
        self.assertIsNone(caldav.login_for("https://calendar.example/other/", {url: login}))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "caldav.json"
            path.write_text('{"https://calendar.example/work/": {"username": "reader", "password": "secret"}}')
            path.chmod(0o600)
            logins, problem = caldav.read_logins(path)
        self.assertIsNone(problem)
        self.assertEqual(caldav.login_for(url, logins), login)

    def test_parent_credentials_apply_to_child_calendars_but_not_sibling_paths(self):
        parent = "http://calendar.example/andreas/"
        login = {"username": "reader", "password": "secret"}
        logins = {parent: login}
        self.assertEqual(caldav.login_for(parent + "work/", logins), login)
        self.assertEqual(caldav.login_for("http://calendar.example/andreas", logins), login)
        self.assertIsNone(caldav.login_for("http://calendar.example/andreas2/work/", logins))
        self.assertIsNone(caldav.login_for("http://calendar.example/andreas/%2e%2e/private/", logins))
        self.assertIsNone(caldav.login_for("https://calendar.example/andreas/work/", logins))

    def test_calendar_credentials_file_must_be_private(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "caldav.json"
            path.write_text("{}")
            path.chmod(0o644)
            logins, problem = caldav.read_logins(path)
        if caldav.os.name == "posix":
            self.assertEqual(logins, {})
            self.assertIn("mode to 600", problem)

    def test_authenticated_redirects_cannot_cross_origins_or_downgrade_to_http(self):
        handler = caldav._SameOriginRedirect()
        request = caldav.urllib.request.Request("https://calendar.example/a", headers={"Authorization": "Basic secret"})
        same_origin = handler.redirect_request(request, None, 302, "Found", Message(), "https://calendar.example/b")
        self.assertEqual(same_origin.get_header("Authorization"), "Basic secret")
        self.assertIsNone(handler.redirect_request(request, None, 302, "Found", Message(), "https://other.example/b"))
        self.assertIsNone(handler.redirect_request(request, None, 302, "Found", Message(), "http://calendar.example/b"))

    def test_caldav_transport_rejects_write_methods(self):
        with self.assertRaisesRegex(caldav.CalDAVError, "read-only"):
            caldav._request("https://calendar.example/work/", "PUT")

    def test_rejects_non_calendar_collection_and_invalid_addresses(self):
        propfind = f'''<D:multistatus xmlns:D="{caldav.DAV}"><D:response><D:propstat>
        <D:prop><D:resourcetype><D:collection/></D:resourcetype></D:prop></D:propstat></D:response></D:multistatus>'''.encode()
        with patch.object(caldav, "_request", return_value=(propfind, "https://example.test/feed", Message())):
            with self.assertRaises(caldav.CalDAVError):
                read_calendar("https://example.test/feed")
        with self.assertRaises(caldav.CalDAVError):
            read_calendar("file:///tmp/calendar.ics")
