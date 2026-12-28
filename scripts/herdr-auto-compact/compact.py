#!/usr/bin/env python3
"""Send /compact to every Claude session in Herdr once it has gone N hours since its last compact.

Runs every 30 minutes from launchd. A session is compacted only when it is idle or done, with no unsent
draft in its prompt box; otherwise it is retried on the next run. A session seen for the first
time gets a baseline of "now", so it is compacted N hours later, not immediately.
N is auto_compact.every_hours in the config (default 5).
State: ~/.local/state/herdr-auto-compact.json (session id -> last compact epoch).
"""
import json, os, re, subprocess, sys, time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "skills", "herdr-orchestrator", "scripts"))
from smconfig import CONFIG, expand  # noqa: E402

HERDR = expand(CONFIG["herdr_bin"])
STATE = os.path.expanduser("~/.local/state/herdr-auto-compact.json")
EVERY = float(CONFIG["auto_compact"]["every_hours"]) * 3600
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
DIM = "\x1b[2m"

def h(*a):
    r = subprocess.run([HERDR, *a], capture_output=True, text=True)
    return r

def draft(pane):
    out = h("agent", "read", pane, "--source", "visible", "--format", "ansi").stdout
    for line in reversed(out.splitlines()[-15:]):
        if "❯" not in line:
            continue
        after = line.split("❯", 1)[1]
        text = ANSI.sub("", after).strip()
        if not text or re.sub(r"^(?:\s|\x1b\[0m)*", "", after).startswith(DIM):
            return ""
        return text
    return ""

def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)

def main():
    r = h("agent", "list")
    if r.returncode:
        log(f"herdr unavailable: {r.stderr.strip()[:200]}"); return
    agents = [a for a in json.loads(r.stdout)["result"]["agents"] if a.get("agent") == "claude"]
    try:
        state = json.load(open(STATE))
    except Exception:
        state = {}
    now = time.time()
    live = set()
    for a in agents:
        sid = (a.get("agent_session") or {}).get("value")
        if not sid:
            continue
        live.add(sid)
        name = a.get("name") or a["pane_id"]
        last = state.setdefault(sid, now)
        if now - last < EVERY:
            continue
        status = a.get("agent_status")
        if status not in ("idle", "done"):
            log(f"{name}: due but {status}, retry next run"); continue
        d = draft(a["pane_id"])
        if d:
            log(f"{name}: due but has unsent draft, skipping"); continue
        p = h("agent", "prompt", a["pane_id"], "/compact")
        if p.returncode == 0:
            state[sid] = now
            log(f"{name}: sent /compact")
        else:
            log(f"{name}: /compact failed: {(p.stderr or p.stdout).strip()[:200]}")
    state = {k: v for k, v in state.items() if k in live}
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(state, open(STATE, "w"))

if __name__ == "__main__":
    main()
