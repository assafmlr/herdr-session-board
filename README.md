# herdr-session-board

A control tower for running many [Claude Code](https://claude.com/claude-code) sessions side by side in
[Herdr](https://github.com/ogulcancelik/herdr) (a terminal multiplexer for coding agents) on macOS.

- **Orchestrator skill** (`orchestrator/`): turns one Claude session into a session manager that watches
  every other session, tells you which ones need you and why, flags stuck ones, and opens new sessions.
- **Web page** (`orchestrator/ui/`): a local board of all sessions on `http://127.0.0.1:7878/`, with a live terminal
  per session, a new-session form, an "ask the session manager" box and optional Jira, GitHub and on-call views.
- **Terminal board** (`board.py`): the same board in a terminal pane.
- **Auto-compact** (`scripts/herdr-auto-compact/`): sends `/compact` to idle sessions every few hours.
- **Daily snapshot** (`bin/snapshot.py`): copies chosen folders (Claude memory, reports, settings) into a local
  data folder and writes a Markdown log of the open sessions.

## Requirements

- macOS (launchd jobs, Keychain)
- [Herdr](https://github.com/ogulcancelik/herdr) (`brew install herdr`) with its `herdr` CLI on `PATH`, and Claude Code running inside it
- Python 3.10+ (stdlib only)
- [`gh`](https://cli.github.com/), signed in, for the PR and GitHub views (optional)
- [`ttyd`](https://github.com/tsl0922/ttyd) and `tmux` for live terminals in the page (optional: `brew install ttyd tmux`)
- [`acli`](https://developer.atlassian.com/cloud/acli/), signed in to Jira (`acli jira auth login`), for the Jira view (optional)

## Install

```bash
git clone https://github.com/assafmlr/herdr-session-board.git ~/herdr-session-board
cd ~/herdr-session-board
python3 bin/install.py            # first run creates ~/.config/session-manager/config.json, then stops
$EDITOR ~/.config/session-manager/config.json
python3 bin/install.py            # links the skill and loads the launchd jobs
```

`install.py`:

1. creates `~/.config/session-manager/config.json` from `config.example.json` if it is missing;
2. links `orchestrator/` to `~/.claude/skills/herdr-orchestrator` (the skill Claude Code loads);
3. renders `launchd/*.plist.in` into `~/Library/LaunchAgents/<label>.plist` and loads each job.

Options: `--jobs ui,auto-compact,snapshot` to install only some jobs, `--no-load` to write the plists without loading them,
`--out DIR` to only render the plists into `DIR` (to review them).

Then, in a Claude session inside Herdr, say "orchestrate my sessions".

## Configuration

One JSON file, outside the repo: `~/.config/session-manager/config.json`, or the path in `$SESSION_MANAGER_CONFIG`.
Every key is optional; missing keys use the defaults in `orchestrator/scripts/smconfig.py`.
`python3 orchestrator/scripts/smconfig.py [key ...]` prints the effective values.

| Key | Default | Meaning |
|---|---|---|
| `herdr_bin` | `herdr` | Herdr CLI, a name on `PATH` or a path (`~` allowed) |
| `manager.pane` / `manager.name` | `""` / `session-manager` | the session-manager's pane id and agent name: it is left out of the board and gets the manager's controls |
| `manager.workspace` | `""` | workspace new sessions open in when the page starts them |
| `manager.workspace_prefix` | `🎛` | label prefix of the session-manager's workspace (sorted first, focused after regrouping) |
| `trusted_remotes` | `[]` | regexes on a checkout's `origin` URL: in matching folders the "trust this folder" prompt is answered automatically |
| `auto_trust` | `false` | answer the "trust this folder" prompt for every new session, whatever the folder (see the note below) |
| `ui.port` | `7878` | page port (127.0.0.1 only) |
| `ui.title` | `Session Manager` | page title |
| `ui.manager_label` | `""` | name for the session manager in the "Ask …" box (empty: "Ask the manager") |
| `ui.default_cwd` | `~` | default folder in the new-session form |
| `jira.site` | `""` | e.g. `https://your-site.atlassian.net`. Empty turns the Jira view off |
| `jira.cloud_id` / `jira.account_id` | `""` | used to find acli's token in the Keychain (`acli` account `jira:<cloud_id>:<account_id>`) |
| `jira.sprint_field` | `customfield_10020` | your Jira's sprint custom field |
| `jira.jql` | open tickets assigned to you + done in the active sprint | what the Jira view lists |
| `jira.ticket_prefixes` | `[]` | project keys (e.g. `["PROJ"]`) recognised in session names, branches and PR titles |
| `oncall.file` | `~/.config/session-manager/oncall.json` | upcoming on-call shifts shown in the header (written by Claude from the PagerDuty MCP; see `SKILL.md`) |
| `oncall.url` / `oncall.pagerduty_user_id` | `""` | link for the on-call chip; your PagerDuty user id |
| `auto_compact.every_hours` | `5` | hours between `/compact`s per session |
| `launchd.python` | `python3` on `PATH` | interpreter for the jobs |
| `launchd.labels.{ui,auto_compact,snapshot}` | `local.session-manager.*` | launchd job labels (also the log names in `~/Library/Logs/`) |
| `snapshot.dest` | `~/.config/session-manager/data` | where the snapshot writes |
| `snapshot.mirror` | `[]` | `[{"from": path, "to": path-under-dest, "include": [globs]}]`: folders are mirrored with `rsync --delete` |
| `snapshot.session_log` | `true` | write `<dest>/logs/sessions/<date>.md` |
| `snapshot.schedule` | 16:00 every day | `{"hour", "minute", "weekdays": [0-6]}` (0 = Sunday; empty = every day) |

> **Note on `auto_trust`:** the folder-trust prompt is Claude Code's safety check before it reads a folder's project settings, hooks and MCP servers. Turning `auto_trust` on skips that check for every folder a new session opens in, so keep it for a machine where you only open your own code. To trust only your own repos, leave it off and list them in `trusted_remotes`.

The page also keeps an API token in `~/.config/herdr-ui/token` (mode 0600) and its tmux config in `~/.config/herdr-ui/tmux.conf`.

`herdr/config.example.toml` is an optional Herdr sidebar layout that suits this setup; copy it to `~/.config/herdr/config.toml`.

### Name your board

"Session Manager" is only the default: give the board and its session manager names of your own. It's all in your
config, so no code changes and nothing to merge when you update.

```json
{
  "ui": { "title": "The Hive", "manager_label": "Queen Bee" },
  "launchd": { "labels": { "ui": "com.yourname.the-hive" } }
}
```

- `ui.title` is the page heading and browser tab title (the tab shows `(N) The Hive` when N sessions wait on you).
- `ui.manager_label` names the session manager in the "Ask …" box ("Ask Queen Bee").
- `launchd.labels.ui` (optional) renames the web page's launchd job and its log file. Re-run `python3 bin/install.py`
  after changing it; first unload the old job with `launchctl bootout gui/$(id -u)/<old label>` and delete `~/Library/LaunchAgents/<old label>.plist`.

Restart the page to apply the new names: `launchctl kickstart -k gui/$(id -u)/<ui label>`.

Pick a name you're free to use: avoid other people's trademarks, nicknames and product names.

## Usage

### Orchestrator (`orch.py`)

```bash
O=~/.claude/skills/herdr-orchestrator/scripts/orch.py
python3 $O overview [--all]                      # board of all sessions, blocked first
python3 $O watch --interval 15 --long-min 20     # one line per change (for Claude Code's Monitor tool)
python3 $O peek <pane|name> [lines]              # recent screen output
python3 $O tell <pane|name> "text" [--force]     # send a prompt (refuses if busy or you have an unsent draft)
python3 $O focus <pane|name>                     # switch your Herdr view there
python3 $O new <name> <cwd> --prompt "task" [--trust] [--new-workspace] [-- <claude args>]
python3 $O close <name>                          # close a session this orchestrator opened
```

It must run inside a Herdr pane (`HERDR_ENV=1`). `SKILL.md` has the rules the session manager follows: it never
answers approvals or questions for you, never closes sessions it didn't open, and never commits.

### Web page

`http://127.0.0.1:7878/` (the `ui` launchd job). Restart after changing `server.py`:
`launchctl kickstart -k gui/$(id -u)/<ui label>`. `index.html` is re-read on every request.
Run it by hand with `python3 orchestrator/ui/server.py [--port N] [--manager-pane P] [--workspace W] [--new-token]`.

### Terminal board and groups

```bash
python3 orchestrator/scripts/board.py [--interval 15] [--once]
python3 orchestrator/scripts/regroup.py <pane|name> <group>   # bugs refinement investigations questions reviews implementation design-docs automated
python3 orchestrator/scripts/regroup.py --sort
```

Sessions are grouped by the coloured dot at the start of their tab label (🔴 bugs, 🟠 refinement, 🟣 investigations,
🟡 questions, 🔵 reviews, 🟢 implementation, 🟤 design-docs, ⚪ automated).

### Auto-compact

The `auto_compact` job runs `scripts/herdr-auto-compact/compact.py` every 30 minutes. A session is compacted once it has
gone `every_hours` since its last compact, and only when it is idle with no unsent draft. State:
`~/.local/state/herdr-auto-compact.json`; log: `~/Library/Logs/<label>.log`.

### Snapshot

`bin/snapshot.sh` (the `snapshot` job) runs `bin/snapshot.py`; `--dry-run` lists what it would copy. It never commits:
the data folder is plain files.

### Clickable pane links (optional)

The skill writes pane ids as `herdr://focus/<pane>` links. To make them clickable, save this as an AppleScript
application (Script Editor → Export → Application), add `CFBundleURLTypes` with scheme `herdr` to its `Info.plist`,
and register it with `lsregister -f <app>`:

```applescript
on open location u
  set p to text 15 thru -1 of u -- strip "herdr://focus/"
  do shell script "PATH=$HOME/.local/bin:/opt/homebrew/bin:$PATH herdr agent focus " & quoted form of p
end open location
```

## Uninstall

```bash
python3 bin/install.py --uninstall     # unloads and removes the jobs and the skill link
rm -rf ~/.config/session-manager ~/.config/herdr-ui   # optional: settings, data and the page token
```

## License

[MIT](LICENSE)
