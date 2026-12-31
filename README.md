# herdr-session-board

A control tower for running many [Claude Code](https://claude.com/claude-code) sessions side by side in
[Herdr](https://github.com/ogulcancelik/herdr) (a terminal multiplexer for coding agents) on macOS.

- **Orchestrator skill** (`skills/herdr-orchestrator/`): turns one Claude session into a session manager that watches
  every other session, tells you which ones need you and why, flags stuck ones, and opens new sessions.
- **Web page** (`skills/herdr-orchestrator/ui/`): a local board of all sessions on `http://127.0.0.1:7878/`, with a live terminal
  per session, a new-session form, an "ask the session manager" box and optional Jira, GitHub, calendar and on-call views.
- **Terminal board** (`board.py`): the same board in a terminal pane.
- **Auto-compact** (`scripts/herdr-auto-compact/`): sends `/compact` to idle sessions every few hours.
- **Daily snapshot** (`tools/snapshot.py`): copies chosen folders (Claude memory, reports, settings) into a local
  data folder and writes a Markdown log of the open sessions.
- **Setup skill** (`skills/herdr-board-setup/`): guided install and configuration, including the GitHub and Jira logins.

## Requirements

- macOS (launchd jobs, Keychain)
- [Herdr](https://github.com/ogulcancelik/herdr) (`brew install herdr`) with its `herdr` CLI on `PATH`, and Claude Code running inside it
- Python 3.10+ (stdlib only)
- [`gh`](https://cli.github.com/), signed in, for the PR and GitHub views (optional)
- [`ttyd`](https://github.com/tsl0922/ttyd) and `tmux` for live terminals in the page (optional: `brew install ttyd tmux`)
- [`acli`](https://developer.atlassian.com/cloud/acli/), signed in to Jira (`acli jira auth login --web`), or a Jira API token, for the Jira view (optional; see [Jira login](#jira-login))

## Install

### As a Claude Code plugin (recommended)

In Claude Code:

```
/plugin install herdr-session-board --marketplace assafmlr/herdr-session-board
```

(or, on older Claude Code: `/plugin marketplace add assafmlr/herdr-session-board`, then
`/plugin install herdr-session-board@herdr-session-board`). Restart Claude Code, then say **"set up the board"**.

The `herdr-board-setup` skill checks the requirements, asks for each setting, walks you through the GitHub
(`gh auth login`) and Jira (`acli jira auth login --web`, or an API token) logins you choose, writes the config and runs `tools/install.py`.
It never asks for a token in the chat or writes one to a file: `gh`, `acli` and the macOS Keychain keep the logins.

The plugin's folder changes on every update, so `install.py` copies what the launchd jobs run to
`~/.local/share/herdr-session-board`. **After a plugin update, say "set up the board" again** (or re-run
`tools/install.py` from the new plugin folder) to refresh that copy.

### From a git checkout

```bash
git clone https://github.com/assafmlr/herdr-session-board.git ~/herdr-session-board
cd ~/herdr-session-board
python3 tools/install.py          # first run creates ~/.config/session-manager/config.json, then stops
$EDITOR ~/.config/session-manager/config.json
python3 tools/install.py          # links the skills and loads the launchd jobs
```

Here the jobs run from the checkout, so `git pull` updates them (restart the page after `server.py` changes).
Saying "set up the board" in Claude Code works here too, once the skills are linked.

### What `install.py` does

1. creates `~/.config/session-manager/config.json` from `config.example.json` if it is missing;
2. from a checkout, links `skills/herdr-orchestrator` and `skills/herdr-board-setup` into `~/.claude/skills`;
   as the plugin, links nothing and copies the runtime to `~/.local/share/herdr-session-board` instead
   (detected from where it runs; `--plugin` / `--checkout` override);
3. renders `launchd/*.plist.in` into `~/Library/LaunchAgents/<label>.plist` and loads each job.

Options: `--jobs ui,auto-compact,snapshot` to install only some jobs, `--no-load` to write the plists without loading them,
`--out DIR` to only render the plists into `DIR` (to review them).

Then, in a Claude session inside Herdr, say "orchestrate my sessions".

## Configuration

One JSON file, outside the repo: `~/.config/session-manager/config.json`, or the path in `$SESSION_MANAGER_CONFIG`.
Every key is optional; missing keys use the defaults in `skills/herdr-orchestrator/scripts/smconfig.py`.
`python3 skills/herdr-orchestrator/scripts/smconfig.py [key ...]` prints the effective values.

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
| `jira.auth` | `acli` | `acli` (its OAuth login) or `api_token` (see [Jira login](#jira-login)) |
| `jira.email` | `""` | your Atlassian account email, for `api_token` |
| `jira.cloud_id` / `jira.account_id` | `""` | for `acli`: used to find its token in the Keychain (`acli` account `jira:<cloud_id>:<account_id>`). With `api_token`, only `cloud_id` is used, and only for tokens made with scopes |
| `jira.sprint_field` | `customfield_10020` | your Jira's sprint custom field |
| `jira.jql` | open tickets assigned to you + done in the active sprint | what the Jira view lists |
| `jira.ticket_prefixes` | `[]` | project keys (e.g. `["PROJ"]`) recognised in session names, branches and PR titles |
| `oncall.file` | `~/.config/session-manager/oncall.json` | upcoming on-call shifts shown in the header (written by Claude from the PagerDuty MCP; see `SKILL.md`) |
| `oncall.url` / `oncall.pagerduty_user_id` | `""` | link for the on-call chip; your PagerDuty user id |
| `calendar.enabled` | `false` | `true` adds the Calendar view and the next-meeting chip (needs the calendar's address in the Keychain, see "Calendar" below) |
| `calendar.calendars` | `[]` | which calendars to show, e.g. `[{"id": "primary", "name": "Me"}, {"id": "abc@group.calendar.google.com", "name": "Team"}]`. The first is yours: only its meetings reach the chip and the count. Empty: your main one |
| `calendar.days` | `7` | how many days after today the Calendar view lists (1–31) |
| `calendar.source` | `ical` | `ical`: Google's secret iCal address, read live; `file`: a copy written by Claude, for organizations that turn that address off |
| `calendar.file` | `~/.config/session-manager/calendar.json` | that copy |
| `calendar.refresh` | 8–19 at :50, Sunday–Thursday | when the `calendar` launchd job makes a new copy: hourly `from`–`to`, at `minute`, on `weekdays` (0 = Sunday). Re-run `tools/install.py --jobs calendar` after a change |
| `auto_compact.every_hours` | `5` | hours between `/compact`s per session |
| `launchd.python` | `python3` on `PATH` | interpreter for the jobs |
| `launchd.labels.{ui,auto_compact,snapshot,calendar}` | `local.session-manager.*` | launchd job labels (also the log names in `~/Library/Logs/`) |
| `snapshot.dest` | `~/.config/session-manager/data` | where the snapshot writes |
| `snapshot.mirror` | `[]` | `[{"from": path, "to": path-under-dest, "include": [globs]}]`: folders are mirrored with `rsync --delete` |
| `snapshot.session_log` | `true` | write `<dest>/logs/sessions/<date>.md` |
| `snapshot.schedule` | 16:00 every day | `{"hour", "minute", "weekdays": [0-6]}` (0 = Sunday; empty = every day) |

> **Note on `auto_trust`:** the folder-trust prompt is Claude Code's safety check before it reads a folder's project settings, hooks and MCP servers. Turning `auto_trust` on skips that check for every folder a new session opens in, so keep it for a machine where you only open your own code. To trust only your own repos, leave it off and list them in `trusted_remotes`.

The page also keeps an API token in `~/.config/herdr-ui/token` (mode 0600) and its tmux config in `~/.config/herdr-ui/tmux.conf`.

`herdr/config.example.toml` is an optional Herdr sidebar layout that suits this setup; copy it to `~/.config/herdr/config.toml`.

### Jira login

- **`acli`** (default): run `acli jira auth login --web`. The board reads acli's OAuth token from the Keychain and has
  acli refresh it. When that refresh stops working, you have to log in again.
- **`api_token`**: doesn't need acli, and works until the token expires (you pick the date, up to a year).
  1. Create a token at <https://id.atlassian.com/manage-profile/security/api-tokens>. A token made *with scopes* needs
     `read:jira-work` and `write:jira-work` (for status changes), and `jira.cloud_id` in the config.
  2. Copy it, then store it from the clipboard, so it never lands in your shell history:
     ```bash
     security add-generic-password -U -s herdr-session-board-jira -a you@example.com -w "$(pbpaste)" && pbcopy </dev/null
     ```
     (Don't use `-w` without a value: its prompt cuts long tokens short.)
  3. Set `"auth": "api_token"` and `"email": "you@example.com"` under `jira`, then restart the page.

  To replace an expired token, repeat steps 1 and 2; no restart needed. To remove it:
  `security delete-generic-password -s herdr-session-board-jira`.

**Jira from any Claude session.** `skills/herdr-orchestrator/scripts/jira.py` calls the Jira REST API (v3) with the
same login, so every session can share the board's login and needs no acli or token of its own. It prints the JSON
response and never prints the token:

```bash
J=<plugin or checkout>/skills/herdr-orchestrator/scripts/jira.py
python3 $J check                                   # is the login working?
python3 $J GET "/issue/PROJ-1?expand=changelog"    # ticket with its history
python3 $J GET /issue/PROJ-1/comment
python3 $J POST /search/jql --data '{"jql": "assignee = currentUser()", "fields": ["summary"]}'
python3 $J PUT /issue/PROJ-1 --data @body.json     # body from a file
```

To have every session use it, point them at it from your `~/.claude/CLAUDE.md`.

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
- `launchd.labels.ui` (optional) renames the web page's launchd job and its log file. Re-run `python3 tools/install.py`
  after changing it; first unload the old job with `launchctl bootout gui/$(id -u)/<old label>` and delete `~/Library/LaunchAgents/<old label>.plist`.

Restart the page to apply the new names: `launchctl kickstart -k gui/$(id -u)/<ui label>`.

Pick a name you're free to use: avoid other people's trademarks, nicknames and product names.

## Usage

### Orchestrator (`orch.py`)

```bash
O=<plugin or checkout>/skills/herdr-orchestrator/scripts/orch.py
python3 $O overview [--all]                      # board of all sessions, blocked first
python3 $O watch --interval 15 --long-min 20     # one line per change (for Claude Code's Monitor tool)
python3 $O peek <pane|name> [lines]              # recent screen output
python3 $O tell <pane|name> "text" [--force]     # send a prompt (refuses if busy or you have an unsent draft)
python3 $O focus <pane|name>                     # switch your Herdr view there
python3 $O new <name> <cwd> --prompt "task" [--trust] [--new-workspace] [-- <claude args>]
python3 $O close <name>                          # close a session this orchestrator opened
```

For Jira calls from sessions with the board's login, see `jira.py` under [Jira login](#jira-login).

It must run inside a Herdr pane (`HERDR_ENV=1`). `SKILL.md` has the rules the session manager follows: it never
answers approvals or questions for you, never closes sessions it didn't open, and never commits.

### Web page

`http://127.0.0.1:7878/` (the `ui` launchd job). Restart after changing `server.py`:
`launchctl kickstart -k gui/$(id -u)/<ui label>`. `index.html` is re-read on every request.
Run it by hand with `python3 skills/herdr-orchestrator/ui/server.py [--port N] [--manager-pane P] [--workspace W] [--new-token]`.

What the page does:

- Next on-call notice in the header, read from the file at `oncall.file` in the config. The server has no PagerDuty access: to refresh it, use the PagerDuty MCP (`list_oncalls`, the user id at `oncall.pagerduty_user_id`, the next 90 days) and rewrite that file (`fetched_at`, `shifts[]` with `schedule`, `schedule_url`, `start`, `end`, `note`). The page marks it out of date after 3 days.
- **Calendar** view (`/#calendar`) and next-meeting chip in the header, read-only. `GET /api/calendar` (`?force=1` from Refresh) reads Google Calendar's "Secret address in iCal format" from the Keychain (service `herdr-session-board-calendar`, account `ical`), at most every 5 minutes, and expands repeating events itself (`scripts/ics.py`). One card per day, with Join (Meet, Zoom, Teams, Webex links) and Open. The chip shows the current meeting, or the next one from 10 minutes before it starts; it leaves out all-day, declined and "Free" events and blocks of 12 hours or more. After a failed read the last list stays, with the error. Anyone with the address can read the calendar, so it's never in the config, an error or the page. To store it, copy it (Google Calendar settings → your calendar → Integrate calendar) and run `security add-generic-password -U -s herdr-session-board-calendar -a ical -w "$(pbpaste)" && pbcopy </dev/null`. To revoke it, use Reset on the same settings page. With several calendars, each has its own address, stored with the calendar's id as the account (`ical` for `primary`). **Without that address** (`calendar.source: "file"`) the view shows a copy that Claude makes, and says when; it warns after 24 hours. The `calendar` launchd job makes a new copy hourly (`calendar.refresh`): `scripts/calrefresh.py` runs `claude -p` (Haiku) with only the read-only `list_events` tool of the claude.ai Google Calendar connector allowed. Its log is `~/Library/Logs/<calendar label>.log`; if it says the connection returned an error, sign in again with `/mcp`. To refresh by hand, run that script, or call the Google Calendar connector's `list_events` for each calendar (`startTime` today at 00:00, `endTime` three weeks later, `orderBy: startTime`, `pageSize: 250`), then `python3 skills/herdr-orchestrator/scripts/calfile.py <saved result.json> [<the next calendar's> …] --until <endTime date>`.
- **Layout:** all four views (Sessions, My Jira, PRs & CI, Calendar) share one look: a centred column, summary tiles with counts at the top, one card per group (coloured dot, name, count badge), two-line rows (bold title; muted details) and coloured status chips. Click a card's header (or press Enter on it) to collapse or expand that group; collapsed groups are remembered in localStorage, and a collapsed session group still shows "❗ N" when sessions in it are waiting on the user. The address always names the current view (`#jira`, `#github`, `#calendar`, or `#pane=<open session>`/nothing for Sessions), and the view is also kept in localStorage, so a reload returns to the same view and open panel.
- **My Jira** view (header switch, or `/#jira`): tiles In progress / To do / Done this sprint, then one card per sprint: the active sprint (its Done tickets folded behind "Show N done tickets"), future sprints by start date, and Backlog = open and in no sprint (sprint field `jira.sprint_field`). Each row has the key and summary, type, priority (High and above), parent epic, last update, a status chip, a button for each session whose name contains the ticket key, and a link to each of the user's open PRs with the key in its branch or title (coloured by PR state, with its CI result). `GET /api/jira` reads the Jira login from the Keychain (`jira.auth`), calls the Jira REST search (`assignee = currentUser() AND (statusCategory != Done OR sprint in openSprints())`), refreshes acli's token on 401 (`acli` login only), and caches for 50 s; the page refetches every minute and on return to the tab. Each ticket has a status button: it lists Jira's allowed transitions (`GET /api/jira/transitions`) and, after the user confirms, applies one (`POST /api/jira/transition`). The server only changes tickets in the user's own open assigned list, and only with a transition Jira currently offers. The **board button** picks the Jira board to watch (search by name, `GET /api/jira/boards?q=`; or "All my tickets"); the choice is remembered in localStorage, and the first time it's the board of the user's active sprint. With a board, the cards show only the user's tickets on it (the header says how many are elsewhere), plus an **Unassigned** card (`GET /api/jira/board?id=`): its open unassigned tickets, active and future sprints first, then the top of the backlog, 30 at most, with "Start session" and "Assign to me" (`POST /api/jira/assign`, after the user confirms; it re-reads the ticket first and never takes one from someone else), but no status changes. Boards use Jira's agile API, which needs a login allowed to read boards (an API token without scopes is).
- Each session row shows `ctx N% · 5h N%` parsed from its status bar (`CTX:` / `5h:`; last seen value while blocked), and, when its name contains a ticket key with one of the `jira.ticket_prefixes` (e.g. proj-1234), that ticket's Jira status as a chip (`GET /api/jira/keys`); a Done/Cancelled ticket shows "✓ Done · close?". Tickets with no session have "＋ Start session", which opens the new-session form prefilled (name = key, group by type: Bug→bugs, Spike→investigations, Epic→refinement, else implementation; prompt with the ticket link and "plan first, no commits").
- Each row lists the session's **open PRs** as links (repo#number, CI ✓/✗/●, draft, review) on a line above `ctx · 5h`. The server fetches all the user's open PRs in one read-only search (`gh api graphql`, `is:pr is:open author:@me`) in a background thread every 90 s, and matches them to a session by repo + branch (branch read from `.git` files, no git commands) or by the ticket key in the PR's branch or title, so one session can show PRs in several repos. Merged/closed PRs aren't shown.
- "While you were away": the page keeps a snapshot in localStorage while it's focused; on return after ≥30 min it shows a dismissible card with sessions that finished a turn, now need the user, were opened or closed, ticket status changes, and PR/CI changes.
- **PRs & CI** view (GitHub; header switch, or `/#github`): all the user's open PRs from the same search (`GET /api/prs`, `?force=1` from Refresh), with tiles and a card each for Ready to merge / Needs attention / Waiting / Drafts (by `mergeStateStatus`, `mergeable`, CI rollup and review decision; empty cards hidden). Each row has a CI badge, repo #number and title, branch → base, +/− lines, opened/updated times, state chips, and a button to the session that owns the PR, or, on a PR with a problem and no session, "＋ Fix in a new session": the new-session form prefilled with the PR, what's wrong and the failing checks (folder: that of a live session in the same repo, else the default). "Open to merge ↗" appears **only on PRs in Ready to merge**, and only opens the PR on GitHub at its merge box: the page never merges or approves. Failed CI links to each failing check (CircleCI job URLs from the status contexts). A draft's "Mark ready" button ("draft · mark ready" on session rows) runs `gh pr ready` after the user confirms (`POST /api/prs/ready`), only for the user's own open draft PRs: the page's only GitHub write. The **Waiting for my review** card lists others' open, non-draft PRs that request the user's review (`review-requested:@me`): asked by name first, then through a team, bots last, 20 at most, each with the session reviewing it (its name has the PR number, like `pr123-…`) or "＋ Start review session" (prefilled; the prompt says not to comment, approve or push). The **Main branch CI** card below the pull requests has one chip per repo where the user has an open PR or merged one in the last 14 days: the CI state of the default branch's latest commit, linking to that branch's runs on CircleCI or GitHub Actions (for any other CI, its commits page). Repos with no CI on that commit are left out.
- **Terminal** column on the right of the Sessions view (header ">_ Terminal" button or the column's ✕ hides it; drag its left edge to resize; both remembered): a plain login shell (`$SHELL -l`) in the home folder via ttyd at `/term/shell/` (`POST /api/shell`), behind the same token cookie, Host check and Unix socket as the session terminals. The shell runs in one tmux session on the page's own tmux server (`tmux -L session-board`, config `~/.config/herdr-ui/tmux.conf`: status off, mouse on, 50k history), so reloads and hiding only detach. It has one tmux window per session folder: opening a session's panel switches to (or creates) a window named after the session in its cwd, and closing the panel switches to the `home` window (`POST /api/shell {"pane": ...}`, `new-window -S`). The server only switches windows; it never types into a shell. Every open page shares that one shell. ttyd exits with its last client (`-q`); without tmux it falls back to a fresh `$SHELL -l` per connection.
- **The Sessions view always shows a panel:** with none open (fresh load, coming back from My Jira or PRs & CI) it opens **the session manager's panel**. Closing another session's panel (✕ or Esc), closing the session itself, or a viewed session that stays gone for 20 s (not during a restart) also lands on the session manager's panel.
- Status icons: the session manager always has the basketball (dribbling while working). Every other session gets a random icon from boots, dancing shoes, man (flick-flak), ballerina (pirouette), skateboarder, juggler, swimmer, surfer and boxer, and a new random one (never the same twice in a row) each time it starts a new turn. Assigned server-side in `$TMPDIR/herdr-orchestrator/ui-icons.json`. Each animation's phase follows the page clock (negative `animation-delay` via `--ad`), so the 5 s board refresh doesn't restart them.
- Live board with tiles Waiting on you / Your turn / Working / Sessions (hidden while a panel is open, when the total number of sessions, without the manager, shows under the manager's message box instead), one card per tab-dot group (empty groups shown as chips), the open row marked with a blue edge, each row with a one-line preview of what the session last said, and the browser tab title showing "(N)" sessions waiting on the user. The header's "waiting on you" / "your turn" counts open the next such session on each click, and opening a session expands its group if it was collapsed. The line above the groups has "Collapse all" / "Expand all" and "Close N finished": sessions whose Jira ticket is done and that are idle with no unsent draft, listed with checkboxes to confirm, and checked again right before each one is closed. Optional desktop alerts (header button) while the page isn't in front: session blocked / turn finished, a PR's CI failed or it became ready to merge, a main branch started failing (with alerts on, PRs are also polled in the background).
- Per-session **Live** view: the session's real terminal in an iframe. The server starts `ttyd` (Homebrew) on a private Unix socket running `herdr agent attach <pane>`, behind a token-cookie proxy at `/term/<pane>/`. Typing there is the user typing, exactly as in Herdr (Esc, approvals, everything). While a panel is open, Herdr shows that session at the panel's size; it goes back when the panel closes (ttyd exits with its last client). Without ttyd it falls back to a polled picture of the screen.
- A session's header shows its name, status and folder. Its **⋯** menu (not on the session manager) has: change group (picking a group applies it: tab dot + `/color`), rename (type a name, press Enter: tab + agent), compact (sends `/compact`; only while idle with no unsent draft), restart on the latest Claude Code (`/exit` → `claude --resume <id> -n <name>` → rename back → `/color`), and close with confirmation.
- A new-session form that runs `orch.py new --trust` (the user wants every session opened from the UI to trust its folder), then sets the dot and `/color`, then sends the prompt.
- **Clash warning:** "⚠ also editing <folder>: <session>" on a row and in its header when two live sessions both changed files in the same checkout or worktree in the last 2 hours. The server reads the sessions' transcripts (`~/.claude/projects`, only what was added since the last look) for the edit tools' files and for shell commands that write in place (`sed -i`, Python `write_text` / `open(…, "w")`, `git apply`); other shell writes are missed.
- An idle session whose context is 75% full or more, with no unsent draft, has a **Compact** button on its row.
- **Security:** binds to 127.0.0.1 only, with a token on every API call. The token is saved in `~/.config/herdr-ui/token` (mode 0600) and reused, so restarts don't break open pages; `--new-token` rotates it and open pages reload themselves.

### Tests

```bash
python3 -m unittest discover -s tests
```

`tests/test_server.py` checks the server's logic with GitHub and Jira replaced by fakes. `tests/test_page.py` runs the page in headless
Chrome against `tests/fake_board.py`, a server with made-up data (skipped if no Chrome is found; `CHROME=<path>` picks one). Neither touches
real sessions, GitHub or Jira.

### Terminal board and groups

```bash
python3 skills/herdr-orchestrator/scripts/board.py [--interval 15] [--once]
python3 skills/herdr-orchestrator/scripts/regroup.py <pane|name> <group>   # bugs refinement investigations questions reviews implementation design-docs automated
python3 skills/herdr-orchestrator/scripts/regroup.py --sort
```

Sessions are grouped by the coloured dot at the start of their tab label (🔴 bugs, 🟠 refinement, 🟣 investigations,
🟡 questions, 🔵 reviews, 🟢 implementation, 🟤 design-docs, ⚪ automated).

### Auto-compact

The `auto_compact` job runs `scripts/herdr-auto-compact/compact.py` every 30 minutes. A session is compacted once it has
gone `every_hours` since its last compact, and only when it is idle with no unsent draft. State:
`~/.local/state/herdr-auto-compact.json`; log: `~/Library/Logs/<label>.log`.

### Snapshot

`tools/snapshot.sh` (the `snapshot` job) runs `tools/snapshot.py`; `--dry-run` lists what it would copy. It never commits:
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
python3 tools/install.py --uninstall   # unloads and removes the jobs, the skill links and the runtime copy
/plugin uninstall herdr-session-board   # in Claude Code, if you installed the plugin
rm -rf ~/.config/session-manager ~/.config/herdr-ui   # optional: settings, data and the page token
```

## License

[MIT](LICENSE)
