"""The page served with made-up data: no Herdr, GitHub or Jira. POSTs are only recorded (GET /sent lists them).

Look at it yourself: python3 tests/fake_board.py [port], then open http://127.0.0.1:<port>/
"""
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills", "herdr-orchestrator", "ui", "index.html")
SPRINT = {"id": 1, "name": "Sprint 1", "state": "active", "start": "2026-01-01", "end": "2026-01-14", "board": 5}


def session(pane, name, status, **more):
    return {"pane": pane, "name": name, "status": status, "cwd": "/work/shop", "repo": "acme/shop", "session_id": "sid-" + pane,
            "for": 60, "preview": "last line", "clash": [], "prs": [], **more}


def pr(number, **more):
    return {"repo": "acme/shop", "number": number, "title": f"Change {number}", "url": f"https://example.com/{number}", "branch": f"b{number}",
            "base": "main", "plus": 1, "minus": 1, "created": "2026-01-01T00:00:00Z", "updated": "2026-01-02T00:00:00Z", "ci": "ok",
            "mergeable": "MERGEABLE", "merge_state": "CLEAN", "review": "APPROVED", "failed": [], **more}


def review(number, author, me=False):
    return {**pr(number), "author": author, "me": me, "teams": [] if me else ["team-x"]}


def ticket(key, status="To Do", cat="new", sprint=None):
    return {"key": key, "summary": f"Summary {key}", "type": "Task", "status": status, "cat": cat, "priority": "Medium",
            "updated": "2026-01-02T00:00:00Z", "parent": None, "url": "#", "sprint": sprint}


GROUPS = [
    {"key": "bugs", "dot": "🔴", "sessions": [
        session("1", "ab-1-login", "blocked", question="Run the tests?"),
        session("2", "ab-2-cart", "idle", ctx=80, five_h=10, clash=[{"folder": "shop", "path": "/work/shop", "with": ["ab-3-pay"]}])]},
    {"key": "reviews", "dot": "🔵", "sessions": [
        session("3", "ab-3-pay", "working", ctx=90), session("4", "pr21-shop-review", "done", ctx=20),
        session("5", "ab-5-menu", "idle", ctx=95, draft="half a thought")]},
    {"key": "implementation", "dot": "🟢", "sessions": []},
]
DATA = {
    "/api/meta": {"groups": [{"key": g["key"], "dot": g["dot"]} for g in GROUPS], "ticket_prefixes": ["ab"], "jira": True, "calendar": True, "terminal": False,
                  "manager_label": "Boss", "default_cwd": "/default", "title": "Board", "jira_site": "https://example.com"},
    "/api/jira": {"issues": [ticket("AB-1", "In Progress", "indeterminate", SPRINT), ticket("AB-7")], "fetched_at": time.time()},
    "/api/jira/keys": {"tickets": {f"AB-{n}": {"key": f"AB-{n}", "status": "Done", "cat": "done", "url": "#"} for n in (2, 3, 5)}},
    "/api/jira/boards": {"boards": [{"id": 7, "name": "Seven", "type": "kanban", "project": "SV"}]},
    "/api/prs": {"prs": [pr(1, branch="feature/AB-1-x"), pr(2, ci="fail", merge_state="BLOCKED", failed=[{"name": "unit", "url": "https://example.com/ci"}])],
                 "main_ci": [{"repo": "acme/shop", "branch": "main", "ci": "ok", "url": "#"}], "fetched_at": time.time(),
                 "reviews": [review(20, "ann", me=True), review(21, "bob")], "reviews_total": 9},
}


def calendar():
    """Today: a declined and an all-day event, one going on now, one in 40 minutes. Next: a week-long shift from tomorrow."""
    now = time.time()
    midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))

    def ev(title, start, end, **more):
        return {"title": title, "start": start, "end": end, "all_day": False, "location": "", "call": "", "url": "", "answer": "", "free": False, **more}
    return {"days": 7, "fetched_at": now, "skipped": 0, "error": "", "code": "", "events": [
        ev("Holiday", midnight, midnight + 86400, all_day=True, free=True),
        ev("Sync <b>", now - 600, now + 1200, location="Room 1", call="https://meet.google.com/abc", url="https://calendar.google.com/calendar/event?eid=x"),
        ev("Skipped", now + 300, now + 900, answer="declined"),
        ev("Review", now + 2400, now + 4200, answer="needs-action"),
        ev("On-call", midnight + 86400 * 2 + 54000, midnight + 86400 * 9)]}


def make_server(port=0, extra=""):
    """extra: HTML added to the page, for the tests' script."""
    sent, gone = [], set()

    class Handler(BaseHTTPRequestHandler):
        def out(self, data, status=200, kind="application/json"):
            body = data.encode() if isinstance(data, str) else json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/":
                with open(PAGE, encoding="utf-8") as f:
                    return self.out(f.read() + extra, kind="text/html; charset=utf-8")
            if u.path == "/sent":
                return self.out(sent)
            if u.path == "/api/board":
                groups = [{**g, "sessions": [s for s in g["sessions"] if s["pane"] not in gone]} for g in GROUPS]
                return self.out({"groups": groups, "counts": {"blocked": 1, "turn": 3}, "manager": session("9", "boss", "idle", manager=True)})
            if u.path == "/api/jira/board":
                n = parse_qs(u.query)["id"][0]
                return self.out({"id": int(n), "name": {"5": "Five", "7": "Seven"}[n], "mine": ["AB-1"], "unassigned_total": 50,
                                 "unassigned": [ticket("AB-8", sprint=SPRINT), ticket("AB-9")]})
            if u.path == "/api/calendar":
                return self.out(calendar())
            self.out(DATA.get(u.path, {}))

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if self.path != "/api/icons/seed":
                sent.append([self.path, body])
            if self.path == "/api/close":
                gone.add(body["pane"])
            self.out({"ok": True, "message": "ok"})

        def log_message(self, *a):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    srv = make_server(int(sys.argv[1]) if len(sys.argv) > 1 else 8973)
    print(f"http://127.0.0.1:{srv.server_port}/")
    srv.serve_forever()
