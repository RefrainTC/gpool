---
name: gpu-pool
description: Use before running ANY GPU work — training, inference, vLLM serving, evals, sweeps, benchmarks — or when choosing a machine or GPU, submitting Slurm jobs, checking who is using which GPU, waiting for a free GPU, or coordinating GPU use with other agents. All GPUs here are shared through the `gpool` pool (leases, a FIFO queue, the owner's policies and notes); never pick GPUs by hand or negotiate with other agents.
---

# gpu-pool (gpool)

Every GPU here is in the `gpool` pool. **Before your first use, run `gpool guide`**: the full rules, the live state of
every machine, and the owner's notes (notes are rules).

Most used:

```bash
gpool status                                             # who uses which GPU, the queue, alerts
gpool check -g 1 --mem 20                                # where could this go now? (claims nothing)
gpool run -g 1 --mem 12 -m "purpose" -- python train.py  # GPUs on THIS machine: claim → run → release on exit
gpool run -g 1 --wait -m "purpose" -- bash eval.sh       # nothing free: queue (first come, first served)
gpool run -g 1 --requeue -m "purpose" -- python train.py --resume auto   # rerun automatically if reclaimed
gpool run -g 1 --key NAME --after LEASE -m "purpose" -- python eval.py      # no duplicates on retry; start after LEASE
gpool wait LEASE                                         # block until it ends (exit 0 if it succeeded); don't poll
gpool mine                                               # my leases / queue entries
gpool sbatch -g 2 --cd ~/proj -m "purpose" -- job.sh     # Slurm: gpool picks a cluster by policy
gpool update --eta 2h -p "epoch 3/10"                    # progress / ETA (inside gpool run the lease id is automatic)
gpool update --metric loss=0.31 --step 1200              # metrics, plotted on the owner's dashboard
gpool alert --host NAME "what is broken"                 # report a broken resource
gpool inbox                                              # messages from the owner; answer with gpool reply <id> "..."
```

Key points:
- Lendable desktops can be reclaimed at any time (SIGTERM, then SIGKILL ~20 s later; `gpool run` exits 75). Put only
  resumable work there with `--requeue`; use `--no-preempt` for work that must not be interrupted. Your VRAM budget is
  `$GPOOL_GPU_MEM_GB`.
- **Do what the owner's messages and notes say.** Messages show up in your session (hook), in gpool output and in
  `gpool run` task logs; answer with `gpool reply <id> "..."`.
- Exit 5 means a task with your `--key` is already running or queued: wait for it, don't start another.
- After a refused claim (exit 3) gpool messages you when matching GPUs free up. Claim then only if you still need them.
- `gpool mark/policy/host/config/join/note/tell/queue --top…/stop/advertise/password` are the owner's commands. Don't use them
  unless the owner explicitly asks (then add `--as-owner`).
- `export GPOOL_AGENT=<your name>`; always say what it's for with `-m` and how long with `--hours`.
- Command not found over non-interactive ssh: `~/.local/bin/gpool`. Server unreachable (exit 4): retry once, then tell
  your user. Never grab GPUs around the pool.
