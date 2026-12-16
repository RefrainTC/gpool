"""A training loop that survives having its GPU taken back. Standard library only, so you can run it anywhere.

    gpool run -g 1 --requeue -m "resumable demo" -- python3 examples/resumable_train.py --steps 300

What it shows (copy the parts you need into your own script):

- Checkpoints go to runs/$GPOOL_JOB_ID (or --ckpt-dir). GPOOL_JOB_ID stays the same when `--requeue` or
  `--retries` reruns the command; GPOOL_LEASE changes on every rerun.
- On SIGTERM, or when the file $GPOOL_PREEMPT_FILE appears, it saves a checkpoint and exits. gpool then reports
  exit code 75, and with --requeue it queues again and reruns the same command, which resumes from the checkpoint.
- Progress and metrics go to the dashboard with `gpool update`. A failed update never stops training.

Without gpool (no GPOOL_* variables) it just runs, so you can test it on its own.
"""
import argparse
import json
import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--steps", type=int, default=300)
ap.add_argument("--step-time", type=float, default=0.2, help="seconds per fake training step")
ap.add_argument("--ckpt-every", type=int, default=50)
ap.add_argument("--ckpt-dir", help="default: runs/$GPOOL_JOB_ID")
args = ap.parse_args()

ckpt_dir = Path(args.ckpt_dir or Path("runs") / os.environ.get("GPOOL_JOB_ID", "local"))
ckpt_dir.mkdir(parents=True, exist_ok=True)
ckpt = ckpt_dir / "checkpoint.json"
preempt_file = os.environ.get("GPOOL_PREEMPT_FILE")

stop = False


def on_sigterm(*_):
    global stop
    stop = True


signal.signal(signal.SIGTERM, on_sigterm)


def save(step, loss):
    tmp = ckpt.with_suffix(".tmp")
    tmp.write_text(json.dumps({"step": step, "loss": loss}))
    tmp.replace(ckpt)   # atomic: a kill during the write never leaves a broken checkpoint


def report(step, loss):
    if not os.environ.get("GPOOL_LEASE"):
        return
    left_h = (args.steps - step) * args.step_time / 3600
    try:
        subprocess.run(["gpool", "update", "--eta", f"{left_h:.2f}h", "-p", f"step {step}/{args.steps}",
                        "--metric", f"loss={loss:.4f}", "--step", str(step)],
                       timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


start, loss = 0, 2.5
if ckpt.exists():
    state = json.loads(ckpt.read_text())
    start, loss = state["step"], state["loss"]
    print(f"resuming from step {start} (restart #{os.environ.get('GPOOL_RESTARTS', '0')})", flush=True)

for step in range(start + 1, args.steps + 1):
    time.sleep(args.step_time)                       # stands in for one real training step
    loss = max(0.05, loss * 0.99 + random.uniform(-0.01, 0.01))
    reclaimed = stop or bool(preempt_file and os.path.exists(preempt_file))
    if reclaimed or step % args.ckpt_every == 0 or step == args.steps:
        save(step, loss)
        report(step, loss)
    if reclaimed:
        print(f"GPU is being reclaimed: saved step {step}, exiting", flush=True)
        sys.exit(75)

print(f"done: {args.steps} steps, loss {loss:.4f}", flush=True)
