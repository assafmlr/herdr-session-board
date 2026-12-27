---
name: herdr-board-setup
description: Use when the user wants to install, set up, configure or re-configure the Herdr session board (the orchestrator skill, the local web page on 127.0.0.1, auto-compact and snapshot jobs), or to connect or fix one of its integrations (GitHub, Jira, PagerDuty on-call). Triggers on "set up the board", "install the session board", "configure the session manager", "connect Jira to the board", "the board's GitHub view is empty".
---

# Herdr board setup

Guided install of this repo on macOS: check the requirements, ask the user for each setting, sign in to
each service the user picks, write `~/.config/session-manager/config.json`, run `bin/install.py`, and
check that the page works.

`REPO` = the root of this checkout (the folder holding `bin/install.py`). `SET="python3 $REPO/.claude/skills/herdr-board-setup/scripts/setconfig.py"`.

## Credential rules (non-negotiable)

- **Never ask the user to paste a token, password or key into the chat, and never write one to a file.**
  The board stores no secrets: `gh` keeps the GitHub login, `acli` keeps the Jira OAuth token in the
  login Keychain, and the page makes its own local token. `setconfig.py` refuses credential-like keys.
- Interactive logins open a browser or prompt in a terminal, so the user runs them, not you: ask them to
  type `! <command>` in the prompt (for example `! gh auth login`). Then check the result yourself.
- Only ids go into the config (Jira site, cloud id, account id, PagerDuty user id). Read them from the
  tool that holds the login rather than asking the user to type them, and show them before saving.
- Never print token values. When you check a login, print status only (`gh auth status`, not `gh auth token`).
- Ask before each integration: every one is optional, and the user may want none.

## Steps

Ask with **AskUserQuestion** (2–4 options each, a recommended default first). Group related questions in one
call. If a config already exists, show `$SET --show` and ask only about what the user wants to change.

### 1. Requirements

Run and report one line per item:

```bash
sw_vers -productVersion; python3 --version
command -v herdr && herdr --version; echo "HERDR_ENV=$HERDR_ENV"
command -v claude; command -v gh; command -v acli; command -v ttyd; command -v tmux
```

- No macOS or Python < 3.10: stop and say why.
- No `herdr`: offer `brew install herdr` (ask first). The board needs it.
- No `ttyd`/`tmux`: optional (live terminals in the page). Offer `brew install ttyd tmux`.
- `gh` and `acli` are checked in step 3, only if the user wants those views.

### 2. Basics

Ask:

- **Board name** (`ui.title`, default `Session Manager`) and **manager name** (`ui.manager_label`). Remind
  them to avoid other people's trademarks, nicknames and product names.
- **Port** (`ui.port`, default 7878; check it is free with `lsof -iTCP:<port> -sTCP:LISTEN`).
- **Default folder** for new sessions (`ui.default_cwd`, e.g. `~/code`).
- **Folder trust:** `trusted_remotes` (regexes on `origin` URLs, e.g. `^(https://github\.com/|git@github\.com:)my-org/`)
  is the recommended choice; `auto_trust: true` skips Claude Code's folder-trust check for every folder. Quote the
  README note on `auto_trust` before they choose it.
- **Jobs:** which of `ui`, `auto-compact` (`auto_compact.every_hours`, default 5), `snapshot` (time, `snapshot.mirror`
  folders) to install.

If this session runs inside Herdr and should be the manager, read its pane and workspace with
`herdr pane current` and offer them for `manager.pane` / `manager.workspace`.

Save with one `$SET '<json>'` call per step.

### 3. Integrations (ask which ones: GitHub, Jira, on-call, none)

**GitHub** (PRs on session rows and the GitHub view; read-only except "Mark ready"):

1. `gh auth status` (status only). Not signed in → ask the user to run `! gh auth login` and pick github.com.
2. If several accounts are listed, the page uses the **active** one. Ask which account owns the PRs they want to
   see; if it isn't active, they can run `! gh auth switch -u <account>`. Say this switches the account for every
   `gh` command on the machine.
