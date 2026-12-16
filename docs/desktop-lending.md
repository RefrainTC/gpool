# Lending a Windows gaming PC

The `desktop` role turns a Windows PC with an NVIDIA GPU into a pool machine that agents use only while you don't. It runs inside WSL 2 (CUDA works there out of the box with a recent NVIDIA driver).

```bash
# inside WSL on the gaming PC; the exact line comes from `gpool join` on the server
curl -fsSL http://SERVER:8642/install.sh | bash -s -- desktop --server http://SERVER:8642 --token AGENT_TOKEN --owner-token OWNER_TOKEN
```

It installs:

- the node daemon in WSL, started by Windows at logon (`gpool-node (WSL).lnk` in your Startup folder). The `wsl.exe` process it starts keeps WSL running;
- a **tray icon** (green = lent or lendable, gray = you're using it, yellow = not lending now, orange = reclaiming, red = server unreachable). Right-click it to switch modes; double-click it to open the dashboard;
- desktop shortcuts: *I need it*, *Lend it*, *Auto*, and a dashboard link;
- a small PowerShell sampler that the node reads every 6 s: keyboard/mouse idle time, the foreground app, fullscreen state, the running Steam game, and per-process 3D use and VRAM. It never leaves your PC except as the "owner is using the GPU" signal; agents only see "the owner is using this machine".

## Modes

| Mode | Behavior |
|---|---|
| **In use by me** (`owner`) | Reclaim now; lend nothing. Use `--until 23:30` / the tray's "for…" items to switch back to *auto* later. |
| **Auto** (default) | Lend unless you are using the GPU. Watching video, browsing and coding don't count. Games and local LLMs do. |
| **Lent** | Always lend. By default a game still reclaims it (`preempt_on_game`). |

CLI: `gpool mark desktop owner|auto|lent [--until 2h] --as-owner`.

## What counts as "you are using the GPU"

In order, any of these means yes:

1. A process from `game_names`.
2. A Steam game is running.
3. A fullscreen foreground app (not a browser) uses at least `fullscreen_util`% 3D.
4. Any process uses at least `game_util`% 3D for 15 s in a row (`GAME_CONFIRM`).

Processes in `ignore_names` (video players by default) and system processes (`WIN_IGNORE`) never count. After you stop, gpool waits `game_cooldown_minutes` before lending again. The dashboard lists the Windows apps that recently used the GPU, with one-click "counts as me" or "ignore" buttons.

Prefer the old rule "lend after I've been away N minutes"? Set `lend_when=idle` and `idle_minutes`.

## What happens to agents on reclaim

`gpool run` gets told on its next heartbeat (5 s on lendable machines). It sends SIGTERM to the task's process group, waits `grace_seconds` (20), then sends SIGKILL, and exits with code 75. With `--requeue` it queues again and reruns the same command later. The node is a backstop: it kills the process group if `gpool run` itself is stuck. GPU processes in WSL that bypassed gpool are stopped too (`kill_unmanaged`: `agents` = only those started by Claude Code/Codex, `all`, or `none`). A process with `GPOOL_PROTECT=1` in its environment is never touched.

While lent, `vram_reserve_gb` (3 GB) is kept free for Windows, and agents get the rest as `GPOOL_GPU_MEM_GB`.

## Lending rule fields (`gpool policy desktop owner.KEY=VALUE`)

| Key | Default | |
|---|---|---|
| `lend_when` | `gpu` | `gpu`: lend unless you use the GPU. `idle`: lend after `idle_minutes` without input. |
| `idle_minutes` | 10 | for `lend_when=idle` |
| `preempt_on_game` | true | reclaim when you start using the GPU, even in *lent* mode |
| `preempt_when_active` | false | `idle` only: reclaim on any keyboard/mouse input |
| `game_util`, `fullscreen_util` | 30, 10 | 3D % thresholds |
| `game_names`, `ignore_names` | `[]`, video players | process names without `.exe` |
| `game_cooldown_minutes` | 5 | |
| `grace_seconds` | 20 | SIGTERM → SIGKILL |
| `vram_reserve_gb` | 3 | |
| `kill_unmanaged` | `agents` | `agents` / `all` / `none` |

## Turning it off

`gpool host lend desktop off --as-owner` keeps the machine as a normal (always available) node. `./install.sh uninstall` inside WSL removes the tray, shortcuts and startup items too.
