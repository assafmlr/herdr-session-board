"""Server logic, with GitHub, Jira and the transcripts replaced by fakes. Nothing here leaves the machine."""
import io
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

sys.dont_write_bytecode = True
os.environ["SESSION_MANAGER_CONFIG"] = "/nonexistent/config.json"  # defaults only, never the user's settings
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "herdr-orchestrator", "ui"))
import server  # noqa: E402  (puts scripts/ on the path)
import calfile  # noqa: E402
import calrefresh  # noqa: E402

SID = "00000000-0000-0000-0000-00000000000%d"


class Clashes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.realpath(tmp.name)
        for repo in ("a", "b"):
            os.makedirs(os.path.join(self.dir, repo, ".git"))
        os.makedirs(os.path.join(self.dir, "projects", "p"))
        self.now = time.time()
        server._edits.clear()
        patch = mock.patch.object(server, "TRANSCRIPTS", os.path.join(self.dir, "projects"))
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, n, tool, inp, ago=60, tail="\n"):
        at = datetime.fromtimestamp(self.now - ago, timezone.utc).isoformat().replace("+00:00", "Z")
        entry = {"type": "assistant", "timestamp": at, "cwd": self.dir,
                 "message": {"content": [{"type": "tool_use", "name": tool, "input": inp}]}}
        with open(os.path.join(self.dir, "projects", "p", SID % n + ".jsonl"), "a") as f:
            f.write(json.dumps(entry) + tail)

    def clashes(self):
        rows = [{"session_id": SID % n, "name": f"s{n}"} for n in (1, 2)]
        server.mark_clashes(rows, self.now)
        return [[(c["folder"], c["with"]) for c in r["clash"]] for r in rows]

    def test_same_checkout(self):
        self.write(1, "Edit", {"file_path": f"{self.dir}/a/x.py"})
        self.write(2, "Bash", {"command": f"cd {self.dir}/a && sed -i '' s/x/y/ x.py"})
        self.assertEqual(self.clashes(), [[("a", ["s2"])], [("a", ["s1"])]])

    def test_python_open_for_writing(self):
        self.write(1, "Write", {"file_path": f"{self.dir}/a/x.py"})
        self.write(2, "Bash", {"command": f"cd {self.dir}/a; python3 -c 'open(p,\"w\").write(t)'"})
        self.assertEqual(self.clashes()[0], [("a", ["s2"])])

    def test_no_clash(self):
        self.write(1, "Edit", {"file_path": f"{self.dir}/a/x.py"})
        self.write(2, "Edit", {"file_path": f"{self.dir}/b/x.py"})             # another checkout
        self.write(2, "Read", {"file_path": f"{self.dir}/a/x.py"})             # only reads
        self.write(2, "Bash", {"command": f"cd {self.dir}/a && grep x x.py"})  # only reads
        self.write(2, "Edit", {"file_path": f"{self.dir}/a/x.py"}, ago=3 * 3600)  # long ago
        self.assertEqual(self.clashes(), [[], []])

    def test_reads_what_is_added_later(self):
        self.write(1, "Edit", {"file_path": f"{self.dir}/a/x.py"})
        self.write(2, "Edit", {"file_path": f"{self.dir}/a/x.py"}, tail="")  # half-written line
        self.assertEqual(self.clashes(), [[], []])
        with open(os.path.join(self.dir, "projects", "p", SID % 2 + ".jsonl"), "a") as f:
            f.write("\n")
        self.assertEqual(self.clashes(), [[("a", ["s2"])], [("a", ["s1"])]])


