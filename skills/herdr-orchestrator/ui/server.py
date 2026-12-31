#!/usr/bin/env python3
"""Local web UI for the Herdr session manager.

  python3 server.py [--port 7878] [--manager-pane w1:p1] [--workspace w1] [--new-token]

Defaults come from ~/.config/session-manager/config.json (see config.example.json).

Serves one page on http://127.0.0.1:<port>/ with a live board of every Claude
session in Herdr, a per-session detail panel and actions, a new-session form and
an "ask the session manager" box. Backend: the herdr CLI plus
../scripts/orch.py (tell / new / focus semantics and draft detection).

Security: binds to 127.0.0.1 only, checks the Host header (DNS rebinding), and
requires a per-start random token in the X-Session-Token header on every /api
call. The token is embedded in the served page. No shell is ever used: every
subprocess gets an argument list.
"""
import argparse
import hashlib
import glob
import hmac
import html
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, tzinfo
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
ORCH = os.path.join(SCRIPTS, "orch.py")
sys.path.insert(0, SCRIPTS)
import ics  # noqa: E402
import orch  # noqa: E402  reuse input_draft / question_snippet / NAME_RE
from smconfig import CONFIG, calendars, expand  # noqa: E402

# (dot, key, /color) in display order.
GROUPS = [
    ("🔴", "bugs", "red"),
    ("🟠", "refinement", "orange"),
    ("🟣", "investigations", "purple"),
    ("🟡", "questions", "yellow"),
    ("🔵", "reviews", "blue"),
    ("🟢", "implementation", "green"),
    ("🟤", "design-docs", "pink"),
    ("⚪", "automated", "default"),
]
GROUP_BY_KEY = {g[1]: g for g in GROUPS}
BANG = "❗"
PANE_RE = re.compile(r"^w[A-Za-z0-9]+:p[A-Za-z0-9]+$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
DEFAULT_CWD = CONFIG["ui"]["default_cwd"]
STATE_FILE = os.path.join(os.environ.get("TMPDIR", "/tmp"), "herdr-orchestrator", "ui-state.json")
BOARD_STATE_FILE = os.path.join(os.environ.get("TMPDIR", "/tmp"), "herdr-orchestrator", "board-state.json")
BOARD_STATE = {}
# Status icons: one per session, picked once and kept for the session's whole life (keyed by its
# Claude session id, which survives restarts/resumes). Add names here and CSS .ic-<name> in index.html.
ICON_NAMES = ["boots", "ball", "dance", "man", "ballerina", "skate", "juggle", "swim", "surf", "boxer"]
MANAGER_ICON = "ball"                                   # the session manager always dribbles
SESSION_ICONS = [n for n in ICON_NAMES if n != MANAGER_ICON]  # what new sessions are picked from
ICONS_FILE = os.path.join(os.environ.get("TMPDIR", "/tmp"), "herdr-orchestrator", "ui-icons.json")
ICON_FORGET_AFTER = 7 * 86400

CFG = {"manager_pane": CONFIG["manager"]["pane"], "manager_name": CONFIG["manager"]["name"],
       "workspace": CONFIG["manager"]["workspace"]}
STATE_LOCK = threading.Lock()
BOARD_CACHE = {"at": 0.0, "data": None}
BOARD_TTL = 1.5


class ApiError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


# ---------------------------------------------------------------- herdr / orch

def run(argv, timeout=30, env=None):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise ApiError(504, "timeout", f"{' '.join(argv[:3])} timed out after {timeout}s")


def herdr(*args, timeout=30):
    r = run(["herdr", *args], timeout=timeout)
    if r.returncode != 0:
        raise ApiError(502, "herdr", f"herdr {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()[:300]}")
    return r


def herdr_json(*args):
    out = herdr(*args).stdout
    try:
        return json.loads(out)["result"]
    except Exception:
        raise ApiError(502, "herdr", f"unexpected herdr output for {' '.join(args[:2])}")


def orch_env():
    env = dict(os.environ)
    env.setdefault("HERDR_ENV", "1")
    env.setdefault("HERDR_WORKSPACE_ID", CFG["workspace"])
    return env


def orch_cmd(*args, timeout=60):
    return run([sys.executable, ORCH, *args], timeout=timeout, env=orch_env())


def safe(fn, *a, default=""):
    """orch helpers call sys.exit on herdr errors; never let that kill a request thread."""
    try:
        return fn(*a)
    except (SystemExit, Exception):
        return default


def live_agent(pane):
    if not PANE_RE.match(pane or ""):
        raise ApiError(400, "bad_pane", "invalid pane id")
    r = run(["herdr", "agent", "get", pane])
    if r.returncode != 0:
        raise ApiError(404, "gone", f"no live agent in {pane}")
    agent = json.loads(r.stdout)["result"]["agent"]
    if agent.get("agent") != "claude":
        raise ApiError(404, "gone", f"{pane} is not running Claude")
    return agent


def is_manager(agent):
    return agent.get("pane_id") == CFG["manager_pane"] or agent.get("name") == CFG["manager_name"]


def gate(agent, allow_busy=False, what="send"):
    """tell semantics: refuse on a draft, a blocked dialog, or (unless allowed) a busy session."""
    pane, status = agent["pane_id"], agent.get("agent_status")
    if status == "blocked":
        raise ApiError(409, "blocked", "The session is waiting on an approval or question dialog. "
                       "Answer it in Herdr; nothing was sent.")
    draft = safe(orch.input_draft, pane)
    if draft:
        raise ApiError(409, "draft", f"The session has unsent text in its prompt box ({draft[:80]!r}). "
                       "Send or clear it in Herdr first; nothing was sent.", draft=draft)
    if status in ("idle", "done"):
        return
    if status == "working":
        if allow_busy:
            return
        if what == "send":
            raise ApiError(409, "busy", "The session is working; the message would land mid-turn. Nothing was sent.")
        raise ApiError(409, "busy", f"The session is working; {what} only runs while it is idle. Nothing was done.")
    raise ApiError(409, "unknown", f"Session state is '{status}', so it isn't safe to send. Nothing was sent.")


def tell(pane, text, force=False):
    args = ["tell", pane, text] + (["--force"] if force else [])
    r = orch_cmd(*args)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip().removeprefix("orch: ")
        raise ApiError(409 if r.returncode == 3 else 502, "refused" if r.returncode == 3 else "orch", msg)
    return r.stdout.strip()


# ---------------------------------------------------------------- labels / groups

def parse_label(label):
    """'❗ 🔴 name' -> ('❗ ', group_tuple or None, 'name')."""
    i = 0
    while i < len(label) and (label[i] == BANG or label[i].isspace() or label[i] == "\ufe0f"):
        i += 1
    prefix, rest = label[:i], label[i:]
    for g in GROUPS:
        if rest.startswith(g[0]):
            return prefix, g, rest[len(g[0]):].lstrip("\ufe0f").strip()
    return prefix, None, rest.strip()


def make_label(prefix, group, name):
    return f"{prefix}{group[0]} {name}" if group else f"{prefix}{name}"


def tab_info(tab_id):
    try:
        return herdr_json("tab", "get", tab_id)["tab"]
    except ApiError:
        return None


# ---------------------------------------------------------------- board

def load_state(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = f"{STATE_FILE}.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


CTX_RE = re.compile(r"CTX:\s*(\d{1,3})%")
FIVE_H_RE = re.compile(r"5h:\s*(\d{1,3})%")
LAST_CTX = {}


def session_row(a, tabs, now, state, new_state):
    pane, status = a["pane_id"], a.get("agent_status", "unknown")
    sid = (a.get("agent_session") or {}).get("value") or pane
    prev = state.get(sid)
    if prev and prev.get("status") == status:
        since = prev.get("since")
    elif prev:
        since = now  # we saw the change happen
    else:
        seed = BOARD_STATE.get(sid) or {}  # board.py tracks the same thing; borrow its clock
        since = seed.get("since") if seed.get("status") == status else None
    new_state[sid] = {"status": status, "since": since}
    tab = tabs.get(a.get("tab_id"), {})
    label = tab.get("label") or ""
    prefix, group, rest = parse_label(label)
    draft = question = preview = ""
    if status == "blocked":
        question = safe(orch.question_snippet, pane, 240)
    else:
        r = run(["herdr", "agent", "read", pane, "--source", "visible", "--format", "ansi"])
        if r.returncode == 0:
            draft = draft_from_ansi(r.stdout)
            preview = last_activity(r.stdout)
            plain = orch.ANSI_RE.sub("", r.stdout)
            m, m5 = CTX_RE.search(plain), FIVE_H_RE.search(plain)
            if m or m5:
                LAST_CTX[sid] = {"ctx": min(100, int(m.group(1))) if m else None,
                                 "five_h": min(100, int(m5.group(1))) if m5 else None}
    return {
        "pane": pane,
        "name": a.get("name") or rest or pane,
        "session_id": sid,
        "status": status,
        "for": (now - since) if since else None,
        "group": group[1] if group else None,
        "dot": group[0] if group else "",
        "bang": BANG in prefix,
        "tab_id": a.get("tab_id"),
        "tab_label": label,
        "tab_panes": tab.get("pane_count", 1),
        "cwd": a.get("cwd") or "",
        "title": a.get("terminal_title_stripped") or "",
        "draft": draft,
        "question": question,
        "preview": preview,
        "ctx": (LAST_CTX.get(sid) or {}).get("ctx"),        # % context used, from the status bar
        "five_h": (LAST_CTX.get(sid) or {}).get("five_h"),  # % of the 5-hour usage limit (last seen while blocked)
        "manager": is_manager(a),
    }


def draft_from_ansi(text):
    """Same rule as orch.input_draft, on a screen we already read: undimmed text after the last ❯."""
    for line in reversed(text.splitlines()[-15:]):
        if "❯" not in line:
            continue
        after = line.split("❯", 1)[1]
        plain = orch.ANSI_RE.sub("", after).strip()
        if not plain or re.sub(r"^(?:\s|\x1b\[0m)*", "", after).startswith(orch.DIM):
            return ""
        return plain
    return ""


SEP_LINE = "─" * 10
DONE_RE = re.compile(r"^\S\s+\S+ for [0-9hms ]+(·|$)")          # "✻ Baked for 10s · done 16:38"
SPINNER_RE = re.compile(r"esc to interrupt|^\S\s+\S+…")          # "✢ Pondering… (12s · esc to interrupt)"
SLASH_ECHO_RE = re.compile(r"^(❯\s*/\S+|⎿\s+Session color set|⎿\s+\(no content\))")
LEAD_GLYPH_RE = re.compile(r"^[⏺⎿※●•◼◻✻✶✳✢·\s]+")


def last_activity(ansi):
    """The start of the last meaningful paragraph above the input box (what the session last said or did)."""
    text = CTRL_RE.sub("", CSI_RE.sub("", OSC_RE.sub("", ansi.replace("\r", ""))))
    lines = text.split("\n")
    seps = [i for i, l in enumerate(lines) if SEP_LINE in l]
    end = seps[-2] if len(seps) >= 2 else len(lines)
    i = end - 1
    while i >= 0:
        t = lines[i].strip()
        if not t or DONE_RE.search(t) or SPINNER_RE.search(t) or SLASH_ECHO_RE.search(t) \
                or "/effort" in t or "ctrl+o to expand" in t or t.startswith("∷") or "Compacted while idle" in t or "ctrl+enter to send" in t \
                or LEAD_GLYPH_RE.sub("", t).startswith("Tip:") or "Jump to bottom" in t or "/clear to save" in t or t[:1] in "│|┃┌└├╭╰" or set(t) <= set("─━│┃╭╮╰╯├┤┬┴┼ "):
            i -= 1
            continue
        break
    if i < 0:
        return ""
    def para_start(line):  # a line that begins a paragraph: a glyph (⏺ ※ ❯ …) or not indented
        stripped = line.lstrip()
        return not line.startswith(" ") or stripped[:1] in "⏺⎿※●•✻❯"

    start = i
    while start > 0 and lines[start - 1].strip() and SEP_LINE not in lines[start - 1] and not para_start(lines[start]):
        start -= 1
    para = " ".join(l.strip() for l in lines[start:i + 1])
    para = LEAD_GLYPH_RE.sub("", para).replace("(turn off recaps in /config)", "").strip()
    return para[:240]


# ---- sessions editing the same checkout (read from their transcripts; nothing is written)
CLASH_HOURS = 2
TRANSCRIPTS = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "projects")
_edits = {}  # session id -> {"path", "pos", "roots": {checkout: last edit time}}
SHELL_WRITE_RE = re.compile(r"\bsed -i|\.write_text\(|\bopen\([^)\n]*,\s*[\"'][wa]b?[\"']|\bgit apply\b")
SHELL_CD_RE = re.compile(r"(?:^|[;&|\n]\s*)cd\s+([^\s;&|]+)")


def git_top(path):
    """The checkout (or worktree) a path is in, or None."""
    d = os.path.abspath(path)
    while d != os.path.dirname(d):
        if os.path.exists(os.path.join(d, ".git")):
            return d
        d = os.path.dirname(d)
    return None


def edited_paths(entry):
    """Paths one transcript entry wrote to: the edit tools' files, and the folder of shell commands that edit in place."""
    content = (entry.get("message") or {}).get("content")
    if entry.get("type") != "assistant" or not isinstance(content, list):
        return []
    out = []
    for b in content:
        if not isinstance(b, dict) or b.get("type") != "tool_use":
            continue
        inp = b.get("input") or {}
        if b.get("name") in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            out.append(inp.get("file_path") or inp.get("notebook_path"))
        elif b.get("name") == "Bash" and SHELL_WRITE_RE.search(str(inp.get("command"))):
            cds = SHELL_CD_RE.findall(inp["command"])
            out.append(os.path.join(entry.get("cwd") or "/", os.path.expanduser(cds[-1].strip("'\""))) if cds else entry.get("cwd"))
    return [p for p in out if isinstance(p, str) and p]


def edited_roots(sid, now):
    """Checkouts this session edited in the last CLASH_HOURS. Reads only what was added to its transcript since last time."""
    if not UUID_RE.match(sid):
        return set()
    e = _edits.get(sid)
    if not e:
        found = glob.glob(os.path.join(TRANSCRIPTS, "*", sid + ".jsonl"))
        if not found:
            return set()
        e = _edits[sid] = {"path": found[0], "pos": max(0, os.path.getsize(found[0]) - 4_000_000), "roots": {}}
    with open(e["path"], "rb") as f:
        f.seek(e["pos"])
        data = f.read()
    end = data.rfind(b"\n") + 1  # leave a half-written last line for next time
    e["pos"] += end
    for line in data[:end].splitlines():
        if b'"tool_use"' not in line:
            continue
        try:
            entry = json.loads(line)
            at = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()
        except (ValueError, KeyError, AttributeError):
            continue
        if now - at < CLASH_HOURS * 3600:
            for root in filter(None, map(git_top, edited_paths(entry))):
                e["roots"][root] = max(at, e["roots"].get(root, 0))
    return {r for r, at in e["roots"].items() if now - at < CLASH_HOURS * 3600}


def mark_clashes(rows, now):
    """row["clash"]: checkouts this session and another live one both edited lately."""
    roots = {r["session_id"]: safe(edited_roots, r["session_id"], now, default=set()) for r in rows}
    for r in rows:
        r["clash"] = []
        for root in sorted(roots[r["session_id"]]):
            others = [o["name"] for o in rows if o is not r and root in roots[o["session_id"]]]
            if others:
                r["clash"].append({"folder": os.path.basename(root), "path": root, "with": others})


def build_board():
    now = time.time()
    agents = [a for a in herdr_json("agent", "list")["agents"] if a.get("agent") == "claude"]
    tabs = {t["tab_id"]: t for t in herdr_json("tab", "list").get("tabs", [])}
    with STATE_LOCK:
        state, new_state = load_state(STATE_FILE), {}
        BOARD_STATE.clear()
        BOARD_STATE.update(load_state(BOARD_STATE_FILE))
        rows = [session_row(a, tabs, now, state, new_state) for a in agents]
        # keep entries for sessions briefly gone (e.g. mid-restart) for an hour
        for k, v in state.items():
            if k not in new_state and now - (v.get("gone_at") or now) < 3600:
                new_state[k] = {**v, "gone_at": v.get("gone_at") or now}
        save_state(new_state)
        assign_icons(rows, now)
    for r in rows:
        r["prs"] = open_prs_for(r)
        r["repo"] = git_head(r["cwd"])[0]
    mark_clashes(rows, now)
    order = {"blocked": 0, "idle": 1, "done": 1, "working": 2}
    rows.sort(key=lambda r: (order.get(r["status"], 3), -(r["for"] or 0), r["name"]))
    manager = next((r for r in rows if r["pane"] == CFG["manager_pane"]), None) or \
        next((r for r in rows if r["manager"]), None)
    groups = []
    for dot, key, color in GROUPS:
        members = [r for r in rows if r["group"] == key and not r["manager"]]
        groups.append({"key": key, "dot": dot, "color": color, "sessions": members})
    other = [r for r in rows if r["group"] is None and not r["manager"]]
    if other:
        groups.append({"key": "other", "dot": "", "color": "default", "sessions": other})
    counts = {}
    for r in rows:
        if r["manager"]:
            continue
        k = {"idle": "turn", "done": "turn"}.get(r["status"], r["status"])
        counts[k] = counts.get(k, 0) + 1
    return {"at": now, "manager": manager, "groups": groups, "counts": counts}


def board():
    if BOARD_CACHE["data"] is None or time.time() - BOARD_CACHE["at"] > BOARD_TTL:
        BOARD_CACHE["data"], BOARD_CACHE["at"] = build_board(), time.time()
    return BOARD_CACHE["data"]


def invalidate():
    BOARD_CACHE["data"] = None


# ---------------------------------------------------------------- ANSI -> HTML

CSI_RE = re.compile(r"\x1b\[([0-9;:?<>=]*)([ -/]*[@-~])")
OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
ESC_MISC_RE = re.compile(r"\x1b[()#][0-9A-Za-z]|\x1b[=>78DEHMNOPZc\\]")
CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
BASE16 = ["#1e1e1e", "#e06c75", "#98c379", "#e5c07b", "#61afef", "#c678dd", "#56b6c2", "#d4d4d8",
          "#5c6370", "#ff7b86", "#b5e890", "#ffd580", "#82c4ff", "#de9bf0", "#7fd6e0", "#ffffff"]
DEFAULT_FG, DEFAULT_BG = "#d4d4d8", "#0d1117"


def c256(n):
    n = max(0, min(255, n))
    if n < 16:
        return BASE16[n]
    if n < 232:
        n -= 16
        lv = lambda v: 0 if v == 0 else 55 + v * 40  # noqa: E731
        return "#%02x%02x%02x" % (lv(n // 36), lv(n // 6 % 6), lv(n % 6))
    v = 8 + (n - 232) * 10
    return "#%02x%02x%02x" % (v, v, v)


def apply_sgr(st, params):
    ps = [int(p) if p.isdigit() else 0 for p in re.split(r"[;:]", params)] if params else [0]
    i = 0
    flags = {1: "b", 2: "d", 3: "i", 4: "u", 7: "r", 9: "s"}
    unflags = {22: ("b", "d"), 23: ("i",), 24: ("u",), 27: ("r",), 29: ("s",)}
    while i < len(ps):
        p = ps[i]
        if p == 0:
            st.clear()
        elif p in flags:
            st[flags[p]] = True
        elif p in unflags:
            for k in unflags[p]:
                st.pop(k, None)
        elif 30 <= p <= 37:
            st["fg"] = c256(p - 30)
        elif 90 <= p <= 97:
            st["fg"] = c256(p - 82)
        elif p == 39:
            st.pop("fg", None)
        elif 40 <= p <= 47:
            st["bg"] = c256(p - 40)
        elif 100 <= p <= 107:
            st["bg"] = c256(p - 92)
        elif p == 49:
            st.pop("bg", None)
        elif p in (38, 48):
            key = "fg" if p == 38 else "bg"
            if i + 2 < len(ps) and ps[i + 1] == 5:
                st[key] = c256(ps[i + 2])
                i += 2
            elif i + 4 < len(ps) and ps[i + 1] == 2:
                st[key] = "#%02x%02x%02x" % tuple(min(255, x) for x in ps[i + 2:i + 5])
                i += 4
        i += 1


def style_of(st):
    fg, bg = st.get("fg"), st.get("bg")
    if st.get("r"):
        fg, bg = bg or DEFAULT_BG, fg or DEFAULT_FG
    css = []
    if fg:
        css.append(f"color:{fg}")
    if bg:
        css.append(f"background:{bg}")
    if st.get("b"):
        css.append("font-weight:700")
    if st.get("d"):
        css.append("opacity:.6")
    if st.get("i"):
        css.append("font-style:italic")
    deco = " ".join(x for x, k in (("underline", "u"), ("line-through", "s")) if st.get(k))
    if deco:
        css.append(f"text-decoration:{deco}")
    return ";".join(css)


def ansi_to_html(text):
    text = OSC_RE.sub("", text).replace("\r", "")
    out, st, pos = [], {}, 0

    def emit(chunk):
        chunk = CTRL_RE.sub("", ESC_MISC_RE.sub("", chunk).replace("\x1b", ""))
        if not chunk:
            return
        s, esc = style_of(st), html.escape(chunk)
        out.append(f'<span style="{s}">{esc}</span>' if s else esc)

    for m in CSI_RE.finditer(text):
        emit(text[pos:m.start()])
        if m.group(2) == "m" and not m.group(1).startswith(("?", "<", ">", "=")):
            apply_sgr(st, m.group(1))
        pos = m.end()
    emit(text[pos:])
    return "".join(out)


def strip_trailing_blank(text):
    lines = text.replace("\r", "").split("\n")
    plain = lambda l: CTRL_RE.sub("", CSI_RE.sub("", OSC_RE.sub("", l))).strip()  # noqa: E731
    while lines and not plain(lines[-1]):
        lines.pop()
    return "\n".join(lines)


# ---------------------------------------------------------------- actions

def act_output(pane, lines):
    agent = live_agent(pane)
    lines = max(20, min(2000, lines))
    r = run(["herdr", "pane", "read", pane, "--source", "recent", "--lines", str(lines), "--format", "ansi"])
    if r.returncode != 0:
        raise ApiError(502, "herdr", "could not read the pane")
    return {"html": ansi_to_html(strip_trailing_blank(r.stdout)), "status": agent.get("agent_status")}


KEY_RE = re.compile(r"^(?:(?:ctrl|alt|shift)\+){0,3}(?:[a-z0-9]|enter|esc|tab|backspace|up|down|left|right|space|"
                    r"f[1-9]|f1[0-2]|[\[\]\\/;',.`=-])$")
LAYOUT_CACHE = {}


def pane_cols(pane):
    """Width of the pane in Herdr's layout (cached briefly), so the page can size its font."""
    hit = LAYOUT_CACHE.get(pane)
    if hit and time.time() - hit[0] < 5:
        return hit[1]
    cols = None
    r = run(["herdr", "pane", "layout", "--pane", pane])
    if r.returncode == 0:
        try:
            for p in json.loads(r.stdout)["result"]["layout"]["panes"]:
                if p["pane_id"] == pane:
                    cols = p["rect"]["width"]
        except Exception:
            pass
    LAYOUT_CACHE[pane] = (time.time(), cols)
    return cols


def act_screen(pane, have):
    agent = live_agent(pane)
    r = run(["herdr", "pane", "read", pane, "--source", "visible", "--format", "ansi"])
    if r.returncode != 0:
        raise ApiError(502, "herdr", "could not read the pane")
    digest = hashlib.sha1(r.stdout.encode()).hexdigest()[:16]
    base = {"status": agent.get("agent_status"), "hash": digest, "cols": pane_cols(pane)}
    if have == digest:
        return {**base, "same": True}
    return {**base, "html": ansi_to_html(r.stdout.rstrip("\n"))}


def act_keys(body):
    """Forward the user's own keystrokes / pastes to a pane, in order.

    events: [{"t": "typed text"} | {"k": "ctrl+c"} | {"p": "pasted text"}]
    """
    pane, events = body.get("pane", ""), body.get("events")
    if not isinstance(events, list) or not events or len(events) > 500:
        raise ApiError(400, "bad_events", "events must be a non-empty list")
    live_agent(pane)
    keys = []

    def flush_keys():
        if keys:
            herdr("pane", "send-keys", pane, *keys)
            keys.clear()

    for ev in events:
        if not isinstance(ev, dict):
            raise ApiError(400, "bad_events", "bad event")
        if "k" in ev:
            k = str(ev["k"]).lower()
            if not KEY_RE.match(k):
                raise ApiError(400, "bad_key", f"unsupported key {k!r}")
            keys.append(k)
            continue
        flush_keys()
        if "t" in ev:
            text = CTRL_RE.sub("", str(ev["t"]))[:10000]
            if text:
                herdr("pane", "send-text", pane, text)
        elif "p" in ev:
            text = str(ev["p"]).replace("\r\n", "\n").replace("\x1b", "")[:100000]
            if text:
                herdr("pane", "send-text", pane, "\x1b[200~" + text + "\x1b[201~")
        else:
            raise ApiError(400, "bad_events", "bad event")
    flush_keys()
    return {"ok": True}


def act_tell(body):
    pane, text, force = body.get("pane", ""), (body.get("text") or "").strip(), bool(body.get("force"))
    if not text:
        raise ApiError(400, "empty", "message is empty")
    agent = live_agent(pane)
    gate(agent, allow_busy=force)
    out = tell(pane, text, force=force and agent.get("agent_status") == "working")
    invalidate()
    return {"ok": True, "message": out}


def act_focus(body):
    pane = body.get("pane", "")
    live_agent(pane)
    r = orch_cmd("focus", pane)
    if r.returncode != 0:
        raise ApiError(502, "orch", (r.stderr or r.stdout).strip())
    return {"ok": True, "message": f"focused {pane} in Herdr"}


def act_group(body):
    pane, key = body.get("pane", ""), body.get("group", "")
    group = GROUP_BY_KEY.get(key)
    if not group:
        raise ApiError(400, "bad_group", "unknown group")
    agent = live_agent(pane)
    if is_manager(agent):
        raise ApiError(403, "manager", "the session manager has no group")
    gate(agent, what="a group change")
    tab = tab_info(agent["tab_id"]) or {}
    prefix, _, rest = parse_label(tab.get("label") or "")
    tell(pane, f"/color {group[2]}")
    herdr("tab", "rename", agent["tab_id"], make_label(prefix, group, rest or agent.get("name") or pane))
    invalidate()
    return {"ok": True, "message": f"moved to {group[0]} {group[1]} and set /color {group[2]}"}


def act_rename(body):
    pane, name = body.get("pane", ""), (body.get("name") or "").strip()
    if not orch.NAME_RE.match(name):
        raise ApiError(400, "bad_name", "name must match [a-z][a-z0-9_-]* (max 32 chars)")
    agent = live_agent(pane)
    if is_manager(agent):
        raise ApiError(403, "manager", "the session manager can't be renamed from here")
    other = run(["herdr", "agent", "get", name])
    if other.returncode == 0 and json.loads(other.stdout)["result"]["agent"]["pane_id"] != pane:
        raise ApiError(409, "taken", f"another live agent is already named '{name}'")
    herdr("agent", "rename", pane, name)
    tab = tab_info(agent["tab_id"]) or {}
    prefix, group, _ = parse_label(tab.get("label") or "")
    herdr("tab", "rename", agent["tab_id"], make_label(prefix, group, name))
    invalidate()
    return {"ok": True, "message": f"renamed to {name}"}


def pane_agent(pane):
    r = run(["herdr", "pane", "get", pane])
    if r.returncode != 0:
        return None
    p = json.loads(r.stdout)["result"]["pane"]
    return p if p.get("agent") == "claude" else None


def act_restart(body):
    pane = body.get("pane", "")
    agent = live_agent(pane)
    if is_manager(agent):
        raise ApiError(403, "manager", "the session manager can't be restarted from here")
    sid = (agent.get("agent_session") or {}).get("value") or ""
    name = agent.get("name") or ""
    if not UUID_RE.match(sid):
        raise ApiError(409, "no_session", "Herdr doesn't know this session's id, so it can't be resumed")
    if not orch.NAME_RE.match(name):
        raise ApiError(409, "bad_name", f"agent name {name!r} isn't a plain [a-z0-9_-] name; rename it first")
    gate(agent, what="a restart")
    tab = tab_info(agent["tab_id"]) or {}
    _, group, _ = parse_label(tab.get("label") or "")
    steps = []

    tell(pane, "/exit")
    steps.append("sent /exit")
    deadline = time.time() + 60
    while pane_agent(pane) is not None:
        if time.time() > deadline:
            raise ApiError(504, "exit_timeout", "Claude didn't exit within 60s; check the pane", steps=steps)
        time.sleep(1)
    steps.append("claude exited")
    time.sleep(1)  # let the shell print its prompt
    # sid is a UUID and name matches [a-z][a-z0-9_-]*, so this line is safe to type into the shell.
    herdr("pane", "run", pane, f"claude --resume {sid} -n {name}")
    steps.append(f"ran claude --resume {sid} -n {name}")
    deadline = time.time() + 90
    while True:
        p = pane_agent(pane)
        if p and p.get("agent_status") in ("idle", "done", "blocked"):
            break
        if time.time() > deadline:
            raise ApiError(504, "start_timeout", "Claude didn't come back within 90s; check the pane", steps=steps)
        time.sleep(1)
    herdr("agent", "rename", pane, name)
    steps.append(f"renamed agent back to {name}")
    if group and group[2] != "default":
        try:
            a2 = live_agent(pane)
            gate(a2)
            tell(pane, f"/color {group[2]}")
            steps.append(f"re-applied /color {group[2]}")
        except ApiError as e:
            steps.append(f"skipped /color: {e.message}")
    invalidate()
    return {"ok": True, "message": "restarted on the installed Claude Code", "steps": steps}


def act_close(body):
    pane = body.get("pane", "")
    agent = live_agent(pane)
    if is_manager(agent):
        raise ApiError(403, "manager", "the session manager can't be closed from here")
    tab = tab_info(agent["tab_id"]) or {}
    if tab.get("pane_count", 1) <= 1:
        herdr("tab", "close", agent["tab_id"])
        msg = f"closed tab {agent['tab_id']}"
    else:
        herdr("pane", "close", pane)
        msg = f"closed pane {pane} (its tab has other panes)"
    invalidate()
    return {"ok": True, "message": msg}


def find_tab_by_label(label):
    for t in herdr_json("tab", "list").get("tabs", []):
        if t.get("label") == label and t.get("workspace_id") == CFG["workspace"]:
            return t
    return None


def wait_sendable(pane, seconds=15):
    deadline = time.time() + seconds
    last = None
    while time.time() < deadline:
        try:
            gate(live_agent(pane))
            return None
        except ApiError as e:
            last = e
        time.sleep(1)
    return last


def act_new(body):
    name = (body.get("name") or "").strip()
    cwd = os.path.abspath(os.path.expanduser((body.get("cwd") or DEFAULT_CWD).strip()))
    group = GROUP_BY_KEY.get(body.get("group", ""))
    prompt = (body.get("prompt") or "").strip()
    if not orch.NAME_RE.match(name):
        raise ApiError(400, "bad_name", "name must match [a-z][a-z0-9_-]* (max 32 chars)")
    if not os.path.isdir(cwd):
        raise ApiError(400, "bad_cwd", f"{cwd} is not a directory")
    if not group:
        raise ApiError(400, "bad_group", "pick a group")
    if run(["herdr", "agent", "get", name]).returncode == 0:
        raise ApiError(409, "taken", f"an agent named '{name}' is already live")

    # Open without the prompt so /color lands while the session is still idle, then send the prompt.
    r = orch_cmd("new", name, cwd, "--trust", timeout=180)  # the user asked for every UI session to trust its folder
    out = (r.stdout + r.stderr).strip()
    tab = safe(find_tab_by_label, name, default=None)
    if tab:
        safe(herdr, "tab", "rename", tab["tab_id"], make_label("", group, name))
    invalidate()
    if r.returncode == 3:
        m = re.search(r"\b(w[A-Za-z0-9]+:p[A-Za-z0-9]+)\b", out)
        return {"ok": False, "trust": True, "pane": m.group(1) if m else None, "prompt": prompt,
                "message": "Claude is waiting on the folder-trust prompt (this folder's origin isn't in trusted_remotes). "
                           "Answer it in Herdr, then set /color and send the prompt from the session panel."}
    if r.returncode != 0:
        raise ApiError(502, "orch", out.removeprefix("orch: ") or "orch.py new failed")
    got = run(["herdr", "agent", "get", name])
    if got.returncode != 0:
        raise ApiError(502, "gone", f"orch.py reported success but no agent named '{name}' is live: {out}")
    pane = json.loads(got.stdout)["result"]["agent"]["pane_id"]
    notes = [out]
    if group[2] != "default":
        err = wait_sendable(pane)
        if err:
            notes.append(f"skipped /color: {err.message}")
        else:
            tell(pane, f"/color {group[2]}")
            notes.append(f"set /color {group[2]}")
    if prompt:
        time.sleep(1)
        err = wait_sendable(pane)
        if err:
            return {"ok": False, "pane": pane, "prompt": prompt, "notes": notes,
                    "message": f"Session opened but the prompt wasn't sent: {err.message}"}
        tell(pane, prompt)
        notes.append("sent the prompt")
    invalidate()
    return {"ok": True, "pane": pane, "message": f"started {name} in {pane}", "notes": notes}


def act_ask(body):
    text = (body.get("text") or "").strip()
    if not text:
        raise ApiError(400, "empty", "message is empty")
    try:
        agent = live_agent(CFG["manager_pane"])
    except ApiError:
        raise ApiError(404, "gone", f"the session manager isn't live in {CFG['manager_pane']}")
    gate(agent, allow_busy=False)  # never mid-turn, never over a draft
    out = tell(agent["pane_id"], text)
    invalidate()
    return {"ok": True, "message": out}


# ---------------------------------------------------------------- embedded terminal (ttyd)

TTYD = shutil.which("ttyd")
TERM_DIR = os.path.join(os.environ.get("TMPDIR", "/tmp"), "herdr-ui-term")
TERMS = {}  # slug -> {"proc", "sock", "pane"}
TERMS_LOCK = threading.Lock()
SLUG_RE = re.compile(r"^(w[A-Za-z0-9]+-p[A-Za-z0-9]+|shell)$")
COOKIE = "herdr_ui_token"


def term_alive(t):
    return t and t["proc"].poll() is None and os.path.exists(t["sock"])


def ensure_term(pane):
    """Start (or reuse) a ttyd on a private Unix socket running `herdr agent attach <pane>`.

    ttyd exits by itself when its last browser client disconnects (-q), which detaches from the
    session and lets Herdr restore the pane's own size.
    """
    if not TTYD:
        raise ApiError(501, "no_ttyd", "ttyd is not installed (brew install ttyd)")
    live_agent(pane)
    slug = pane.replace(":", "-")
    with TERMS_LOCK:
        t = TERMS.get(slug)
        if term_alive(t):
            return {"url": f"/term/{slug}/", "started": False}
        os.makedirs(TERM_DIR, mode=0o700, exist_ok=True)
        os.chmod(TERM_DIR, 0o700)
        sock = os.path.join(TERM_DIR, slug + ".sock")
        try:
            os.unlink(sock)
        except FileNotFoundError:
            pass
        argv = [TTYD, "-i", sock, "-W", "-O", "-q", "-b", f"/term/{slug}", "-d", "3",
                "-t", "fontSize=13", "-t", "fontFamily=SF Mono, Menlo, Monaco, monospace",
                "-t", 'theme={"background":"#0d1117","foreground":"#d4d4d8"}',
                "-t", "disableLeaveAlert=true", "-t", "disableResizeOverlay=true", "-t", f"titleFixed={pane}",
                "herdr", "agent", "attach", pane]
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        deadline = time.time() + 5
        while not os.path.exists(sock):
            if proc.poll() is not None or time.time() > deadline:
                proc.kill()
                raise ApiError(502, "ttyd", "ttyd didn't start")
            time.sleep(0.05)
        TERMS[slug] = {"proc": proc, "sock": sock, "pane": pane}
        return {"url": f"/term/{slug}/", "started": True}


def tmux_bin():
    return shutil.which("tmux") or next((t for t in ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux") if os.access(t, os.X_OK)), None)


def tmux_conf_path():
    return os.path.join(os.path.dirname(TOKEN_FILE), "tmux.conf")


def write_tmux_conf(shell):
    with open(tmux_conf_path(), "w") as f:
        f.write("set -g status off\nset -g mouse on\nset -g history-limit 50000\n"
                "set -g window-size latest\nset -g default-terminal xterm-256color\n"
                f"set -g default-shell {shell}\nset -g escape-time 10\n")


def tmux_args(*args):
    return [tmux_bin(), "-L", "session-board", "-f", tmux_conf_path(), *args]


def tmux_ensure_session():
    if run(tmux_args("has-session", "-t", "shell")).returncode != 0:
        run(tmux_args("new-session", "-d", "-s", "shell", "-n", "home", "-c", os.path.expanduser("~")))
        return
    names = run(tmux_args("list-windows", "-t", "shell", "-F", "#{window_name}")).stdout.split()
    if "home" not in names:  # a shell from before per-folder windows existed becomes the home window
        run(tmux_args("rename-window", "-t", "shell:^", "home"))


def shell_window(pane):
    """Switch the shared terminal to the window for this session's folder (created the first time),
    or to the 'home' window when no session is open. Only switches windows: never types into a shell."""
    if not tmux_bin():
        return {"window": None, "cwd": None}
    if pane:
        agent = live_agent(pane)
        cwd = agent.get("cwd") or ""
        if not os.path.isdir(cwd):
            cwd = os.path.expanduser("~")
        name = re.sub(r"[^A-Za-z0-9_-]", "-", agent.get("name") or pane.replace(":", "-"))[:40] or "session"
    else:
        cwd, name = os.path.expanduser("~"), "home"
    tmux_ensure_session()
    r = run(tmux_args("new-window", "-S", "-t", "shell:", "-n", name, "-c", cwd))  # -S: select it if it exists
    if r.returncode != 0:
        raise ApiError(502, "tmux", (r.stderr or r.stdout).strip()[:200] or "tmux failed")
    return {"window": name, "cwd": cwd}


def act_shell(body):
    out = ensure_shell()
    if "pane" in body:
        out.update(shell_window(body.get("pane") or ""))
    return out


def ensure_shell():
    """A plain login shell for the page's Terminal block: ttyd on a private Unix socket, reached only
    through the token-cookie proxy at /term/shell/. Each browser connection gets its own fresh shell in the
    home folder, which ends when that page closes or reloads; ttyd exits with its last client (-q), so a
    server restart never leaves one behind, and the page starts it again when needed."""
    if not TTYD:
        raise ApiError(501, "no_ttyd", "ttyd is not installed (brew install ttyd)")
    with TERMS_LOCK:
        t = TERMS.get("shell")
        if term_alive(t):
            return {"url": "/term/shell/", "started": False}
        os.makedirs(TERM_DIR, mode=0o700, exist_ok=True)
        os.chmod(TERM_DIR, 0o700)
        sock = os.path.join(TERM_DIR, "shell.sock")
        try:
            os.unlink(sock)
        except FileNotFoundError:
            pass
        shell = os.environ.get("SHELL") or "/bin/zsh"
        if not os.path.isabs(shell) or not os.access(shell, os.X_OK):
            shell = "/bin/zsh"
        tmux = tmux_bin()
        if tmux:
            # Long-lived shells on the page's own tmux server (-L session-board, separate from any other tmux):
            # every browser connection attaches to the same session, so reloads and hiding only detach.
            write_tmux_conf(shell)
            tmux_ensure_session()
            run_cmd = tmux_args("attach-session", "-t", "shell")
        else:
            run_cmd = [shell, "-l"]
        argv = [TTYD, "-i", sock, "-W", "-q", "-b", "/term/shell", "-d", "3", "-w", os.path.expanduser("~"),
                "-t", "fontSize=12", "-t", "fontFamily=SF Mono, Menlo, Monaco, monospace",
                "-t", 'theme={"background":"#0d1117","foreground":"#d4d4d8"}',
                "-t", "disableLeaveAlert=true", "-t", "disableResizeOverlay=true", "-t", "titleFixed=Terminal",
                *run_cmd]
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True, cwd=os.path.expanduser("~"))
        deadline = time.time() + 5
        while not os.path.exists(sock):
            if proc.poll() is not None or time.time() > deadline:
                proc.kill()
                raise ApiError(502, "ttyd", "ttyd didn't start")
            time.sleep(0.05)
        TERMS["shell"] = {"proc": proc, "sock": sock, "pane": "shell"}
        return {"url": "/term/shell/", "started": True}


def stop_terms():
    with TERMS_LOCK:
        for t in TERMS.values():
            if t["proc"].poll() is None:
                t["proc"].terminate()
        TERMS.clear()


def load_icons():
    try:
        with open(ICONS_FILE) as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("sessions"), dict):
            return data
    except Exception:
        pass
    return {"seeded": False, "sessions": {}}


def save_icons(data):
    os.makedirs(os.path.dirname(ICONS_FILE), exist_ok=True)
    tmp = f"{ICONS_FILE}.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, ICONS_FILE)


# ---------------------------------------------------------------- branch / PR / CI per session (read-only)
# The branch and GitHub repo come from reading .git files (no git commands). PRs come from read-only
# GitHub's search (gh api graphql), fetched in the background and cached, so the board never waits on GitHub.
PR_TTL = 90
_pr_lock = threading.Lock()
_pr_sem = threading.Semaphore(2)
# Ticket keys in session names: only the projects listed in jira.ticket_prefixes (none: no matching).
TICKET_PREFIXES = [p for p in CONFIG["jira"]["ticket_prefixes"] if re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,14}", p)]
TICKET_IN_NAME_RE = re.compile(rf"(?:^|[^a-z0-9])((?:{'|'.join(TICKET_PREFIXES)})-[0-9]{{1,7}})(?![0-9])", re.I) \
    if TICKET_PREFIXES else None


def git_head(cwd):
    """(repo 'owner/name' on github.com or None, branch or None) for a folder, from its .git files."""
    d = os.path.abspath(cwd or "/")
    while True:
        g = os.path.join(d, ".git")
        if os.path.exists(g):
            break
        if d == os.path.dirname(d):
            return None, None
        d = os.path.dirname(d)
    try:
        gitdir = g
        if os.path.isfile(g):  # worktree: "gitdir: <path>"
            with open(g) as f:
                gitdir = os.path.normpath(os.path.join(d, f.read().split("gitdir:", 1)[1].strip()))
        with open(os.path.join(gitdir, "HEAD")) as f:
            head = f.read().strip()
        branch = head[len("ref: refs/heads/"):] if head.startswith("ref: refs/heads/") else None
        common = gitdir
        if os.path.exists(os.path.join(gitdir, "commondir")):
            with open(os.path.join(gitdir, "commondir")) as f:
                common = os.path.normpath(os.path.join(gitdir, f.read().strip()))
        with open(os.path.join(common, "config")) as f:
            cfg = f.read()
        m = re.search(r'\[remote "origin"\][^\[]*?url\s*=\s*(\S+)', cfg)
        repo = None
        if m:
            u = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", m.group(1))
            repo = u.group(1) if u else None
        return repo, branch
    except Exception:
        return None, None


MAIN_CI_DAYS = 14  # the main-branch CI card also covers repos where I merged a PR in the last N days
REVIEWS_MAX = 20
BOT_RE = re.compile(r"renovate|dependabot|\bbot\b|-bot$", re.I)
MY_PRS_QUERY = """query {
  viewer { login }
  reviews: search(query: "is:pr is:open draft:false review-requested:@me -author:@me archived:false sort:updated-desc", type: ISSUE, first: 50) {
    issueCount
    nodes { ... on PullRequest {
      number title url createdAt updatedAt headRefName baseRefName additions deletions
      author { login } repository { nameWithOwner }
      reviewRequests(first: 20) { nodes { requestedReviewer { ... on User { login } ... on Team { name } } } }
      commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
    } }
  }
  merged: search(query: "is:pr is:merged author:@me archived:false merged:>=%s sort:updated-desc", type: ISSUE, first: 100) {
    nodes { ... on PullRequest { repository { nameWithOwner } } }
  }
  search(query: "is:pr is:open author:@me archived:false", type: ISSUE, first: 100) {
    nodes { ... on PullRequest {
      number title url isDraft createdAt updatedAt headRefName baseRefName reviewDecision
      mergeable mergeStateStatus additions deletions
      repository { nameWithOwner }
      reviewRequests(first: 10) { nodes { requestedReviewer { ... on User { login } ... on Team { name } } } }
      commits(last: 1) { nodes { commit { statusCheckRollup { state
        contexts(first: 100) { nodes {
          __typename
          ... on CheckRun { name conclusion detailsUrl }
          ... on StatusContext { context state targetUrl } } } } } } }
    } }
  }
}"""
_my_prs = {"at": 0.0, "list": [], "running": False, "error": "", "main_ci": [], "reviews": [], "reviews_total": 0}


def ci_state(rollup):
    st = ((rollup or {}).get("state") or "").upper()
    return "fail" if st in ("FAILURE", "ERROR") else "pending" if st in ("PENDING", "EXPECTED") else "ok" if st == "SUCCESS" else None


def main_ci_url(repo, branch, urls):
    """The page listing a branch's CI runs, on whichever CI its checks point to (CircleCI, GitHub Actions, else its commits)."""
    q = quote(branch, safe="")
    if any(u.startswith("https://app.circleci.com/") for u in urls):
        m = next(filter(None, (re.match(r"https://app\.circleci\.com/pipelines/([\w.-]+/[\w.-]+/[\w.-]+)", u) for u in urls)), None)
        return f"https://app.circleci.com/pipelines/{m.group(1) if m else 'github/' + repo}?branch={q}"
    if any(u.startswith(f"https://github.com/{repo}/actions/") for u in urls):
        return f"https://github.com/{repo}/actions?query=branch%3A{q}"
    return f"https://github.com/{repo}/commits/{quote(branch)}"


def fetch_main_ci(repos):
    """CI state of the default branch's latest commit in each repo (read-only)."""
    repos = [r for r in repos if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", r)][:30]
    if not repos:
        return []
    parts = []
    for i, repo in enumerate(repos):
        owner, name = repo.split("/")
        parts.append(f'''r{i}: repository(owner: "{owner}", name: "{name}") {{ defaultBranchRef {{ name target {{ ... on Commit {{
          statusCheckRollup {{ state contexts(first: 100) {{ nodes {{ __typename
            ... on CheckRun {{ detailsUrl }} ... on StatusContext {{ targetUrl }} }} }} }} }} }} }} }}''')
    r = run(["gh", "api", "graphql", "-f", "query=query { " + "\n".join(parts) + " }"], timeout=40)
    try:  # one unreadable repo makes gh exit 1 but still print the others
        data = json.loads(r.stdout).get("data") or {}
    except ValueError:
        raise RuntimeError((r.stderr or r.stdout).strip()[:200])
    out = []
    for i, repo in enumerate(repos):
        ref = (data.get(f"r{i}") or {}).get("defaultBranchRef")
        if not ref:
            continue
        roll = (ref.get("target") or {}).get("statusCheckRollup") or {}
        if not ci_state(roll):
            continue  # no CI on the latest commit: nothing to show or open
        urls = [c.get("detailsUrl") or c.get("targetUrl") or "" for c in ((roll.get("contexts") or {}).get("nodes") or [])]
        out.append({"repo": repo, "branch": ref["name"], "ci": ci_state(roll), "url": main_ci_url(repo, ref["name"], urls)})
    return out


def review_requests(data):
    """Open PRs of others waiting for my review: those asking me by name, then people's, then bots', newest first."""
    me = (data.get("viewer") or {}).get("login") or ""
    found = data.get("reviews") or {}
    out = []
    for p in found.get("nodes") or []:
        if not p.get("number"):
            continue
        asked = [n.get("requestedReviewer") or {} for n in ((p.get("reviewRequests") or {}).get("nodes") or [])]
        out.append({"number": p["number"], "title": p.get("title", ""), "url": p.get("url", ""),
                    "repo": (p.get("repository") or {}).get("nameWithOwner", ""), "author": (p.get("author") or {}).get("login", ""),
                    "branch": p.get("headRefName", ""), "base": p.get("baseRefName", ""),
                    "plus": p.get("additions") or 0, "minus": p.get("deletions") or 0,
                    "created": p.get("createdAt", ""), "updated": p.get("updatedAt", ""),
                    "ci": ci_state((((p.get("commits") or {}).get("nodes") or [{}])[0].get("commit") or {}).get("statusCheckRollup")),
                    "me": bool(me) and any(a.get("login") == me for a in asked),
                    "teams": [a["name"] for a in asked if a.get("name")]})
    out.sort(key=lambda p: (not p["me"], bool(BOT_RE.search(p["author"]))))  # stable: keeps newest first within each
    return out[:REVIEWS_MAX], found.get("issueCount") or len(out)


def fetch_my_prs():
    """All my open PRs on GitHub in one read-only GraphQL search."""
    try:
        since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - MAIN_CI_DAYS * 86400))
        with _pr_sem:
            r = run(["gh", "api", "graphql", "-f", f"query={MY_PRS_QUERY % since}"], timeout=40)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[:200])
        data = json.loads(r.stdout).get("data") or {}
        nodes = (data.get("search") or {}).get("nodes") or []
        merged = (data.get("merged") or {}).get("nodes") or []
        out = []
        for p in nodes:
            if not p.get("number"):
                continue
            roll = ((((p.get("commits") or {}).get("nodes") or [{}])[0].get("commit") or {}).get("statusCheckRollup") or {})
            failed = []
            for c in ((roll.get("contexts") or {}).get("nodes") or []):
                if c.get("__typename") == "StatusContext" and (c.get("state") or "").upper() in ("FAILURE", "ERROR"):
                    failed.append({"name": (c.get("context") or "").removeprefix("ci/circleci: "), "url": c.get("targetUrl") or ""})
                elif c.get("__typename") == "CheckRun" and (c.get("conclusion") or "").upper() in ("FAILURE", "TIMED_OUT", "STARTUP_FAILURE", "ACTION_REQUIRED"):
                    failed.append({"name": c.get("name") or "", "url": c.get("detailsUrl") or ""})
            out.append({"number": p["number"], "url": p["url"], "title": p.get("title", ""),
                        "repo": (p.get("repository") or {}).get("nameWithOwner", ""), "branch": p.get("headRefName", ""),
                        "draft": bool(p.get("isDraft")), "review": p.get("reviewDecision") or "",
                        "ci": ci_state(roll),
                        "updated": p.get("updatedAt", ""), "created": p.get("createdAt", ""),
                        "failed": [f for f in failed if f["url"].startswith("https://")][:10],
                        "base": p.get("baseRefName", ""), "mergeable": p.get("mergeable") or "",
                        "merge_state": p.get("mergeStateStatus") or "",
                        "plus": p.get("additions") or 0, "minus": p.get("deletions") or 0,
                        "reviewers": [(n.get("requestedReviewer") or {}).get("login") or (n.get("requestedReviewer") or {}).get("name") or ""
                                      for n in ((p.get("reviewRequests") or {}).get("nodes") or [])]})
        with _pr_lock:
            _my_prs.update(at=time.time(), list=out, error="")
            _my_prs["reviews"], _my_prs["reviews_total"] = review_requests(data)
        repos = sorted({n for p in nodes + merged if (n := (p.get("repository") or {}).get("nameWithOwner"))}, key=str.lower)
        try:
            with _pr_sem:
                main_ci = fetch_main_ci(repos)
            with _pr_lock:
                _my_prs["main_ci"] = main_ci
        except Exception as e:  # keep the last known states; the PR list is still good
            print(f"main-branch CI: {e}", file=sys.stderr)
    except Exception as e:
        with _pr_lock:
            _my_prs.update(at=time.time(), error=str(e))
    finally:
        with _pr_lock:
            _my_prs["running"] = False


def my_prs(force=False):
    """All my open PRs, for the GitHub tab (read-only; never merges)."""
    with _pr_lock:
        stale = time.time() - _my_prs["at"] > (5 if force else PR_TTL)
    if stale:
        with _pr_lock:
            busy = _my_prs["running"]
            _my_prs["running"] = True
        if not busy:
            fetch_my_prs()  # the tab asked: fetch now rather than in the background
    with _pr_lock:
        if _my_prs["error"] and not _my_prs["list"]:
            raise ApiError(502, "github", f"GitHub search failed: {_my_prs['error']}")
        return {"prs": list(_my_prs["list"]), "fetched_at": _my_prs["at"], "error": _my_prs["error"],
                "main_ci": list(_my_prs["main_ci"]), "reviews": list(_my_prs["reviews"]), "reviews_total": _my_prs["reviews_total"]}


def act_pr_ready(body):
    """Mark one of my open draft PRs ready for review (`gh pr ready`). The only GitHub write the page does."""
    repo, number = body.get("repo"), body.get("number")
    if not isinstance(repo, str) or not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo) or not isinstance(number, int):
        raise ApiError(400, "bad_pr", "bad repo or PR number")
    with _pr_lock:
        pr = next((p for p in _my_prs["list"] if p["repo"] == repo and p["number"] == number), None)
    if not pr:
        raise ApiError(403, "not_mine", f"{repo}#{number} isn't one of your open PRs")
    if not pr["draft"]:
        raise ApiError(409, "not_draft", f"{repo}#{number} is already ready for review")
    r = run(["gh", "pr", "ready", str(number), "--repo", repo], timeout=60)
    if r.returncode != 0:
        raise ApiError(502, "github", f"GitHub refused: {(r.stderr or r.stdout).strip()[:300]}")
    with _pr_lock:
        _my_prs["running"] = True
    fetch_my_prs()
    invalidate()
    return {"ok": True, "message": f"{repo.split('/')[-1]}#{number} is ready for review"}


