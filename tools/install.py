#!/usr/bin/env python3
"""Install the session manager for the current user (macOS).

  install.py [--jobs ui,auto-compact,snapshot,calendar] [--out DIR] [--no-load] [--plugin | --checkout] [--uninstall]

1. Creates ~/.config/session-manager/config.json from config.example.json if it is missing.
2. Makes the skills available to Claude Code:
   - from a git checkout: links skills/herdr-orchestrator and skills/herdr-board-setup into ~/.claude/skills;
   - as the Claude Code plugin: nothing to link (the plugin provides the skills), but the plugin's folder
     changes on every update, so the files the launchd jobs run are copied to a fixed folder,
     ~/.local/share/herdr-session-board (re-run after each plugin update to refresh the copy).
   The mode is detected (a path under ~/.claude/plugins/ or $CLAUDE_PLUGIN_ROOT means plugin);
   --plugin / --checkout override it.
3. Renders launchd/*.plist.in with the labels, python and schedule from the config into
   ~/Library/LaunchAgents (or --out DIR, which only renders: nothing is copied, linked or loaded),
   then (re)loads each job with launchctl unless --no-load.
The calendar job (hourly copy of the calendar) is only in the default set when calendar.source is "file".
--uninstall unloads and removes the jobs, the skill links and the runtime copy; the config and data folder stay.
"""
import argparse
import os
import shutil
import subprocess
import sys

REPO = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
sys.path.insert(0, os.path.join(REPO, "skills", "herdr-orchestrator", "scripts"))
import smconfig  # noqa: E402

HOME = os.path.expanduser("~")
AGENTS = os.path.join(HOME, "Library", "LaunchAgents")
SKILLS_DIR = os.path.join(HOME, ".claude", "skills")
SKILLS = ["herdr-orchestrator", "herdr-board-setup"]
RUNTIME = os.path.join(HOME, ".local", "share", "herdr-session-board")
MARKER = ".herdr-session-board-runtime"  # only a folder holding this file is ever replaced or deleted
RUNTIME_PARTS = ["tools", "scripts", "skills/herdr-orchestrator", "config.example.json", "LICENSE"]
JOBS = {"ui": "ui", "auto-compact": "auto_compact", "snapshot": "snapshot", "calendar": "calendar"}  # template -> labels key
DOMAIN = f"gui/{os.getuid()}"


def plugin_mode(a):
    if a.plugin or a.checkout:
        return a.plugin
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    return bool(root and os.path.realpath(root) == REPO) or os.path.join(HOME, ".claude", "plugins") + os.sep in REPO + os.sep


def calendar(sched):
    one = lambda wd: ("    <dict>" + (f"<key>Weekday</key><integer>{wd}</integer>" if wd is not None else "")
                      + f"<key>Hour</key><integer>{int(sched['hour'])}</integer>"
                      f"<key>Minute</key><integer>{int(sched['minute'])}</integer></dict>")
    days = sched.get("weekdays") or [None]
    return "  <array>\n" + "\n".join(one(d) for d in days) + "\n  </array>"


def hourly(r):
    one = "    <dict><key>Weekday</key><integer>{}</integer><key>Hour</key><integer>{}</integer><key>Minute</key><integer>{}</integer></dict>"
    return "  <array>\n" + "\n".join(one.format(int(d), h, int(r["minute"])) for d in r["weekdays"] for h in range(int(r["from"]), int(r["to"]) + 1)) + "\n  </array>"


def default_jobs():
    c = smconfig.load()["calendar"]
    return [j for j in JOBS if j != "calendar" or c["enabled"] and c["source"] == "file"]


