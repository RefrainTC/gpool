#!/usr/bin/env bash
# gpool installer. Safe to rerun. Works from a git clone (./install.sh ...) or piped from a running server:
#   curl -fsSL http://SERVER:8642/install.sh | bash -s -- node --server http://SERVER:8642 --token AGENT_TOKEN
#
# Roles (pick one):
#   server     the coordinator + dashboard on this machine (also a node if it has NVIDIA GPUs)
#   node       this Linux machine's GPUs join the pool            needs --server --token
#   desktop    a Windows gaming PC, run inside WSL: lend its GPU while you're not gaming (tray icon + shortcuts)
#                                                                 needs --server --token --owner-token
#   client     CLI only, no GPUs (laptop, Slurm login node, ...)  needs --server --token
#   agents     Claude Code / Codex integration only (skill, inbox hook, one line in CLAUDE.md / AGENTS.md)
#   update     reinstall the app files from the same source and restart running services
#   uninstall  remove services, app and agent integration (--purge also deletes config, tokens and state)
#
# Options: --server URL  --token TOKEN  --owner-token TOKEN  --name NAME (this machine's name in the pool)
#          --label TEXT (desktop: what the GPU is called, default its model)  --port N (server, default 8642)
#          --lang en|zh  --no-agents (skip the agent integration)  --no-start (write files, start nothing)
#          --from DIR|URL (where to get the app: a clone, a server URL or a .tar.gz URL)
# Everything goes under your home: ~/.local/share/gpool/app, ~/.local/bin/gpool, ~/.config/gpool, ~/.local/state/gpool.
# No sudo needed (it only tries `loginctl enable-linger` so services survive logout).

set -euo pipefail

REPO_TARBALL="https://github.com/RefrainTC/gpool/archive/refs/heads/main.tar.gz"
APP="$HOME/.local/share/gpool/app"
BIN="$HOME/.local/bin"
CONF="$HOME/.config/gpool"
STATE="$HOME/.local/state/gpool"
UNITS="$HOME/.config/systemd/user"
HOOK_CMD='bash "$HOME/.local/share/gpool/app/hooks/inbox-hook.sh"'

say()  { printf '\033[1m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33m[!]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31m[x]\033[0m %s\n' "$*" >&2; exit 1; }

ROLE="" SERVER="" TOKEN="" OWNER_TOKEN="" NAME="" LABEL="" PORT=8642 LANG_OPT="" AGENTS=1 START=1 FROM="" PURGE=0

parse_args() {
  [ $# -gt 0 ] || { sed -n '2,23p' "${BASH_SOURCE[0]:-/dev/null}" 2>/dev/null | sed 's/^# \{0,1\}//'; exit 2; }
  ROLE="$1"; shift
  while [ $# -gt 0 ]; do
    case "$1" in
      --server) SERVER="${2%/}"; shift ;;
      --token) TOKEN="$2"; shift ;;
      --owner-token) OWNER_TOKEN="$2"; shift ;;
      --name) NAME="$2"; shift ;;
      --label) LABEL="$2"; shift ;;
      --port) PORT="$2"; shift ;;
      --lang) LANG_OPT="$2"; shift ;;
      --from) FROM="$2"; shift ;;
      --no-agents) AGENTS=0 ;;
      --no-start) START=0 ;;
      --purge) PURGE=1 ;;
      -h|--help) ROLE=""; parse_args; ;;
      *) die "unknown option: $1" ;;
    esac
    shift
  done
  if [ -z "$LANG_OPT" ]; then
    case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in zh*) LANG_OPT=zh ;; *) LANG_OPT=en ;; esac
  fi
  case "$LANG_OPT" in zh*) LANG_OPT=zh ;; *) LANG_OPT=en ;; esac
}

need_python() {
  command -v python3 >/dev/null || die "python3 not found (needs Python 3.8+)"
  python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' || die "needs Python 3.8+, found $(python3 -V 2>&1)"
}

is_wsl() { grep -qi microsoft /proc/version 2>/dev/null; }
has_systemd() { command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; }