class Reviews(unittest.TestCase):
    def test_order_and_who_was_asked(self):
        def pr(n, author, *asked):
            return {"number": n, "author": {"login": author}, "reviewRequests": {"nodes": [{"requestedReviewer": a} for a in asked]}}
        team = {"name": "team-x"}
        out, total = server.review_requests({"viewer": {"login": "me"}, "reviews": {"issueCount": 40, "nodes": [
            pr(1, "renovate", team), pr(2, "ann", team), pr(3, "bob", {"login": "me"}, team), pr(4, "cat", {"login": "dan"})]}})
        self.assertEqual([(p["number"], p["me"]) for p in out], [(3, True), (2, False), (4, False), (1, False)])
        self.assertEqual((out[1]["teams"], total), (["team-x"], 40))
        self.assertEqual(server.review_requests({}), ([], 0))


class Assign(unittest.TestCase):
    def setUp(self):
        server._jira_boards.clear()
        server._jira_boards["1"] = (time.time(), {"unassigned": [{"key": "AB-1"}]})
        self.calls, self.assignee = [], None

        def call(method, path, body=None):
            self.calls.append((method, path, body))
            if path == "/myself":
                return 200, {"accountId": "acc"}, ""
            return (204, None, "") if method == "PUT" else (200, {"fields": {"assignee": self.assignee}}, "")
        for name, fake in (("jira_call", call), ("jira_mine", lambda force=False: None), ("JIRA_ACCOUNT", "")):
            p = mock.patch.object(server, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]

    def test_assigns_to_me(self):
        self.assertTrue(server.act_jira_assign({"key": "AB-1"})["ok"])
        self.assertEqual(self.writes(), [("PUT", "/issue/AB-1/assignee", {"accountId": "acc"})])

    def test_never_takes_it_from_someone(self):
        self.assignee = {"displayName": "Ann"}
        with self.assertRaises(server.ApiError) as e:
            server.act_jira_assign({"key": "AB-1"})
        self.assertIn("Ann", e.exception.message)
        self.assertEqual(self.writes(), [])

    def test_only_listed_tickets(self):
        for key in ("AB-2", "nope", None, "AB-1/../x"):
            with self.assertRaises(server.ApiError):
                server.act_jira_assign({"key": key})
        self.assertEqual(self.calls, [])


def ics_feed(*events):
    return "\r\n".join(["BEGIN:VCALENDAR", "X-WR-TIMEZONE:Asia/Jerusalem"] + [f"BEGIN:VEVENT\r\n{e}\r\nEND:VEVENT" for e in events] + ["END:VCALENDAR"])


