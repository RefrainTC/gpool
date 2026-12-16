#!/bin/bash
# gpool: a Claude Code PostToolUse hook (install.sh adds it to ~/.claude/settings.json).
# At most every 20 s per session, ask the pool whether the owner sent this agent an instant message; if so, put it
# into the agent's context. It also tells the pool "this agent is working" (so broadcasts reach it).
# Always exits 0: it must never block the agent.
sid="${CLAUDE_CODE_SESSION_ID:-}"
if [ -z "$sid" ]; then
  head=$(dd bs=1024 count=1 2>/dev/null)
  sid=$(printf '%s' "$head" | grep -o '"session_id" *: *"[^"]*"' | head -1 | sed 's/.*"\([^"]*\)"$/\1/')
fi
cat >/dev/null 2>&1
[ -n "$sid" ] || exit 0
case "$sid" in *[!A-Za-z0-9_-]*) exit 0;; esac
dir="$HOME/.local/state/gpool/hook"
f="$dir/$sid"
now=$(date +%s)
last=$(cat "$f" 2>/dev/null || echo 0)
[ $((now - last)) -lt "${GPOOL_HOOK_EVERY:-20}" ] && exit 0
mkdir -p "$dir" 2>/dev/null && echo "$now" > "$f"
[ $((RANDOM % 200)) -eq 0 ] && find "$dir" -type f -mtime +2 -delete 2>/dev/null
GPOOL_HOOK_SESSION="$sid" GPOOL_HOOK_CWD="$PWD" timeout 8 python3 "$HOME/.local/share/gpool/app/gpool.py" inbox --hook </dev/null 2>/dev/null
exit 0
