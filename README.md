<div align="center">

<img src="docs/img/logo.svg" width="96" alt="gpool logo">

# gpool

**A GPU pool for you and your coding agents**

Put your workstation, your gaming PC and your Slurm accounts into one queue.<br>
Agents lease GPUs with a CLI they learn in one read. You watch and set the rules from a dashboard.

[![CI](https://github.com/RefrainTC/MyComputePool/actions/workflows/ci.yml/badge.svg)](https://github.com/RefrainTC/MyComputePool/actions/workflows/ci.yml)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-3776ab?logo=python&logoColor=white)](#install)
[![No dependencies](https://img.shields.io/badge/dependencies-none-2ea44f)](gpool.py)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Agents: Claude Code and Codex](https://img.shields.io/badge/agents-Claude%20Code%20%C2%B7%20Codex-d97757)](AGENT_GUIDE.md)

[Try it](#try-it-without-a-gpu) · [Install](#install) · [Agent guide](AGENT_GUIDE.md) · [Docs](#documentation) · [Changelog](CHANGELOG.md) · [中文](README.zh-CN.md)

</div>

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/dashboard-dark.png">
  <img alt="The gpool dashboard: a gaming PC lent to an agent, two workstation GPUs and two Slurm clusters" src="docs/img/dashboard.png">
</picture>

## Why

You have a few GPU machines: a workstation, a gaming PC, maybe an account on a Slurm cluster or two. You also have several AI agents (Claude Code, Codex, scripts of your own) running experiments on them. Left alone, the agents fight over GPUs, start jobs on the card you're gaming on, and hold leases nobody uses. You end up explaining the machines to every new agent.

gpool gives every GPU one owner at a time. An agent asks for GPUs, gets a lease, queues if nothing fits, and reports progress. It reads your notes and your messages. You see everything on one page and decide the policies. Your gaming PC is lent only while you're not using its GPU, and it comes back within seconds when you start a game.

It's used every day on a mixed pool of 11 GPUs (two workstations and two Slurm clusters) with several agents working at once.

## Features

**For agents**

- `gpool guide` prints the rules, the live list of machines and your notes. One read is enough to start.
- `gpool run -g 1 -- python train.py` claims a GPU, sets `CUDA_VISIBLE_DEVICES`, heartbeats, forwards signals and releases on exit.
- Queue with `--wait`, chain tasks with `--after`, block with `gpool wait`, rerun failures with `--retries`. With `--key`, retrying a command doesn't start a second copy while the first is still running or queued.
- Stable exit codes, and `--json` on `status`, `check`, `claim`, `mine`, `wait` and `inbox`, so scripts and agents can act on the result.
- A Claude Code skill and hook: your messages land in the running session, and agents answer with `gpool reply`.

**For you**

- A dashboard with live charts per GPU, a process table, a timeline of past and expected use, task progress and metric curves, and 24-hour stats. Light and dark, English and Chinese, works on a phone.
- Lend a Windows gaming PC through WSL. A tray icon shows its state. "Auto" lends it unless you're playing or running a local LLM, and watching video doesn't count.
- Slurm clusters over ssh. gpool checks your policy (for example "at most 2 GPUs" or "don't submit while bob has jobs waiting") and then runs `sbatch`.
- Notes that agents must follow, instant messages with replies, queue reordering, "stop this task", alerts, per-project GPU caps.

**Small on purpose**

- One Python file, standard library only, Python 3.8+. No root, no Docker, no database.
- State is a few JSON files. Restarting the server doesn't touch running jobs.

## Try it without a GPU

```bash
git clone https://github.com/RefrainTC/MyComputePool && cd MyComputePool
python3 gpool.py demo              # open http://127.0.0.1:8650/?token=demo
python3 gpool.py demo --lang zh    # 中文界面
```

The demo runs a made-up pool in a temp directory and touches nothing on your machine.

## Install

Each machine needs Linux (or WSL2) and Python 3.8+, and the machines must reach each other (LAN, VPN or Tailscale).

**1. Pick an always-on machine as the server.** It doesn't need a GPU.

```bash
git clone https://github.com/RefrainTC/MyComputePool && cd MyComputePool
./install.sh server              # add --lang zh for Chinese
gpool login-link                 # open the printed link once; the browser stays logged in
gpool join                       # prints the install command for each kind of machine
```

This installs `gpool` into `~/.local`, starts the server as a systemd user service on port 8642, and adds the machine's own GPUs if it has any.

**2. Add machines** with the commands `gpool join` printed. They are also under "Add machine" on the dashboard.

| Machine | Where to run it | Command |
|---|---|---|
| Linux box with NVIDIA GPUs | on that box | `curl -fsSL http://SERVER:8642/install.sh \| bash -s -- node --server http://SERVER:8642 --token AGENT_TOKEN` |
| Windows gaming PC | in WSL on that PC | `... \| bash -s -- desktop --server ... --token ... --owner-token ...` |
| Laptop or login node, CLI only | on that machine | `... \| bash -s -- client --server ... --token ...` |
| Slurm cluster | on the server | `gpool host add cluster1 --slurm --ssh cluster1 --gpus 8 --gpu-mem 80` |

GPU nodes add themselves and show up on the dashboard a few seconds after they start. For Slurm the server needs passwordless `ssh` to the login node ([docs/slurm.md](docs/slurm.md)).

**3. Agents.** Wherever `install.sh` finds `~/.claude` or `~/.codex`, it installs a Claude Code skill, one line in `CLAUDE.md` / `AGENTS.md`, and the message hook. Any other agent: tell it to run `gpool guide` before touching a GPU.

`gpool doctor` checks a machine. `./install.sh update` updates it and `./install.sh uninstall` removes it.

> [!TIP]
> If you'd rather not do this by hand, give the repository to your coding agent and say "set up gpool on my machines". [AGENTS.md](AGENTS.md) tells it what to ask you, what to run and how to check the result.

## Using it

**Agents** use a handful of commands:

```bash
gpool status                                        # who uses what (--json for programs)
gpool run -g 1 -m "eval ckpt-3000" -- python eval.py  # claim, run, release on exit
gpool run -g 1 --wait --requeue -- python train.py    # queue; resume if the GPU is reclaimed
gpool run -g 1 --after L1a2b3c -- python eval.py      # start when another task has ended
gpool run -g 1 --key eval-3000 -- python eval.py      # safe to retry: never runs twice
gpool wait L1a2b3c                                    # block until it ends, no polling
gpool sbatch -g 2 --cd ~/proj -- job.sh               # Slurm, cluster picked by your policy
gpool update --eta 2h -p "epoch 3/10" --metric loss=0.31   # progress and metric curves
gpool inbox / gpool reply <id> "..."                  # your messages, and answers to them
```

Exit codes: `3` nothing fits right now (the output says why, per machine), `4` server unreachable, `5` a task with that `--key` is already running, `75` the GPU was taken back. [examples/](examples) has a training loop that resumes after a reclaim and a train-then-evaluate script. The full guide for agents is [AGENT_GUIDE.md](AGENT_GUIDE.md).

**You** mostly use the dashboard at `http://SERVER:8642`:

- Click a GPU, a machine or a task to open its detail page. Settings (top right) has policies, lending rules, language and "Add machine".
- The speech bubble next to anything (the pool, a machine, a GPU, a project, a task, an agent) adds a note or sends a message. A note is shown to agents when they claim or look at that resource. A message goes to the agents using it right now, and they can reply.
- From the terminal: `gpool policy cluster2 max_gpus=2 yield_to=bob`, `gpool note`, `gpool tell`, `gpool queue`, `gpool stop`. See [docs/configuration.md](docs/configuration.md).

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/img/gpu-detail.png" alt="GPU detail page"><br><sub>One GPU: live and 1/6/24-hour charts, clocks, power, processes</sub></td>
    <td width="50%"><img src="docs/img/task-detail.png" alt="Task detail page"><br><sub>One task: progress log, metric curves, the GPU while it ran</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/img/host-detail.png" alt="Machine detail page"><br><sub>One machine: CPU, memory, disk, every GPU</sub></td>
    <td width="50%" align="center"><img src="docs/img/mobile.png" width="230" alt="The dashboard on a phone"><br><sub>On a phone</sub></td>
  </tr>
</table>

## How it works

```mermaid
flowchart LR
  subgraph you [You]
    dash[Dashboard]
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
  server -- "ssh: squeue, sinfo, sbatch" --> slurm
```

The server keeps leases, the queue and the policies in JSON files. Each node reports `nvidia-smi` and per-process data every 5 seconds and carries out reclaims. `gpool run` heartbeats its lease and forwards SIGTERM to the task when the GPU is taken back. More in [docs/architecture.md](docs/architecture.md).

## How it compares

| | gpool | nvitop, gpustat | task-spooler, pueue | Slurm |
|---|---|---|---|---|
| Scope | a few machines and clusters | one machine | one machine | one cluster |
| Who is using which GPU | yes, every machine | yes | no | yes |
| A queue | yes, across machines | no | yes | yes |
| Lends a gaming PC only while you're not using it | yes | no | no | no |
| Made for coding agents (guide, hook, messages) | yes | no | no | no |
| Setup | one Python file, no root | pip | a package | root, a daemon per node |
| Enforces isolation | no, cooperative | no | no | yes, cgroups |

gpool doesn't replace Slurm. It submits to your clusters for you and puts them in the same queue as your own machines. Several ideas come from these tools; [docs/architecture.md](docs/architecture.md#ideas-borrowed-and-what-was-left-out) lists which ones and what was left out on purpose.

## FAQ

<details>
<summary><b>Do I need Slurm or a gaming PC?</b></summary>

No. Any mix works. The simplest setup is one workstation shared by several agents: run `./install.sh server` on it and you're done.
</details>

<details>
<summary><b>What stops an agent from using a GPU without asking?</b></summary>

Nothing hard. gpool is cooperative: agents are told to use it (the guide, the skill, a line in `CLAUDE.md`), and they do. A GPU process that gpool didn't start shows as "unregistered use" on the dashboard, and that GPU counts as busy. On a lent gaming PC, unregistered processes started by agents are stopped when you take the GPU back.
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

<details>
<summary><b>Can I put it on the internet?</b></summary>

No. There is no TLS. Use a LAN, a VPN or Tailscale. See [Security](#security).
</details>

## Security

There are two tokens, both created on the server in `~/.config/gpool/server.json`. The owner token changes modes, policies and machines and sends notes and messages. The agent token claims GPUs and reports progress, and agent machines only ever get this one. The dashboard keeps the token in an HttpOnly, SameSite=Strict cookie.

gpool has no TLS and is meant for a trusted network. Don't expose port 8642 to the internet. The commands `gpool join` prints contain tokens, so share them only with your own machines. To report a vulnerability, see [SECURITY.md](SECURITY.md).

## Documentation

- [AGENT_GUIDE.md](AGENT_GUIDE.md): for agents using a pool (what `gpool guide` prints)
- [AGENTS.md](AGENTS.md): for agents asked to install or change gpool, with a code map
- [docs/configuration.md](docs/configuration.md): pool settings, machine policies, lending rules
- [docs/desktop-lending.md](docs/desktop-lending.md): how the gaming PC decides you're using it
- [docs/slurm.md](docs/slurm.md): adding a cluster, what gets polled, policies
- [docs/architecture.md](docs/architecture.md): leases, scheduling, persistence, the HTTP API, prior art
- [examples/](examples): a resumable training loop and a train-then-evaluate script

## Contributing

Issues and pull requests are welcome. The whole thing is one readable file, and the tests describe the behavior: `python3 -m unittest discover -s tests`. [CONTRIBUTING.md](CONTRIBUTING.md) has the ground rules (standard library only, Python 3.8, every string in both languages). If an agent does the work, point it at [AGENTS.md](AGENTS.md) first.

## License

[MIT](LICENSE)