# ---------- app files ----------

src_dir() {   # the clone this script lives in, if any
  local d
  d="$(cd "$(dirname "${BASH_SOURCE[0]:-.}")" 2>/dev/null && pwd)" || return 1
  [ -f "$d/gpool.py" ] && [ -d "$d/web" ] && echo "$d"
}

fetch_app() {   # -> sets SRC to a directory holding gpool.py, web/, win/, ...
  local from="$FROM" tmp
  if [ -z "$from" ]; then
    from="$(src_dir || true)"
    [ -n "$from" ] || from="${SERVER:-}"
    [ -n "$from" ] || from="$REPO_TARBALL"
  fi
  if [ -d "$from" ]; then SRC="$from"; return; fi
  command -v curl >/dev/null || die "curl not found"
  tmp="$(mktemp -d)"; GPOOL_TMP="$tmp"; trap 'rm -rf "${GPOOL_TMP:-}"' EXIT
  case "$from" in
    *.tar.gz|*.tgz) say "downloading $from" ;;
    http*) from="${from%/}/dl/gpool.tar.gz"; say "downloading the app from $from" ;;
    *) die "--from must be a directory or a URL" ;;
  esac
  curl -fsSL "$from" | tar -xz -C "$tmp" || die "download failed: $from"
  SRC="$(dirname "$(find "$tmp" -maxdepth 3 -name gpool.py -print -quit)")"
  [ -f "$SRC/gpool.py" ] || die "no gpool.py in $from"
}