def open_prs_for(row):
    """The open PRs of mine that belong to this session: same repo and branch, or the ticket key in the PR's branch or title."""
    with _pr_lock:
        if time.time() - _my_prs["at"] > PR_TTL and not _my_prs["running"]:
            _my_prs["running"] = True
            threading.Thread(target=fetch_my_prs, daemon=True).start()
        prs = list(_my_prs["list"])
    repo, branch = git_head(row.get("cwd"))
    m = TICKET_IN_NAME_RE.search(row.get("name") or "") if TICKET_IN_NAME_RE else None
    key = m.group(1).lower() if m else None
    mine = []
    for p in prs:
        same_branch = repo and branch and branch not in ("main", "master", "develop") and p["repo"] == repo and p["branch"] == branch
        by_key = key and re.search(rf"(?<![a-z0-9]){re.escape(key)}(?![0-9])", (p["branch"] + " " + p["title"]).lower())
        if same_branch or by_key:
            mine.append(p)
    return sorted(mine, key=lambda p: p["updated"], reverse=True)


def assign_icons(rows, now):
    """Every session has an icon, and gets a new random one (never the one it just had) each time it
    starts a new turn: going to "working" from any other status. The session manager always keeps the basketball."""
    data, changed = load_icons(), False
    sessions = data["sessions"]
    live = {r["session_id"] for r in rows}
    for r in rows:
        if r["manager"]:
            r["icon"] = MANAGER_ICON
            continue
        e = sessions.get(r["session_id"])
        if e is None or e.get("icon") not in SESSION_ICONS:  # the ball is the manager's: give older holders another
            counts = {n: 0 for n in SESSION_ICONS}
            for sid in live:
                ic = (sessions.get(sid) or {}).get("icon")
                if ic in counts:
                    counts[ic] += 1
            least = min(counts.values())
            e = {"icon": secrets.choice([n for n in SESSION_ICONS if counts[n] == least]), "seen": now}
            sessions[r["session_id"]] = e
            changed = True
        elif r["status"] == "working" and e.get("status") not in (None, "working"):
            e["icon"] = secrets.choice([n for n in SESSION_ICONS if n != e["icon"]])  # new turn, new icon
            changed = True
        elif now - e.get("seen", 0) > 600:
            e["seen"] = now
            changed = True
        if e.get("status") != r["status"]:
            e["status"] = r["status"]
            changed = True
        r["icon"] = e["icon"]
    for sid in [k for k, v in sessions.items() if now - v.get("seen", 0) > ICON_FORGET_AFTER]:
        del sessions[sid]
        changed = True
    if changed:
        save_icons(data)