class Calendar(unittest.TestCase):
    TZ = ZoneInfo("Asia/Jerusalem")
    WEEKLY = "UID:a@google.com\r\nSUMMARY:Standup\r\nDTSTART;TZID=Asia/Jerusalem:20260105T100000\r\nDTEND;TZID=Asia/Jerusalem:20260105T101500\r\n"

    def list(self, *events, first=(2026, 3, 23), days=7, me="me@x.com"):
        lo = datetime(*first, tzinfo=self.TZ)
        found, skipped = server.ics.events_between(ics_feed(*events), lo.timestamp(), lo.timestamp() + days * 86400, self.TZ, me)
        self.assertEqual(skipped, 0)
        return found

    def starts(self, *events, **more):
        return [datetime.fromtimestamp(e["start"], self.TZ).strftime("%m-%d %H:%M") for e in self.list(*events, **more)]

    def rule(self, rule, start="20260105T100000", **more):
        return self.starts(f"UID:r\r\nDTSTART;TZID=Asia/Jerusalem:{start}\r\nRRULE:{rule}", **more)

    def test_weekly_keeps_its_hour_over_summer_time(self):  # the clock changes on 27 March 2026
        self.assertEqual(self.starts(self.WEEKLY + "RRULE:FREQ=WEEKLY;BYDAY=SU,TH"), ["03-26 10:00", "03-29 10:00"])

    def test_changed_removed_and_cancelled_occurrences(self):
        self.assertEqual(self.starts(
            self.WEEKLY + "RRULE:FREQ=DAILY;UNTIL=20260327T065959Z\r\nEXDATE;TZID=Asia/Jerusalem:20260323T100000",
            "UID:a@google.com\r\nRECURRENCE-ID;TZID=Asia/Jerusalem:20260324T100000\r\nDTSTART:20260324T130000Z\r\nDTEND:20260324T133000Z",
            "UID:a@google.com\r\nSTATUS:CANCELLED\r\nRECURRENCE-ID:20260325T080000Z\r\nDTSTART:20260325T080000Z"), ["03-24 15:00", "03-26 10:00"])

    def test_rules(self):
        for rule, more, want in [
            ("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE", {}, []), ("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE", {"first": (2026, 3, 30)}, ["03-30 10:00", "04-01 10:00"]),
            ("FREQ=DAILY;COUNT=79", {}, ["03-23 10:00", "03-24 10:00"]), ("FREQ=DAILY;INTERVAL=5", {}, ["03-26 10:00"]),
            ("FREQ=MONTHLY;BYDAY=-1TH", {}, ["03-26 10:00"]), ("FREQ=MONTHLY;BYDAY=4MO", {}, ["03-23 10:00"]),
            ("FREQ=MONTHLY;BYMONTHDAY=-5", {}, ["03-27 10:00"]), ("FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1", {"days": 10}, ["03-31 10:00"]),
            ("FREQ=MONTHLY", {"start": "20260131T100000", "first": (2026, 2, 20), "days": 40}, ["03-31 10:00"]),
            ("FREQ=YEARLY", {"start": "20200325T100000"}, ["03-25 10:00"]), ("FREQ=YEARLY;UNTIL=20250101", {"start": "20200325T100000"}, []),
        ]:
            with self.subTest(rule):
                self.assertEqual(self.rule(rule, **more), want)

    def test_all_day_and_already_running(self):
        got = self.list("UID:d\r\nSUMMARY:Off\r\nDTSTART;VALUE=DATE:20260322\r\nDTEND;VALUE=DATE:20260324",
                        "UID:e\r\nDTSTART;VALUE=DATE:20260322\r\nDTEND;VALUE=DATE:20260323",
                        "UID:s\r\nSUMMARY:Shift\r\nDTSTART:20260315T080000Z\r\nDTEND:20260323T080000Z")
        self.assertEqual([(e["title"], e["all_day"]) for e in got], [("Shift", False), ("Off", True)])

    def test_details(self):
        e, = self.list("UID:a@google.com\r\nSUMMARY:Plan\\, part 1\r\nDTSTART;TZID=Israel Standard Time:20260323T100000\r\nDURATION:PT1H30M\r\n"
                       'ATTENDEE;CN="Me: x";PARTSTAT=DECLINED:mailto:Me@x.com\r\nDESCRIPTION:Join https://acme.zoom.us/j/1?pwd=a\r\n b\\nBye\r\n'
                       "BEGIN:VALARM\r\nDESCRIPTION:alarm\r\nEND:VALARM")
        self.assertEqual((e["title"], e["end"] - e["start"], e["answer"], e["call"]), ("Plan, part 1", 5400, "declined", "https://acme.zoom.us/j/1?pwd=ab"))
        self.assertEqual(e["url"], "https://calendar.google.com/calendar/event?eid=YSBtZUB4LmNvbQ")

    def test_broken_event_is_counted(self):
        self.assertEqual(server.ics.events_between(ics_feed("UID:x\r\nDTSTART:soon"), 0, 1, self.TZ), ([], 1))


