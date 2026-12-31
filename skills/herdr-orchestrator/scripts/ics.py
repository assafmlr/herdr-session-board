"""Reads an iCalendar (.ics) feed and lists the events in a time window, with repeating events expanded.

Standard library only. Covers what Google Calendar writes: RRULE (daily, weekly, monthly, yearly with
INTERVAL, COUNT, UNTIL, BYDAY, BYMONTHDAY, BYMONTH, BYSETPOS, WKST), RDATE, EXDATE, and single changed
or cancelled occurrences (RECURRENCE-ID).
"""
import base64
import calendar
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

DAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
CALL_RE = re.compile(r"https://(?:meet\.google\.com/[a-z]|[\w.-]*zoom\.us/(?:j|my|w)/|teams\.microsoft\.com/(?:l/meetup-join|meet)/|"
                     r"teams\.live\.com/meet/|[\w.-]*webex\.com/)[^\s<>\"'\\]*")


def parse_line(line):
    """'NAME;PARAM="x":value' -> (NAME, {PARAM: x}, value). A colon or semicolon inside quotes doesn't split."""
    parts, start, quoted = [], 0, False
    for i, c in enumerate(line):
        if c == '"':
            quoted = not quoted
        elif c in ";:" and not quoted:
            parts.append(line[start:i])
            start = i + 1
            if c == ":":
                break
    else:
        return line.upper(), {}, ""
    params = dict(p.split("=", 1) for p in parts[1:] if "=" in p)
    return parts[0].upper(), {k.upper(): v.strip('"') for k, v in params.items()}, line[start:]


def text(v):
    return re.sub(r"\\(.)", lambda m: "\n" if m[1] in "nN" else m[1], v)


def read(data):
    """The calendar's own properties and its events, each {NAME: [(params, value), …]}."""
    head, events, stack, ev = {}, [], [], None
    for line in re.sub(r"\r?\n[ \t]", "", data).splitlines():
        if not line:
            continue
        name, params, value = parse_line(line)
        if name == "BEGIN":
            stack.append(value.upper())
            if value.upper() == "VEVENT":
                ev = {}
        elif name == "END":
            if value.upper() == "VEVENT" and ev is not None:
                events.append(ev)
                ev = None
            if stack:
                stack.pop()
        elif stack and stack[-1] == "VEVENT":
            ev.setdefault(name, []).append((params, value))
        elif stack == ["VCALENDAR"]:
            head[name] = value
    return head, events


def zone(name, default):
    try:
        return ZoneInfo(name) if name else default
    except Exception:  # not an IANA name, e.g. Outlook's "Israel Standard Time"
        return default


def when(params, value, tz):
    """A date for an all-day value, else a datetime with its time zone (tz when it names none)."""
    if params.get("VALUE") == "DATE" or len(value) == 8:
        return datetime.strptime(value[:8], "%Y%m%d").date()
    if value.endswith("Z"):
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    return datetime.strptime(value, "%Y%m%dT%H%M%S").replace(tzinfo=zone(params.get("TZID"), tz))


def instant(d, tz):
    """Comparable across time zones; an all-day date counts from midnight in tz."""
    return (d if isinstance(d, datetime) else datetime(d.year, d.month, d.day, tzinfo=tz)).timestamp()


def duration(v):
    m = re.fullmatch(r"([+-]?)P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", v)
    if not m:
        return timedelta(0)
    w, d, h, mi, s = (int(x or 0) for x in m.groups()[1:])
    return timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s) * (-1 if m[1] == "-" else 1)


def month_days(y, m, by_day, by_monthday, default):
    """The days of one month a MONTHLY or YEARLY rule picks."""
    n = calendar.monthrange(y, m)[1]
    days = set(range(1, n + 1))
    if by_monthday:
        days &= {d if d > 0 else n + 1 + d for d in by_monthday}
    if by_day:
        first, picked = date(y, m, 1).weekday(), set()
        for nth, wd in by_day:
            same = list(range(1 + (wd - first) % 7, n + 1, 7))
            if not nth:
                picked |= set(same)
            elif abs(nth) <= len(same):
                picked.add(same[nth - 1 if nth > 0 else nth])
        days &= picked
    if not by_day and not by_monthday:
        days &= {default}
    return [date(y, m, d) for d in sorted(days)]


