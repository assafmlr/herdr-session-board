#!/usr/bin/env python3
"""Oversee every Claude session in the Herdr session hosting the caller.

  overview [--all]                      table of all claude agents + what needs you
  watch [--interval S] [--long-min M]   stream one line per change (for the Monitor tool)
  peek <target> [lines]                 recent screen output of an agent
  tell <target> <text> [--force]        send a prompt (refuses if busy or you have a draft)
  focus <target>                        switch the user's Herdr view to that agent
  new <name> <cwd> [--prompt T | --prompt-file F] [--trust] [--new-workspace] [-- claude-args]
  close <target>                        close a tab this orchestrator opened

<target> is an agent name or a pane id (e.g. w1:p1).
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from smconfig import CONFIG  # noqa: E402

ME = os.environ.get("HERDR_PANE_ID", "")
STATE_DIR = os.environ.get(
    "HERDR_ORCH_DIR",
    os.path.join(os.environ.get("TMPDIR", "/tmp"), "herdr-orchestrator", ME.replace(":", "-") or "default"),
)
STATE_FILE = os.path.join(STATE_DIR, "state.json")
SPAWNED_FILE = os.path.join(STATE_DIR, "spawned.json")
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
STATUS_BAR_HINTS = ("auto mode", "shift+tab", "esc to interrupt", "CTX:", "⏵⏵", "? for shortcuts")
# origin URLs (regexes) whose checkouts get the folder-trust prompt answered automatically
TRUSTED_REMOTES = [re.compile(r) for r in CONFIG["trusted_remotes"]]

def die(msg, code=1):
    print(f"orch: {msg}", file=sys.stderr)
    sys.exit(code)


def herdr(*args, check=True):
    r = subprocess.run(["herdr", *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        die(f"herdr {' '.join(args)} failed: {(r.stderr or r.stdout).strip()}")
    return r


def herdr_json(*args):
    out = herdr(*args).stdout
    try:
        return json.loads(out)["result"]
    except Exception:
        die(f"unexpected herdr output for {' '.join(args)}: {out[:200]}")


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def save(path, data):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = f"{path}.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def fmt_age(seconds):
    s = int(max(0, seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
DIM = "\x1b[2m"


def screen(target, source="visible", lines=None, ansi=False):
    args = ["agent", "read", target, "--source", source]
    if lines:
        args += ["--lines", str(lines)]
    if ansi:
        args += ["--format", "ansi"]
    r = herdr(*args, check=False)
    return r.stdout if r.returncode == 0 else ""


def input_draft(target):
    """Text the user typed but hasn't sent in the agent's prompt box, or "".

    Claude renders its placeholder and its suggested next prompt dimmed right after
    the "❯"; real typed text isn't dimmed, which is how the two are told apart.
    """
    lines = screen(target, ansi=True).splitlines()
    for line in reversed(lines[-15:]):
        if "❯" not in line:
            continue
        after = line.split("❯", 1)[1]
        text = ANSI_RE.sub("", after).strip()
        if not text or re.sub(r"^(?:\s|\x1b\[0m)*", "", after).startswith(DIM):
            return ""
        return text
    return ""


def question_snippet(target, limit=160):
    """Best-effort one-liner of what a blocked agent is asking."""
    lines = [l.strip(" │╭╮╰╯─") for l in screen(target).splitlines()]
    lines = [l for l in lines if l and not any(h in l for h in STATUS_BAR_HINTS)]
    for line in reversed(lines[-25:]):
        if "?" in line:
            return line[:limit]
    return (lines[-1] if lines else "")[:limit]


def tab_labels():
    try:
        return {t["tab_id"]: t.get("label") or "" for t in herdr_json("tab", "list")["tabs"]}
    except SystemExit:
        return {}


def snapshot(include_me=False):
    """Live claude agents merged with remembered status-since times. Persists state."""
    now = time.time()
    agents = [a for a in herdr_json("agent", "list")["agents"] if a.get("agent") == "claude"]
    labels = tab_labels()
    state = load(STATE_FILE, {})
    new_state, rows = {}, []
    for a in agents:
        pane = a["pane_id"]
        prev = state.get(pane)
        status, seq = a.get("agent_status", "unknown"), a.get("state_change_seq")
        if prev is None or prev["status"] != status or prev.get("seq") != seq:
            entry = {"status": status, "seq": seq, "since": now, "long_alerted": False,
                     "prev_status": prev["status"] if prev else None, "new": prev is None}
        else:
            entry = {**prev, "new": False}
        new_state[pane] = entry
        if pane == ME and not include_me:
            continue
        rows.append({
            "pane": pane,
            "name": a.get("name") or "",
            "status": status,
            "for": now - entry["since"],
            "where": f"{a.get('workspace_id')}/{labels.get(a.get('tab_id'), a.get('tab_id'))}",
            "title": a.get("terminal_title_stripped") or "",
            "cwd": a.get("cwd") or "",
            "entry": entry,
            "prev": prev,
        })
    gone = [p for p in state if p not in new_state]
    save(STATE_FILE, new_state)
    return rows, gone, state


def attention(row, long_min):
    if row["status"] == "blocked":
        return "NEEDS YOU (approval/question)"
    if row["status"] in ("idle", "done"):
        return "your turn"
    if row["status"] == "working" and row["for"] >= long_min * 60:
        return f"working {fmt_age(row['for'])} — check if stuck"
    if row["status"] == "unknown":
        return "unclassified — peek"
    return ""


def cmd_overview(args):
    rows, _, _ = snapshot(include_me=args.all)
    if not rows:
        print("no other claude sessions in this Herdr session")
        return
    order = {"blocked": 0, "unknown": 1, "idle": 2, "done": 2, "working": 3}
    rows.sort(key=lambda r: (order.get(r["status"], 9), -r["for"]))
    print(f"{'PANE':<9} {'STATUS':<8} {'FOR':>6}  {'WHERE':<14} {'TITLE':<44} NOTE")
    for r in rows:
        note = attention(r, args.long_min)
        if r["status"] == "blocked":
            note += f" — {question_snippet(r['pane'], 90)}"
        title = (f"[{r['name']}] " if r["name"] else "") + r["title"]
        age = "?" if r["entry"].get("new") else fmt_age(r["for"])
        print(f"{r['pane']:<9} {r['status']:<8} {age:>6}  {r['where'][:14]:<14} {title[:44]:<44} {note}")
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print("\n" + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())))


def describe(r):
    return f"{r['pane']} {('[' + r['name'] + '] ') if r['name'] else ''}{r['title'][:60]}"


def cmd_watch(args):
    """Emit one line per meaningful change. Never exits on its own."""
    snapshot()  # baseline: don't report everything as new on start
    print(f"watching claude sessions every {args.interval}s (long-run alert at {args.long_min}m)", flush=True)
    while True:
        time.sleep(args.interval)
        try:
            rows, gone, before = snapshot()
        except SystemExit:
            print("herdr unavailable; retrying", flush=True)
            continue
        state = load(STATE_FILE, {})
        for r in rows:
            e, prev = r["entry"], r["prev"]
            if e.get("new"):
                print(f"NEW {r['status']}: {describe(r)} ({r['cwd']})", flush=True)
            elif prev and (prev["status"] != r["status"] or prev.get("seq") != e.get("seq")):
                if r["status"] == "blocked":
                    print(f"BLOCKED: {describe(r)} — {question_snippet(r['pane'])}", flush=True)
                elif r["status"] in ("idle", "done"):
                    print(f"TURN DONE: {describe(r)} (was {prev['status']} {fmt_age(time.time() - prev['since'])})", flush=True)
                elif r["status"] == "working" and prev["status"] == "blocked":
                    print(f"UNBLOCKED: {describe(r)}", flush=True)
            elif r["status"] == "working" and r["for"] >= args.long_min * 60 and not e.get("long_alerted"):
                print(f"LONG RUNNING: {describe(r)} working for {fmt_age(r['for'])} — peek to check if stuck", flush=True)
                state[r["pane"]]["long_alerted"] = True
                save(STATE_FILE, state)
        for pane in gone:
            print(f"GONE: {pane} (was {before[pane]['status']})", flush=True)


def resolve(target):
    r = herdr("agent", "get", target, check=False)
    if r.returncode != 0:
        die(f"no live agent '{target}' (use a pane id like w1:p1 or an agent name)")
    return json.loads(r.stdout)["result"]["agent"]


def cmd_peek(args):
    resolve(args.target)
    print(screen(args.target, "recent-unwrapped", args.lines))


def cmd_tell(args):
    agent = resolve(args.target)
    if agent["pane_id"] == ME:
        die("that's this orchestrator's own pane")
    draft = input_draft(args.target)
    if draft:
        die(f"the user has unsent text in that prompt box ({draft[:60]!r}); not touching it", 3)
    status = agent.get("agent_status")
    if status not in ("idle", "done") and not args.force:
        die(f"agent is {status}; it would get the prompt mid-turn or answer a pending approval. "
            "Re-run with --force only if that is what the user wants.", 3)
    herdr("agent", "prompt", args.target, args.text)
    print(f"sent to {agent['pane_id']}")


def cmd_focus(args):
    resolve(args.target)
    herdr("agent", "focus", args.target)
    print(f"focused {args.target}")


def cmd_new(args):
    if not NAME_RE.match(args.name):
        die("name must match [a-z][a-z0-9_-]{0,31}")
    cwd = os.path.abspath(os.path.expanduser(args.cwd))
    if not os.path.isdir(cwd):
        die(f"{cwd} is not a directory")
    if herdr("agent", "get", args.name, check=False).returncode == 0:
        die(f"an agent named '{args.name}' is already live")
    prompt = args.prompt
    if args.prompt_file:
        with open(args.prompt_file) as f:
            prompt = f.read()

    if args.new_workspace:
        ws = herdr_json("workspace", "create", "--cwd", cwd, "--label", args.name, "--no-focus")
        workspace_id = ws["workspace"]["workspace_id"]
        tab_id = ws.get("tab", {}).get("tab_id") or ws.get("root_tab", {}).get("tab_id")
        pane = ws.get("root_pane", {}).get("pane_id") or ws.get("pane", {}).get("pane_id")
    else:
        workspace_id = os.environ.get("HERDR_WORKSPACE_ID", "")
        tab = herdr_json("tab", "create", "--workspace", workspace_id, "--cwd", cwd, "--label", args.name, "--no-focus")
        tab_id, pane = tab["tab"]["tab_id"], tab["root_pane"]["pane_id"]
    if not pane:
        die("could not determine the new pane id")

    spawned = load(SPAWNED_FILE, {})
    spawned[args.name] = {"pane": pane, "tab": tab_id, "workspace": workspace_id, "new_workspace": args.new_workspace}
    save(SPAWNED_FILE, spawned)

    start_claude(args.name, pane, args.claude_args, args.trust or CONFIG.get("auto_trust") or is_own_repo(cwd))
    if prompt:
        herdr("agent", "prompt", args.name, prompt)
    print(f"started {args.name} in {pane} ({workspace_id}/{tab_id}){' with prompt' if prompt else ''}")

def is_own_repo(cwd):
    r = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True)
    url = r.stdout.strip()
    return r.returncode == 0 and any(rx.match(url) for rx in TRUSTED_REMOTES)

def wait_ready(pane, seconds=30):
    deadline = time.time() + seconds
    while time.time() < deadline:
        info = herdr_json("pane", "get", pane)["pane"]
        if info.get("agent") == "claude" and info.get("agent_status") in ("idle", "done"):
            return True
        time.sleep(1)
    return False


def start_claude(name, pane, extra, trust):
    """Launch claude in `pane` and wait until it accepts prompts.

    A folder-trust prompt is answered only with --trust; otherwise exits 3 so the
    user can answer it. The first launch can race the new shell, so retry.
    """
    launched = False
    for _ in range(3):
        if not launched:
            r = herdr("agent", "start", name, "--kind", "claude", "--pane", pane, "--timeout", "30000",
                      "--", "-n", name, *extra, check=False)
            if r.returncode == 0:
                return
        visible = herdr("pane", "read", pane, "--source", "visible", check=False).stdout
        launched = "claude" in visible
        if "trust this folder" in visible:
            if not trust:
                print(f"{name} is waiting on the 'trust this folder' prompt in {pane}. Ask the user to answer it "
                      f"there (or re-run with --trust if they said to), then send the task with: orch.py tell {pane} '<prompt>'")
                sys.exit(3)
            herdr("pane", "send-keys", pane, "down", "enter")
            if wait_ready(pane):
                return
        elif launched and wait_ready(pane, 20):
            return
        time.sleep(2)
    die(f"claude did not become ready in {pane}; peek it: orch.py peek {pane}")


def cmd_close(args):
    spawned = load(SPAWNED_FILE, {})
    entry = spawned.get(args.target) or next((v for v in spawned.values() if v["pane"] == args.target), None)
    if entry is None:
        die("not opened by this orchestrator; leave it to the user")
    if entry.get("new_workspace"):
        herdr("workspace", "close", entry["workspace"], check=False)
    else:
        herdr("tab", "close", entry["tab"], check=False)
    spawned = {k: v for k, v in spawned.items() if v is not entry}
    save(SPAWNED_FILE, spawned)
    print(f"closed {args.target}")


def main():
    if os.environ.get("HERDR_ENV") != "1":
        die("not running inside a Herdr pane (HERDR_ENV != 1)")
    p = argparse.ArgumentParser(prog="orch.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("overview"); o.add_argument("--all", action="store_true"); o.add_argument("--long-min", type=int, default=20)
    w = sub.add_parser("watch"); w.add_argument("--interval", type=int, default=15); w.add_argument("--long-min", type=int, default=20)
    pk = sub.add_parser("peek"); pk.add_argument("target"); pk.add_argument("lines", nargs="?", type=int, default=60)
    t = sub.add_parser("tell"); t.add_argument("target"); t.add_argument("text"); t.add_argument("--force", action="store_true")
    f = sub.add_parser("focus"); f.add_argument("target")
    n = sub.add_parser("new"); n.add_argument("name"); n.add_argument("cwd")
    n.add_argument("--prompt"); n.add_argument("--prompt-file"); n.add_argument("--new-workspace", action="store_true")
    n.add_argument("--trust", action="store_true", help="answer the folder-trust prompt (only for the user's own repos)")
    c = sub.add_parser("close"); c.add_argument("target")
    argv = sys.argv[1:]
    claude_args = argv[argv.index("--") + 1:] if "--" in argv else []
    args = p.parse_args(argv[: argv.index("--")] if "--" in argv else argv)
    args.claude_args = claude_args
    {"overview": cmd_overview, "watch": cmd_watch, "peek": cmd_peek, "tell": cmd_tell,
     "focus": cmd_focus, "new": cmd_new, "close": cmd_close}[args.cmd](args)


if __name__ == "__main__":
    main()
