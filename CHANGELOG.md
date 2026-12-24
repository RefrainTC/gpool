# Changelog

All notable changes to gpool. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Claude Code usage of all your machines: with `usage_minutes` set, every node reports what its own ccusage says, and the dashboard and `gpool usage` show the total and each machine (cost, tokens, per day, per model). All Claude Code directories of a machine count, including the Windows side of a WSL node. `gpool usage push` reports from a machine without a node.
- `gpool config export` and `gpool config apply`: pool settings, machine policies and notes as one YAML file, for agents and for git. `--dry-run` prints the changes; a file older than the current settings is refused.
- Settings for how long messages are kept: `keep_messages_days` and `keep_auto_messages_hours`. Messages can be deleted on the dashboard.
- Per-cluster Slurm settings for group accounts: `slurm_user` (your name on that cluster, when it differs from the pool's), `shared_account` (several people submit as one user; only the jobs gpool submitted count as yours for `max_gpus` and on the dashboard, and agents are told to touch only their own job ids) and `sbatch_args` (added to every `gpool sbatch` there, e.g. `--qos=...`). `gpool host add` takes `--slurm-user`, `--shared-account` and `--sbatch-args`.
- `gpool status` lists at most 6 Slurm users per cluster, and the dashboard at most 5 queued users, with a count of the rest. Big shared clusters have dozens.
- A dashboard password, so a phone or another browser can log in without a token. Set it under Settings or with `gpool password`. The server stores a salted PBKDF2 hash, and an address that gets it wrong 10 times in 10 minutes is refused for the rest of those 10 minutes.
- `#settings` opens Settings directly.
- [docs/tips.md](docs/tips.md) (and a Chinese version): Tailscale, logging in on a phone, Linux services, Slurm over ssh, the gaming PC, working with agents.

### Changed

- Notes and messages stay short on the dashboard: long texts show two lines, long lists the first few entries, and automatic reminders are one folded group. A new automatic reminder replaces the older one about the same thing, and they expire after 24 hours instead of 7 days.
- The repository moved to github.com/RefrainTC/gpool. Old links and clones of RefrainTC/MyComputePool redirect there.
- The login box says what to enter and where a password or the login link comes from.
- A queued task without an estimate now says "no estimate yet" instead of "wait unknown".
- The README was reorganized, with screenshots of every part of the dashboard in light and dark, English and Chinese.

### Fixed

- `gpool host add --max-gpus 0` (a cluster to watch, never to submit to) was taken as "no limit".
- A big cluster without per-GPU data shows its totals instead of "No Slurm status yet", and a long list of queued users no longer sticks out of the card.
- Slurm clusters are polled in parallel. One that hangs (a VPN that dropped, a slow login node) used to delay every cluster after it by up to 25 seconds per round.
- The demo's gaming PC showed a VRAM budget that left out its own task's memory.
- `install.sh` claimed it installed the Claude Code skill and hook when it found only Codex.
- docs/slurm.md said only the server needs ssh to a cluster. `gpool sbatch` submits from the machine it runs on, so that machine needs it too.

## [0.4.0] - 2026-12-16

First public release. Versions 0.1 to 0.3 were used privately on one pool; 0.4 makes everything configurable and adds what a new user needs to get started.

### Added

- Setup for any pool: `install.sh` with `server`, `node`, `desktop`, `client`, `agents`, `update` and `uninstall` roles; `gpool join` prints the install command for each kind of machine; GPU nodes add themselves when they first report.
- `gpool host` (add, remove, change, lend), `gpool config` for pool-wide settings, `gpool doctor` to check a machine, and `gpool demo` to try the dashboard without a GPU.
- English and Chinese everywhere: CLI, dashboard, Windows tray, agent guide (`lang` in `gpool config`).
- Task dependencies: `--after LEASE` and `--after-ok` on `run`, `claim` and `sbatch`, and `gpool wait` to block until leases end.
- `--retries N` reruns a command that exits nonzero. Reclaims are still handled by `--requeue`.
- `--key` makes submissions idempotent: a second request with the same key and project gets the existing lease (exit code 5 for `run` and `sbatch`).
- `--gpu-type 4090,5090` picks GPU models by substring. Slurm hosts get their model from the probe or from the host label.
- `max_gpus_per_project` caps how many GPUs one project can hold at once, local and Slurm together.
- Tasks get `CUDA_DEVICE_ORDER=PCI_BUS_ID` (GPU numbers match `nvidia-smi`), `GPOOL_JOB_ID` (the same across reruns) and `GPOOL_PREEMPT_FILE` (appears when the GPU is being taken back).
- An agent whose lease has sat below 5% GPU utilization for 20 minutes gets a message about it.
- `examples/`: a resumable training loop and a train-then-evaluate script.

### Fixed

- After a server restart, every lease older than 20 minutes looked idle, because the server had not seen any GPU activity yet. Idle time now counts from server start at the earliest.

## [0.3.0] - 2026-12-16 (private)

Detail pages for GPUs, machines and tasks; notes scoped to the pool, a project, a machine, a GPU or a task; instant messages delivered into Claude Code sessions by a hook; queue reordering and "stop this task"; automatic "this machine is idle" broadcasts; 24-hour statistics.

## [0.2.0] - 2026-12-15 (private)

Game-aware lending of a Windows desktop, the tray app, owner and agent tokens, history charts, a redesigned dashboard.

## [0.1.0] - 2026-12-15 (private)

Server, node daemon, CLI and dashboard for one pool of workstations and Slurm clusters.

[Unreleased]: https://github.com/RefrainTC/gpool/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/RefrainTC/gpool/releases/tag/v0.4.0
