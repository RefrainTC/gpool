<div align="center">

<img src="docs/img/logo.svg" width="96" alt="gpool logo">

# gpool

**A GPU pool for you and your coding agents**

Put your workstation, your gaming PC and your Slurm accounts into one queue.<br>
Agents lease GPUs with a CLI they learn in one read. You watch and set the rules from a dashboard.

[![CI](https://github.com/RefrainTC/gpool/actions/workflows/ci.yml/badge.svg)](https://github.com/RefrainTC/gpool/actions/workflows/ci.yml)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-3776ab?logo=python&logoColor=white)](#install)
[![No dependencies](https://img.shields.io/badge/dependencies-none-2ea44f)](gpool.py)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Agents: Claude Code and Codex](https://img.shields.io/badge/agents-Claude%20Code%20%C2%B7%20Codex-d97757)](AGENT_GUIDE.md)

[Try it](#try-it-without-a-gpu) · [Install](#install) · [Tips](#tips) · [Agent guide](AGENT_GUIDE.md) · [Docs](#documentation) · [Changelog](CHANGELOG.md) · [中文](README.zh-CN.md)

</div>

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/dashboard-dark.png">
  <img alt="The gpool dashboard: notes for agents, a gaming PC lent to one task, pool stats, and a workstation and the gaming PC with live GPU charts" src="docs/img/dashboard.png">
</picture>
<p align="center"><sub>The gaming PC is lent while its owner isn't using it. One workstation GPU runs a process gpool didn't start, so it counts as busy.</sub></p>

## Why

You have a few GPU machines: a workstation, a gaming PC, maybe an account on a Slurm cluster or two. Several agents (Claude Code, Codex, your own scripts) run experiments on them. Left alone, they fight over GPUs, start jobs on the card you're gaming on and hold leases nobody uses, and you explain the machines again to every new agent.

gpool gives every GPU one owner at a time. Agents ask for GPUs, queue when nothing fits, report progress and follow your notes. You see it all on one page. It runs every day on a workstation, a gaming PC and two Slurm clusters (11 GPUs), with several agents working at once.

<table>
<tr>
<td width="50%" valign="top">

**Any mix of GPUs, one queue**<br>
Workstations, a gaming PC, Slurm accounts. Also worth it for a single machine shared by a few agents.

</td>
<td width="50%" valign="top">

**Lend your gaming PC, get it back in seconds**<br>
Agents use it while you're away. Start a game or a local LLM and the GPU comes back; resumable jobs continue later by themselves.

</td>
</tr>
<tr>
<td valign="top">

**Made for coding agents**<br>
`gpool guide` teaches an agent the pool in one read. Your messages show up in a running Claude Code session, and agents answer them.

</td>
<td valign="top">

**Everything on one page, also on your phone**<br>
Live charts per GPU, a timeline of past and expected use, tasks with progress and ETAs, 24-hour stats.

</td>
</tr>
<tr>
<td valign="top">

**Polite on shared clusters**<br>
"At most 2 GPUs" or "don't submit while bob has jobs waiting" is checked before every `sbatch`.

</td>
<td valign="top">

**One file, nothing to babysit**<br>
Python 3.8+ standard library. No root, no Docker, no database. Restarting the server leaves running jobs alone.

</td>
</tr>
</table>

### What an agent sees

<img src="docs/img/terminal.png" alt="An agent runs gpool check: cluster1 is free, and each other machine gets a reason why not, followed by the owner's notes. Then gpool run --wait queues its task with an estimate">

Every "no" comes with a reason, every answer comes with the owner's notes, and a queued task gets an estimate of when it will start.

## Try it without a GPU

```bash
git clone https://github.com/RefrainTC/gpool && cd gpool
python3 gpool.py demo              # open http://127.0.0.1:8650/?token=demo
python3 gpool.py demo --lang zh    # 中文界面
```

The demo runs a made-up pool in a temp directory and touches nothing on your machine.

## A tour of the dashboard

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/timeline-dark.png">
  <img alt="Timeline of every GPU over the last 12 hours, with expected use drawn translucent after now" src="docs/img/timeline.png">
</picture>
<p align="center"><sub><b>Timeline.</b> Who used which GPU, and after "now", when running and queued work should finish.</sub></p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/tasks-dark.png">
  <img alt="Tasks with progress and ETAs, the queue, and the notes and messages card with an agent's reply" src="docs/img/tasks.png">
</picture>
<p align="center"><sub><b>Tasks, queue, notes and messages.</b> Reorder the queue, stop a task, leave notes agents must follow, send a message and read the reply.</sub></p>

<table>
<tr>
<td width="33%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/gpu-detail-dark.png"><img alt="GPU detail page" src="docs/img/gpu-detail.png"></picture><br><sub><b>A GPU:</b> live and 1/6/24-hour charts, clocks, power, processes</sub></td>
<td width="33%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/task-detail-dark.png"><img alt="Task detail page" src="docs/img/task-detail.png"></picture><br><sub><b>A task:</b> progress log, metric curves, the GPU while it ran</sub></td>
<td width="33%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/host-detail-dark.png"><img alt="Machine detail page" src="docs/img/host-detail.png"></picture><br><sub><b>A machine:</b> CPU, memory, disk, every GPU</sub></td>
</tr>
</table>

<table>
<tr>
<td width="240" align="center"><img src="docs/img/mobile.png" width="200" alt="The dashboard on a phone"></td>
<td valign="middle">

**On your phone**

- See what every GPU is doing, and whether a task finished or failed
- Take the gaming PC back, or lend it until tomorrow morning
- Leave agents a note or send them a message

Log in with a password you set once ([how](#3-log-in-on-your-phone-and-other-browsers)). With Tailscale it works from anywhere.

</td>
</tr>
</table>

<details>
<summary><b>More: Slurm clusters, the last 24 hours</b></summary>
<br>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/clusters-dark.png">
  <img alt="Two Slurm clusters with per-GPU use, other users' jobs and the owner's limits" src="docs/img/clusters.png">
</picture>
<p align="center"><sub>Slurm clusters next to your own machines, with your limits and other users' jobs.</sub></p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/stats-dark.png">
  <img alt="The last 24 hours: occupancy, idle GPU-hours, energy, use per machine and per project, and agent activity" src="docs/img/stats.png">
</picture>
<p align="center"><sub>The last 24 hours: occupancy, idle GPU-hours, energy, use per machine and per project, and what each agent did.</sub></p>
</details>

### Claude Code usage on all your machines

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/usage-dark.png">
  <img alt="Claude Code usage of three machines: cost, tokens, stacked bars per day, and tables by machine and by model" src="docs/img/usage.png">
</picture>

ccusage reports one machine at a time. With `gpool config usage_minutes=60`, every node reports its own numbers, and you see the total as well as each machine. [Details](docs/configuration.md#claude-code-usage-gpool-usage).

## Install

Each machine needs Linux (or WSL2) and Python 3.8+, and has to reach the server over the network.

> [!TIP]
> **Rather not do this by hand?** Give the repository to your coding agent and say "set up gpool on my machines". [AGENTS.md](AGENTS.md) tells it what to ask you, what to run and how to check the result.

### 1. The server

Pick a machine that is always on. It doesn't need a GPU.

```bash
git clone https://github.com/RefrainTC/gpool && cd gpool
./install.sh server              # add --lang zh for Chinese
gpool login-link                 # open the printed link once; the browser stays logged in
```

This installs `gpool` into `~/.local`, starts the server as a systemd user service on port 8642, and adds the machine's own GPUs if it has any.

**Only one machine? You're done.** Agents on it can use the pool now.

### 2. More machines

Run `gpool join` on the server, or open Settings → Add machines on the dashboard. It prints the install command for each kind of machine with the tokens filled in, for example:

```bash
curl -fsSL http://SERVER:8642/install.sh | bash -s -- node --server http://SERVER:8642 --token "$AGENT_TOKEN"
```

| Machine | Role | What it does |
|---|---|---|
| Linux box with NVIDIA GPUs | `node` | Reports its GPUs every 5 seconds and carries out reclaims. Appears on the dashboard by itself. |
| Windows gaming PC | `desktop`, run inside WSL | The same, plus a tray icon and shortcuts. Lent only while you're not using the GPU. |
| Laptop or login node without GPUs | `client` | Just the CLI, for you and your agents. |
| Slurm cluster | `gpool host add cluster1 --slurm --ssh cluster1 --gpus 8` on the server | Polled over ssh every 30 seconds. Agents submit with `gpool sbatch`. See [docs/slurm.md](docs/slurm.md). |

> [!TIP]
> **Machines in different places?** Say the workstation is in the lab and the gaming PC at home. Install [Tailscale](https://tailscale.com) on each machine and sign in with the same account. They then reach each other by name (`http://workstation:8642`) as if they were on one LAN, with no port forwarding and no public IP, and the traffic is encrypted. It's free for personal use. On the gaming PC, install it in Windows, not inside WSL. [More in the tips](docs/tips.md#networking).

### 3. Log in on your phone and other browsers

The dashboard is at `http://SERVER:8642`. A browser that hasn't logged in yet asks for a password or a token. Set a password once, under Settings in a browser that is already logged in or with `gpool password` on the server, and use it on any device. Without a password, open the link `gpool login-link` prints.

### 4. Agents

Where `install.sh` finds Claude Code, it adds a skill, one line in `~/.claude/CLAUDE.md` and a hook that delivers your messages into running sessions. For Codex it adds the line to `~/.codex/AGENTS.md`. Any other agent: tell it to run `gpool guide` before it touches a GPU.

`gpool doctor` checks a machine and says what to fix. `./install.sh update` updates it and `./install.sh uninstall` removes it.

## Using it

### Agents

```bash
gpool guide                                           # the rules, the machines, your notes: read first
gpool check -g 2 --mem 20                             # where would it fit, and why not elsewhere

gpool run -g 1 -m "eval ckpt-3000" -- python eval.py  # claim, run, release on exit
gpool run -g 1 --wait --requeue -- python train.py    # queue; rerun if the GPU is taken back
gpool run -g 1 --after L1a2b3c -- python eval.py      # start when another task has ended
gpool run -g 1 --key eval-3000 -- python eval.py      # safe to retry: never runs twice
gpool sbatch -g 2 --cd ~/proj -- job.sh               # Slurm, cluster picked by your limits
gpool wait L1a2b3c                                    # block until it ends, no polling

gpool update --eta 2h -p "epoch 3/10" --metric loss=0.31   # progress, ETA, metric curves
gpool inbox; gpool reply <id> "on it"                 # your messages, and answers to them
```

> [!NOTE]
> `gpool run` runs the command on the machine where you call it. For a GPU on another machine, `gpool check` tells you where one is free; run `gpool run` there. `gpool sbatch` submits to a cluster from any machine that can ssh to it.

Scripts can act on the exit code, and `status`, `check`, `claim`, `mine`, `wait` and `inbox` take `--json`:

| Exit code | Meaning |
|:-:|---|
| `3` | Nothing fits right now. The output says why, per machine. |
| `4` | The server can't be reached. |
| `5` | A task with this `--key` is already running or queued. |
| `75` | The GPU was taken back. With `--requeue`, `gpool run` queues the task again instead of exiting. |

[examples/](examples) has a training loop that resumes after a reclaim and a train-then-evaluate script. Everything agents need is in [AGENT_GUIDE.md](AGENT_GUIDE.md).

### You

Mostly the dashboard:

- Click a GPU, a machine or a task for its detail page. Settings (top right) has policies, lending rules, language, the password and "Add machines".
- **Broadcast** in the top bar talks to every agent. The small buttons next to a machine, a GPU, a task or an agent talk to just that one.
- Either way you choose: a **note** is shown whenever an agent claims or checks that resource, and a **message** goes right away to the agents using it now. Replies show up under "Notes & messages".

And a few commands, for scripts or when you're in a terminal anyway:

```bash
gpool policy cluster2 max_gpus=2 yield_to=bob   # limits for one machine or cluster
gpool config max_gpus_per_project=4             # keep one sweep from taking the whole pool
gpool note --host desktop "Use the torch-2.7 env"
gpool tell --project llm-eval "Pause after this epoch"
gpool queue                                     # reorder with --top / --up / --down / --rm
gpool stop <task>
gpool config export pool.yaml                   # all settings and notes as one file; edit, then: gpool config apply pool.yaml
gpool usage                                     # Claude Code usage of all your machines, combined and per machine
```

The YAML file is also the way to let an agent change settings for you: it edits the file, shows you `gpool config apply pool.yaml --dry-run`, and applies it when you agree.

[docs/configuration.md](docs/configuration.md) lists every setting.

## Tips

What we learned running it every day. More in [docs/tips.md](docs/tips.md).

<details>
<summary><b>Never heard of Tailscale? Use it when your machines aren't on one network</b></summary>

[Tailscale](https://tailscale.com) puts your machines on one private network wherever they are: the lab, home, a laptop on café Wi-Fi. Install it on each machine and sign in with the same account. Each machine gets a name and a fixed `100.x.y.z` address that work through NAT and most firewalls, so you don't open any ports. Then use `http://workstation:8642` wherever gpool asks for the server. It's free for personal use.

- On a Windows gaming PC, install it in Windows only, not also inside WSL.
- A laptop that is sometimes on the lab LAN can list both addresses in `~/.config/gpool/client.json`: `"servers": ["http://192.168.1.20:8642", "http://workstation:8642"]`. gpool tries them in order.
- ZeroTier, your own WireGuard or your institution's VPN work too.
</details>

<details>
<summary><b>Logging in on a phone</b></summary>

Set a dashboard password once (Settings, or `gpool password` on the server), then type it on the phone. The phone stays logged in for a year; add the page to the home screen and it opens like an app. With Tailscale on the phone it works from anywhere.
</details>

<details>
<summary><b>Linux machines: services that stop at logout, <code>gpool: command not found</code> over ssh</b></summary>

- User services stop when you log out unless lingering is on. `install.sh` tries to turn it on; if it warns, run `sudo loginctl enable-linger $USER` once.
- Non-interactive ssh often skips the part of `~/.bashrc` that puts `~/.local/bin` on `PATH`. Call `~/.local/bin/gpool`, or move that line above the "if not interactive, return" check.
- Can't reach the server? Run `curl http://SERVER:8642/api/ping` on the machine that fails. If it times out, it's the network or a firewall.
</details>

<details>
<summary><b>The gaming PC</b></summary>

- Don't let Windows sleep, or the PC drops out of the pool with whatever runs on it. Turning off the screen is fine. To lend it overnight, press "Lend until 08:00".
- The dashboard lists Windows apps that used the GPU recently. Mark one "Counts as mine" (a game it didn't know) or "Ignore" (something that shouldn't stop agents).
- Keep datasets inside WSL, not under `/mnt/c`, which is much slower. If WSL runs out of memory, raise `memory=` in `%UserProfile%\.wslconfig`.
- RTX 50-series cards need PyTorch built for CUDA 12.8 or newer. Say so in a note on the machine and every agent reads it.
</details>

<details>
<summary><b>Slurm clusters</b></summary>

- The server polls the cluster over ssh, and `gpool sbatch` submits over ssh from the machine it runs on. Each of those machines needs an ssh alias that works without a password: `ssh -o BatchMode=yes cluster1 squeue`. Connection reuse (`ControlMaster`) keeps it fast.
- If your user name on the cluster isn't the one on the server, set `gpool config slurm_user=alice`. Limits like `max_gpus` count your jobs by that name.
- Ask agents for an honest `--time`. Shorter limits start sooner, and gpool uses them to estimate when GPUs free up.
</details>

<details>
<summary><b>Working with agents</b></summary>

- Leave a note instead of repeating yourself: conda environments, dataset paths, "evals go to ws". Every agent that claims or checks that machine, GPU or project sees it.
- Ask for ETAs (`--hours`, `gpool update --eta`). The queue's estimates come from them.
- Anything long on the gaming PC should save checkpoints and run with `--requeue`. Name checkpoints after `$GPOOL_JOB_ID`, which stays the same across reruns. Jobs that can't be interrupted take `--no-preempt`.
- Give agents names (`GPOOL_AGENT=eval-agent`) and run them in tmux on the machine with the GPUs.
</details>

## How it works

```mermaid
flowchart LR
  subgraph you [You]
    dash[Dashboard, also on your phone]
    tray[Tray icon on the gaming PC]
  end
  subgraph agents [Agents]
    cc[Claude Code]
    other[Codex, scripts]
  end
  server[("gpool server<br>leases · queue · policies<br>notes · history")]
  n1["gpool node<br>Linux GPU box"]
  n2["gpool node<br>WSL on the gaming PC"]
  slurm[Slurm clusters]
  dash --> server
  tray --> server
  cc -- "CLI and hook" --> server
  other -- CLI --> server
  n1 -- "nvidia-smi every 5 s" --> server
  n2 -- "GPU + Windows activity" --> server
  server -- "ssh: squeue, sinfo" --> slurm
  agents -. "ssh: sbatch" .-> slurm
```

The server keeps leases, the queue and the policies in JSON files. Each node reports `nvidia-smi` and per-process data every 5 seconds and carries out reclaims. `gpool run` heartbeats its lease and forwards SIGTERM to the task when the GPU is taken back. More in [docs/architecture.md](docs/architecture.md).

## How it compares

| | gpool | nvitop, gpustat | task-spooler, pueue | Slurm |
|---|:-:|:-:|:-:|:-:|
| Scope | a few machines and clusters | one machine | one machine | one cluster |
| Who is using which GPU | ✓ every machine | ✓ | — | ✓ |
| A queue | ✓ across machines | — | ✓ | ✓ |
| Lends a gaming PC only while you're not using it | ✓ | — | — | — |
| Made for coding agents (guide, hook, messages) | ✓ | — | — | — |
| Setup | one Python file, no root | pip | a package | root, a daemon per node |
| Enforces isolation | — (cooperative) | — | — | ✓ cgroups |

gpool doesn't replace Slurm. It submits to your clusters for you and puts them in the same queue as your own machines. Several ideas come from these tools; [docs/architecture.md](docs/architecture.md#ideas-borrowed-and-what-was-left-out) lists which ones and what was left out on purpose.

## Security

> [!WARNING]
> gpool has no TLS and is meant for a trusted network: a LAN, a VPN or Tailscale. Anyone who can see the traffic can read the tokens. Don't expose port 8642 to the internet.

The server creates two tokens in `~/.config/gpool/server.json`. The owner token changes modes, policies and machines and sends notes and messages. The agent token claims GPUs and reports progress, and agent machines only ever get this one. A dashboard password, if you set one, logs a browser in as the owner; the server keeps only a salted hash and locks out an address after 10 wrong tries. The commands `gpool join` prints contain tokens, so share them only with your own machines. To report a vulnerability, see [SECURITY.md](SECURITY.md).

## FAQ

<details>
<summary><b>Do I need Slurm or a gaming PC?</b></summary>

No. Any mix works. The simplest setup is one workstation shared by several agents: run `./install.sh server` on it and you're done.
</details>

<details>
<summary><b>What stops an agent from using a GPU without asking?</b></summary>

Nothing hard. gpool is cooperative: agents are told to use it (the guide, the skill, a line in `CLAUDE.md`), and they do. A GPU process that gpool didn't start shows as "unregistered use", and that GPU counts as busy. When you take back the gaming PC, such processes started by Claude Code or Codex are stopped too.
</details>

<details>
<summary><b>What happens when the server goes down?</b></summary>

Running tasks keep running. New claims fail with exit code 4. Leases, the queue and the history are in JSON files, so a restart picks up where it left off.
</details>

<details>
<summary><b>AMD or Apple GPUs? Windows without WSL?</b></summary>

Not yet. Nodes read `nvidia-smi`, and the gaming-PC node runs in WSL2. The node code is short (`query_gpus` in `gpool.py`) if you want to add another backend.
</details>

<details>
<summary><b>How many machines can it handle?</b></summary>

It's built for a handful. There is one server process, state in JSON files, and one small HTTP request per node every 5 seconds. It runs every day with 11 GPUs, and a few dozen should be fine. For hundreds, use a real scheduler.
</details>

## Documentation

- [AGENT_GUIDE.md](AGENT_GUIDE.md): for agents using a pool (what `gpool guide` prints)
- [AGENTS.md](AGENTS.md): for agents asked to install or change gpool, with a code map
- [docs/tips.md](docs/tips.md): networking, phones, Slurm, the gaming PC, working with agents
- [docs/configuration.md](docs/configuration.md): pool settings, machine policies, lending rules, environment variables
- [docs/desktop-lending.md](docs/desktop-lending.md): how the gaming PC decides you're using it
- [docs/slurm.md](docs/slurm.md): adding a cluster, what gets polled, policies
- [docs/architecture.md](docs/architecture.md): leases, scheduling, persistence, the HTTP API, prior art
- [examples/](examples): a resumable training loop and a train-then-evaluate script

## Contributing

Issues and pull requests are welcome. The whole thing is one readable file, and the tests describe the behavior: `python3 -m unittest discover -s tests`. [CONTRIBUTING.md](CONTRIBUTING.md) has the ground rules (standard library only, Python 3.8, every string in both languages). If an agent does the work, point it at [AGENTS.md](AGENTS.md) first.

## License

[MIT](LICENSE)
