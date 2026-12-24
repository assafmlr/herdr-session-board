#!/usr/bin/env python3
"""Live, read-only board of every Claude session in this Herdr session, grouped by workspace.

  board.py [--interval S] [--once]

Groups follow the tab label's leading emoji (🔴 bugs, 🟠 refinement, ...).
Keeps its own state file, so it never interferes with orch.py watch.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from smconfig import CONFIG  # noqa: E402

GROUP_ORDER = [CONFIG["manager"]["workspace_prefix"], "🔴", "🟠", "🟣", "🟡", "🔵", "🟢", "🟤", "⚪"]
GROUP_NAMES = [("🔴", "bugs"), ("🟠", "refinement"), ("🟣", "investigations"), ("🟡", "questions"),
               ("🔵", "reviews"), ("🟢", "implementation"), ("🟤", "design-docs"), ("⚪", "automated")]
STATE_FILE = os.path.join(os.environ.get("TMPDIR", "/tmp"), "herdr-orchestrator", "board-state.json")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
DIM = "\x1b[2m"
HINTS = ("auto mode", "shift+tab", "esc to interrupt", "CTX:", "⏵⏵", "? for shortcuts")

C = {"reset": "\x1b[0m", "bold": "\x1b[1m", "dim": "\x1b[2m", "red": "\x1b[31m",
     "green": "\x1b[32m", "yellow": "\x1b[33m", "blue": "\x1b[34m", "magenta": "\x1b[35m", "cyan": "\x1b[36m"}
STATUS_LOOK = {
    "blocked": ("❗ waiting on you", "red"),
    "idle": ("✓ your turn", "green"),
    "done": ("✓ your turn", "green"),
    "working": ("● working", "yellow"),
    "unknown": ("? unknown", "dim"),
}


def herdr_json(*args):
    r = subprocess.run(["herdr", *args], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)["result"]
    except Exception:
        return None


def screen(pane, ansi=False):
    args = ["agent", "read", pane, "--source", "visible"]
    if ansi:
        args += ["--format", "ansi"]
    r = subprocess.run(["herdr", *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def draft(pane):
    for line in reversed(screen(pane, ansi=True).splitlines()[-15:]):
        if "❯" not in line:
            continue
        after = line.split("❯", 1)[1]
        text = ANSI_RE.sub("", after).strip()
        if not text or re.sub(r"^(?:\s|\x1b\[0m)*", "", after).startswith(DIM):
            return ""
        return text
    return ""


def question(pane):
    lines = [l.strip(" │╭╮╰╯─") for l in screen(pane).splitlines()]
    lines = [l for l in lines if l and not any(h in l for h in HINTS)]
    for line in reversed(lines[-25:]):
        if "?" in line:
            return line
    return lines[-1] if lines else ""


def age(sec):
    sec = int(sec)
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m"
    if sec < 86400:
        return f"{sec // 3600}h{(sec % 3600) // 60:02d}m"
    return f"{sec // 86400}d{(sec % 86400) // 3600}h"


def width(s):
    """Rough terminal cell width: emoji and CJK count as 2."""
    w = 0
    for ch in ANSI_RE.sub("", s):
        o = ord(ch)
        if o in (0xFE0F, 0x200D):
            continue
        w += 2 if o >= 0x1F000 or 0x2E80 <= o <= 0xFFDC else 1
    return w


def fit(s, n):
    out, w = "", 0
    for ch in s:
        cw = width(ch)
        if w + cw > n:
            return out[:-1] + "…" if out else ""
        out += ch
        w += cw
    return out + " " * (n - w)


def group_key(label):
    for i, g in enumerate(GROUP_ORDER):
        if label.startswith(g):
            return i
    return len(GROUP_ORDER)


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


def render():
    now = time.time()
    agents = herdr_json("agent", "list")
    if agents is None:
        return f"{C['red']}herdr unavailable — retrying{C['reset']}"
    tabs = {t["tab_id"]: t.get("label") or "" for t in (herdr_json("tab", "list") or {}).get("tabs", [])}
    wss = {w["workspace_id"]: w.get("label") or w["workspace_id"]
           for w in (herdr_json("workspace", "list") or {}).get("workspaces", [])}
    me = os.environ.get("HERDR_MANAGER_PANE", CONFIG["manager"]["pane"])
    me_name = CONFIG["manager"]["name"]
    state, new_state = load_state(), {}
    groups = {}
    for a in agents["agents"]:
        if a.get("agent") != "claude":
            continue
        pane, status, seq = a["pane_id"], a.get("agent_status", "unknown"), a.get("state_change_seq")
        sess = (a.get("agent_session") or {}).get("value") or pane
        prev = state.get(sess)
        since = prev["since"] if prev and prev["status"] == status else now
        new_state[sess] = {"status": status, "since": since}
        if pane == me or (me_name and a.get("name") == me_name):
            continue
        name = a.get("name") or re.sub(r"^\W+\s*", "", tabs.get(a.get("tab_id"), "")) or pane
        note = ""
        if status == "blocked":
            note = question(pane)
        elif status in ("idle", "done"):
            d = draft(pane)
            if d:
                note = f"✎ unsent draft: {d}"
        tab = tabs.get(a.get("tab_id"), "")
        ws = next((f"{d} {n}" for d, n in GROUP_NAMES if tab.startswith(d)), "other")
        groups.setdefault(ws, []).append({"pane": pane, "name": name, "status": status,
                                          "for": now - since if prev else None, "note": note})
    save_state(new_state)

    cols = shutil.get_terminal_size((100, 40)).columns
    order = {"blocked": 0, "unknown": 1, "idle": 2, "done": 2, "working": 3}
    out = [f"{C['bold']}SESSIONS{C['reset']}  {C['dim']}{time.strftime('%H:%M:%S')}{C['reset']}",
           f"{C['dim']}❗ needs you  ✓ your turn  ● working{C['reset']}" if cols < 70 else "", ""]
    totals = {}
    for ws in sorted(groups, key=lambda w: (group_key(w), w)):
        rows = sorted(groups[ws], key=lambda r: (order.get(r["status"], 9), -(r["for"] or 0)))
        out.append(f"{C['bold']}{ws}{C['reset']} {C['dim']}({len(rows)}){C['reset']}")
        for r in rows:
            totals[r["status"]] = totals.get(r["status"], 0) + 1
            label, color = STATUS_LOOK.get(r["status"], (r["status"], "dim"))
            for_ = age(r["for"]) if r["for"] is not None else "–"
            if cols < 70:
                icon, text = label.split(" ", 1)
                name_w = max(cols - 13, 10)
                line = f" {C[color]}{icon}{C['reset']} {fit(r['name'], name_w)} {C['dim']}{for_:>6}{C['reset']}"
            else:
                line = f"  {fit(r['name'], 28)} {C[color]}{fit(label, 17)}{C['reset']} {for_:>6}  {C['dim']}{r['pane']}{C['reset']}"
            out.append(line)
            if r["note"]:
                tint = C["red"] if r["status"] == "blocked" else C["cyan"]
                out.append(f"    {tint}{fit(r['note'], max(cols - 5, 20)).rstrip()}{C['reset']}")
        out.append("")
    if not groups:
        out.append(f"{C['dim']}no other claude sessions{C['reset']}")
    summary = []
    if totals.get("blocked"):
        summary.append(f"{C['red']}{totals['blocked']} waiting on you{C['reset']}")
    turn = totals.get("idle", 0) + totals.get("done", 0)
    if turn:
        summary.append(f"{C['green']}{turn} your turn{C['reset']}")
    if totals.get("working"):
        summary.append(f"{C['yellow']}{totals['working']} working{C['reset']}")
    out.append(" · ".join(summary))
    return "\n".join(out)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--interval", type=float, default=15)
    p.add_argument("--once", action="store_true")
    a = p.parse_args()
    if a.once:
        print(render())
        return
    try:
        sys.stdout.write("\x1b[?25l")
        while True:
            frame = render()
            sys.stdout.write("\x1b[H\x1b[2J" + frame + "\n")
            sys.stdout.flush()
            time.sleep(a.interval)
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[?25h")


if __name__ == "__main__":
    main()
