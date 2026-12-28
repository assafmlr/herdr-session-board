---
name: herdr-orchestrator
description: Use when running inside Herdr (HERDR_ENV=1) and the user wants this session to act as the orchestrator over all their other Claude sessions — monitor progress, spot stuck or blocked sessions, report what needs them, nudge idle sessions, or open new sessions for new work. Triggers on "orchestrate my sessions", "monitor my sessions", "which sessions need me", "what are my sessions doing", "start a new session for X".
---

# Herdr Orchestrator

## Overview

This session becomes the control tower for every Claude session in the user's Herdr session: it watches them all, tells the user which ones need them and why, summarizes progress, flags sessions that look stuck, and opens new sessions on request. The user still drives each session; the orchestrator watches, reports, and acts only where the user has said it may.

**REQUIRED BACKGROUND:** the `herdr` skill (CLI semantics, agent states, safety rules). For fan-out work with brief/result files, the `herdr-parallel` skill.

`O=<this skill's base directory>/scripts/orch.py`, as an absolute path — always run as `python3 "$O" …`. Claude Code shows the base directory when it loads this skill: a folder under `~/.claude/plugins/` for the plugin, `~/.claude/skills/herdr-orchestrator` for a manual install.

## Start

1. `test "$HERDR_ENV" = 1` must pass. If not, say you're not inside Herdr and stop.
2. `python3 "$O" overview` and give the user a short board (see **Reporting**).
3. Start the watcher with the **Monitor** tool so changes arrive as notifications:
   - command: `python3 <absolute path of $O> watch --interval 15 --long-min 20`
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

### Prompts typed into the wrong session

Whenever you peek a session, read its real draft (`board.draft(<pane>)`; an empty string is grey suggestion text, not a draft) and the user's latest submitted prompt. If either one belongs to another session's work (a different ticket, repo or PR, or orchestration tooling typed into a task session), tell the user right away: which session it landed in, which session owns that work, and suggest moving it there. Don't move, delete or send anything yourself; the user decides. If the prompt was already submitted and the session started on it, say so and suggest interrupting it.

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

- **Code:** the `ui/` folder next to this file. The running page uses the copy `install.py` made: `~/.local/share/herdr-session-board/skills/herdr-orchestrator/ui/` for the plugin, the git checkout itself otherwise (the launchd plist shows which). `server.py` is a Python stdlib server that wraps the herdr CLI and `orch.py`; `index.html` is vanilla JS.
- **Settings** come from `~/.config/session-manager/config.json` (or `$SESSION_MANAGER_CONFIG`); `python3 scripts/smconfig.py [key ...]` prints them. Keys are listed in the repo's `config.example.json` and README.
- **Runs as** the launchd job named by `launchd.labels.ui` in the config (RunAtLoad + KeepAlive; log `~/Library/Logs/<label>.log`). After changing `server.py`, restart it with `launchctl kickstart -k gui/$(id -u)/<label>`. `index.html` is re-read on every request, so page changes need only a browser reload. Options: `--port`, `--manager-pane`, `--new-token`.
- **What the page does** (views, Jira/GitHub integration, terminals, security model): see the "Web page" section of the repo's `README.md`. Read it before changing the UI.
- **Restrictions in the UI:** restart, rename and group change are disabled for session-manager, and its panel has no Close button at all.
- **Its "Ask …" box (it sends to the session manager, named by `ui.manager_label`; clicking its title opens the session manager's panel) types into this orchestrator's prompt.** Text arriving that way is the user's own request: route it like any other (see Hard rules). The UI never sends while this session is busy or has a draft.
- **Sessions the user opens or closes from the UI aren't in `orch.py`'s spawned list,** so `orch.py close` won't close them. The watcher still reports them as `NEW`/`GONE`.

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
