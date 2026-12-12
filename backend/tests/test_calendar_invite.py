import asyncio
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from lumen import calendar_invite as ci
from lumen import office, tools


class CalendarInvite(unittest.TestCase):
    def test_parse_when(self):
        self.assertEqual(ci.parse_when("2026-12-15 10:30"), (datetime(2026, 12, 15, 10, 30), False))
        self.assertEqual(ci.parse_when("15/12/2026 alle 9:05"), (datetime(2026, 12, 15, 9, 5), False))
        self.assertEqual(ci.parse_when("2026-12-15T10:30:00"), (datetime(2026, 12, 15, 10, 30), False))
        self.assertEqual(ci.parse_when("15/12/2026"), (date(2026, 12, 15), True))
        with self.assertRaises(ci.InviteError):
            ci.parse_when("domani")

    def test_build_meeting(self):
        data = ci.build_ics([{
            "title": "Riunione budget, Q1", "start": "2026-12-15 10:30", "duration_minutes": 45,
            "location": "Sala Verdi", "description": "Ordine del giorno:\n1. Budget; 2. Varie",
            "attendees": ["Anna Neri <anna@example.com>", "luca@example.com"], "url": "https://meet.example.com/x",
            "repeat": "settimanale", "count": 4}]).decode()
        self.assertTrue(data.startswith("BEGIN:VCALENDAR\r\n"))
        self.assertIn("DTSTART;TZID=Europe/Rome:20261215T103000", data)
        self.assertIn("DTEND;TZID=Europe/Rome:20261215T111500", data)
        self.assertIn("SUMMARY:Riunione budget\\, Q1", data)
        self.assertIn("ATTENDEE;CN=Anna Neri;ROLE=REQ-PARTICIPANT", data)
        self.assertIn("RRULE:FREQ=WEEKLY;COUNT=4", data)
        self.assertIn("TRIGGER:-PT15M", data)
        self.assertTrue(all(len(line.encode()) <= 75 for line in data.split("\r\n")))
        event = ci.read_events(data)[0]
        self.assertEqual(event["DESCRIPTION"][0],
                         "Ordine del giorno:\n1. Budget; 2. Varie\n\nCollegamento: https://meet.example.com/x")
        self.assertEqual(event["attendees"], ["Anna Neri <anna@example.com>", "luca@example.com"])

    def test_all_day_and_errors(self):
        data = ci.build_ics([{"title": "Ferie", "start": "2026-08-10", "end": "2026-08-14"}]).decode()
        self.assertIn("DTSTART;VALUE=DATE:20260810", data)
        self.assertIn("DTEND;VALUE=DATE:20260815", data)
        self.assertIn("TRANSP:TRANSPARENT", data)
        self.assertNotIn("VALARM", data)
        for bad, message in (({"title": "x", "start": "2026-01-02 10:00", "end": "2026-01-02 09:00"}, "dopo"),
                             ({"start": "2026-01-02"}, "titolo"),
                             ({"title": "x", "start": "2026-01-02", "attendees": ["nonvalido"]}, "non valido"),
                             ({"title": "x", "start": "2026-01-02", "repeat": "ogni tanto"}, "repeat")):
            with self.assertRaisesRegex(ci.InviteError, message):
                ci.build_ics([bad])


class CalendarTool(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctx = tools.Ctx("chat-ics", {"id": "progetto-ics", "folder": str(self.root)})

    def test_tool_preview_and_summary(self):
        result = asyncio.run(tools.execute("create_calendar_event", {
            "title": "Revisione contratto", "start": "2026-12-16 15:00", "end": "2026-12-16 16:30",
            "attendees": "a@example.com, b@example.com", "location": "Teams"}, self.ctx))
        self.assertEqual(result.artifacts[0]["path"], "inviti/Revisione contratto.ics")
        self.assertIn("«Revisione contratto», 16/12/2026 15:00", result.text)
        self.assertIn("Outlook", result.text)
        page = office.preview_html(self.root / "inviti" / "Revisione contratto.ics")
        self.assertIn("16/12/2026 15:00 – 16:30", page)
        self.assertIn("a@example.com, b@example.com", page)
        again = asyncio.run(tools.execute("create_calendar_event", {"events": [
            {"title": "Revisione contratto", "start": "2026-12-17"}, {"title": "Firma", "start": "2026-12-18 9:00"}]},
            self.ctx))
        self.assertEqual(again.artifacts[0]["path"], "inviti/Revisione contratto (2).ics")
        self.assertIn("2 eventi", again.text)
        with self.assertRaisesRegex(ValueError, "Data non riconosciuta"):
            asyncio.run(tools.execute("create_calendar_event", {"title": "x", "start": "presto"}, self.ctx))
        self.assertIn(".ics", office.PREVIEW_EXT)

    def test_file_slug(self):
        self.assertEqual(tools._file_slug("Riunione di avanzamento progetto Alfa – martedì 15 dicembre, ore 10:30 (Teams)", "x"),
                         "Riunione di avanzamento progetto Alfa martedì 15 dicembre")
        self.assertEqual(tools._file_slug("???", "bozza"), "bozza")


if __name__ == "__main__":
    unittest.main()