class CalendarFeed(unittest.TestCase):
    URL = "https://calendar.google.com/calendar/ical/me%40x.com/private-abc123/basic.ics"

    def setUp(self):
        self.secret, self.answer, self.reads, self.accounts = self.URL + "\n", ics_feed(), 0, []

        def urlopen(url, timeout):
            self.reads += 1
            if isinstance(self.answer, Exception):
                raise self.answer
            return io.BytesIO(self.answer.encode())

        def run(argv, **k):
            self.accounts.append(argv[argv.index("-a") + 1])
            return mock.Mock(returncode=0 if self.secret else 44, stdout=self.secret)
        for p in (mock.patch.object(server, "CAL_ON", True), mock.patch.object(server, "run", run), mock.patch("urllib.request.urlopen", urlopen),
                  mock.patch.dict(server._cal, {"at": 0.0, "tried": 0.0, "feeds": [], "day": None, "events": [], "error": "", "code": ""})):
            p.start()
            self.addCleanup(p.stop)

    def test_reads_then_keeps(self):
        soon = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.answer = ics_feed(f"UID:a\r\nSUMMARY:Hi\r\nDTSTART:{soon}")
        self.assertEqual([e["title"] for e in server.my_calendar()["events"]], ["Hi"])
        server.my_calendar()
        self.assertEqual(self.reads, 1)
        self.answer = OSError("no network")
        after = server.my_calendar(force=True)
        self.assertEqual((len(after["events"]), after["code"]), (1, "calendar"))

    def test_several_calendars(self):
        soon = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.answer = ics_feed(f"UID:a\r\nSUMMARY:In both\r\nDTSTART:{soon}")
        with mock.patch.dict(server.CONFIG["calendar"], {"calendars": [{"id": "primary", "name": "Me"}, {"id": "t@x", "name": "Team"}]}):
            r = server.my_calendar()
            self.assertEqual((self.accounts, [(e["title"], e["mine"]) for e in r["events"]]), (["ical", "t@x"], [("In both", True)]))
            self.secret = ""
            self.assertTrue(server.my_calendar(force=True)["error"].startswith("Me: "))

    def test_the_address_never_gets_out(self):
        for e in (OSError(self.URL), urllib.error.URLError(self.URL), urllib.error.HTTPError(self.URL, 404, self.URL, {}, None), ValueError(self.URL)):
            self.answer = e
            self.assertNotIn("private-", json.dumps(server.my_calendar(force=True)))

    def test_only_googles_secret_address(self):
        for bad in ("", "http://calendar.google.com/calendar/ical/a/private-b/basic.ics", "https://evil.com/calendar/ical/a/private-b/basic.ics", "hunter2"):
            self.secret = bad
            r = server.my_calendar(force=True)
            self.assertEqual((r["code"], self.reads, "hunter2" in r["error"]), ("calendar_setup", 0, False))