def act_icons_seed(body):
    """One-time migration: adopt the icons the user's browser was already showing."""
    seen = body.get("icons")
    if not isinstance(seen, dict):
        raise ApiError(400, "bad_icons", "icons must be an object")
    with STATE_LOCK:
        data = load_icons()
        if data.get("seeded"):
            return {"ok": True, "adopted": 0}
        n = 0
        for sid, icon in list(seen.items())[:500]:
            if isinstance(sid, str) and icon in ICON_NAMES:
                data["sessions"][sid] = {"icon": icon, "seen": time.time()}
                n += 1
        if n:
            data["seeded"] = True
            save_icons(data)
    invalidate()
    return {"ok": True, "adopted": n}


ONCALL_FILE = expand(CONFIG["oncall"]["file"])


def oncall():
    """Upcoming PagerDuty shifts, written by Claude from the PagerDuty MCP (the server has no PD access)."""
    try:
        with open(ONCALL_FILE) as f:
            return json.load(f)
    except Exception:
        return {"shifts": []}


# ---------------------------------------------------------------- Calendar: my next days (read-only)
# Google's "Secret address in iCal format". Whoever has it can read the whole calendar, so it's only in the
# login Keychain: never in the config, an error message, or anything sent to the page.
class LocalZone(tzinfo):
    """This Mac's time zone, whatever it is on each date (summer time included)."""
    def utcoffset(self, dt):
        return dt.replace(tzinfo=None).astimezone().utcoffset() if dt else None

    def dst(self, dt):
        return None

    def tzname(self, dt):
        return "local"


