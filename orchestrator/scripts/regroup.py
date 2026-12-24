#!/usr/bin/env python3
"""Put a session into a group workspace and keep group workspaces in group order.

  regroup.py <pane|name> <group>     move a session into its group (creates the workspace if needed), then sort
  regroup.py --sort                  only re-sort group workspaces

Groups: bugs refinement investigations questions reviews implementation design-docs automated.
Herdr lists workspaces in creation order and has no reorder command, so sorting re-creates every
group workspace that sits out of order (sessions keep running; pane ids change). Agent and tab
names are re-applied after each move. Focus returns to the session-manager workspace.
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from smconfig import CONFIG  # noqa: E402

GROUPS = [("bugs", "🔴"), ("refinement", "🟠"), ("investigations", "🟣"), ("questions", "🟡"),
          ("reviews", "🔵"), ("implementation", "🟢"), ("design-docs", "🟤"), ("automated", "⚪")]
DOTS = {g: d for g, d in GROUPS}
MANAGER_WS_PREFIX = CONFIG["manager"]["workspace_prefix"]


def h(*a):
    r = subprocess.run(["herdr", *a], capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"herdr {' '.join(a)} failed: {(r.stderr or r.stdout).strip()}")
    return json.loads(r.stdout)["result"]


def rank(label):
    for i, (_, d) in enumerate(GROUPS):
        if label.startswith(d):
            return i
    return None


def move(pane, ws=None):
    args = ["pane", "move", pane] + (["--workspace", ws, "--new-tab"] if ws else ["--new-workspace"])
    m = h(*args)["move_result"]
    return m["pane"], (m.get("created_workspace") or {}).get("workspace_id", ws)


def relabel(p, name):
    h("tab", "rename", p["tab_id"], name)
    h("agent", "rename", p["pane_id"], name)


def manager_ws():
    for w in h("workspace", "list")["workspaces"]:
        if w["label"].startswith(MANAGER_WS_PREFIX):
            return w["workspace_id"]
    return None


def sort():
    wss = h("workspace", "list")["workspaces"]
    grouped = [w for w in wss if rank(w["label"]) is not None]
    want = sorted(grouped, key=lambda w: rank(w["label"]))
    # keep the longest prefix already in order; recreate everything after the first misplaced one
    start = next((i for i, (a, b) in enumerate(zip(grouped, want)) if a["workspace_id"] != b["workspace_id"]), None)
    if start is None:
        return
    agents = h("agent", "list")["agents"]
    tabs = {t["tab_id"]: t for t in h("tab", "list")["tabs"]}
    for w in want[start:]:
        panes = sorted((a for a in agents if a["workspace_id"] == w["workspace_id"]),
                       key=lambda a: tabs.get(a["tab_id"], {}).get("number", 0))
        new = None
        for a in panes:
            name = a.get("name") or tabs.get(a["tab_id"], {}).get("label") or a["pane_id"]
            p, new = move(a["pane_id"], new)
            relabel(p, name)
            print(f"{w['label']}: {name} -> {p['pane_id']}")
        if new:
            h("workspace", "rename", new, w["label"])


def main():
    if sys.argv[1:] == ["--sort"]:
        sort()
    elif len(sys.argv) == 3 and sys.argv[2] in DOTS:
        target, group = sys.argv[1], sys.argv[2]
        a = h("agent", "get", target)["agent"]
        name = a.get("name") or target
        label = f"{DOTS[group]} {group}"
        ws = next((w["workspace_id"] for w in h("workspace", "list")["workspaces"] if w["label"] == label), None)
        p, ws = move(a["pane_id"], ws)
        h("workspace", "rename", ws, label)
        relabel(p, name)
        print(f"{name} -> {p['pane_id']} in {label}")
        sort()
    else:
        sys.exit(__doc__)
    m = manager_ws()
    if m:
        h("workspace", "focus", m)
    for w in h("workspace", "list")["workspaces"]:
        print(w["number"], w["label"], w["tab_count"])


if __name__ == "__main__":
    main()
