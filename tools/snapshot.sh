#!/bin/zsh
# launchd entry point for the daily snapshot (tools/snapshot.py does the work).
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
exec python3 "${0:A:h}/snapshot.py" "$@"
