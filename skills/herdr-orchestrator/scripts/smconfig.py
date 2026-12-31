"""Settings for the session manager, read from a JSON file outside the repo.

Path: $SESSION_MANAGER_CONFIG, else ~/.config/session-manager/config.json. Missing file or
missing keys fall back to DEFAULTS; see config.example.json at the repo root.
"""
import copy
import json
import os
import sys

DEFAULTS = {
    "herdr_bin": "herdr",
    "manager": {"pane": "", "name": "session-manager", "workspace": "", "workspace_prefix": "🎛"},
    "trusted_remotes": [],
    "auto_trust": False,
    "ui": {"port": 7878, "title": "Session Manager", "manager_label": "", "default_cwd": "~"},
    "jira": {
        "auth": "acli",  # "acli" (its OAuth login) or "api_token" (a Jira API token in the Keychain)
        "site": "",
        "email": "",
        "cloud_id": "",
        "account_id": "",
        "sprint_field": "customfield_10020",
        "jql": "assignee = currentUser() AND (statusCategory != Done OR sprint in openSprints()) ORDER BY updated DESC",
        "ticket_prefixes": [],
    },
    "oncall": {"file": "~/.config/session-manager/oncall.json", "url": "", "pagerduty_user_id": ""},
    "calendar": {
        "enabled": False,
        "calendars": [],  # [{"id": "team@group.calendar.google.com", "name": "Team"}, …]; the first is mine. Empty: my main one
        "days": 7,
        "source": "ical",  # "ical" (Google's secret iCal address, in the Keychain) or "file" (written by Claude, scripts/calfile.py)
        "file": "~/.config/session-manager/calendar.json",
        "refresh": {"from": 8, "to": 19, "minute": 50, "weekdays": [0, 1, 2, 3, 4]},  # the job that rewrites the file, hourly; 0: Sunday
    },
    "auto_compact": {"every_hours": 5},
    "launchd": {
        "python": "",
        "labels": {
            "ui": "local.session-manager.ui",
            "auto_compact": "local.session-manager.auto-compact",
            "snapshot": "local.session-manager.snapshot",
            "calendar": "local.session-manager.calendar",
        },
    },
    "snapshot": {
        "dest": "~/.config/session-manager/data",
        "mirror": [],
        "session_log": True,
        "schedule": {"hour": 16, "minute": 0, "weekdays": []},
    },
}


def path():
    return os.path.expanduser(os.environ.get("SESSION_MANAGER_CONFIG", "~/.config/session-manager/config.json"))


def _merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def load():
    cfg = copy.deepcopy(DEFAULTS)
    try:
        with open(path()) as f:
            _merge(cfg, json.load(f))
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        print(f"session-manager: ignoring unreadable config {path()}: {e}", file=sys.stderr)
    return cfg


def calendars(cfg):
    """The calendars to show, mine first."""
    return [{"id": c["id"], "name": c.get("name") or c["id"]} for c in cfg["calendar"]["calendars"]] or [{"id": "primary", "name": "My calendar"}]


def expand(p):
    return os.path.expanduser(os.path.expandvars(p)) if p else p


CONFIG = load()


if __name__ == "__main__":
    keys = sys.argv[1:]
    v = CONFIG
    for k in keys:
        v = v[k]
    print(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, indent=2))
