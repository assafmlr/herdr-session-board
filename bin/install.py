#!/usr/bin/env python3
"""Install the session manager for the current user (macOS).

  install.py [--jobs ui,auto-compact,snapshot] [--out DIR] [--no-load] [--uninstall]

1. Creates ~/.config/session-manager/config.json from config.example.json if it is missing.
2. Links this repo's orchestrator/ to ~/.claude/skills/herdr-orchestrator.
3. Renders launchd/*.plist.in with the labels, python and schedule from the config into
   ~/Library/LaunchAgents (or --out DIR, which only renders: nothing is linked or loaded),
   then (re)loads each job with launchctl unless --no-load.
--uninstall unloads and removes the jobs and the skill link; the config and data folder stay.
"""
import argparse
import os
import shutil
import subprocess
import sys

REPO = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
sys.path.insert(0, os.path.join(REPO, "orchestrator", "scripts"))
import smconfig  # noqa: E402

HOME = os.path.expanduser("~")
AGENTS = os.path.join(HOME, "Library", "LaunchAgents")
SKILL_LINK = os.path.join(HOME, ".claude", "skills", "herdr-orchestrator")
JOBS = {"ui": "ui", "auto-compact": "auto_compact", "snapshot": "snapshot"}  # template -> labels key
DOMAIN = f"gui/{os.getuid()}"


def calendar(sched):
    one = lambda wd: ("    <dict>" + (f"<key>Weekday</key><integer>{wd}</integer>" if wd is not None else "")
                      + f"<key>Hour</key><integer>{int(sched['hour'])}</integer>"
                      f"<key>Minute</key><integer>{int(sched['minute'])}</integer></dict>")
    days = sched.get("weekdays") or [None]
    return "  <array>\n" + "\n".join(one(d) for d in days) + "\n  </array>"


def render(job, cfg):
    with open(os.path.join(REPO, "launchd", f"{job}.plist.in")) as f:
        s = f.read()
    python = cfg["launchd"]["python"] or shutil.which("python3") or "/usr/bin/python3"
    path = ":".join(dict.fromkeys([os.path.dirname(shutil.which(cfg["herdr_bin"]) or "") or f"{HOME}/.local/bin",
                                   "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]))
    for k, v in {"__LABEL__": cfg["launchd"]["labels"][JOBS[job]], "__PYTHON__": python, "__REPO__": REPO,
                 "__HOME__": HOME, "__PATH__": path, "__CALENDAR__": calendar(cfg["snapshot"]["schedule"])}.items():
        s = s.replace(k, v)
    return s


def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--jobs", default=",".join(JOBS))
    p.add_argument("--out")
    p.add_argument("--no-load", action="store_true")
    p.add_argument("--uninstall", action="store_true")
    a = p.parse_args()
    jobs = [j.strip() for j in a.jobs.split(",") if j.strip()]
    bad = [j for j in jobs if j not in JOBS]
    if bad:
        sys.exit(f"unknown job(s): {', '.join(bad)} (choose from {', '.join(JOBS)})")

    if a.out:
        cfg = smconfig.load()
        os.makedirs(a.out, exist_ok=True)
        for j in jobs:
            dst = os.path.join(a.out, cfg["launchd"]["labels"][JOBS[j]] + ".plist")
            with open(dst, "w") as f:
                f.write(render(j, cfg))
            print(f"rendered {dst}")
        return

    if a.uninstall:
        cfg = smconfig.load()
        for j in jobs:
            label = cfg["launchd"]["labels"][JOBS[j]]
            launchctl("bootout", f"{DOMAIN}/{label}")
            dst = os.path.join(AGENTS, label + ".plist")
            if os.path.exists(dst):
                os.remove(dst)
            print(f"removed {label}")
        if os.path.islink(SKILL_LINK) and os.path.realpath(SKILL_LINK) == os.path.join(REPO, "orchestrator"):
            os.remove(SKILL_LINK)
            print(f"removed {SKILL_LINK}")
        return

    cfg_path = smconfig.path()
    if not os.path.exists(cfg_path):
        os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
        shutil.copy(os.path.join(REPO, "config.example.json"), cfg_path)
        print(f"created {cfg_path} from config.example.json: edit it, then re-run install")
    cfg = smconfig.load()

    if os.path.lexists(SKILL_LINK):
        if os.path.realpath(SKILL_LINK) != os.path.join(REPO, "orchestrator"):
            sys.exit(f"{SKILL_LINK} exists and points elsewhere; move it away first")
    else:
        os.makedirs(os.path.dirname(SKILL_LINK), exist_ok=True)
        os.symlink(os.path.join(REPO, "orchestrator"), SKILL_LINK)
        print(f"linked {SKILL_LINK} -> {REPO}/orchestrator")

    os.makedirs(AGENTS, exist_ok=True)
    os.makedirs(os.path.join(HOME, "Library", "Logs"), exist_ok=True)
    for j in jobs:
        label = cfg["launchd"]["labels"][JOBS[j]]
        dst = os.path.join(AGENTS, label + ".plist")
        with open(dst, "w") as f:
            f.write(render(j, cfg))
        print(f"wrote {dst}")
        if not a.no_load:
            launchctl("bootout", f"{DOMAIN}/{label}")
            r = launchctl("bootstrap", DOMAIN, dst)
            print(f"  loaded {label}" if r.returncode == 0 else f"  load failed: {(r.stderr or r.stdout).strip()}")


if __name__ == "__main__":
    main()