LOCAL_TZ = LocalZone()
CAL_KEYCHAIN = "herdr-session-board-calendar"
CAL_ON = bool(CONFIG["calendar"]["enabled"])
CAL_DAYS = max(1, min(31, int(CONFIG["calendar"]["days"])))
CAL_FILE = expand(CONFIG["calendar"]["file"]) if CONFIG["calendar"]["source"] == "file" else ""
CAL_STALE = 24 * 3600  # a file older than this gets a warning
CAL_TTL = 300  # seconds between reads
CAL_RETRY = 60  # and after a failed one
CAL_URL_RE = re.compile(r"https://calendar\.google\.com/calendar/ical/([^/\s]+)/private-[^/\s]+/basic\.ics")
_cal = {"at": 0.0, "tried": 0.0, "feeds": [], "error": "", "code": "", "day": None, "events": [], "skipped": 0}
_cal_lock = threading.Lock()


def calendar_feed(account):
    """(one calendar as iCal text, its address). account: whose address in the Keychain. Raises ApiError."""
    import urllib.error, urllib.request
    r = run(["security", "find-generic-password", "-s", CAL_KEYCHAIN, "-a", account, "-w"])
    if r.returncode != 0:
        raise ApiError(502, "calendar_setup", "No calendar address in the Keychain yet.")
    url = r.stdout.strip()
    m = CAL_URL_RE.fullmatch(url)
    if not m:
        raise ApiError(502, "calendar_setup", "What's in the Keychain isn't a Google Calendar secret iCal address.")
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            feed = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):
            raise ApiError(502, "calendar_setup", f"Google refused the address ({e.code}): it was reset, or your organization turned secret addresses off.")
        raise ApiError(502, "calendar", f"Google Calendar answered with an error ({e.code}).")
    except Exception as e:  # the reason only: str(e) could hold the address
        raise ApiError(502, "calendar", f"Can't reach Google Calendar ({type(getattr(e, 'reason', e)).__name__}).")
    if not feed.lstrip().startswith("BEGIN:VCALENDAR"):
        raise ApiError(502, "calendar", "Google sent something that isn't a calendar.")
    return feed, unquote(m[1])


