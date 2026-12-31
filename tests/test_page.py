"""The page in headless Chrome against fake_board.py. Skipped when no Chrome is found (CHROME=<path> picks one)."""
import glob
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fake_board  # noqa: E402

CHROME = os.environ.get("CHROME") or next(iter(
    sorted(glob.glob(os.path.expanduser("~/Library/Caches/ms-playwright/chromium_headless_shell-*/*/headless_shell")), reverse=True)
    + [p for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",) if os.path.exists(p)]
    + [p for p in map(shutil.which, ("google-chrome", "chromium", "chromium-browser")) if p]), None)

# Runs in the page. Each check is [name, got, wanted]; the page's own names (openDetail, $, …) are in scope.
SCRIPT = r"""<script>
const T = [], eq = (name, got, want) => T.push([name, got, want]);
const pause = (ms = 400) => new Promise((r) => setTimeout(r, ms));
const q = (x) => document.querySelector(x), all = (x) => [...document.querySelectorAll(x)];
const sent = async () => (await (await fetch("/sent")).json());
const open_ = () => all("#board [data-fold]").filter((h) => !h.parentElement.classList.contains("shut")).map((h) => h.dataset.fold.split(":")[1]);
const row = (pane) => all("#board .row").find((r) => r.dataset.pane === pane);
let bad = "";
addEventListener("error", (e) => { bad += e.message; });
addEventListener("unhandledrejection", (e) => { bad += e.reason; });
addEventListener("load", () => setTimeout(async () => {
  try {
    // --- sessions
    eq("total", q("#sessTotal").innerText.split("\n"), ["5 sessions", "✓ Close 1 finished", "Collapse all"]);
    q("#foldAll").click();
    eq("collapse all", open_(), []);
    q('[data-jump="blocked"]').click();
    eq("jump to the blocked session opens its group", [selected, open_()], ["1", ["bugs"]]);
    const seen = [];
    for (let i = 0; i < 4; i++) { q('[data-jump="turn"]').click(); seen.push(selected); }
    eq("your turn goes round", seen, ["2", "4", "5", "2"]);
    q('[data-fold="sessions:bugs"]').click();
    await refreshBoard();
    eq("a collapsed group stays collapsed", open_(), ["reviews"]);
    openDetail("2");
    eq("entering a session opens its group", open_(), ["bugs", "reviews"]);
    eq("page itself didn't scroll", document.scrollingElement.scrollTop, 0);
    eq("clash on the row and in the header", [row("2").querySelector(".clash").textContent, $("dAlert").textContent.includes("also editing shop: ab-3-pay"), !!row("1").querySelector(".clash")],
      ["⚠ also editing shop: ab-3-pay", true, false]);
    eq("compact on full, idle rows only", all("#board .row").filter((r) => r.querySelector(".rowcompact")).map((r) => r.dataset.pane), ["2"]);
    openDetail("9");
    row("2").querySelector(".rowcompact").click();
    await pause();
    eq("row compact sends, without opening the session", [(await sent()).pop(), selected], [["/api/tell", { pane: "2", text: "/compact" }], "9"]);

    // --- a session's header
    eq("manager: no menu, no ✕", [$("dMore").hidden, $("dClose").hidden], [true, true]);
    openDetail("2");
    $("dMore").click();
    eq("menu opens", $("dMenu").hidden, false);
    document.body.click();
    eq("a click elsewhere closes it", $("dMenu").hidden, true);
    $("aCompact").click();
    await pause();
    eq("menu compact", (await sent()).length, 2);
    openDetail("5");
    eq("no compact over a draft", [$("aCompact").disabled, $("aCompact").title], [true, "it has an unsent draft"]);
    $("dClose").click();
    await pause();
    eq("✕ goes back to the manager and closes nothing", [selected, (await sent()).length], ["9", 2]);

    // --- closing finished sessions (idle, no draft, ticket done)
    openDetail("2");
    q("#closeDone").click();
    await pause();
    eq("only safe ones are listed", all(".picks input").map((x) => x.value), ["sid-2"]);
    $("cYes").click();
    await pause(1500);
    eq("closed", [(await sent()).pop(), selected], [["/api/close", { pane: "2" }], "9"]);

    // --- PRs
    showView("github");
    await pause();
    eq("fix button on the failing PR", all("#ghList .jstart").map((x) => x.dataset.number), ["2"]);
    q("#ghList .jstart").click();
    eq("fix form", [$("nName").value, $("nName").checkValidity(), $("nCwd").value, $("nPrompt").value.includes("- unit: https://example.com/ci")], ["pr-2-shop", true, "/work/shop", true]);
    $("newDlg").close();
    showView("github");
    const rv = q('[data-fold="github:reviews"]').parentElement;
    eq("reviews", [rv.querySelector(".cnt").textContent, [...rv.querySelectorAll(".acts")].map((x) => x.innerText)], ["2 of 9", ["＋ Start review session", "▶ pr21-shop-review"]]);
    rv.querySelector(".jreview").click();
    eq("review form", [$("nName").value, $("nName").checkValidity(), $("nCwd").value, $("nGroup").value], ["pr20-shop-review", true, "/work/shop", "reviews"]);
    $("newDlg").close();

    // --- calendar
    const mt = (title, from, to, more) => ({ title, s: from * 60000, e: to * 60000, all_day: false, free: false, answer: "", ...more });
    const nx = (...list) => (nextMeeting(list, 0) || {}).title;
    eq("next meeting", [nx(mt("a", 60, 90)), nx(mt("cur", -10, 30), mt("later", 30, 60)), nx(mt("cur", -10, 30), mt("soon", 9, 60))], ["a", "cur", "soon"]);
    eq("not a meeting", nx(mt("no", 5, 9, { answer: "declined" }), mt("day", 0, 1440, { all_day: true }), mt("free", 5, 9, { free: true }), mt("shift", -60, 1440), mt("past", -9, -5), mt("team", 5, 9, { mine: false })), undefined);
    const noon = new Date(2026, 0, 5, 12).getTime();
    eq("when", [12, 180, 1440, 2880].map((m) => calWhen(noon + m * 60000, noon)).map((x) => x.replace(/^[A-Z]\w+/, "Day")), ["in 12 min", "at 15:00", "tomorrow 12:00", "Day 12:00"]);
    showView("calendar");
    await pause();
    eq("calendar tab", [$("calMain").hidden, $("jiraMain").hidden, $("vCal").classList.contains("on"), location.hash], [false, true, true, "#calendar"]);
    eq("next-meeting chip", [$("calChip").textContent, $("calChip").className], ["📅 Now: Sync <b>", "oncall now"]);
    const on = q("#calList .crow.now");
    eq("the one going on", [on.querySelector(".ttl").textContent, [...on.querySelectorAll("a")].map((a) => a.textContent + " " + a.href)], ["Sync <b>", ["Join https://meet.google.com/abc", "Open ↗ https://calendar.google.com/calendar/event?eid=x"]]);
    eq("a shift shows on each of its days", all("#calList .crow").filter((r) => r.querySelector(".ttl").textContent === "On-call").map((r) => r.querySelector(".tm").textContent), ["from 15:00", ...Array(5).fill("All day")]);
    CAL = { events: [], days: 7, fetched_at: midnight(Date.now()) / 1000, error: "", source: "file" };
    renderCal();
    eq("Claude's copy says when, and has no Refresh", [$("calNote").textContent, $("calRefresh").hidden], ["Today and the next 7 days · copied by Claude at 00:00", true]);
    CAL = { events: [], days: 7, fetched_at: null, error: "No address", code: "calendar_setup" };
    renderCal();
    eq("setup steps, no chip", [$("calList").textContent.includes("Secret address in iCal format"), $("calNote").textContent, $("calChip").hidden], [true, "No address", true]);
    showView("sessions");

    // --- alerts
    const g = pr0(PRS.prs[0]), mains = (ci) => [{ repo: "r", branch: "main", ci, url: "u" }];
    function pr0(p) { return { ok: p, bad: { ...p, ci: "fail", merge_state: "BLOCKED" }, unknown: { ...p, merge_state: "UNKNOWN" } }; }
    const run = (...steps) => { let p = null; return steps.map(([a, b]) => { const r = prAlerts(p, a, b); p = r.next; return r.out.length; }); };
    eq("nothing on the first load", run([[g.bad], mains("fail")]), [0]);
    eq("PR: failed once, then ready", run([[g.ok], []], [[g.bad], []], [[g.bad], []], [[g.ok], []]), [0, 1, 0, 1]);
    eq("PR: GitHub still computing isn't news", run([[g.ok], []], [[g.unknown], []], [[g.ok], []]), [0, 0, 0]);
    eq("main: once per breakage", run(...["ok", "pending", "fail", "pending", "fail", "ok", "fail"].map((c) => [[], mains(c)])), [0, 0, 1, 0, 0, 0, 1]);

    // --- Jira
    const keys = () => all("#jiraList .lcard").map((c) => c.querySelector(".lt").textContent + ": " + [...c.querySelectorAll(".ref")].map((x) => x.textContent));
    showView("jira");
    await pause(800);
    eq("first time: the active sprint's board", [$("jiraBoardBtn").textContent, keys()], ["Five ▾", ["Sprint 1: AB-1", "Unassigned: AB-8,AB-9"]]);
    const first = q("#jiraList .lrow");
    eq("ticket links", [first.querySelector(".jsess").textContent, first.querySelector(".prstate").innerText], ["▶ ab-1-login", "✓ shop #1 ↗"]);
    $("jiraBoardBtn").click();
    $("boardQ").value = "sev";
    $("boardQ").dispatchEvent(new Event("input"));
    await pause(900);
    $("boardList").querySelector("button").click();
    await pause(900);
    eq("picked board is remembered", [$("jiraBoardBtn").textContent, JSON.parse(localStorage.jiraBoard).id], ["Seven ▾", 7]);
    const n = (await sent()).length;
    q(".jassign").click();
    await pause();
    $("cNo").click();
    await pause();
    eq("assign: cancel changes nothing", (await sent()).length, n);
    q(".jassign").click();
    await pause();
    $("cYes").click();
    await pause(900);
    eq("assign", (await sent()).pop(), ["/api/jira/assign", { key: "AB-8" }]);
    pickBoard("all");
    await pause(900);
    eq("all my tickets", keys(), ["Sprint 1: AB-1", "Backlog: AB-7"]);
  } catch (e) { bad += e.stack; }
  eq("page errors", bad, "");
  const out = document.createElement("pre");
  out.id = "RESULT";
  out.textContent = JSON.stringify(T);
  document.body.append(out);
}, 1200));
</script>"""


@unittest.skipUnless(CHROME, "no Chrome found")
class Page(unittest.TestCase):
    def test_page(self):
        srv = fake_board.make_server(extra=SCRIPT)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            r = subprocess.run([CHROME, "--headless", "--disable-gpu", f"--user-data-dir={profile}", "--window-size=1100,600",
                                "--virtual-time-budget=60000", "--dump-dom", f"http://127.0.0.1:{srv.server_port}/"],
                               capture_output=True, text=True, timeout=120)
        m = re.search(r'<pre id="RESULT">(.*?)</pre>', r.stdout, re.S)
        self.assertTrue(m, "the page's checks didn't finish: " + r.stderr[-500:])
        checks = json.loads(html.unescape(m[1]))
        self.assertGreater(len(checks), 30)
        for name, got, want in checks:
            with self.subTest(name):
                self.assertEqual(got, want)


if __name__ == "__main__":
    unittest.main()
