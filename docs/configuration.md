# Configuration

All configuration lives on the server in `~/.config/gpool/`:

| File | What | Who edits it |
|---|---|---|
| `pool.json` | pool settings, machines, policies, notes | the dashboard (Settings), `gpool host/policy/config/note`, or by hand while the server is stopped |
| `server.json` | `token` (owner), `agent_token`, `port`, `password` (a salted hash, if you set one with `gpool password`) | created on first start; keep it private (mode 600) |
| `client.json` (every machine) | `servers`, `token`, optional `owner_token`, `dashboard`, `lang` | `install.sh` |

State (leases, queue, events, 24 h history) is in `~/.local/state/gpool/` on the server. You can delete it to start over; the config stays.

Prefer the CLI or the dashboard over editing `pool.json`: they validate values and apply them without a restart.

## Pool settings: `gpool config`

```bash
gpool config                                  # show
gpool config lang=zh owner_name=Alice --as-owner
gpool config --client lang=en                 # this machine's CLI only (also: GPOOL_LANG=en)
```

| Key | Default | Meaning |
|---|---|---|
| `lang` | `en` | Language of the dashboard (each viewer can override it in Settings) and of everything the server writes: reasons, events, messages to agents. `en` or `zh`. |
| `owner_name` | `""` | Shown as the author of your notes and messages ("owner" if empty). |
| `slurm_user` | the server's user | Your user name on the Slurm clusters, used to count "your" jobs against `max_gpus`. A cluster where your name differs sets its own `slurm_user`. |
| `auto_add_nodes` | `true` | A node reporting from an unknown machine is added as a local host. Turn off to accept only machines you added with `gpool host add`. |
| `max_gpus_per_project` | `null` | One project may hold at most this many GPUs at once, local and Slurm together. Stops one agent's sweep from taking the whole pool. `null` = no cap. |
| `keep_messages_days` | 7 | Your messages are deleted after this many days. |
| `keep_auto_messages_hours` | 24 | Automatic reminders ("this machine is idle") are deleted after this many hours, or when a newer one about the same thing replaces them. |
| `usage_minutes` | `null` (off) | How often every node reports its Claude Code usage, see [below](#claude-code-usage-gpool-usage). |

## Everything as one YAML file: `gpool config export` / `apply`

The pool settings, every machine's policies and the notes, in one file. An agent can edit it, or you can keep it in git. Applying it has the same effect as changing the fields on the dashboard, with the same checks.

```bash
gpool config export pool.yaml
# edit pool.yaml
gpool config apply pool.yaml --dry-run        # prints every change, changes nothing
gpool config apply pool.yaml --as-owner       # --as-owner is only needed inside an agent
```

```yaml
revision: 3f2a90c1d7be
pool:
  max_gpus_per_project: 4
hosts:
  cluster2:
    max_gpus: 2
    yield_to: [bob]
notes:
  - id: N1a2b3
    scope: host
    target: cluster2
    text: "Bob's group: at most 2 GPUs"
    expires: null
```

- **What you leave out stays as it is**: single fields, machines, whole sections. `notes` is the exception: if the section is there, it is the complete list, so a note you remove from it is deleted. A note without an `id` is new.
- A new name under `hosts` adds that machine. Removing one takes `gpool host rm`, because that also ends its leases.
- If anything in the file is wrong, nothing is applied, and every problem is listed.
- `revision` stands for the settings you exported. If someone changed them since, `apply` refuses: export again and redo the edit (`--force` skips the check).
- Tokens, the password, the lending mode (`gpool mark`) and notes on single tasks are not in the file.
- It is a subset of YAML: mappings, lists, quoted and plain text, `|` and `>` blocks, comments. Anchors, tags and `{a: b}` are errors.

## Machines: `gpool host`

```bash
gpool host                                            # list
gpool host add box2 --hostname box2.lan               # a local GPU machine (its node can then join)
gpool host add cluster1 --slurm --ssh cluster1 --gpus 8 --gpu-mem 80 --gpu-name "A100 80GB"
gpool host lend desktop on                            # lend a desktop only while you're not using it
gpool host set cluster1 max_gpus=4 yield_to=bob,carol priority=2
gpool host rm box2                                    # ends its leases and forgets it
```

(Agents need `--as-owner` for all but `gpool host`/`gpool host list`.)

### Fields of every machine

| Field | Default | Meaning |
|---|---|---|
| `label` | the name | Display name on the dashboard. |
| `aliases` | `[]` | Other names accepted by `--host` (e.g. `5090`). |
| `hostnames` | `[]` | Hostnames the node reports; used to recognize the machine. |
| `ssh` | `""` / the name | ssh alias. For Slurm, how the server reaches the login node. For local machines, only shown in hints. |
| `enabled` | `true` | `false` takes the machine out of scheduling without deleting it. |
| `priority` | 1 local, 2 lent, 5 Slurm | Lower is preferred when several machines fit. |
| `notes` | | Legacy free-text note; use `gpool note --host` instead. |

### Local machines (`kind: local`)

| Field | Default | Meaning |
|---|---|---|
| `gpus_allowed` | `null` (all) | Only these GPU indices are open to the pool, e.g. `[1]`. |
| `max_lease_hours` | 72 (24 lent) | Longest lease (`--hours`) accepted. |
| `preemptible` | `false` (`true` lent) | Agents are told the owner may reclaim it; `--no-preempt` skips it. |
| `idle_notify_minutes` | `null` (30 lent) | After this long fully idle, recently active agents are told it's free (at most every 3 h). |
| `owner` | (lent only) | Lending rules, see [desktop-lending.md](desktop-lending.md). |

### Slurm clusters (`kind: slurm`)

| Field | Default | Meaning |
|---|---|---|
| `gpus_total` | 4 | GPUs on the cluster (or partition). Used when per-GPU status isn't available. |
| `gpus_per_node` | `gpus_total` | Largest job (in GPUs) that fits on one node. |
| `gpu_mem_gb` | 24 | VRAM per GPU, for `--mem` checks (0 = don't check). |
| `gpu_name` | detected | GPU model shown on the dashboard. |
| `max_gpus` | `null` | Your running + pending GPUs there may not exceed this. `0` = watch only: the cluster is on the dashboard, but gpool never submits to it. |
| `yield_to` | `[]` | Don't submit while any of these users has jobs pending. |
| `max_hours` | 168 | Longest `--hours` accepted. |
| `partition` | `""` | Watch only this partition and submit to it. |
| `gpu_probe` | see [slurm.md](slurm.md) | Shell command printing per-GPU status. |
| `disk_path` | `$HOME` | Disk shown on the dashboard. |
| `tz_hours` | detected | The cluster's UTC offset, if `date +%z` there is wrong. |
| `slurm_user` | the pool's `slurm_user` | Your user name on this cluster, if it differs from the others. |
| `shared_account` | `false` | Several people submit as this one user (a group account). Only the jobs gpool submitted count as yours, for `max_gpus` and on the dashboard; the rest show as other people's. Agents are told to touch only the job ids gpool gave them. |
| `sbatch_args` | `""` | Arguments `gpool sbatch` adds to every submission there, before the agent's own (which win on conflict), e.g. `--qos=myqos --account=lab`. |

## Notes

```bash
gpool note "Jobs over 8 h go to cluster1 first" --as-owner                 # everyone
gpool note --host cluster2 "Bob's group: at most 2 GPUs" --as-owner
gpool note --gpu ws/1 "flaky, short jobs only" --until 6h --as-owner
gpool note --project llm-eval "pin vllm 0.9" --notify --as-owner           # --notify also messages the agents now
gpool notes                                                                 # list; gpool note --rm N1a2b3 to delete
```

## Claude Code usage: `gpool usage`

If you use Claude Code on several machines, each one only knows its own usage. gpool collects what [ccusage](https://github.com/ryoppippi/ccusage) says on every machine and shows it combined and per machine, on the dashboard and on the command line.

```bash
gpool config usage_minutes=60 --as-owner      # every node reports once an hour
gpool usage                                   # last 30 days: all machines, then each one
gpool usage --host ws --days 7 --daily        # one machine, day by day
gpool usage push --host laptop                # report this machine now, e.g. from cron on a laptop without a node
gpool usage forget --host laptop --as-owner   # delete a machine's records
```

- ccusage must be installed on each machine (`npm install -g ccusage`). gpool looks in `PATH` and the usual npm, nvm, bun and Homebrew places. If it's elsewhere, set `"ccusage": "/path/to/ccusage"` in that machine's `client.json`. gpool never downloads it.
- All Claude Code directories of a machine are counted: `~/.claude`, those of other accounts (`~/.claude-*`), and from WSL also the Windows side (`C:\Users\*\.claude`). To choose them yourself, set `"claude_dirs": ["~/.claude"]` in `client.json`.
- Only totals per day and model leave the machine: token counts and cost. No conversations, no project names.
- Claude Code deletes old transcripts. gpool keeps what was already reported, so the history outlives them.
- Costs are what the API would charge, as ccusage estimates it, not your subscription bill. Models it has no price for count as $0 and are marked `*`.
- Days follow each machine's own time zone.

## Environment variables

| Variable | Used by | Meaning |
|---|---|---|
| `GPOOL_URL`, `GPOOL_TOKEN`, `GPOOL_OWNER_TOKEN` | CLI | Override `client.json`. |
| `GPOOL_LANG` | CLI | `en` / `zh` for this shell. |
| `GPOOL_AGENT`, `GPOOL_PROJECT` | CLI | Who you are, which project (default: hostname:tmux-session, git repo name). |
| `GPOOL_CONF_DIR`, `GPOOL_STATE_DIR` | all | Use other directories (handy for tests). |
| `GPOOL_PROTECT=1` | your processes | A GPU process with this is never stopped by a reclaim. |
| `GPOOL_HOOK_EVERY` | inbox hook | Seconds between inbox checks per session (default 20). |
| `GPOOL_HTTP_LOG=1` | server | Log every HTTP request. |

Set inside `gpool run`:

| Variable | Meaning |
|---|---|
| `CUDA_VISIBLE_DEVICES` | The leased GPUs. Inside your program they are `cuda:0` … `cuda:N-1`. |
| `CUDA_DEVICE_ORDER=PCI_BUS_ID` | So GPU numbers match `nvidia-smi`. |
| `GPOOL_LEASE` | This run's lease id (it changes when `--requeue` or `--retries` reruns the command). |
| `GPOOL_JOB_ID` | Stays the same across reruns: name checkpoint and output directories after it. |
| `GPOOL_GPU_MEM_GB` | Your VRAM budget per GPU (on a lent desktop, the memory kept for Windows is already subtracted). |
| `GPOOL_RESTARTS` | How many times the command has been rerun. |
| `GPOOL_PREEMPT_FILE` | A path that appears, containing the reason, when the GPU is being taken back. |
| `GPOOL_DEADLINE` | Epoch seconds, when the machine is lent until a given time. |