def calendar_file():
    """my_calendar from the file Claude writes (scripts/calfile.py), for when there is no secret address."""
    out = {"events": [], "days": CAL_DAYS, "fetched_at": None, "skipped": 0, "error": "", "code": "", "source": "file"}
    try:
        with open(CAL_FILE, encoding="utf-8") as f:
            d = json.load(f)
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        lo, hi = today.timestamp(), (today + timedelta(days=CAL_DAYS + 1)).timestamp()
        out["events"] = [e for e in d["events"] if e["start"] < hi and (e["end"] > lo or e["start"] == e["end"] >= lo)]
        out["fetched_at"] = d["fetched_at"]
        if time.time() - d["fetched_at"] > CAL_STALE or d["until"] < hi:
            out.update(code="calendar_stale", error="This copy of your calendar is old: ask Claude to refresh the board's calendar.")
    except FileNotFoundError:
        out.update(code="calendar_file", error="No copy of your calendar yet: ask Claude to refresh the board's calendar.")
    except (OSError, ValueError, KeyError, TypeError):
        out.update(events=[], fetched_at=None, code="calendar_file", error="The copy of your calendar can't be read: ask Claude to refresh the board's calendar.")
    return out


def my_calendar(force=False):
    """The events from today's midnight on, for CAL_DAYS days after today. After a failed read: the last good list, plus the error."""
    if not CAL_ON:
        raise ApiError(404, "calendar_off", "The calendar isn't set up: set calendar.enabled in the config.")
    if CAL_FILE:
        return calendar_file()
    with _cal_lock:
        now = time.time()
        if force or now - _cal["at"] > CAL_TTL and now - _cal["tried"] > CAL_RETRY:
            _cal["tried"] = now
            try:
                feeds = []
                for c in calendars(CONFIG):
                    name = c["name"]
                    feeds.append((c, *calendar_feed("ical" if c["id"] == "primary" else c["id"])))
                _cal.update(feeds=feeds, at=now, error="", code="", day=None)
            except ApiError as e:
                _cal.update(error=f"{name}: {e.message}", code=e.code)
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        if _cal["feeds"] and _cal["day"] != today:
            hi = (today + timedelta(days=CAL_DAYS + 1)).timestamp()
            read = [(c, *ics.events_between(feed, today.timestamp(), hi, LOCAL_TZ, me)) for c, feed, me in _cal["feeds"]]
            _cal["events"], _cal["skipped"] = ics.merge([(c, events) for c, events, _ in read]), sum(n for *_, n in read)
            _cal["day"] = today
        return {"events": _cal["events"], "days": CAL_DAYS, "fetched_at": _cal["at"] or None, "skipped": _cal["skipped"],
                "error": _cal["error"], "code": _cal["code"]}