install_app() {
  fetch_app
  say "installing the app into $APP"
  mkdir -p "$APP" "$BIN" "$CONF" "$STATE"
  chmod 700 "$CONF"
  if [ "$(cd "$SRC" && pwd)" != "$(cd "$APP" && pwd)" ]; then
    local f
    for f in gpool.py install.sh AGENT_GUIDE.md AGENT_GUIDE.zh.md LICENSE README.md; do
      [ -f "$SRC/$f" ] && cp "$SRC/$f" "$APP/$f"
    done
    for f in web win hooks scripts skill; do
      [ -d "$SRC/$f" ] && { rm -rf "${APP:?}/$f"; cp -r "$SRC/$f" "$APP/$f"; }
    done
  fi
  chmod +x "$APP/gpool.py" "$APP/install.sh" "$APP"/scripts/*.sh "$APP"/hooks/*.sh 2>/dev/null || true
  ln -sfn "$APP/gpool.py" "$BIN/gpool"
  case ":$PATH:" in
    *":$BIN:"*) ;;
    *) for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
         [ -f "$rc" ] && ! grep -q 'gpool: ~/.local/bin' "$rc" && \
           printf '\nexport PATH="$HOME/.local/bin:$PATH"   # gpool: ~/.local/bin\n' >> "$rc"
       done
       warn "$BIN was not on your PATH: added it to your shell rc. Open a new shell (or: export PATH=\"$BIN:\$PATH\")." ;;
  esac
  export PATH="$BIN:$PATH"
}

write_client() {   # $1 = servers JSON list, $2 = token, $3 = owner token or "", $4 = dashboard
  python3 - "$CONF/client.json" "$1" "$2" "$3" "$4" "$LANG_OPT" <<'PY'
import json, os, sys
p, servers, token, owner, dash, lang = sys.argv[1:]
d = {}
if os.path.exists(p):
    try:
        d = json.load(open(p, encoding="utf-8"))
    except Exception:
        d = {}
d.update(servers=json.loads(servers), token=token, dashboard=dash, lang=lang)
if owner:
    d["owner_token"] = owner
tmp = p + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(d, f, indent=1)
os.chmod(tmp, 0o600)
os.replace(tmp, p)
PY
}

check_server() {   # $1 = url, $2 = token
  [ -n "$SERVER" ] || die "--server URL is required (the owner gets it from \`gpool join\` on the server)"
  [ -n "$TOKEN" ] || die "--token is required (the agent token; \`gpool join\` on the server prints the full command)"
  local code
  code=$(curl -s -o /dev/null -w '%{http_code}' -H "X-Gpool-Token: $TOKEN" "$SERVER/api/status" || true)
  case "$code" in
    200) say "server $SERVER is reachable and accepts the token" ;;
    401) die "the server rejected the token" ;;
    000) die "cannot reach $SERVER (firewall? wrong address? try: curl $SERVER/api/ping)" ;;
    *) warn "unexpected answer from $SERVER: HTTP $code" ;;
  esac
}

# ---------- services ----------

unit() {   # $1 = name, $2 = args after gpool.py
  mkdir -p "$UNITS"
  cat > "$UNITS/gpool-$1.service" <<EOF
[Unit]
Description=gpool $1 (GPU pool)
After=network-online.target

[Service]
ExecStart=/usr/bin/env python3 %h/.local/share/gpool/app/gpool.py $2
Restart=always
RestartSec=3
Environment=PYTHONUNBUFFERED=1
Environment=PATH=/usr/local/bin:/usr/bin:/bin:/usr/lib/wsl/lib:%h/.local/bin

[Install]
WantedBy=default.target
EOF
}

start_service() {   # $1 = server|node, $2 = args
  [ "$START" = 1 ] || return 0
  if has_systemd; then
    unit "$1" "$2"
    systemctl --user daemon-reload
    systemctl --user enable "gpool-$1" >/dev/null 2>&1
    systemctl --user restart "gpool-$1"
    loginctl enable-linger "$USER" >/dev/null 2>&1 || \
      warn "could not enable lingering: gpool-$1 stops when you log out (fix: sudo loginctl enable-linger $USER)"
    say "gpool-$1 runs as a systemd user service (logs: journalctl --user -u gpool-$1 -f)"
  else
    pkill -u "$USER" -f "$APP/gpool.py $1" 2>/dev/null || true
    if [ "$1" = node ]; then
      nohup "$APP/scripts/run-node.sh" ${2#node} >/dev/null 2>&1 &
    else
      nohup bash -c "while true; do python3 '$APP/gpool.py' $2 >> '$STATE/server.log' 2>&1; sleep 3; done" >/dev/null 2>&1 &
    fi
    warn "no systemd user session: started gpool $1 in the background; it will NOT restart after a reboot."
    if [ "$1" = node ]; then
      warn "to start it at boot: crontab -e, then add: @reboot $APP/scripts/run-node.sh ${2#node}"
    else
      warn "to start it at boot: crontab -e, then add: @reboot python3 $APP/gpool.py $2 >> $STATE/server.log 2>&1"
    fi
  fi
}

stop_services() {
  if has_systemd; then
    for u in server node; do
      systemctl --user disable --now "gpool-$u" >/dev/null 2>&1 || true
      rm -f "$UNITS/gpool-$u.service"
    done
    systemctl --user daemon-reload 2>/dev/null || true
  fi
  pkill -u "$USER" -f "$APP/scripts/run-node.sh" 2>/dev/null || true
  pkill -u "$USER" -f "$APP/gpool.py (node|server)" 2>/dev/null || true
}

wait_for() {   # $1 = description, $2... = command; retries for ~30 s
  local what="$1"; shift
  for _ in $(seq 60); do "$@" >/dev/null 2>&1 && return 0; sleep 0.5; done
  warn "timed out waiting for $what"
  return 1
}

gpu_label() {
  command -v nvidia-smi >/dev/null || return 0
  nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 |
    awk -F', *' '{n=$1; sub(/^NVIDIA (GeForce )?/, "", n); printf "%s %dGB", n, ($2+512)/1024}'
}

host_id() { python3 -c 'import re,sys; print(re.sub(r"[^a-z0-9_.-]+","-",sys.argv[1].lower()).strip("-.")[:40])' "$1"; }

# ---------- roles ----------

role_server() {
  install_app
  if [ ! -f "$CONF/pool.json" ]; then
    printf '{"lang": "%s"}\n' "$LANG_OPT" > "$CONF/pool.json"
  fi
  start_service server "server --port $PORT"
  [ "$START" = 1 ] || return 0
  wait_for "the server" curl -sf "http://127.0.0.1:$PORT/api/ping" || die "the server did not start: journalctl --user -u gpool-server -n 50"
  local agent lan
  agent=$(python3 -c 'import json,os;print(json.load(open(os.path.expanduser("~/.config/gpool/server.json")))["agent_token"])')
  lan=$(hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9]+\.' | grep -vE '^(127|172\.1[78])\.' | head -1)
  write_client "[\"http://127.0.0.1:$PORT\"]" "$agent" "" "http://${lan:-127.0.0.1}:$PORT"
  unset agent
  gpool config lang="$LANG_OPT" --as-owner >/dev/null 2>&1 || true
  if command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1; then
    say "NVIDIA GPUs found: this machine joins the pool too"
    start_service node "node${NAME:+ --host $NAME}"
  fi
  [ "$AGENTS" = 1 ] && role_agents quiet
  cat <<EOF

gpool server is running.
  Dashboard:  http://${lan:-127.0.0.1}:$PORT/   (log in: run \`gpool login-link\` and open the link once)
  Add more:   \`gpool join\` prints copy-paste commands for other machines (nodes, a gaming PC, Slurm, laptops)
  Check:      \`gpool status\`, \`gpool doctor\`
  Agents:     tell yours "use gpool for GPUs, start with \`gpool guide\`" (already in CLAUDE.md / AGENTS.md if installed)
Port $PORT must be reachable from your other machines (LAN, VPN or Tailscale). Don't expose it to the internet.
EOF
}

role_node() {
  need_server_args
  install_app
  write_client "[\"$SERVER\"]" "$TOKEN" "${OWNER_TOKEN:-}" "$SERVER"
  command -v nvidia-smi >/dev/null || warn "no nvidia-smi here: the node will report no GPUs (use the client role instead?)"
  local args="node${NAME:+ --host $NAME}${1:+ $1}"
  if is_wsl && [ "${1:-}" = "--lend" ]; then
    :   # desktop: Windows starts the node (see role_desktop)
  else
    start_service node "$args"
  fi
  [ "$AGENTS" = 1 ] && role_agents quiet
  if [ "${1:-}" != "--lend" ]; then
    say "done. This machine shows up in \`gpool status\` within a few seconds (as ${NAME:-$(hostname)})."
  fi
}

need_server_args() { check_server; }

role_client() {
  need_server_args
  install_app
  write_client "[\"$SERVER\"]" "$TOKEN" "${OWNER_TOKEN:-}" "$SERVER"
  [ "$AGENTS" = 1 ] && role_agents quiet
  say "done. Try: gpool status"
}

role_desktop() {
  is_wsl || die "the desktop role runs inside WSL on the Windows PC whose GPU you want to lend"
  [ -n "$OWNER_TOKEN" ] || die "--owner-token is required (the tray and shortcuts switch modes as the owner)"
  command -v powershell.exe >/dev/null || die "powershell.exe not reachable from WSL (is Windows interop on?)"
  [ -n "$NAME" ] || NAME="$(host_id "$(hostname)")"
  [ -n "$LABEL" ] || LABEL="$(gpu_label)"
  [ -n "$LABEL" ] || LABEL="$NAME"
  role_node --lend
  local winhome win distro
  winhome="$(wslpath "$(cmd.exe /c 'echo %USERPROFILE%' 2>/dev/null </dev/null | tr -d '\r')")"
  [ -d "$winhome" ] || die "cannot find your Windows profile folder"
  win="$winhome/gpool"
  distro="${WSL_DISTRO_NAME:-}"
  [ -n "$distro" ] || die "WSL_DISTRO_NAME is not set"
  say "installing the Windows side into $(wslpath -w "$win")"
  mkdir -p "$win"
  cp -r "$APP/win/." "$win/"
  python3 - "$win/config.json" "$SERVER" "$OWNER_TOKEN" "$NAME" "$LABEL" "$LANG_OPT" <<'PY'
import json, os, sys
p, server, owner, host, label, lang = sys.argv[1:]
with open(p, "w", encoding="utf-8") as f:
    json.dump({"servers": [server], "token": owner, "host": host, "label": label, "lang": lang}, f, indent=1)
PY
  # gpool-node.vbs: Windows starts the WSL node at logon, hidden; the wsl.exe process keeps WSL alive.
  printf '%s\r\n' "' gpool: start the node daemon in WSL at Windows logon, hidden. Written by install.sh." \
    "CreateObject(\"WScript.Shell\").Run \"wsl.exe -d $distro -u $USER -- $APP/scripts/run-node.sh --host $NAME --lend\", 0, False" \
    > "$win/gpool-node.vbs"
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w "$win/install.ps1")" </dev/null | tr -d '\r' | sed 's/^/    /'
  pkill -u "$USER" -f "$APP/scripts/run-node.sh" 2>/dev/null || true
  pkill -u "$USER" -f "$APP/gpool.py node" 2>/dev/null || true
  sleep 1
  [ "$START" = 1 ] && (cd "$win" && wscript.exe gpool-node.vbs </dev/null)
  say "waiting for the server to see $NAME"
  if wait_for "$NAME to join" bash -c "gpool host --json 2>/dev/null | grep -q '\"id\": \"$NAME\"'"; then
    GPOOL_OWNER_TOKEN="$OWNER_TOKEN" gpool host lend "$NAME" on --as-owner >/dev/null || warn "could not turn lending on for $NAME"
    say "done. $NAME ($LABEL) is lent to agents while you're not using the GPU. Tray icon: bottom-right of the taskbar."
  else
    warn "the node has not reported yet; check ~/.local/state/gpool/node.log, then: gpool host lend $NAME on --as-owner"
  fi
}

AGENT_LINE_EN='- GPUs: all GPU work (training, inference, evals) goes through the `gpool` pool. Run `gpool guide` first (skill: gpu-pool).'
AGENT_LINE_ZH='- GPU：所有 GPU 工作（训练、推理、评测）都通过资源池 `gpool` 申请和登记，先运行 `gpool guide`（技能：gpu-pool）。'

role_agents() {
  [ "${1:-}" = quiet ] || install_app
  local line="$AGENT_LINE_EN" skill="$APP/skill/SKILL.md" did=""
  [ "$LANG_OPT" = zh ] && line="$AGENT_LINE_ZH"
  [ "$LANG_OPT" = zh ] && [ -f "$APP/skill/SKILL.zh.md" ] && skill="$APP/skill/SKILL.zh.md"
  if [ -d "$HOME/.claude" ] || command -v claude >/dev/null; then
    mkdir -p "$HOME/.claude/skills/gpu-pool"
    cp "$skill" "$HOME/.claude/skills/gpu-pool/SKILL.md"
    add_line "$HOME/.claude/CLAUDE.md" "$line"
    merge_hook
    did="Claude Code (skill gpu-pool, inbox hook, one line in ~/.claude/CLAUDE.md)"
  fi
  if [ -d "$HOME/.codex" ] || command -v codex >/dev/null; then
    mkdir -p "$HOME/.codex"
    add_line "$HOME/.codex/AGENTS.md" "$line"
    did="${did:+$did; }Codex (one line in ~/.codex/AGENTS.md)"
  fi
  if [ -n "$did" ]; then
    say "agent integration installed: $did"
  else
    [ "${1:-}" = quiet ] || warn "neither ~/.claude nor ~/.codex found: nothing to integrate. Other agents: point them to \`gpool guide\`."
  fi
}

add_line() {   # $1 = file, $2 = line; idempotent (keyed on "gpool guide")
  touch "$1"
  grep -q 'gpool guide' "$1" && sed -i '/gpool guide/d' "$1"
  printf '%s\n' "$2" >> "$1"
}

merge_hook() {   # add gpool's PostToolUse hook to ~/.claude/settings.json; keep every other hook as it is
  python3 - "$HOME/.claude/settings.json" "$HOOK_CMD" "${1:-add}" <<'PY'
import json, os, shutil, sys
p, cmd, mode = sys.argv[1:]
try:
    d = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
except Exception as e:
    print(f"[!] {p} is not valid JSON ({e}); not touching it. Add the hook by hand: {cmd}", file=sys.stderr)
    sys.exit(0)
before = json.dumps(d, sort_keys=True)
lst = d.setdefault("hooks", {}).setdefault("PostToolUse", [])
for e in lst:
    e["hooks"] = [h for h in e.get("hooks", []) if "gpool" not in h.get("command", "")]
lst[:] = [e for e in lst if e.get("hooks")]
if mode == "add":
    lst.append({"matcher": "*", "hooks": [{"type": "command", "command": cmd, "timeout": 10}]})
if not lst:
    d["hooks"].pop("PostToolUse")
if not d["hooks"]:
    d.pop("hooks")
if json.dumps(d, sort_keys=True) != before:
    if os.path.exists(p) and not os.path.exists(p + ".bak-gpool"):
        shutil.copy2(p, p + ".bak-gpool")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp-gpool"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, p)
PY
}

role_update() {
  [ -f "$APP/gpool.py" ] || die "gpool is not installed here"
  if [ -z "$FROM" ] && [ -z "$(src_dir || true)" ] && [ -f "$CONF/client.json" ]; then
    SERVER="$(python3 -c 'import json,os;print(json.load(open(os.path.expanduser("~/.config/gpool/client.json")))["servers"][0])' 2>/dev/null || true)"
    case "$SERVER" in *127.0.0.1*|*localhost*) SERVER="" ;; esac   # the server updates itself from git/GitHub
  fi
  install_app
  if has_systemd; then
    for u in server node; do
      systemctl --user is-active -q "gpool-$u" 2>/dev/null && systemctl --user restart "gpool-$u" && say "restarted gpool-$u"
    done
  fi
  if pgrep -u "$USER" -f "$APP/scripts/run-node.sh" >/dev/null; then
    pkill -u "$USER" -f "$APP/gpool.py node" && say "restarted the node (run-node.sh relaunches it)"
  fi
  [ -d "$HOME/.claude/skills/gpu-pool" ] && role_agents quiet
  say "now at gpool $(python3 "$APP/gpool.py" --version)"
}

role_uninstall() {
  say "stopping services"
  stop_services
  if is_wsl && command -v cmd.exe >/dev/null; then
    local winhome
    winhome="$(wslpath "$(cmd.exe /c 'echo %USERPROFILE%' 2>/dev/null </dev/null | tr -d '\r')" 2>/dev/null || true)"
    if [ -f "$winhome/gpool/install.ps1" ]; then
      powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w "$winhome/gpool/install.ps1")" -Uninstall </dev/null | tr -d '\r' || true
      rm -rf "$winhome/gpool"
    fi
  fi
  say "removing agent integration"
  rm -rf "$HOME/.claude/skills/gpu-pool"
  for f in "$HOME/.claude/CLAUDE.md" "$HOME/.codex/AGENTS.md"; do
    [ -f "$f" ] && sed -i '/gpool guide/d' "$f"
  done
  [ -f "$HOME/.claude/settings.json" ] && merge_hook remove
  say "removing the app"
  rm -f "$BIN/gpool"
  rm -rf "$HOME/.local/share/gpool"
  if [ "$PURGE" = 1 ]; then
    rm -rf "$CONF" "$STATE"
    say "deleted config, tokens and state"
  else
    say "kept $CONF and $STATE (pool config, tokens, history); --purge deletes them"
  fi
}

main() {
  parse_args "$@"
  need_python
  case "$ROLE" in
    server) role_server ;;
    node) role_node ;;
    client) role_client ;;
    desktop) need_server_args; role_desktop ;;
    agents) role_agents ;;
    update) role_update ;;
    uninstall) role_uninstall ;;
    *) die "unknown role '$ROLE' (server | node | desktop | client | agents | update | uninstall)" ;;
  esac
}

main "$@"
