#!/bin/bash
# Keeps `gpool node` running: single instance (flock), restarted 5 s after a crash. Arguments go to `gpool node`.
# On a lendable Windows desktop, Windows starts this at logon through gpool-node.vbs
# (the wsl.exe process stays alive, so WSL keeps running). Elsewhere systemd usually runs gpool node directly.
APP="$(cd "$(dirname "$0")/.." && pwd)"
ST="$HOME/.local/state/gpool"; mkdir -p "$ST"
exec 9>"$ST/node.lock"
flock -n 9 || { echo "gpool node is already running"; exit 0; }
PY="$(command -v python3 || echo /usr/bin/python3)"
export PATH="/usr/lib/wsl/lib:/usr/local/bin:/usr/bin:/bin:$HOME/.local/bin:/mnt/c/Windows/System32:/mnt/c/Windows/System32/WindowsPowerShell/v1.0:$PATH"
while true; do
  [ -f "$ST/node.log" ] && [ "$(stat -c %s "$ST/node.log")" -gt 5000000 ] && mv -f "$ST/node.log" "$ST/node.log.1"
  "$PY" "$APP/gpool.py" node "$@" >> "$ST/node.log" 2>&1
  echo "$(date '+%F %T') node exited rc=$?, restarting in 5 s" >> "$ST/node.log"
  sleep 5
done