# ---------------------------------------------------------------- Jira: my open tickets (read-only)
# Two logins, picked by jira.auth in the config; both live in the login Keychain, never in the config:
#   acli       acli's OAuth token; it lasts ~1h and any acli command refreshes it.
#   api_token  a Jira API token the user made, stored as service JIRA_KEYCHAIN, account = jira.email.
JIRA_KEYCHAIN = "herdr-session-board-jira"
JIRA_AUTH = CONFIG["jira"]["auth"] or "acli"
JIRA_EMAIL = CONFIG["jira"]["email"]
JIRA_SITE = CONFIG["jira"]["site"].rstrip("/")
JIRA_CLOUD = CONFIG["jira"]["cloud_id"]
JIRA_ACCOUNT = CONFIG["jira"]["account_id"]
JIRA_ON = bool(JIRA_SITE and (JIRA_EMAIL if JIRA_AUTH == "api_token" else JIRA_CLOUD and JIRA_ACCOUNT))
# Default: everything open, plus what's already done in the active sprint (to see the whole sprint).
JIRA_JQL = CONFIG["jira"]["jql"]
JIRA_SPRINT_FIELD = CONFIG["jira"]["sprint_field"]


def pick_sprint(sprints):
    """The sprint a ticket belongs to now: an active one, else the next future one, else none (backlog)."""
    sprints = [x for x in (sprints or []) if isinstance(x, dict)]
    for state in ("active", "future"):
        found = [x for x in sprints if x.get("state") == state]
        if found:
            x = sorted(found, key=lambda x: x.get("startDate") or "9999")[0]
            return {"id": x.get("id"), "name": x.get("name", ""), "state": state,
                    "start": x.get("startDate", ""), "end": x.get("endDate", ""), "board": x.get("boardId")}
    return None
_jira = {"at": 0.0, "data": None}
_jira_lock = threading.Lock()


