# AGENTS.md: setting up and changing gpool

This file is for an AI agent that was handed this repository. Two jobs are common:

1. **"Set up gpool on my machines."** Follow *Setup* below.
2. **"Change gpool so that ..."** Read *Code map* and *Verify*.

If you only need to *use* an existing pool for GPU work, read [AGENT_GUIDE.md](AGENT_GUIDE.md) (or run `gpool guide`) instead.

## Ground rules

- **Tokens are secrets.** The owner token (`token` in `~/.config/gpool/server.json`) can change everything; the agent token can claim GPUs. Don't print them, don't paste them into chats, issues or commits, and don't echo them in commands you show the user. Load them into a shell variable when a command needs one. `gpool join` prints commands that contain tokens: show them to the user only when the user asked for them.
- **Ask before you touch other machines.** Running `install.sh` on a machine, adding an ssh key, opening a firewall port or enabling lingering are the user's decisions. Propose the exact command, then run it once the user says yes (or let the user run it).
- **The owner's commands are the owner's.** `gpool mark/policy/host/config/join/note/tell/queue --top/stop/advertise/login-link/password` refuse to run inside an agent unless you add `--as-owner`. Add it only when the user explicitly asked for that action.
- **Don't break a running pool.** On a machine that already runs gpool, `./install.sh update` updates in place. Don't delete `~/.config/gpool` or `~/.local/state/gpool`: they hold the tokens, the policies and the history.

## Setup

### Interview the user first

Ask these in one message, and suggest defaults:

1. Which machine is always on? It becomes the **server**. It needs Linux or WSL and Python ≥ 3.8, and it doesn't need a GPU.
2. Which machines have NVIDIA GPUs? For each: plain Linux (**node**), or a Windows PC whose GPU should be lent only while the user isn't using it (**desktop**, installed inside WSL)?
3. Any Slurm clusters? For each, the ssh alias the server can use without a password, total GPUs, GB per GPU, a partition if any, and limits (for example "at most 2 GPUs", "yield to user bob").
4. How do the machines reach each other: LAN, VPN or Tailscale? What address should the others use for the server?
5. Language for the dashboard and messages (`en` or `zh`), and the owner's display name.

### Then install

```bash
# on the server (from a clone of this repo)
./install.sh server --lang en
gpool config owner_name="Alice" --as-owner      # optional
gpool join --as-owner                           # commands for the other machines (contain tokens!)

# on each GPU node (the user runs it, or you over ssh with their OK)
curl -fsSL http://SERVER:8642/install.sh | bash -s -- node --server http://SERVER:8642 --token "$AGENT_TOKEN"

# inside WSL on a gaming PC
curl -fsSL http://SERVER:8642/install.sh | bash -s -- desktop --server http://SERVER:8642 --token "$AGENT_TOKEN" --owner-token "$OWNER_TOKEN"

# a Slurm cluster, on the server
gpool host add cluster1 --slurm --ssh cluster1 --gpus 8 --gpu-mem 80 --max-gpus 4 --as-owner
```

`install.sh --help` lists every role and option. The installer is idempotent; rerun it to repair a machine.

### Verify the setup

Run these, and fix anything that fails before you tell the user it works:

```bash
gpool doctor                     # on every machine: config, server, token, node service, agent integration
gpool host                       # every machine listed; local ones "online"; Slurm ones show idle/total
gpool check -g 1                 # a candidate exists (or a clear reason per machine)
gpool run -g 1 -m "smoke test" -- python3 -c "import os; print(os.environ['CUDA_VISIBLE_DEVICES'])"   # on a GPU node
```

Then give the user the dashboard address. To log in, they open the link `gpool login-link` prints on the server, and for their phone they can set a dashboard password with `gpool password` on the server or under Settings. Let them type the password themselves; don't choose one for them.

Common problems:

- *"cannot reach the gpool server"*: a firewall on the server (`sudo ufw allow 8642/tcp` on the LAN interface), the wrong address, or the server isn't running (`systemctl --user status gpool-server`).
- *A node doesn't show up*: look in `journalctl --user -u gpool-node -n 50` or `~/.local/state/gpool/node.log`. Is `nvidia-smi` working? Is `auto_add_nodes` off (`gpool config`)?
- *Services stop when the user logs out*: `sudo loginctl enable-linger $USER`.
- *A Slurm host shows "Slurm status unknown"*: run `ssh -o BatchMode=yes ALIAS squeue` on the server. It must work without a password prompt.
- *WSL desktop*: the node is started by Windows at logon (`gpool-node.vbs` in the Startup folder), not by systemd. Its log is `~/.local/state/gpool/node.log`.

## Code map

Everything is in `gpool.py` (about 5000 lines, standard library only). Search for these names:

