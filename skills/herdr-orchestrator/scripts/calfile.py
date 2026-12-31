#!/usr/bin/env python3
"""Turn what the Google Calendar connector's list_events returned into the file the board's Calendar view reads.

  python3 calfile.py <saved list_events result.json> [<the next calendar's> …] --until 2026-01-22

Used when Google's secret iCal address isn't available (calendar.source: "file"). Claude calls list_events
from today's midnight to --until, once per calendar in calendar.calendars, then runs this
on the saved results, in the same order. Prints counts only.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ics  # noqa: E402
from smconfig import CONFIG, calendars, expand  # noqa: E402

ANSWERS = {"needsAction": "needs-action"}  # the rest are spelled as in iCal


def stamp(t):
    """Epoch seconds; an all-day date counts from this Mac's midnight."""
    return datetime.fromisoformat(t.get("dateTime") or t["date"][:10]).timestamp()


def convert(e):
    mine = next((a.get("responseStatus", "") for a in e.get("attendees", []) if a.get("self")), "")
    fields = {"X-GOOGLE-CONFERENCE": json.dumps(e.get("conferenceData") or ""), "LOCATION": e.get("location", ""), "DESCRIPTION": e.get("description", "")}
    return {"id": e.get("id", ""), "title": e.get("summary") or "(No title)", "start": stamp(e["start"]), "end": stamp(e["end"]), "all_day": "dateTime" not in e["start"],
            "location": e.get("location", ""), "call": ics.call_link({k: [({}, v)] for k, v in fields.items()}),
            "url": e["htmlLink"] if e.get("htmlLink", "").startswith(("https://www.google.com/calendar/", "https://calendar.google.com/")) else "",
            "answer": ANSWERS.get(mine, mine), "free": e.get("availability") == "AVAILABILITY_FREE" or e.get("transparency") == "transparent"}


def save(results, until):
    """Write the view's file from one list_events result per calendar, each covering today up to until. Returns what it did, in words."""
    cals = calendars(CONFIG)
    if len(results) != len(cals):
        raise ValueError(f"{len(results)} results for {len(cals)} calendars ({', '.join(c['name'] for c in cals)})")
    for data in results:
        if data.get("nextPageToken"):
            raise ValueError("a result has more pages: use pageSize 250 or an earlier endTime")
        if "timeZone" not in data:
            raise ValueError("that isn't a list_events result")
    events = ics.merge([(c, [convert(e) for e in data.get("events", []) if e.get("status") != "cancelled"]) for c, data in zip(cals, results)])
    path = expand(CONFIG["calendar"]["file"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump({"fetched_at": time.time(), "until": until.timestamp(), "events": events}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return f"{len(events)} events from {len(cals)} calendar{'s' if len(cals) > 1 else ''} until {until:%Y-%m-%d} written to {path}"


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("results", nargs="+")
    p.add_argument("--until", required=True, help="the endTime of the list_events calls (YYYY-MM-DD)")
    a = p.parse_args()
    results = []
    for path in a.results:
        with open(path, encoding="utf-8") as f:
            results.append(json.load(f))
    try:
        print(save(results, datetime.fromisoformat(a.until)))
    except ValueError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