def jira_acli_token():
    r = run(["security", "find-generic-password", "-s", "acli", "-a", f"jira:{JIRA_CLOUD}:{JIRA_ACCOUNT}", "-w"])
    if r.returncode != 0:
        raise ApiError(502, "jira_auth", "No Jira login found: run `acli jira auth login` in a terminal.")
    try:
        import base64, gzip
        raw = base64.b64decode(r.stdout.strip().removeprefix("go-keyring-base64:"))
        return json.loads(gzip.decompress(raw))["access_token"]
    except Exception:
        raise ApiError(502, "jira_auth", "Couldn't read acli's Jira login: run `acli jira auth login` in a terminal.")


JIRA_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{1,14}-[0-9]{1,7}$")


def jira_api_token():
    r = run(["security", "find-generic-password", "-s", JIRA_KEYCHAIN, "-a", JIRA_EMAIL, "-w"])
    if r.returncode != 0 or not r.stdout.strip():
        raise ApiError(502, "jira_auth", f"No Jira API token in the Keychain for {JIRA_EMAIL}: see \"Jira login\" in the README.")
    return r.stdout.strip()


def jira_request(base, auth, method, path, body):
    """One HTTP request to Jira. Returns (status, json-or-None, error-text)."""
    import urllib.request, urllib.error
    req = urllib.request.Request(
        f"{base}{path}" if path.startswith("/rest/") else f"{base}/rest/api/3{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": auth, "Accept": "application/json", "Content-Type": "application/json"},
        method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            # Jira may answer a bad API token as an anonymous visitor (200, no tickets) and only say so here.
            if "AUTHENTICATED_FAILED" in (resp.headers.get("X-Seraph-Loginreason") or ""):
                return 401, None, ""
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None), ""
    except urllib.error.HTTPError as e:
        if "AUTHENTICATED_FAILED" in (e.headers.get("X-Seraph-Loginreason") or ""):
            return 401, None, ""
        try:
            err = json.loads(e.read() or b"{}")
            text = "; ".join(err.get("errorMessages", []) + [f"{k}: {v}" for k, v in (err.get("errors") or {}).items()])
        except Exception:
            text = ""
        return e.code, None, text
    except Exception as e:
        raise ApiError(502, "jira", f"Can't reach Jira: {e}")


def jira_call(method, path, body=None):
    """One Jira REST call with the configured login. Returns (status, json-or-None, error-text)."""
    if JIRA_AUTH not in ("acli", "api_token"):
        raise ApiError(502, "jira_auth", f'Unknown jira.auth "{JIRA_AUTH}" in the config: use "acli" or "api_token".')
    if not JIRA_ON:
        need = "jira.site and jira.email" if JIRA_AUTH == "api_token" else "jira.site, jira.cloud_id and jira.account_id"
        raise ApiError(404, "jira_off", f"Jira isn't set up: add {need} to the config.")
    gateway = f"https://api.atlassian.com/ex/jira/{JIRA_CLOUD}"

    if JIRA_AUTH == "api_token":
        import base64
        if not JIRA_SITE.startswith("https://"):
            raise ApiError(502, "jira_auth", "jira.site must start with https:// to use an API token.")
        auth = "Basic " + base64.b64encode(f"{JIRA_EMAIL}:{jira_api_token()}".encode()).decode()
        code, data, err = jira_request(JIRA_SITE, auth, method, path, body)
        if code == 401 and JIRA_CLOUD:  # tokens made with scopes only work through the gateway
            code, data, err = jira_request(gateway, auth, method, path, body)
        if code == 401:
            raise ApiError(502, "jira_auth", "Jira rejected the API token (expired, revoked or wrong email): "
                                             "store a new one, see \"Jira login\" in the README.")
        return code, data, err

    code, data, err = jira_request(gateway, f"Bearer {jira_acli_token()}", method, path, body)
    if code == 401:  # token expired: any acli command refreshes it
        run(["acli", "jira", "workitem", "search", "--jql", "assignee = currentUser()", "--count"], timeout=60)
        code, data, err = jira_request(gateway, f"Bearer {jira_acli_token()}", method, path, body)
    if code == 401:
        raise ApiError(502, "jira_auth", "Jira login expired: run `acli jira auth login --web` in a terminal.")
    return code, data, err


JIRA_FIELDS = ["summary", "status", "priority", "issuetype", "updated", "parent", JIRA_SPRINT_FIELD]


def jira_issue(i):
    """The part of a Jira issue the page shows."""
    f = i.get("fields", {})
    st, par = f.get("status") or {}, f.get("parent") or {}
    return {
        "key": i.get("key"), "summary": f.get("summary") or "",
        "type": (f.get("issuetype") or {}).get("name", ""),
        "status": st.get("name", ""), "cat": (st.get("statusCategory") or {}).get("key", ""),
        "priority": (f.get("priority") or {}).get("name", ""), "updated": f.get("updated", ""),
        "parent": {"key": par.get("key"), "summary": (par.get("fields") or {}).get("summary", "")} if par else None,
        "url": f"{JIRA_SITE}/browse/{i.get('key')}",
        "sprint": pick_sprint(f.get(JIRA_SPRINT_FIELD)),
    }


def jira_mine(force=False):
    with _jira_lock:
        if not force and _jira["data"] and time.time() - _jira["at"] < 50:  # the page polls each minute
            return _jira["data"]
        code, body, err = jira_call("POST", "/search/jql", {
            "jql": JIRA_JQL, "maxResults": 100, "fields": JIRA_FIELDS})
        if code != 200 or body is None:
            raise ApiError(502, "jira", f"Jira answered {code}" + (f": {err}" if err else ""))
        issues = [jira_issue(i) for i in body.get("issues", [])]
        _jira.update(at=time.time(), data={"issues": issues, "fetched_at": time.time(), "jql": JIRA_JQL})
        return _jira["data"]


# ---- boards (Jira's agile API, read-only)
UNASSIGNED_MAX = 30  # a board's backlog can hold hundreds: show its sprints' unassigned tickets, then the top of the backlog
_jira_boards = {}  # board id -> (at, data)


def jira_agile(path, **params):
    from urllib.parse import urlencode
    try:
        code, data, err = jira_call("GET", f"/rest/agile/1.0/board{path}?{urlencode(params)}")
    except ApiError as e:
        if e.code == "jira_auth" and _jira["data"]:  # the same login just listed my tickets, so it's the permission
            raise ApiError(502, "jira_scope", "This Jira login can't read boards: an API token without scopes can, "
                                              "or one with the Jira Software board scopes.")
        raise
    if code != 200 or data is None:
        raise ApiError(502, "jira", f"Jira answered {code}" + (f": {err}" if err else ""))
    return data


def jira_boards(q):
    """Boards whose name contains q."""
    data = jira_agile("", maxResults=30, name=(q or "").strip()[:100])
    return {"boards": [{"id": b["id"], "name": b.get("name", ""), "type": b.get("type", ""),
                        "project": (b.get("location") or {}).get("projectKey", "")} for b in data.get("values", [])]}


def jira_board(raw):
    """One board: which of my tickets are on it, and its open unassigned tickets."""
    if not re.fullmatch(r"[0-9]{1,9}", raw or ""):
        raise ApiError(400, "bad_board", "bad board id")
    at, data = _jira_boards.get(raw, (0, None))
    if data and time.time() - at < 50:
        return data
    info = jira_agile(f"/{raw}")
    mine = jira_agile(f"/{raw}/issue", jql=JIRA_JQL, fields="summary", maxResults=100)
    free = "assignee is EMPTY AND statusCategory != Done"
    fields = ",".join(JIRA_FIELDS)
    sprint = jira_agile(f"/{raw}/issue", jql=f"{free} AND (sprint in openSprints() OR sprint in futureSprints())",
                        fields=fields, maxResults=UNASSIGNED_MAX)
    rest = jira_agile(f"/{raw}/issue", jql=free, fields=fields, maxResults=UNASSIGNED_MAX)  # in the board's rank order
    rank = {"active": 0, "future": 1}
    out = {}
    for i in sorted(map(jira_issue, sprint.get("issues", [])), key=lambda i: rank.get((i["sprint"] or {}).get("state"), 2)):
        out[i["key"]] = i
    for i in map(jira_issue, rest.get("issues", [])):
        out.setdefault(i["key"], i)
    data = {"id": info["id"], "name": info.get("name", ""), "project": (info.get("location") or {}).get("projectKey", ""),
            "mine": [i["key"] for i in mine.get("issues", [])],
            "unassigned": list(out.values())[:UNASSIGNED_MAX], "unassigned_total": rest.get("total", len(out))}
    _jira_boards[raw] = (time.time(), data)
    return data


_jira_keys = {}  # key -> (at, info)


def jira_keys(raw):
    """Status of the tickets that sessions are named after (read-only; any ticket, as Jira lets me see it)."""
    keys = sorted({k.strip().upper() for k in (raw or "").split(",") if k.strip()})[:40]
    if any(not JIRA_KEY_RE.match(k) for k in keys):
        raise ApiError(400, "bad_key", "bad ticket key")
    now = time.time()
    want = [k for k in keys if now - _jira_keys.get(k, (0, None))[0] > 50]
    if want:
        code, body, err = jira_call("POST", "/search/jql", {
            "jql": f"key in ({','.join(want)})", "maxResults": 50, "fields": ["summary", "status"]})
        if code == 200 and body:
            found = {}
            for i in body.get("issues", []):
                st = (i.get("fields") or {}).get("status") or {}
                found[i["key"]] = {"key": i["key"], "status": st.get("name", ""),
                                   "cat": (st.get("statusCategory") or {}).get("key", ""),
                                   "url": f"{JIRA_SITE}/browse/{i['key']}"}
            for k in want:
                _jira_keys[k] = (now, found.get(k))
        elif code not in (200, 400):  # 400: Jira rejects unknown keys in `key in (...)`; leave them unknown
            raise ApiError(502, "jira", f"Jira answered {code}" + (f": {err}" if err else ""))
    return {"tickets": {k: _jira_keys[k][1] for k in keys if k in _jira_keys and _jira_keys[k][1]}}


def my_ticket(key):
    """Only tickets in my own list (open, or done in the active sprint) may be changed from the page."""
    if not isinstance(key, str) or not JIRA_KEY_RE.match(key):
        raise ApiError(400, "bad_key", "bad ticket key")
    if not any(i["key"] == key for i in jira_mine()["issues"]):
        raise ApiError(403, "not_mine", f"{key} isn't in your ticket list")


def jira_transitions(key):
    my_ticket(key)
    code, data, err = jira_call("GET", f"/issue/{key}/transitions")
    if code != 200 or not data:
        raise ApiError(502, "jira", f"Jira answered {code}" + (f": {err}" if err else ""))
    return {"key": key, "transitions": [
        {"id": t["id"], "name": t.get("name", ""), "to": (t.get("to") or {}).get("name", ""),
         "cat": ((t.get("to") or {}).get("statusCategory") or {}).get("key", "")}
        for t in data.get("transitions", [])]}