def rule_dates(rule, first, not_before, last):
    """The rule's dates from first up to last, in order. Whole periods before not_before may be skipped."""
    freq, step = rule.get("FREQ"), max(1, int(rule.get("INTERVAL", 1)))
    by_day = [(int(m[1] or 0), DAYS.index(m[2])) for m in re.finditer(r"([+-]?\d+)?(MO|TU|WE|TH|FR|SA|SU)", rule.get("BYDAY", ""))]
    nums = lambda k: [int(x) for x in rule[k].split(",")] if rule.get(k) else []
    by_monthday, by_month, by_pos = nums("BYMONTHDAY"), nums("BYMONTH"), nums("BYSETPOS")
    weekdays = {wd for _, wd in by_day}
    wkst = DAYS.index(rule.get("WKST", "MO"))
    week = first - timedelta(days=(first.weekday() - wkst) % 7)
    gap = max(0, (not_before - first).days)
    i = {"DAILY": gap // step, "WEEKLY": gap // 7 // step, "MONTHLY": gap // 31 // step, "YEARLY": gap // 366 // step}.get(freq)
    if i is None:
        raise ValueError(f"unsupported FREQ {freq}")
    while True:
        n = i * step
        i += 1
        if freq == "DAILY":
            start = first + timedelta(days=n)
            days = [start] if (not weekdays or start.weekday() in weekdays) and (
                not by_monthday or start in month_days(start.year, start.month, [], by_monthday, 0)) else []
        elif freq == "WEEKLY":
            start = week + timedelta(weeks=n)
            days = [d for d in (start + timedelta(days=k) for k in range(7)) if d.weekday() in (weekdays or {first.weekday()})]
        elif freq == "MONTHLY":
            y, m = divmod(first.year * 12 + first.month - 1 + n, 12)
            start = date(y, m + 1, 1)
            days = month_days(y, m + 1, by_day, by_monthday, first.day)
        else:
            y = first.year + n
            start = date(y, 1, 1)
            days = [d for m in sorted(by_month or [first.month]) for d in month_days(y, m, by_day, by_monthday, first.day)]
        if start > last:
            return
        if by_month:
            days = [d for d in days if d.month in by_month]
        if by_pos:
            days = sorted({days[p - 1 if p > 0 else p] for p in by_pos if 0 < abs(p) <= len(days)})
        yield from (d for d in days if first <= d <= last)


def starts(ev, start, length, lo, hi, tz):
    """Every start of the event (a repeating one has many) that can touch the window, as dates or datetimes."""
    out = []
    timed = isinstance(start, datetime)
    first = start.date() if timed else start
    # A day of slack on both sides: the event's own time zone may be on another date than ours.
    not_before = (datetime.fromtimestamp(lo, timezone.utc) - length).date() - timedelta(days=1)
    last = datetime.fromtimestamp(hi, timezone.utc).date() + timedelta(days=1)
    for _, value in ev.get("RRULE", []):
        rule = dict(p.split("=", 1) for p in value.upper().split(";") if "=" in p)
        count = int(rule["COUNT"]) if rule.get("COUNT") else None
        until = when({}, rule["UNTIL"], start.tzinfo if timed else tz) if rule.get("UNTIL") else None
        n = 0
        for d in rule_dates(rule, first, first if count else not_before, last):
            at = datetime.combine(d, start.time(), start.tzinfo) if timed else d
            if until is not None and (instant(at, tz) > instant(until, tz) if timed and isinstance(until, datetime)
                                      else d > (until.date() if isinstance(until, datetime) else until)):
                break
            n += 1
            if count and n > count:
                break
            if d >= not_before:
                out.append(at)
    if not ev.get("RRULE"):
        out.append(start)
    for params, value in ev.get("RDATE", []):
        out += [when(params, v.split("/")[0], tz) for v in value.split(",")]
    return out


def one(ev, name, default=""):
    return ev[name][0][1] if ev.get(name) else default


def call_link(ev):
    """The video call's address, if the event has one."""
    for v in [one(ev, "X-GOOGLE-CONFERENCE")] + [text(one(ev, k)) for k in ("LOCATION", "DESCRIPTION")]:
        m = CALL_RE.search(v.replace("&amp;", "&"))
        if m:
            return m[0].rstrip(").,;")
    return ""


def google_link(ev, uid, occurrence, me):
    """The event's page in Google Calendar, or that day's page for an event Google didn't create."""
    if uid.endswith("@google.com") and me:
        eid = uid[:-len("@google.com")]
        if occurrence is not None:
            eid += "_" + (occurrence.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ") if isinstance(occurrence, datetime) else occurrence.strftime("%Y%m%d"))
        return "https://calendar.google.com/calendar/event?eid=" + base64.urlsafe_b64encode(f"{eid} {me}".encode()).decode().rstrip("=")
    return ""


def events_between(data, lo, hi, tz, me=""):
    """The events that touch [lo, hi) (epoch seconds), by start. tz: for all-day dates. me: my address, to find my answer.

    Returns (events, skipped): skipped counts the events that couldn't be read."""
    head, raw = read(data)
    cal_tz = zone(head.get("X-WR-TIMEZONE"), tz)
    changed, out, skipped = set(), [], 0  # changed: (uid, original start) of occurrences that have an entry of their own
    for ev in raw:
        if ev.get("RECURRENCE-ID"):
            try:
                changed.add((one(ev, "UID"), instant(when(*ev["RECURRENCE-ID"][0], cal_tz), tz)))
            except ValueError:
                pass
    for ev in raw:
        try:
            if one(ev, "STATUS").upper() == "CANCELLED" or not ev.get("DTSTART"):
                continue
            uid, start = one(ev, "UID"), when(*ev["DTSTART"][0], cal_tz)
            timed = isinstance(start, datetime)
            if ev.get("DTEND"):
                end = when(*ev["DTEND"][0], cal_tz)
                length = timedelta(seconds=instant(end, tz) - instant(start, tz)) if timed else end - start
            elif ev.get("DURATION"):
                length = duration(one(ev, "DURATION"))
            else:
                length = timedelta(0) if timed else timedelta(days=1)
            repeats = bool(ev.get("RRULE") or ev.get("RDATE"))
            if not repeats and not (instant(start, tz) < hi and instant(start, tz) + length.total_seconds() >= lo - 86400):
                continue
            own = when(*ev["RECURRENCE-ID"][0], cal_tz) if ev.get("RECURRENCE-ID") else None
            removed = {instant(when(p, v, cal_tz), tz) for p, value in ev.get("EXDATE", []) for v in value.split(",")}
            answer = next((p.get("PARTSTAT", "") for p, v in ev.get("ATTENDEE", []) if me and v.lower() == "mailto:" + me.lower()), "")
            seen = set()
            for at in starts(ev, start, length, lo, hi, tz) if repeats else [start]:
                key = instant(at, tz)
                if key in seen or own is None and (key in removed or (uid, key) in changed):
                    continue
                seen.add(key)
                if timed:
                    a, b = key, key + length.total_seconds()
                else:
                    a, b = key, instant(at + length, tz)
                if not (a < hi and (b > lo or a == b and a >= lo)):
                    continue
                out.append({"id": uid, "title": text(one(ev, "SUMMARY")) or "(No title)", "start": a, "end": b, "all_day": not timed,
                            "location": text(one(ev, "LOCATION")), "call": call_link(ev),
                            "url": google_link(ev, uid, own if own is not None else at if repeats else None, me),
                            "answer": answer.lower(), "free": one(ev, "TRANSP").upper() == "TRANSPARENT"})
        except (ValueError, KeyError, IndexError, OverflowError):
            skipped += 1
    return sorted(out, key=lambda e: (e["start"], e["end"], e["title"])), skipped


def merge(lists):
    """One list from [(calendar, events), …], mine first. An event that's in several calendars shows once, as the first one's."""
    out, seen = [], set()
    for n, (cal, events) in enumerate(lists):
        for e in events:
            key = (e["id"], e["start"])
            if not e["id"] or key not in seen:
                seen.add(key)
                out.append({**e, "mine": n == 0, "cal": cal["name"]})
    return sorted(out, key=lambda e: (e["start"], e["end"], e["title"]))