class CalendarFile(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file, self.raw = os.path.join(tmp.name, "calendar.json"), os.path.join(tmp.name, "raw.json")
        for p in (mock.patch.object(server, "CAL_ON", True), mock.patch.object(server, "CAL_FILE", self.file),
                  mock.patch.dict(calfile.CONFIG["calendar"], {"file": self.file})):
            p.start()
            self.addCleanup(p.stop)

    def write(self, *events, until_days=20, **more):
        with open(self.raw, "w") as f:
            json.dump({"timeZone": "Asia/Jerusalem", "events": events, **more}, f)
        until = (datetime.now() + timedelta(days=until_days)).strftime("%Y-%m-%d")
        with mock.patch.object(sys, "argv", ["calfile.py", self.raw, "--until", until]), mock.patch("sys.stdout", io.StringIO()):
            calfile.main()

    def event(self, title, days, **more):
        at = datetime.now().astimezone() + timedelta(days=days)
        return {"summary": title, "start": {"dateTime": at.isoformat()}, "end": {"dateTime": (at + timedelta(hours=1)).isoformat()}, **more}

    def test_what_the_view_gets(self):
        day = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
        next_day = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d")
        self.write(self.event("Soon", 0, htmlLink="https://www.google.com/calendar/event?eid=x", description='<a href="https://acme.zoom.us/j/1?a=1&amp;b=2">',
                              attendees=[{"responseStatus": "accepted"}, {"self": True, "responseStatus": "needsAction"}]),
                   self.event("Bad link", 0, htmlLink="javascript:alert(1)"), self.event("Gone", 0, status="cancelled"), self.event("Past", -3), self.event("Later", 15),
                   {"summary": "Off", "start": {"date": day}, "end": {"date": next_day}})
        r = server.my_calendar()
        self.assertEqual((r["error"], [e["title"] for e in r["events"]]), ("", ["Soon", "Bad link", "Off"]))
        soon, bad, off = r["events"]
        self.assertEqual((soon["call"], soon["answer"], bool(soon["url"]), bad["url"], off["all_day"]), ("https://acme.zoom.us/j/1?a=1&b=2", "needs-action", True, "", True))
        self.assertEqual(os.stat(self.file).st_mode & 0o077, 0)

    def test_several_calendars(self):
        until, both = datetime.now() + timedelta(days=20), self.event("Both", 0, id="b")
        mine, team = {"timeZone": "x", "events": [both]}, {"timeZone": "x", "events": [both, self.event("Theirs", 0, id="t")]}
        with mock.patch.dict(calfile.CONFIG["calendar"], {"calendars": [{"id": "primary"}, {"id": "t@x", "name": "Team"}]}):
            calfile.save([mine, team], until)
            self.assertEqual([(e["title"], e["mine"], e["cal"]) for e in server.my_calendar()["events"]], [("Both", True, "primary"), ("Theirs", False, "Team")])
            with self.assertRaisesRegex(ValueError, "1 results for 2"):
                calfile.save([mine], until)

    def test_old_short_missing_or_broken(self):
        self.assertEqual(server.my_calendar()["code"], "calendar_file")
        self.write(until_days=2)
        self.assertEqual(server.my_calendar()["code"], "calendar_stale")
        self.write()
        self.assertEqual(server.my_calendar()["code"], "")
        with mock.patch.object(server.time, "time", lambda now=time.time(): now + 25 * 3600):
            self.assertEqual(server.my_calendar()["code"], "calendar_stale")
        with open(self.file, "w") as f:
            f.write("{")
        self.assertEqual(server.my_calendar()["code"], "calendar_file")

    def test_refuses_a_partial_result(self):
        with self.assertRaises(SystemExit):
            self.write(nextPageToken="x")
        self.assertFalse(os.path.exists(self.file))


class CalendarRefresh(unittest.TestCase):
    ARGS = {"startTime": "a", "endTime": "b", "pageSize": 250}

    def run_(self, tool=calrefresh.TOOL, args=None, error=False, data={"timeZone": "x"}):
        return [json.dumps(d) for d in (
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t", "name": tool, "input": args or self.ARGS}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t", "is_error": error, "content": "…"}]}, "tool_use_result": {"structuredContent": data}},
            {"type": "result", "is_error": False})] + ["not json"]

    def test_takes_the_result(self):
        self.assertEqual(calrefresh.result(self.run_(), self.ARGS), {"timeZone": "x"})

    def test_refuses_anything_else(self):
        for more, why in [({"tool": "other"}, "didn't read"), ({"error": True}, "sign-in"), ({"data": None}, "sign-in"),
                          ({"args": {**self.ARGS, "endTime": "c"}}, "other than"), ({"args": {**self.ARGS, "calendarId": "x"}}, "other than")]:
            with self.subTest(more), self.assertRaisesRegex(ValueError, why):
                calrefresh.result(self.run_(**more), self.ARGS)
        with self.assertRaisesRegex(ValueError, "no credit"):
            calrefresh.result([json.dumps({"type": "result", "is_error": True, "result": "no credit"})], self.ARGS)

    def test_does_nothing_when_off(self):
        with mock.patch.object(calrefresh.subprocess, "run") as run:
            calrefresh.main()
        run.assert_not_called()

    def test_claude_may_only_read(self):
        c = calrefresh.command(self.ARGS)
        self.assertEqual([c[c.index(k) + 1] for k in ("--tools", "--allowedTools", "--permission-mode")], ["ToolSearch", calrefresh.TOOL, "dontAsk"])


if __name__ == "__main__":
    unittest.main()
