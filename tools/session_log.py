#!/usr/bin/env python3
"""Markdown snapshot of every Claude session in Herdr: group, status, folder, branch, last summary."""
import json, os, subprocess, sys, time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "skills", "herdr-orchestrator", "scripts"))
from smconfig import CONFIG, expand  # noqa: E402

HERDR = expand(CONFIG["herdr_bin"])
MANAGER = CONFIG["manager"]
GROUPS = {"🔴": "bugs", "🟠": "refinement", "🟣": "investigations", "🟡": "questions",
          "🔵": "reviews", "🟢": "implementation", "🟤": "design-docs", "⚪": "automated"}
HINTS = ("auto mode", "shift+tab", "esc to interrupt", "CTX:", "⏵⏵", "? for shortcuts", "❯", "───")

def h(*a):
    r = subprocess.run([HERDR, *a], capture_output=True, text=True)
    r.check_returncode()
    return json.loads(r.stdout)["result"]

def branch(cwd):
    r = subprocess.run(["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else "—"

def last_summary(pane):
    r = subprocess.run([HERDR, "pane", "read", pane, "--source", "recent", "--lines", "80"], capture_output=True, text=True)
    lines = [l.strip() for l in r.stdout.splitlines() if l.strip() and not any(x in l for x in HINTS)]
    for i, l in enumerate(lines):
        if l.startswith("※ recap:"):
            return " ".join([l[len("※ recap:"):].strip()] + [x for x in lines[i + 1:i + 3] if not x.startswith(("⎿", "∷", "✻"))])
    for l in reversed(lines):
        if l.startswith("⏺"):
            return l[1:].strip()
    return ""

tabs = {t["tab_id"]: t["label"] for t in h("tab", "list")["tabs"]}
rows = []
for a in h("agent", "list")["agents"]:
    if a.get("agent") != "claude":
        continue
    label = tabs.get(a.get("tab_id"), "")
    group = next((g for d, g in GROUPS.items() if label.startswith(d)), "session-manager" if a["pane_id"] == MANAGER["pane"] or a.get("name") == MANAGER["name"] else "other")
    cwd = a.get("cwd") or ""
    rows.append((group, a.get("name") or a["pane_id"], a.get("agent_status"), cwd.replace(os.path.expanduser("~"), "~"),
                 branch(cwd) if cwd else "—", (a.get("agent_session") or {}).get("value", ""), last_summary(a["pane_id"])))

order = ["session-manager"] + list(GROUPS.values()) + ["other"]
rows.sort(key=lambda r: (order.index(r[0]), r[1]))
print(f"# Sessions — {time.strftime('%Y-%m-%d %H:%M')}\n")
print("| Group | Session | Status | Folder | Branch | Session id |\n|---|---|---|---|---|---|")
for g, n, s, c, b, sid, _ in rows:
    print(f"| {g} | {n} | {s} | `{c}` | `{b}` | `{sid}` |")
print()
for g, n, s, c, b, sid, summ in rows:
    if summ:
        print(f"- **{n}**: {summ}")
