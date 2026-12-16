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
| `max_gpus` | `null` | Your running + pending GPUs there may not exceed this. |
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