| What | Where |
|---|---|
| Language: `tr(en, zh)` pairs, `set_lang`, `init_lang` | top of file; every user-visible string goes through `tr` |
| Timing constants (heartbeats, TTLs, idle thresholds) | `HB_INTERVAL` … `BUSY_MEM_MB` near the top |
| Config defaults and host templates | `DEFAULT_OWNER`, `DEFAULT_POOL`, `HOST_DEFAULTS`, `LEND_SETTINGS`, `new_host`, `set_lending` |
| Fields the owner may change, with types | `POLICY_FIELDS`, `OWNER_FIELDS`, `POOL_FIELDS`, `coerce` |
| "Is the owner using the gaming PC?" | `detect_game`, `owner_state` |
| Scheduler: which GPUs fit a request, ranking | `Pool.candidates` (GPU type, project cap, local and Slurm branches), `Pool.claim` (`--key` dedup), `_make_lease` |
| Queue, reminders, idle broadcasts | `Pool.claim` (waiters), `check_demands`, `advertise`, `check_idle`, `move_waiter` |
| Expiry, reclaims, alerts, history sampling | `Pool.housekeep` |
| Notes and messages | `add_note`, `notes_for`, `recipients`, `send_message`, `prune_messages`, `inbox`, `reply_message` |
| Machines and pool settings | `set_policy`, `set_pool`, `add_host`, `remove_host`, `_auto_add`, `join_info` |
| Settings as a YAML file | `yaml_dump`, `yaml_load`, `config_export`, `config_apply`, `cmd_config_file` |
| Claude Code usage | `find_ccusage`, `collect_usage`, `usage_loop` (node), `usage_report`, `usage_view`, `cmd_usage` |
| What the dashboard gets | `Pool.snapshot`, `gpu_detail`, `host_detail`, `lease_detail`, `stats`, `history_view` |
| Slurm polling over ssh | `slurm_script`, `poll_slurm_host`, `parse_gpu_lines`, `slurm_loop` |
| HTTP API and auth | `make_handler` (routes), `OWNER_ONLY` (owner-only paths) |
| CLI commands | `cmd_*` functions; argparse in `main` |
| Running a task under a lease | `cmd_run`, `run_once` (heartbeats, SIGTERM forwarding, preempt file, requeue, retries) |
| Dependencies and waiting | `wait_leases`, `lease_succeeded`, `cmd_wait` (`--after`, `--after-ok`, `gpool wait`) |
| Node daemon | `cmd_node`, `query_gpus`, `wsl_gpu_procs`, `WinSampler` |
| Demo data | `demo_pool` |

Other files:

- `web/index.html`: the whole dashboard (vanilla JS, no build step). Strings use `tr(en, zh)` too. It reads `GET /api/status` every few seconds.
- `install.sh`: installer for every role. `win/`: Windows tray, shortcuts and the activity sampler (PowerShell). `hooks/inbox-hook.sh`: the Claude Code hook. `skill/`: the Claude Code skill.
- `AGENT_GUIDE.md` / `AGENT_GUIDE.zh.md`: what `gpool guide` prints, followed by the live machine list. Keep it short and correct: every agent reads it.
- `tests/test_logic.py`: unit and HTTP tests with generic fixtures (`sample_conf`, `make_pool`).
- `examples/`: a resumable training loop and a train-then-evaluate script. Keep them working: CI runs the training loop.
- `CHANGELOG.md`: add a line under "Unreleased" for every user-visible change. `CONTRIBUTING.md` has the rules for pull requests.

### Typical customizations

- **New policy field** (for example "only after 22:00"): add it to `HOST_DEFAULTS` and `POLICY_FIELDS`, enforce it in `Pool.candidates` with a `why[hid] = tr(...)` reason, add a test in `PoolTest`, and mention it in `docs/configuration.md`.
- **Different "owner is gaming" rules**: change `detect_game` / `owner_state` and the `OWNER_FIELDS` they read. Tests are in `OwnerStateTest`.
- **Another cluster type** (Kubernetes, a cloud): follow the `slurm` kind. You need a poller that fills `pool.slurm[hid]`-style state, a view function, a branch in `candidates`, and a submit command like `cmd_sbatch`.
- **New CLI command**: write a `cmd_x(args)` and register it in `main`. Add `owner_guard(args, "x")` if it is an owner action, and the API path to `OWNER_ONLY`.
- **New language**: `tr` takes exactly two strings. Adding a third language means changing `tr` and the web page's `tr`. Keep English as the fallback.

## Verify a change

```bash
python3 -m unittest discover -s tests          # must pass on Python 3.8 and newer (CI runs 3.8 and 3.12)
python3 -m py_compile gpool.py && bash -n install.sh
python3 gpool.py demo --port 8650              # look at the dashboard: http://127.0.0.1:8650/?token=demo
GPOOL_URL=http://127.0.0.1:8650 GPOOL_TOKEN=demo python3 gpool.py status
```

Keep the constraints that make gpool easy to install: **one file, standard library only, Python 3.8 syntax**. That means no `match`, no `X | Y` type unions at runtime, and no walrus inside comprehensions you can avoid. Keep every user-visible string bilingual with `tr`. Add a test for every behavior change.