3. Check: `gh api graphql -f query='{viewer{login}}' --jq .data.viewer.login` prints the expected login.
   Needs the `repo` and `read:org` scopes for private org repos; on a scope error, ask them to run
   `! gh auth refresh -s repo,read:org`.

Nothing goes in the config for GitHub.

**Jira** (My Jira view, ticket chips, status transitions through acli's OAuth login):

1. Needs `acli`. Missing → point them to https://developer.atlassian.com/cloud/acli/ (Homebrew:
   `brew tap atlassian/homebrew-acli && brew install acli`; ask before installing).
2. `acli jira auth status`. Not signed in → ask the user to run `! acli jira auth login --web` and finish in the browser. It must be the **OAuth (`--web`)** login:
   the server reads acli's OAuth token from the Keychain, so an API-token login (`--token`) leaves the Jira view broken.
   If `auth_type` in acli's config isn't `oauth`, ask them to log in again with `--web`.
3. Read the ids from acli's own config (no token in it, but show only these fields):
   `grep -E '^\s*(- )?(site|cloud_id|account_id|auth_type):' ~/.config/acli/jira_config.yaml`
   With several profiles, ask which site; `current_profile` is `<cloud_id>:<account_id>`.
4. Check the Keychain entry the server reads exists, without printing it:
   `security find-generic-password -s acli -a "jira:<cloud_id>:<account_id>" >/dev/null && echo found`
5. Ask for `jira.ticket_prefixes` (project keys such as `PROJ`, used to match sessions and PRs to tickets) and
   whether to keep the default `jira.jql`. The sprint field is usually `customfield_10020`; to confirm, after
   install open `/#jira` and check sprints appear.
6. Save `{"jira": {"site": "https://<site>", "cloud_id": ..., "account_id": ..., "ticket_prefixes": [...]}}`.

**On-call** (header chip; the server never calls PagerDuty, Claude refreshes a local file):

1. Needs a PagerDuty MCP server in Claude Code. If none is connected, say so and skip; don't ask for an API key.
2. With it, find the user's PagerDuty user id (the MCP's current-user / users tool) and the org's PagerDuty URL;
   confirm both with the user.
3. Save `{"oncall": {"url": ..., "pagerduty_user_id": ...}}`, then write `oncall.file` as the orchestrator
   skill's README section describes (`fetched_at`, `shifts[]`).

### 4. Install

1. Show the final file: `$SET --show`. Ask the user to confirm it.
2. Optional review first: `python3 $REPO/bin/install.py --out "$TMPDIR/board-plists"` renders the launchd plists only.
3. `python3 $REPO/bin/install.py --jobs <chosen jobs>`. It links `orchestrator/` to `~/.claude/skills/herdr-orchestrator`
   and loads the jobs. If the link "points elsewhere", show where and ask before moving it.

Always write the config with `$SET` **before** running `install.py`: with no config, `install.py` copies
`config.example.json`, whose placeholders (`your-org`, `your-site`) would switch on views that can't work.

### 5. Verify

```bash
python3 $REPO/orchestrator/scripts/smconfig.py ui        # effective settings
launchctl print gui/$(id -u)/<ui label> | grep -E 'state|last exit'
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:<port>/   # 200
tail -n 20 ~/Library/Logs/<ui label>.log
```

Then tell the user to open `http://127.0.0.1:<port>/`, and, for each integration they set up, which view to
check (`/#github`, `/#jira`, the on-call chip). In a Herdr pane, "orchestrate my sessions" starts the manager.

## Changing or removing things later

- Change a setting: `$SET '<json>'`, then `launchctl kickstart -k gui/$(id -u)/<ui label>`. A changed launchd label or
  schedule needs `install.py` again (unload the old label first; see the README).
- Turn Jira off: `$SET '{"jira": {"site": ""}}'`. Sign out: `! acli jira auth logout`, `! gh auth logout`.
- Uninstall: `python3 $REPO/bin/install.py --uninstall`. Deleting `~/.config/session-manager` and
  `~/.config/herdr-ui` also removes settings, data and the page token; ask before deleting them.
