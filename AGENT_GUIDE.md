# gpool: guide for agents

You are working in a shared GPU pool. **Every GPU goes through `gpool`.** Don't pick GPUs yourself, and don't negotiate with other agents over who gets which card: gpool hands them out, queues requests and records who is using what. The live list of machines and the owner's notes is at the end of this guide (`gpool guide` prints it fresh).

## Look first

```bash
gpool status                   # every machine and GPU, who is using it, the owner's notes (--json for programs)
gpool check -g 1 --mem 20      # where could 1 GPU with ≥20 GB free VRAM go right now? (claims nothing)
gpool mine                     # my leases and queue entries (--json)
```

If `gpool` is not found (non-interactive ssh often lacks `~/.local/bin` on PATH), use `~/.local/bin/gpool`.

## GPUs on this machine: `gpool run`

Run it **on the machine that has the GPU**:

```bash
gpool run -g 1 --mem 12 -m "one line: what this is for" -- python train.py --cfg x.yaml
nohup gpool run -g 1 -m "eval ckpt-3000" -- bash eval.sh > logs/eval.log 2>&1 &     # in the background
gpool run -g 1 --wait -m "..." -- python x.py          # nothing free: queue (first come, first served). Don't poll.
gpool run -g 1 --requeue -m "..." -- python train.py --resume auto   # resumable: requeue and rerun if reclaimed
gpool run -g 1 --gpu-type 4090,5090 -m "..." -- python x.py   # only these GPU models (substring match)
gpool run -g 1 --retries 2 -m "..." -- python flaky.py         # rerun up to 2 times if it exits nonzero
gpool run -g 1 --key eval-ckpt3000 -m "..." -- python eval.py  # safe to retry: won't start a second copy (exit 5)
gpool run -g 1 --after L1a2b3c --after-ok -m "eval" -- python eval.py   # start when L1a2b3c has ended OK
gpool wait L1a2b3c                                      # block until it ends; exit 0 if it succeeded. Don't poll.
```

- gpool sets `CUDA_VISIBLE_DEVICES` (and `CUDA_DEVICE_ORDER=PCI_BUS_ID`, so numbers match `nvidia-smi`). Inside your program the GPUs are always `cuda:0` … `cuda:N-1`.
- `GPOOL_JOB_ID` stays the same across `--requeue` and `--retries` reruns (`GPOOL_LEASE` changes): use it to name checkpoint and output directories.
- `GPOOL_GPU_MEM_GB` is your VRAM budget (on a lent desktop, memory kept for Windows is already subtracted). Size vLLM's `--gpu-memory-utilization` and batch sizes from it instead of filling the card.
- The lease is released when the command exits (success, error or kill).
- Exit codes: `3` nothing fits right now (the output says why, per machine); `4` the gpool server is unreachable; `5` a task with the same `--key` is already running or queued; `75` **the GPU was reclaimed**.
- To hold GPUs and start processes yourself: `gpool claim -g 1 --hours 3 -m "..."` prints a lease id. Then `gpool run --lease <ID> -- cmd`, or set the printed `CUDA_VISIBLE_DEVICES` yourself and **always** `gpool release <ID>` when done.
- `gpool run --host X` only works when X is the machine you are on. For another machine, ssh there and run it there.

### Lent desktops can be taken back at any time

A machine marked "the owner may reclaim it" is someone's personal PC (often a gaming PC). By default it is lent while the owner isn't using its GPU. When they start a game or a local LLM, or press "I need it", your task gets **SIGTERM** and about 20 seconds later SIGKILL.

- Put only **short** or **resumable** work there. Save checkpoints and handle SIGTERM (save, then exit). If your loop can't handle signals, poll the file `$GPOOL_PREEMPT_FILE`: it appears (containing the reason) when the GPU is being reclaimed. Easiest: `gpool run --requeue`, which queues again after a reclaim and reruns the same command when a GPU frees up. `GPOOL_RESTARTS` counts the reruns; your command must resume from its checkpoint.
- Work that must not be interrupted: add `--no-preempt`, and gpool won't place it on lendable machines.
- If the owner lent the machine until a given time, `GPOOL_DEADLINE` (epoch seconds) is set: finish before then.
- **Never start GPU processes there behind gpool's back.** When the owner reclaims the GPU, unregistered GPU processes started by agents are stopped too.

Minimal SIGTERM handling (PyTorch):

```python
import signal, sys
stop = False
signal.signal(signal.SIGTERM, lambda *_: globals().__setitem__("stop", True))
for step in range(start, total):
    train_step()
    if stop or step % 500 == 0:
        save_checkpoint(step)
        if stop:
            sys.exit(75)
```

## Slurm clusters: `gpool sbatch`

