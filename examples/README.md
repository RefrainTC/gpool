# Examples

| File | What it shows |
|---|---|
| [resumable_train.py](resumable_train.py) | A training loop that saves a checkpoint and exits when its GPU is taken back, and resumes when `gpool run --requeue` starts it again. Standard library only; it runs without a GPU. |
| [train_then_eval.sh](train_then_eval.sh) | Two queued tasks in a row: train, then evaluate if training succeeded. `--key` makes the script safe to run twice. |
| [pool.json](pool.json) | A pool configuration with a workstation, a lendable gaming PC and a Slurm cluster. The server writes this file for you; it's here as a reference for [docs/configuration.md](../docs/configuration.md). |

Try the training loop under gpool, then take the GPU back from the dashboard (or `gpool mark desktop owner`) while it runs:

```bash
gpool run -g 1 --requeue -m "resumable demo" -- python3 examples/resumable_train.py --steps 300
```
