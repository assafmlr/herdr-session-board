#!/usr/bin/env python3
"""Daily snapshot: copy the configured sources into the local data folder and write a session log.

  snapshot.py [--dry-run]

Reads `snapshot` from the config (see config.example.json):
  dest         folder that receives everything (default ~/.config/session-manager/data)
  mirror       [{"from": <file or folder>, "to": <path under dest>, "include": [glob, ...]}]
               folders are mirrored with rsync --delete; "include" limits a folder to matching names
  session_log  true to write <dest>/logs/sessions/<date>.md from Herdr
Nothing is committed anywhere: the data folder is plain files.
"""
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "skills", "herdr-orchestrator", "scripts"))
from smconfig import CONFIG, expand  # noqa: E402

RSYNC = ["rsync", "-a", "--delete", "--exclude", "__pycache__", "--exclude", "*.pyc", "--exclude", ".DS_Store"]


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def main():
    dry = "--dry-run" in sys.argv[1:]
    snap = CONFIG["snapshot"]
    dest = expand(snap["dest"])
    os.makedirs(dest, exist_ok=True)
    failed = 0
    for m in snap.get("mirror", []):
        src, to = expand(m["from"]), os.path.join(dest, m["to"])
        if not os.path.exists(src):
            log(f"skip {src}: missing")
            continue
        if os.path.isdir(src):
            argv = RSYNC + [f"--include={g}" for g in m.get("include", [])] + (["--exclude=*"] if m.get("include") else [])
            argv += [src.rstrip("/") + "/", to.rstrip("/") + "/"]
        else:
            argv = None
        log(f"{src} -> {to}")
        if dry:
            continue
        os.makedirs(to if argv else os.path.dirname(to), exist_ok=True)
        if argv:
            r = subprocess.run(argv, capture_output=True, text=True)
            if r.returncode:
                failed += 1
                log(f"rsync failed: {r.stderr.strip()[:300]}")
        else:
            shutil.copy2(src, to)
    if snap.get("session_log") and not dry:
        day = time.strftime("%Y-%m-%d")
        out = os.path.join(dest, "logs", "sessions", f"{day}.md")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        r = subprocess.run([sys.executable, os.path.join(HERE, "session_log.py")], capture_output=True, text=True)
        with open(out, "w") as f:
            f.write(r.stdout if r.returncode == 0 else "_herdr unavailable at snapshot time_\n")
        log(f"session log -> {out}" + ("" if r.returncode == 0 else f" (herdr failed: {r.stderr.strip()[:200]})"))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