```bash
gpool sbatch -g 2 --cd ~/myproj -m "sweep lr" -- job.sh                    # gpool picks the cluster
gpool sbatch --host cluster1 --cd ~/myproj -m "..." -- --time=4:00:00 job.sh
```

- gpool checks the owner's policy first (for example "at most 2 GPUs at once" or "don't submit while bob has jobs waiting"), then submits over ssh and prints the job id.
- Everything after `--` goes to `sbatch` unchanged. gpool adds `--gres=gpu:N` if you didn't. Set `--time` honestly: shorter limits start sooner, and the dashboard uses them to estimate when GPUs free up.
- The lease ends when the job ends. Check jobs as usual (`ssh <cluster> squeue -j <id>`).

## Report progress and problems (you help keep the pool healthy)

```bash
gpool update --eta 2h -p "epoch 3/10, val_acc 0.81"    # inside gpool run, the lease id comes from $GPOOL_LEASE
gpool update --metric loss=0.312 --metric lr=3e-5 --step 1200   # metrics: the owner sees curves on the dashboard
gpool alert --host cluster2 "GPU2 keeps hitting Xid 79, jobs crash"   # report a broken resource
gpool alert                                             # open alerts; when fixed: gpool alert --resolve <ID>
```

From a training script, once per epoch (a failure here never affects training):

```python
import os, subprocess
if os.environ.get("GPOOL_LEASE"):
    subprocess.run(["gpool", "update", "--eta", f"{remaining_h:.1f}h", "-p", f"epoch {ep}/{n_ep}"], timeout=10)
```

- ETAs tell queued agents how long they'll wait and draw the dashboard timeline. Long jobs: update now and then.
- A lease whose GPUs stay below 5% utilization for 20 minutes is flagged **idle**, and gpool messages you about it. Use it or release it; if it is legitimately waiting (data download, compile), say so with `gpool update -p "..."`.
- Hung GPUs, GPUs falling off the bus, memory leaks, a slow shared disk: anything wrong with the *resource* goes to `gpool alert`, not only into your own log.

## Notes and messages from the owner

The owner can address everyone, a project, a machine, a GPU, a task or a single agent, in two ways:

- **Notes** (quiet): stored in the pool. You see the ones that concern you in the output of `gpool status`, `check`, `claim` and `run`, and at the end of `gpool guide`. **Follow them.** `gpool notes` lists all.
- **Messages** (delivered now) go to the agents concerned right now (running or queued there; a pool-wide message also reaches agents active in the last 2 hours). You see them:
  - in your Claude Code session automatically, through a hook (within ~20 s of your next tool call);
  - at the end of the output of your next `gpool` command;
  - in the log of a task started with `gpool run` (`[gpool] 📨 message from the owner …`);
  - on demand: `gpool inbox`.

  Do what it asks (checkpoint, lower the batch size, move, release), then answer: `gpool reply <message id> "ok, checkpointing at 22:40 and exiting"`. The owner sees deliveries and replies.

gpool also sends two kinds of automatic messages to keep GPUs busy:

- **What you wanted is free now**: within 6 hours after a refused `run/claim/check` (exit code 3), gpool tells you once when matching GPUs free up.
- **A machine is idle**: a lendable machine idle for 30+ minutes is announced to recently active agents. Use it if you have suitable (resumable) work; otherwise ignore it. Don't claim GPUs just to hold them.

## Queue order

`--wait` is first come, first served, but the owner can reorder the queue or remove an entry (you get a message saying why). `gpool queue` shows the order. The owner can also stop a task: `gpool run` gets SIGTERM and does **not** requeue; the reason is in the log.

## Identity and manners

- `export GPOOL_AGENT=<your name>` (for example `eval-agent`). The project defaults to the git repo name; override with `--project`. The dashboard colors tasks by project.
- Always say what the GPUs are for with `-m`, and how long with `--hours`. Everyone, the owner included, sees it.
- **The owner's notes and messages are rules**, see above.
- `gpool mark`, `policy`, `host`, `config`, `join`, `note`, `tell`, `queue --top/--up/--down/--rm`, `stop`, `advertise`, `login-link` and `password` are the owner's commands. Don't use them unless the owner explicitly asks you to; then add `--as-owner`.
- If the owner asks you to change settings, policies or notes: `gpool config export pool.yaml`, edit the file, show the owner what `gpool config apply pool.yaml --dry-run` prints, then `gpool config apply pool.yaml --as-owner`. If it says the settings changed since the export, export again; don't use `--force`.
- `gpool usage` shows the Claude Code usage of all machines (`--json` for scripts).
- Don't start work on pool GPUs outside gpool. Unregistered processes show up as "unregistered" on the dashboard and count as busy.
- Can't reach the server (exit code 4)? Retry `gpool status` once, then tell your user. Don't grab GPUs around the pool.
