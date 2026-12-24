---
name: herdr-orchestrator
description: Use when running inside Herdr (HERDR_ENV=1) and the user wants this session to act as the orchestrator over all their other Claude sessions — monitor progress, spot stuck or blocked sessions, report what needs them, nudge idle sessions, or open new sessions for new work. Triggers on "orchestrate my sessions", "monitor my sessions", "which sessions need me", "what are my sessions doing", "start a new session for X".
---

# Herdr Orchestrator

## Overview

This session becomes the control tower for every Claude session in the user's Herdr session: it watches them all, tells the user which ones need them and why, summarizes progress, flags sessions that look stuck, and opens new sessions on request. The user still drives each session; the orchestrator watches, reports, and acts only where the user has said it may.

**REQUIRED BACKGROUND:** the `herdr` skill (CLI semantics, agent states, safety rules). For fan-out work with brief/result files, the `herdr-parallel` skill.

`O=~/.claude/skills/herdr-orchestrator/scripts/orch.py` — always run as `python3 "$O" …`.

## Start

1. `test "$HERDR_ENV" = 1` must pass. If not, say you're not inside Herdr and stop.
2. `python3 "$O" overview` and give the user a short board (see **Reporting**).
3. Start the watcher with the **Monitor** tool so changes arrive as notifications:
   - command: `python3 ~/.claude/skills/herdr-orchestrator/scripts/orch.py watch --interval 15 --long-min 20`
   - description: `herdr claude sessions`
   - timeout_ms: the maximum. When it expires, re-arm it with the same command unless the user said to stop.

## Watch events and what to do

| Event | Do |
|-------|----|
| `BLOCKED: <pane> … — <question>` | `peek` it, then tell the user in one line which session is asking what (approval of which command, which question). **Never answer approvals or questions for them.** Offer `focus` to jump there. |
| `TURN DONE: <pane> …` | `peek` it and give a one-line progress note (finished X / asked Y / proposed a plan). If it asked something in plain text, say so — idle can mean "waiting for you". |
| `LONG RUNNING: <pane> … working for Nm` | `peek` it twice ~1 min apart. Same tool retried, the same error looping, or no new output → report it as **likely stuck** with the evidence. Otherwise note it's still progressing. |
| `NEW …` / `GONE …` | Mention briefly in the next report; no action. |
| `UNBLOCKED` | Usually the user answered it; no action. |

Batch quiet events: don't message the user for every TURN DONE when several land together — one short board is better.

## Commands

| Need | Command |
|------|---------|
| Board of all sessions (blocked first) | `python3 "$O" overview` (`--all` includes this session) |
| What a session is doing | `python3 "$O" peek <pane\|name> [lines]` |
| Send a prompt | `python3 "$O" tell <pane\|name> "<text>"` |
| Jump the user's view to a session | `python3 "$O" focus <pane\|name>` |
| Open a new session | `python3 "$O" new <name> <cwd> --prompt "<task>" [--trust] [--new-workspace] [-- <claude args>]` |
| Close a session this orchestrator opened | `python3 "$O" close <name>` |

Targets are pane ids (`w1:p1`, shown in `overview`) or agent names.

## Web UI

The user also has a local web page for managing sessions: `http://127.0.0.1:7878/`.

