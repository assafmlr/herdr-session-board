#!/usr/bin/env python3
"""Call the Jira REST API (v3) with the board's Jira login, for any Claude session.

  jira.py GET  /issue/PROJ-1?expand=changelog
  jira.py GET  /issue/PROJ-1/comment
  jira.py POST /search/jql --data '{"jql": "assignee = currentUser()", "fields": ["summary"]}'
  jira.py PUT  /issue/PROJ-1 --data @body.json
  jira.py check                                   # is the login working? prints the account name

Uses jira.auth from the config: "api_token" reads the token from the Keychain (service
herdr-session-board-jira, account jira.email); "acli" reads acli's OAuth token. The token is
never printed. Prints the JSON response; exit 1 on an HTTP error (status and Jira's message on stderr).
"""
import argparse
import base64
import gzip
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from smconfig import CONFIG  # noqa: E402

KEYCHAIN = "herdr-session-board-jira"
J = CONFIG["jira"]
SITE = J["site"].rstrip("/")
GATEWAY = f"https://api.atlassian.com/ex/jira/{J['cloud_id']}" if J["cloud_id"] else ""


def die(msg):
    sys.exit(f"jira.py: {msg}")


def keychain(service, account):
    r = subprocess.run(["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def logins():
    """(base URL, Authorization header) pairs to try, in order."""
    if (J["auth"] or "acli") == "api_token":
        if not (SITE and J["email"]):
            die("set jira.site and jira.email in the config")
        token = keychain(KEYCHAIN, J["email"])
        if not token:
            die(f"no Jira API token in the Keychain (service {KEYCHAIN}, account {J['email']}): see \"Jira login\" in the README")
        auth = "Basic " + base64.b64encode(f"{J['email']}:{token}".encode()).decode()
        return [(SITE, auth)] + ([(GATEWAY, auth)] if GATEWAY else [])  # scoped tokens only work via the gateway
    if not (GATEWAY and J["account_id"]):
        die("set jira.cloud_id and jira.account_id in the config")
    raw = keychain("acli", f"jira:{J['cloud_id']}:{J['account_id']}")
    if not raw:
        die("no acli Jira login: run `acli jira auth login --web`")
    try:
        tok = json.loads(gzip.decompress(base64.b64decode(raw.removeprefix("go-keyring-base64:"))))["access_token"]
    except Exception:
        die("couldn't read acli's Jira login: run `acli jira auth login --web`")
    return [(GATEWAY, f"Bearer {tok}")]


def call(method, path, body):
    status, text = 0, ""
    for base, auth in logins():
        req = urllib.request.Request(
            f"{base}/rest/api/3{path}", method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": auth, "Accept": "application/json", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                # Jira may answer a bad API token as an anonymous visitor (200) and only say so here.
                if "AUTHENTICATED_FAILED" in (r.headers.get("X-Seraph-Loginreason") or ""):
                    status, text = 401, "login rejected"
                    continue
                raw = r.read()
                return r.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            status, text = e.code, e.read().decode(errors="replace")[:2000]
            if "AUTHENTICATED_FAILED" in (e.headers.get("X-Seraph-Loginreason") or ""):
                status = 401
            if status != 401:
                break
        except urllib.error.URLError as e:
            die(f"can't reach Jira: {e.reason}")
    if status == 401:
        die("Jira rejected the login (expired or revoked): store a new token, see \"Jira login\" in the README")
    sys.stderr.write(f"HTTP {status}: {text}\n")
    sys.exit(1)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("method", help="GET, POST, PUT, DELETE, or `check`")
    p.add_argument("path", nargs="?", help="path after /rest/api/3, e.g. /issue/PROJ-1")
    p.add_argument("--data", help="JSON body, or @file to read it from a file")
    a = p.parse_args()
    if a.method == "check":
        _, me = call("GET", "/myself", None)
        print(f"Jira login OK: {me.get('displayName', '?')} ({SITE or GATEWAY})")
        return
    if not a.path or not a.path.startswith("/"):
        die("give a path starting with /, e.g. /issue/PROJ-1")
    body = None
    if a.data:
        body = json.load(open(a.data[1:])) if a.data.startswith("@") else json.loads(a.data)
    _, data = call(a.method.upper(), a.path, body)
    if data is not None:
        json.dump(data, sys.stdout, indent=2, ensure_ascii=False)
        print()


if __name__ == "__main__":
    main()