def render(job, cfg, root):
    with open(os.path.join(REPO, "launchd", f"{job}.plist.in")) as f:
        s = f.read()
    python = cfg["launchd"]["python"] or shutil.which("python3") or "/usr/bin/python3"
    path = ":".join(dict.fromkeys([os.path.dirname(shutil.which(cfg["herdr_bin"]) or "") or f"{HOME}/.local/bin",
                                   "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]))
    for k, v in {"__LABEL__": cfg["launchd"]["labels"][JOBS[job]], "__PYTHON__": python, "__REPO__": root,
                 "__HOME__": HOME, "__PATH__": path, "__CALENDAR__": calendar(cfg["snapshot"]["schedule"]),
                 "__HOURLY__": hourly(cfg["calendar"]["refresh"])}.items():
        s = s.replace(k, v)
    return s


def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def remove_runtime():
    if not os.path.exists(RUNTIME):
        return True
    if not os.path.exists(os.path.join(RUNTIME, MARKER)):
        print(f"{RUNTIME} exists but wasn't made by install.py; leaving it alone")
        return False
    shutil.rmtree(RUNTIME)
    print(f"removed {RUNTIME}")
    return True


def copy_runtime():
    """Copy what the launchd jobs run to RUNTIME, replacing an earlier copy."""
    if not remove_runtime():
        sys.exit(f"move {RUNTIME} away first")
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")
    for part in RUNTIME_PARTS:
        src, dst = os.path.join(REPO, part), os.path.join(RUNTIME, part)
        if os.path.isdir(src):
            shutil.copytree(src, dst, ignore=ignore)
        elif os.path.exists(src):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
    with open(os.path.join(RUNTIME, MARKER), "w") as f:
        f.write(f"copied by install.py from {REPO}\n")
    print(f"copied the runtime to {RUNTIME}")


def ours(link):
    """A link this checkout made: it points into REPO, or dangles into REPO (e.g. the old orchestrator/ path)."""
    return os.path.islink(link) and (os.readlink(link).startswith(REPO + os.sep) or
                                     os.path.realpath(link).startswith(REPO + os.sep))


def link_skills():
    os.makedirs(SKILLS_DIR, exist_ok=True)
    for name in SKILLS:
        link, target = os.path.join(SKILLS_DIR, name), os.path.join(REPO, "skills", name)
        if os.path.realpath(link) == target and os.path.exists(link):
            continue
        if os.path.lexists(link):
            if not ours(link):
                sys.exit(f"{link} exists and points elsewhere; move it away first")
            os.remove(link)
        os.symlink(target, link)
        print(f"linked {link} -> {target}")


def unlink_skills():
    for name in SKILLS:
        link = os.path.join(SKILLS_DIR, name)
        if ours(link):
            os.remove(link)
            print(f"removed {link}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--jobs")
    p.add_argument("--out")
    p.add_argument("--no-load", action="store_true")
    p.add_argument("--uninstall", action="store_true")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--plugin", action="store_true", help="install as the Claude Code plugin")
    mode.add_argument("--checkout", action="store_true", help="install from this git checkout")
    a = p.parse_args()
    jobs = [j.strip() for j in a.jobs.split(",") if j.strip()] if a.jobs else list(JOBS) if a.uninstall else default_jobs()
    bad = [j for j in jobs if j not in JOBS]
    if bad:
        sys.exit(f"unknown job(s): {', '.join(bad)} (choose from {', '.join(JOBS)})")
    plugin = plugin_mode(a)
    root = RUNTIME if plugin else REPO

    if a.out:
        cfg = smconfig.load()
        os.makedirs(a.out, exist_ok=True)
        for j in jobs:
            dst = os.path.join(a.out, cfg["launchd"]["labels"][JOBS[j]] + ".plist")
            with open(dst, "w") as f:
                f.write(render(j, cfg, root))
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
        unlink_skills()
        remove_runtime()
        return

    cfg_path = smconfig.path()
    if not os.path.exists(cfg_path):
        os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
        shutil.copy(os.path.join(REPO, "config.example.json"), cfg_path)
        print(f"created {cfg_path} from config.example.json: edit it, then re-run install")
    cfg = smconfig.load()

    if plugin:
        print("installing as the Claude Code plugin (the plugin provides the skills)")
        for name in SKILLS:
            link = os.path.join(SKILLS_DIR, name)
            if os.path.lexists(link):
                print(f"  note: {link} also exists, so Claude Code sees this skill twice; remove it if it's an old manual install")
        copy_runtime()
    else:
        link_skills()

    os.makedirs(AGENTS, exist_ok=True)
    os.makedirs(os.path.join(HOME, "Library", "Logs"), exist_ok=True)
    for j in jobs:
        label = cfg["launchd"]["labels"][JOBS[j]]
        dst = os.path.join(AGENTS, label + ".plist")
        with open(dst, "w") as f:
            f.write(render(j, cfg, root))
        print(f"wrote {dst}")
        if not a.no_load:
            launchctl("bootout", f"{DOMAIN}/{label}")
            r = launchctl("bootstrap", DOMAIN, dst)
            print(f"  loaded {label}" if r.returncode == 0 else f"  load failed: {(r.stderr or r.stdout).strip()}")


if __name__ == "__main__":
    main()