- **Code:** `~/.claude/skills/herdr-orchestrator/ui/`. `server.py` is a Python stdlib server that wraps the herdr CLI and `orch.py`; `index.html` is vanilla JS.
- **Settings** come from `~/.config/session-manager/config.json` (or `$SESSION_MANAGER_CONFIG`); `python3 scripts/smconfig.py [key ...]` prints them. Keys are listed in the repo's `config.example.json` and README.
- **Runs as** the launchd job named by `launchd.labels.ui` in the config (RunAtLoad + KeepAlive; log `~/Library/Logs/<label>.log`). After changing `server.py`, restart it with `launchctl kickstart -k gui/$(id -u)/<label>`. `index.html` is re-read on every request, so page changes need only a browser reload. Options: `--port`, `--manager-pane`, `--new-token`.
- **What the page does:**
  - Next on-call notice in the header, read from the file at `oncall.file` in the config. The server has no PagerDuty access: to refresh it, use the PagerDuty MCP (`list_oncalls`, the user id at `oncall.pagerduty_user_id`, the next 90 days) and rewrite that file (`fetched_at`, `shifts[]` with `schedule`, `schedule_url`, `start`, `end`, `note`). The page marks it out of date after 3 days.
  - **Layout:** all three views (Sessions, My Jira, GitHub) share one look: a centred column, summary tiles with counts at the top, one card per group (coloured dot, name, count badge), two-line rows (bold title; muted details) and coloured status chips. The address always names the current view (`#jira`, `#github`, or `#pane=<open session>`/nothing for Sessions), and the view is also kept in localStorage, so a reload returns to the same view and open panel.
  - **My Jira** view (header switch, or `/#jira`): tiles In progress / To do / Done this sprint, then one card per sprint: the active sprint (its Done tickets folded behind "Show N done tickets"), future sprints by start date, and Backlog = open and in no sprint (sprint field `jira.sprint_field`). Each row has the key and summary, type, priority (High and above), parent epic, last update, a status chip, and a button to open the session whose name contains the ticket key. `GET /api/jira` reads acli's OAuth token from the Keychain, calls the Jira REST search (`assignee = currentUser() AND (statusCategory != Done OR sprint in openSprints())`), refreshes the token via acli on 401, and caches for 50 s; the page refetches every minute and on return to the tab. Each ticket has a status button: it lists Jira's allowed transitions (`GET /api/jira/transitions`) and, after the user confirms, applies one (`POST /api/jira/transition`). The server only changes tickets in the user's own open assigned list, and only with a transition Jira currently offers.
  - Each session row shows `ctx N% · 5h N%` parsed from its status bar (`CTX:` / `5h:`; last seen value while blocked), and, when its name contains a ticket key with one of the `jira.ticket_prefixes` (e.g. proj-1234), that ticket's Jira status as a chip (`GET /api/jira/keys`); a Done/Cancelled ticket shows "✓ Done · close?". Tickets with no session have "＋ Start session", which opens the new-session form prefilled (name = key, group by type: Bug→bugs, Spike→investigations, Epic→refinement, else implementation; prompt with the ticket link and "plan first, no commits").
  - Each row lists the session's **open PRs** as links (repo#number, CI ✓/✗/●, draft, review) on a line above `ctx · 5h`. The server fetches all the user's open PRs in one read-only search (`gh api graphql`, `is:pr is:open author:@me`) in a background thread every 90 s, and matches them to a session by repo + branch (branch read from `.git` files, no git commands) or by the ticket key in the PR's branch or title, so one session can show PRs in several repos. Merged/closed PRs aren't shown.
  - "While you were away": the page keeps a snapshot in localStorage while it's focused; on return after ≥30 min it shows a dismissible card with sessions that finished a turn, now need the user, were opened or closed, ticket status changes, and PR/CI changes.
  - **GitHub** view (header switch, or `/#github`): all the user's open PRs from the same search (`GET /api/prs`, `?force=1` from Refresh), with tiles and a card each for Ready to merge / Needs attention / Waiting / Drafts (by `mergeStateStatus`, `mergeable`, CI rollup and review decision; empty cards hidden). Each row has a CI badge, repo #number and title, branch → base, +/− lines, opened/updated times, state chips, and a button to the session that owns the PR. "Open to merge ↗" appears **only on PRs in Ready to merge**, and only opens the PR on GitHub at its merge box: the page never merges or approves. Failed CI links to each failing check (CircleCI job URLs from the status contexts). A draft's "Mark ready" button ("draft · mark ready" on session rows) runs `gh pr ready` after the user confirms (`POST /api/prs/ready`), only for the user's own open draft PRs: the page's only GitHub write.
  - **Terminal** column on the right of the Sessions view (header ">_ Terminal" button or the column's ✕ hides it; drag its left edge to resize; both remembered): a plain login shell (`$SHELL -l`) in the home folder via ttyd at `/term/shell/` (`POST /api/shell`), behind the same token cookie, Host check and Unix socket as the session terminals. The shell runs in one tmux session on the page's own tmux server (`tmux -L session-board`, config `~/.config/herdr-ui/tmux.conf`: status off, mouse on, 50k history), so reloads and hiding only detach. It has one tmux window per session folder: opening a session's panel switches to (or creates) a window named after the session in its cwd, and closing the panel switches to the `home` window (`POST /api/shell {"pane": ...}`, `new-window -S`). The server only switches windows; it never types into a shell. Every open page shares that one shell. ttyd exits with its last client (`-q`); without tmux it falls back to a fresh `$SHELL -l` per connection.
  - **The Sessions view always shows a panel:** with none open (fresh load, coming back from My Jira/GitHub) it opens **the session manager's panel**. Closing another session's panel (✕ or Esc), closing the session itself, or a viewed session that stays gone for 20 s (not during a restart) also lands on the session manager's panel.
  - Status icons: the session manager always has the basketball (dribbling while working). Every other session gets a random icon from boots, dancing shoes, man (flick-flak), ballerina (pirouette), skateboarder, juggler, swimmer, surfer and boxer, and a new random one (never the same twice in a row) each time it starts a new turn. Assigned server-side in `$TMPDIR/herdr-orchestrator/ui-icons.json`. Each animation's phase follows the page clock (negative `animation-delay` via `--ad`), so the 5 s board refresh doesn't restart them.
  - Live board with tiles Waiting on you / Your turn / Working / Sessions (hidden while a panel is open), one card per tab-dot group (empty groups shown as chips), the open row marked with a blue edge, each row with a one-line preview of what the session last said, and the browser tab title showing "(N)" sessions waiting on the user. Optional desktop alerts (header button) for blocked / turn finished.
  - Per-session **Live** view: the session's real terminal in an iframe. The server starts `ttyd` (Homebrew) on a private Unix socket running `herdr agent attach <pane>`, behind a token-cookie proxy at `/term/<pane>/`. Typing there is the user typing, exactly as in Herdr (Esc, approvals, everything). While a panel is open, Herdr shows that session at the panel's size; it goes back when the panel closes (ttyd exits with its last client). Without ttyd it falls back to a polled picture of the screen.
  - Focus, change group (picking a group applies it: tab dot + `/color`), rename (type a name, press Enter: tab + agent), restart on the latest Claude Code (`/exit` → `claude --resume <id> -n <name>` → rename back → `/color`), and close with confirmation.
  - A new-session form that runs `orch.py new --trust` (the user wants every session opened from the UI to trust its folder), then sets the dot and `/color`, then sends the prompt.
- **Restrictions in the UI:** restart, rename and group change are disabled for session-manager, and its panel has no Close button at all.
- **Its "Ask …" box (it sends to the session manager, named by `ui.manager_label`; clicking its title opens the session manager's panel) types into this orchestrator's prompt.** Text arriving that way is the user's own request: route it like any other (see Hard rules). The UI never sends while this session is busy or has a draft.
- **Sessions the user opens or closes from the UI aren't in `orch.py`'s spawned list,** so `orch.py close` won't close them. The watcher still reports them as `NEW`/`GONE`.
- **Security:** binds to 127.0.0.1 only, with a token on every API call. The token is saved in `~/.config/herdr-ui/token` (mode 0600) and reused, so restarts don't break open pages; `--new-token` rotates it and open pages reload themselves.

## Opening new sessions

- Ask before opening one unless the user already asked for it. Each is a full Claude session that costs tokens.
- The prompt must stand alone: goal, repo/cwd, ticket, the facts you already know, scope, and what "done" looks like. The new session sees none of this conversation. Long prompts: write a file and pass `--prompt-file`.
- Code changes in a repo another session is also editing: give the new one its own worktree (`git worktree add …` or `herdr worktree create --cwd <repo> --branch <b> --no-focus`) and use that as `<cwd>`.
- With `auto_trust: true` in the config, the **folder-trust** prompt is answered automatically for every new session. Otherwise it is answered automatically when `<cwd>` is a checkout (or worktree) whose `origin` matches one of the `trusted_remotes` regexes in the config. Exit 3 = claude is waiting on the trust prompt in any other folder. Tell the user which pane, or re-run with `--trust` **only** if the user said to and the folder is their own.
- New sessions open as a tab in this workspace without stealing focus; `--new-workspace` puts one in its own workspace.
- Extra claude flags after `--` (e.g. `-- --model sonnet`, `-- --permission-mode plan`). Never pass a mode that bypasses approvals unless the user explicitly asks.
- Need a written report back from several parallel workers? Use `herdr-parallel`'s `fleet.sh spawn`/`wait`/`read` instead.

## Hard rules

- **The orchestrator never does task work itself.** Any question or task the user brings (a code question, an investigation, a ticket) goes to a session: route it to an existing session that already owns that context (`tell`), otherwise open a new one with `new` without asking first — the user's request is the go-ahead. The orchestrator only watches, reports, routes and opens/closes sessions.

- **Sessions belong to the user.** Prompt a session only when the user asked you to, or to deliver a task you opened it for. `tell` refuses when the session is working/blocked (it would land mid-turn or answer a pending approval) and **always** refuses when the user has typed unsent text in that prompt box. Use `--force` only when the user explicitly wants a mid-turn message; there is no override for a draft.
- **Never approve permission prompts, answer questions, or accept plans** on the user's behalf — report them.
- **Never close panes you didn't open.** `close` only works on this orchestrator's own sessions.
- **Don't commit, push, or open PRs**, and don't ask sessions to, unless the user says so.
- **Don't trust a session's claims blindly** when summarizing — say "reports X" unless you verified it.

## Reporting

Render the board as a markdown table (not bullet lists), rows sorted needs-you → stuck → your turn → working:

```
| Pane | Session | State | For | What / needs |
|------|---------|-------|-----|--------------|
| [w22:p1](herdr://focus/w22:p1) | infra-upgrade | 🔴 Needs you | 3m | wants approval: `terraform apply` |
| [w1Y:p1](herdr://focus/w1Y:p1) | proj-1234 | 🟠 Likely stuck | 41m | same failing `nx test` 3x |
| [w10:p1](herdr://focus/w10:p1) | docs-site | 🟡 Your turn | 1h | finished, proposed: run storybook |
| [w2:pC](herdr://focus/w2:pC) | orch-test | 🟢 Working | 12m | editing tests (progressing) |
```

Always render pane ids as `[<pane>](herdr://focus/<pane>)` links (tables and one-line updates). Clicking them needs a handler for the `herdr://` scheme (optional; see the README: a small AppleScript applet that runs `herdr agent focus <pane>`).

Single-event updates (one TURN DONE / BLOCKED) can stay a one-line sentence; use the table whenever reporting on two or more sessions.

Then one line on what you'll keep watching. Use pane ids so the user can say "focus w22:p1" or "tell w10:p1 go ahead".
