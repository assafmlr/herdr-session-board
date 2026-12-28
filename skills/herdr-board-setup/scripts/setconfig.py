#!/usr/bin/env python3
"""Merge settings into the session-manager config, creating it if missing.

  setconfig.py '<json object>'      # deep-merges the object into the config
  setconfig.py --show               # prints the file as it is (no defaults)

Path: $SESSION_MANAGER_CONFIG, else ~/.config/session-manager/config.json. A missing file starts
empty (missing keys use smconfig.DEFAULTS), not as a copy of config.example.json, so placeholders
never end up in a real config. Refuses any key that looks like a credential: the board never
stores tokens; gh, acli and the Keychain keep them. (`jira.auth: "api_token"` is a mode, not a token.)
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "herdr-orchestrator", "scripts"))
import smconfig  # noqa: E402

SECRET = re.compile(r"token|secret|password|passwd|api[_-]?key|private[_-]?key|credential", re.I)


def keys(d, prefix=""):
    for k, v in d.items():
        yield prefix + k
        if isinstance(v, dict):
            yield from keys(v, prefix + k + ".")


def merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            merge(base[k], v)
        else:
            base[k] = v
    return base


def main():
    path = smconfig.path()
    cur = {}
    if os.path.exists(path):
        with open(path) as f:
            cur = json.load(f)
    if sys.argv[1:] == ["--show"]:
        print(json.dumps(cur, ensure_ascii=False, indent=2))
        return
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    patch = json.loads(sys.argv[1])
    if not isinstance(patch, dict):
        sys.exit("expected a JSON object")
    bad = [k for k in keys(patch) if SECRET.search(k)]
    if bad:
        sys.exit(f"refusing credential-like key(s): {', '.join(bad)} (the board never stores secrets)")
    merge(cur, patch)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cur, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    print(f"updated {path}: {', '.join(keys(patch))}")


if __name__ == "__main__":
    main()
