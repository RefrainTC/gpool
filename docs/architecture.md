# Architecture

```
gpool.py
├── server   ThreadingHTTPServer on :8642, a Pool object, two threads: Slurm polling (30 s) and housekeeping (5 s)
├── node     loop every 5 s: nvidia-smi + per-process info (+ Windows sampler on WSL) → POST /api/node/report
└── CLI      urllib client; agents send X-Gpool-Holder/Session/Project headers so the server knows who is working
```

## Leases

A lease is `{id, host, gpus | n, holder, project, purpose, status, expires, ...}`.

- **Local, `gpool run`**: status `active`. The client heartbeats every 15 s (5 s on lendable machines), and the lease expires 150 s after the last heartbeat. A network blip doesn't kill the task: a late heartbeat revives the lease if nobody took the GPUs.
- **Local, `gpool claim`**: no heartbeat. The lease expires after `--hours` (default 2, capped by `max_lease_hours`); `gpool extend` lengthens it.
- **Slurm**: `submitting` (10 min to call sbatch) → `queued` → `running` → ended when the job leaves `squeue`.
- **Reclaim**: `preempting` → the node and `gpool run` stop the process group → `ended`.

## Scheduling

`Pool.candidates(req)` returns every machine that fits, best first, and a `why` for each machine that doesn't. Local GPUs are free if nobody leased them and no unregistered process holds more than `BUSY_MEM_MB`. The queue is FIFO (the owner can reorder it). A new request can't take GPUs that an earlier waiter could use; `_waiter_reserved` enforces that. `estimate_wait` uses the ETAs agents report.

## Persistence

| File (server) | Content | Written |
|---|---|---|
| `~/.config/gpool/pool.json` | config, notes | on change, atomically |
| `~/.config/gpool/server.json` | tokens, port | once (mode 600) |
| `~/.local/state/gpool/leases.json` | leases, waiters, messages, agents, alerts | on change |
| `~/.local/state/gpool/events.jsonl` | event log | appended |
| `~/.local/state/gpool/history.json` | per-GPU / per-host minute samples, 24 h | every few minutes and on shutdown |

Restarting the server keeps everything. Waiting clients re-register with their original queue time.

## HTTP API

Every route except `/api/ping`, `/install.sh` and `/dl/gpool.tar.gz` needs a token: the `X-Gpool-Token` header or the `gpool_token` cookie. Paths matching `OWNER_ONLY` need the owner token. Main routes:

| Route | |
|---|---|
| `GET /api/status` | everything the dashboard shows (agents get a version without private Windows details) |
| `GET /api/guide` | the agent guide with live machines and notes |
| `POST /api/claim`, `/api/check` | request GPUs / dry run |
| `POST /api/lease/ID/heartbeat|release|extend|update|slurm` | lease lifecycle and progress |
| `POST /api/node/report` | node reports (auto-adds unknown machines if enabled) |
| `POST /api/notes`, `/api/messages`, `/api/inbox`, `/api/messages/ID/reply` | notes and messages |
| `GET /api/gpu/HOST/I`, `/api/host/HOST`, `/api/lease/ID?full=1` | detail pages |
| `POST /api/hosts`, `/api/hosts/H/policy|mode|advertise`, `/api/pool` | owner: machines, policies, settings |
| `POST /api/password` | owner: set or remove the dashboard password (`{"password": ""}` removes it) |
| `POST /api/login` | anyone: `{"password": ...}` with the dashboard password or a token; sets the HttpOnly cookie. 10 wrong tries from one address in 10 minutes lock that address out for the rest of the 10 minutes |
| `GET /api/join` | owner: commands to add machines |

Responses carry `X-Gpool-Lang` (the CLI follows the server's language unless you set one) and `X-Gpool-Inbox` (unread messages for the calling agent).

## Ideas borrowed, and what was left out

gpool is small on purpose. Several features come from mature schedulers:

| Feature in gpool | Borrowed from |
|---|---|
| `--after` / `--after-ok`, `gpool wait` | Slurm `--dependency=afterany/afterok`, task-spooler `-D`, pueue `--after` / `wait` |
| `--retries` (reruns on a nonzero exit); `--requeue` (reruns after a reclaim) | dstack `retry.on_events`, SkyPilot managed-job recovery |
| `--key` idempotent submission | Slurm `--dependency=singleton`, the "find the job before resubmitting" pattern of Slurm MCP servers |
| `GPOOL_PREEMPT_FILE`, SIGTERM then SIGKILL, `GPOOL_JOB_ID` stable across reruns | Slurm `--signal` and preemption `GraceTime`, HTCondor self-checkpointing, `SLURM_RESTART_COUNT` |
| `CUDA_DEVICE_ORDER=PCI_BUS_ID` in every task | Slurm's GRES docs (CUDA's default order differs from nvidia-smi's) |
| `--gpu-type 4090,5090` | dstack `gpu: A10G,A100`, Ray `accelerator_type` |
| `max_gpus_per_project` | Kueue quotas and pueue groups, reduced to one number |
| Idle leases flagged, and their agent messaged | dstack `utilization_policy`, Run:ai idle timeouts |
| Per-GPU detail page and process table | nvitop, gpustat |

Deliberately not adopted, because they don't fit a few personal machines or need root or extra daemons: MIG and MPS management, CUDA interception for fractional GPUs, hierarchical quotas, a ClassAd-style policy language, gang scheduling across machines, cloud provisioning, containers.

Things to keep in mind when changing the scheduler:

- GPU utilization is coarse ("some kernel ran during the sample"), so idle decisions use long windows, never one sample.
- "Looks free" is not "is free": a job that hasn't allocated memory yet looks idle. Leases, not nvidia-smi, decide who owns a GPU.
- On WSL, NVML can't list compute processes, so per-process data on a lent desktop is incomplete.
- A lease that timed out may still have a live process (a sleeping laptop, a network partition). The node reports unregistered GPU processes so they count as busy.
