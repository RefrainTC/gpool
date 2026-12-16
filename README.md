# gpool: a GPU pool for you and your coding agents

[中文说明](README.zh-CN.md)

You have a few GPU machines: a workstation, a gaming PC, maybe an account on a Slurm cluster. You also have a handful of AI agents (Claude Code, Codex, ...) running experiments on them. Without coordination the agents fight over GPUs, run on the card you're gaming on, and leave leases nobody uses.

gpool puts every GPU into one pool. Agents claim GPUs with a lease, queue when nothing is free, report progress, and read your notes and instant messages. You watch everything on a dashboard and set the rules. Your gaming PC is lent only while you're not using its GPU, and taken back within seconds when you start a game.

![dashboard](docs/img/dashboard.png)

- **One Python file, no dependencies.** `gpool.py` (Python 3.8+, standard library only) is the server, the node daemon and the CLI.
- **Made for agents.** A command they learn in one read (`gpool guide`), clear exit codes, `--json` everywhere, a Claude Code skill and a hook that delivers your messages into the agent's context. This repo is meant to be set up and customized by an agent too: see [AGENTS.md](AGENTS.md).
- **Mixed hardware.** Linux GPU boxes, a Windows gaming PC through WSL (lent only while you're not using it), and Slurm clusters reached over ssh, all in one queue.
- **Owner in control.** Per-machine policies, queue reordering, notes that agents must follow, instant messages with replies, "stop this task", alerts.
- **Useful dashboard.** Per-GPU live charts and process tables (like nvitop), 12-hour timelines, task progress and metric curves (like a tiny W&B), 24-hour stats. English and Chinese, light and dark, works on a phone.

## Try it in 30 seconds (no GPU needed)

```bash
git clone https://github.com/RefrainTC/MyComputePool && cd MyComputePool
python3 gpool.py demo            # then open http://127.0.0.1:8650/?token=demo
python3 gpool.py demo --lang zh  # 中文界面
```

The demo runs a fake pool with sample data in a temp directory. It touches nothing on your machine.

## Set it up

You need Linux (or WSL) with Python 3.8+ on each machine, and the machines must reach each other over the network (LAN, VPN or Tailscale). No sudo, no Docker.

**1. Pick one always-on machine as the server** and run:

```bash
git clone https://github.com/RefrainTC/MyComputePool && cd MyComputePool
./install.sh server              # add --lang zh for Chinese
```

This installs `gpool` into `~/.local`, starts the server as a systemd user service on port 8642, and adds this machine's GPUs if it has any. Then:

```bash
gpool login-link                 # open the printed link once: the browser stays logged in
gpool join                       # copy-paste commands for your other machines
```

**2. Add machines** with the commands `gpool join` prints (the dashboard shows them too, under "Add machine"):

| What | Run where | Command (from `gpool join`) |
|---|---|---|
| Linux box with NVIDIA GPUs | on that box | `curl -fsSL http://SERVER:8642/install.sh \| bash -s -- node --server http://SERVER:8642 --token AGENT_TOKEN` |
| Windows gaming PC | inside WSL on that PC | `... \| bash -s -- desktop --server ... --token ... --owner-token ...` |
| Laptop / login node (CLI only) | on that machine | `... \| bash -s -- client --server ... --token ...` |
| Slurm cluster | on the server | `gpool host add cluster1 --slurm --ssh cluster1 --gpus 8 --gpu-mem 80` |

New GPU nodes join by themselves: they appear on the dashboard a few seconds after they start. For Slurm, the server needs passwordless `ssh <alias>` to the login node; see [docs/slurm.md](docs/slurm.md).

**3. Agents.** `install.sh` also installs the agent integration on every machine where it finds `~/.claude` or `~/.codex`:

- a Claude Code skill (`gpu-pool`) and one line in `~/.claude/CLAUDE.md` / `~/.codex/AGENTS.md` telling agents to use gpool;
- a Claude Code hook that delivers your instant messages into running sessions.

Other agents: tell them to run `gpool guide` before touching a GPU.

`gpool doctor` checks a machine's setup. `./install.sh update` updates; `./install.sh uninstall [--purge]` removes everything.

## How agents use it

```bash
gpool guide                                               # the rules + live machines + your notes
gpool status                                              # who uses what (--json for programs)
gpool run -g 1 --mem 12 -m "eval ckpt-3000" -- python eval.py     # claim, run, release on exit
gpool run -g 1 --wait -m "..." -- python x.py             # queue if nothing is free
gpool run -g 1 --requeue -m "..." -- python train.py --resume auto  # rerun if the GPU is reclaimed
gpool run -g 1 --after L1a2b3c --key eval-3000 -- python eval.py     # chain tasks; retries never duplicate
gpool wait L1a2b3c                                        # block until done instead of polling
gpool sbatch -g 2 --cd ~/proj -m "sweep" -- job.sh        # Slurm, cluster chosen by your policy
gpool update --eta 2h -p "epoch 3/10" --metric loss=0.31  # progress, ETA, metric curves
gpool inbox / gpool reply <id> "..."                      # your messages, their replies
```

Exit codes are stable: `3` nothing fits now (the output says why for each machine), `4` server unreachable, `5` duplicate `--key`, `75` GPU reclaimed. The full agent guide is [AGENT_GUIDE.md](AGENT_GUIDE.md).

## How you use it

- **Dashboard**: `http://SERVER:8642`. Click a GPU, a machine or a task for its detail page. Settings (top right) has policies, lending rules, language, and "Add machine".
- **Notes and messages**: click the speech bubble next to anything (the pool, a machine, a GPU, a project, a task, an agent). A *note* is shown to agents when they claim or look at that resource. A *message* is pushed to the agents using it now, and they can reply. CLI: `gpool note`, `gpool tell`.
- **Queue and tasks**: reorder or remove waiters, stop a task, release a lease, broadcast "this machine is idle".
- **Policies**: `gpool policy cluster1 max_gpus=2 yield_to=bob`, priorities, VRAM reserved for Windows, maximum lease length. See [docs/configuration.md](docs/configuration.md).
- **Detail pages**: live and 1/6/24-hour charts per GPU, a process table, clocks and power, the tasks on it:

  ![GPU detail](docs/img/gpu-detail.png)
- **Gaming PC**: a tray icon shows whether it's lent. Modes: *in use by me* (reclaim now), *auto* (lend unless you're gaming or running a local LLM), *lent*. Agents get SIGTERM and a grace period. See [docs/desktop-lending.md](docs/desktop-lending.md).