def act_jira_transition(body):
    key, tid = body.get("key"), str(body.get("id") or "")
    allowed = {t["id"]: t for t in jira_transitions(key)["transitions"]}  # also checks the ticket is mine
    if tid not in allowed:
        raise ApiError(409, "stale", "Jira doesn't offer that status change any more: reload the list")
    code, _, err = jira_call("POST", f"/issue/{key}/transitions", {"transition": {"id": tid}})
    if code not in (200, 204):
        raise ApiError(502, "jira", f"Jira refused the change ({code})" + (f": {err}" if err else ""))
    jira_mine(force=True)
    return {"ok": True, "message": f"{key} moved to {allowed[tid]['to']}"}


def jira_my_account():
    if JIRA_ACCOUNT:
        return JIRA_ACCOUNT
    code, me, err = jira_call("GET", "/myself")
    if code != 200 or not (me or {}).get("accountId"):
        raise ApiError(502, "jira", f"Jira answered {code}" + (f": {err}" if err else ""))
    return me["accountId"]


def act_jira_assign(body):
    """Assign an unassigned ticket of the watched board to me. Never takes a ticket from someone."""
    key = body.get("key")
    if not isinstance(key, str) or not JIRA_KEY_RE.match(key):
        raise ApiError(400, "bad_key", "bad ticket key")
    if not any(i["key"] == key for _, b in _jira_boards.values() for i in b["unassigned"]):
        raise ApiError(403, "not_listed", f"{key} isn't in the unassigned list")
    code, now, err = jira_call("GET", f"/issue/{key}?fields=assignee")
    if code != 200 or not now:
        raise ApiError(502, "jira", f"Jira answered {code}" + (f": {err}" if err else ""))
    who = (now.get("fields") or {}).get("assignee")
    if who:
        _jira_boards.clear()
        raise ApiError(409, "taken", f"{key} was just assigned to {who.get('displayName') or 'someone'}; nothing was changed")
    code, _, err = jira_call("PUT", f"/issue/{key}/assignee", {"accountId": jira_my_account()})
    if code not in (200, 204):
        raise ApiError(502, "jira", f"Jira refused the change ({code})" + (f": {err}" if err else ""))
    _jira_boards.clear()
    jira_mine(force=True)
    return {"ok": True, "message": f"{key} is assigned to you"}


def act_term(body):
    return ensure_term(body.get("pane", ""))


POSTS = {"/api/icons/seed": act_icons_seed, "/api/term": act_term, "/api/keys": act_keys, "/api/tell": act_tell, "/api/focus": act_focus, "/api/group": act_group, "/api/rename": act_rename,
         "/api/restart": act_restart, "/api/close": act_close, "/api/new": act_new, "/api/ask": act_ask,
         "/api/jira/transition": act_jira_transition, "/api/jira/assign": act_jira_assign, "/api/prs/ready": act_pr_ready,
         "/api/shell": act_shell}


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "herdr-ui"
    token = ""
    page = b""
    allowed_hosts = set()

    def log_message(self, fmt, *args):
        status = str(args[1]) if len(args) > 1 else ""
        if self.path.startswith(("/api/keys", "/api/screen")) and status.startswith("2"):
            return
        if self.command == "POST" or status[:1] in "45":
            sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    def send(self, status, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                             "connect-src 'self'; img-src 'self' data:; frame-src 'self'; frame-ancestors 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def guard(self, api):
        if self.headers.get("Host", "") not in self.allowed_hosts:
            self.send(403, {"error": "bad host", "code": "host"})
            return False
        if api and not hmac.compare_digest(self.headers.get("X-Session-Token", ""), self.token):
            self.send(403, {"error": "missing or bad token (reload the page after a server restart)", "code": "token"})
            return False
        return True

    def handle_api(self, fn):
        try:
            self.send(200, fn())
        except ApiError as e:
            self.send(e.status, {"error": e.message, "code": e.code, **e.extra})
        except Exception as e:  # noqa: BLE001
            self.send(500, {"error": f"{type(e).__name__}: {e}", "code": "internal"})

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            if self.guard(api=False):
                self.send(200, load_page(self.token), "text/html; charset=utf-8",
                          {"Set-Cookie": f"{COOKIE}={self.token}; Path=/; HttpOnly; SameSite=Strict"})
            return
        if u.path.startswith("/term/"):
            self.handle_term(u.path)
            return
        if not u.path.startswith("/api/"):
            self.send(404, {"error": "not found"})
            return
        if not self.guard(api=True):
            return
        q = parse_qs(u.query)
        if u.path == "/api/board":
            self.handle_api(board)
        elif u.path == "/api/output":
            lines = int((q.get("lines") or ["200"])[0] or 200)
            self.handle_api(lambda: act_output((q.get("pane") or [""])[0], lines))
        elif u.path == "/api/screen":
            self.handle_api(lambda: act_screen((q.get("pane") or [""])[0], (q.get("have") or [""])[0]))
        elif u.path == "/api/jira":
            self.handle_api(jira_mine)
        elif u.path == "/api/prs":
            self.handle_api(lambda: my_prs((q.get("force") or [""])[0] == "1"))
        elif u.path == "/api/jira/boards":
            self.handle_api(lambda: jira_boards((q.get("q") or [""])[0]))
        elif u.path == "/api/jira/board":
            self.handle_api(lambda: jira_board((q.get("id") or [""])[0]))
        elif u.path == "/api/jira/keys":
            self.handle_api(lambda: jira_keys((q.get("keys") or [""])[0]))
        elif u.path == "/api/jira/transitions":
            self.handle_api(lambda: jira_transitions((q.get("key") or [""])[0]))
        elif u.path == "/api/oncall":
            self.handle_api(oncall)
        elif u.path == "/api/calendar":
            self.handle_api(lambda: my_calendar((q.get("force") or [""])[0] == "1"))
        elif u.path == "/api/meta":
            self.handle_api(lambda: {"groups": [{"dot": d, "key": k, "color": c} for d, k, c in GROUPS],
                                     "default_cwd": DEFAULT_CWD, "manager_pane": CFG["manager_pane"],
                                     "terminal": bool(TTYD), "title": CONFIG["ui"]["title"],
                                     "manager_label": CONFIG["ui"].get("manager_label", ""),
                                     "jira": JIRA_ON, "jira_site": JIRA_SITE, "ticket_prefixes": TICKET_PREFIXES,
                                     "calendar": CAL_ON, "oncall_url": CONFIG["oncall"]["url"]})
        else:
            self.send(404, {"error": "not found"})

    def handle_term(self, path):
        """Authenticated raw proxy (HTTP + WebSocket) to a ttyd Unix socket."""
        if self.headers.get("Host", "") not in self.allowed_hosts:
            self.send(403, {"error": "bad host"})
            return
        cookies = dict(c.strip().split("=", 1) for c in (self.headers.get("Cookie") or "").split(";") if "=" in c)
        if not hmac.compare_digest(cookies.get(COOKIE, ""), self.token):
            self.send(403, {"error": "missing or bad token", "code": "token"})
            return
        slug = path.split("/")[2] if path.count("/") >= 2 else ""
        t = TERMS.get(slug) if SLUG_RE.match(slug) else None
        if not term_alive(t):
            self.send(404, {"error": "terminal not running; reopen the panel", "code": "gone"})
            return
        upgrade = "websocket" in (self.headers.get("Upgrade") or "").lower()
        lines = [f"{self.command} {self.path} HTTP/1.1"]
        for k, v in self.headers.items():
            if k.lower() in ("cookie",) or (not upgrade and k.lower() in ("connection", "keep-alive")):
                continue
            lines.append(f"{k}: {v}")
        if not upgrade:
            lines.append("Connection: close")  # never let the browser reuse this connection for /api calls
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            up.connect(t["sock"])
        except OSError:
            self.send(502, {"error": "terminal unavailable"})
            return
        up.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        self.close_connection = True
        client = self.connection

        def client_to_up():
            try:
                while True:
                    data = self.rfile.read1(65536)
                    if not data:
                        break
                    up.sendall(data)
            except (OSError, ValueError):
                pass
            finally:
                try:
                    up.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        threading.Thread(target=client_to_up, daemon=True).start()
        try:
            while True:
                data = up.recv(65536)
                if not data:
                    break
                client.sendall(data)
        except OSError:
            pass
        finally:
            up.close()
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def do_POST(self):
        u = urlparse(self.path)
        if not self.guard(api=True):
            return
        fn = POSTS.get(u.path)
        if fn is None:
            self.send(404, {"error": "not found"})
            return
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            self.send(415, {"error": "JSON only", "code": "ctype"})
            return
        n = int(self.headers.get("Content-Length") or 0)
        if n > 256 * 1024:
            self.send(413, {"error": "body too large"})
            return
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            self.send(400, {"error": "bad JSON"})
            return
        self.handle_api(lambda: fn(body))


def load_page(token):
    """Read index.html on every request, so page edits only need a browser reload."""
    with open(os.path.join(HERE, "index.html"), encoding="utf-8") as f:
        return f.read().replace("__SESSION_TOKEN__", token).encode()


TOKEN_FILE = os.path.expanduser("~/.config/herdr-ui/token")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")


def load_token(rotate=False):
    """Reuse the saved API token so open pages survive a server restart.

    The file is only trusted when it is a regular file owned by this user and not readable by
    group/others; otherwise (or with --new-token) a fresh token is written with mode 0600.
    """
    os.makedirs(os.path.dirname(TOKEN_FILE), mode=0o700, exist_ok=True)
    if not rotate:
        try:
            st = os.stat(TOKEN_FILE, follow_symlinks=False)
            import stat as _stat
            if _stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077:
                with open(TOKEN_FILE) as f:
                    tok = f.read().strip()
                if TOKEN_RE.match(tok):
                    return tok
        except FileNotFoundError:
            pass
    tok = secrets.token_urlsafe(32)
    tmp = f"{TOKEN_FILE}.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(tok + "\n")
    os.replace(tmp, TOKEN_FILE)
    return tok


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=int(os.environ.get("HERDR_UI_PORT", CONFIG["ui"]["port"])))
    p.add_argument("--manager-pane", default=os.environ.get("HERDR_MANAGER_PANE", CFG["manager_pane"]))
    p.add_argument("--workspace", default=os.environ.get("HERDR_UI_WORKSPACE", CFG["workspace"]))
    p.add_argument("--new-token", action="store_true", help="rotate the saved API token (open pages reload themselves)")
    a = p.parse_args()
    CFG["manager_pane"], CFG["workspace"] = a.manager_pane, a.workspace
    if subprocess.run(["which", "herdr"], capture_output=True).returncode != 0:
        sys.exit("herdr not found on PATH")

    token = load_token(rotate=a.new_token)
    load_page(token)  # fail fast if the page is missing
    Handler.token = token
    Handler.allowed_hosts = {f"127.0.0.1:{a.port}", f"localhost:{a.port}"}
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    except OSError as e:
        sys.exit(f"can't listen on 127.0.0.1:{a.port}: {e}")
    srv.daemon_threads = True
    print(f"Herdr session UI: http://127.0.0.1:{a.port}/   (manager {CFG['manager_pane']}, Ctrl-C to stop)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_terms()


if __name__ == "__main__":
    main()