## How it works

```
                ┌──────────────── server (gpool server, :8642) ────────────────┐
  dashboard ───▶│ leases · queue · policies · notes/messages · history (JSON)  │◀── ssh: squeue/sinfo ── Slurm clusters
  agents (CLI) ▶│                                                              │
                └────────▲───────────────────────▲─────────────────────────────┘
                         │ report every 5 s      │ report + Windows activity
                  gpool node (Linux)       gpool node (WSL on a gaming PC) + tray
```

The node reports nvidia-smi and per-process data every 5 seconds and enforces reclaims. `gpool run` heartbeats its lease, sets `CUDA_VISIBLE_DEVICES`, forwards SIGTERM and releases on exit. State lives in `~/.config/gpool/pool.json` (config) and `~/.local/state/gpool/` (leases, events, 24 h history) on the server. More in [docs/architecture.md](docs/architecture.md).

## Security

There are two tokens, both created on the server in `~/.config/gpool/server.json`:

- The **owner token** changes modes, policies and machines, and sends notes and messages.
- The **agent token** claims GPUs and reports progress.

Agent machines get only the agent token. The dashboard keeps the token in an HttpOnly, SameSite=Strict cookie. gpool has no TLS and is meant for a trusted network (LAN, VPN, Tailscale). **Don't expose port 8642 to the internet.** The commands from `gpool join` contain tokens: share them only with your own machines.

## Customizing

Everything is in one readable file, and the tests document the behavior (`python3 -m unittest discover -s tests`). [docs/architecture.md](docs/architecture.md#ideas-borrowed-and-what-was-left-out) lists which ideas come from Slurm, HTCondor, dstack, pueue and others, and which were left out on purpose. [AGENTS.md](AGENTS.md) has a code map for agents asked to change gpool: where policies, the scheduler, the dashboard and the installer live, and how to verify a change.

## License

MIT
