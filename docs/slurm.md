# Slurm clusters

gpool doesn't replace Slurm. It decides **which** cluster an agent submits to, enforces your limits there, and shows the queue next to your other GPUs.

## Add a cluster

The server polls the cluster's login node over ssh, and `gpool sbatch` submits over ssh from whichever machine it runs on. So the server **and every machine where agents submit jobs** need the same ssh alias, working without a password prompt (on a login node of the cluster itself, gpool submits directly). [tips.md](tips.md#make-ssh-to-the-login-node-fast-and-quiet) has an ssh config that reuses one connection.

```bash
ssh -o BatchMode=yes cluster1 squeue | head -3     # on the server and on each submitting machine
gpool host add cluster1 --slurm --ssh cluster1 --gpus 8 --gpu-mem 80 --as-owner
gpool host set cluster1 max_gpus=4 yield_to=bob --as-owner     # optional limits
```

On a group account that several people share, tell gpool your name there and that it is shared, so their jobs don't count against your limits. Arguments the cluster always needs (a QOS, an account) can be added to every submission:

```bash
gpool host add cluster2 --slurm --ssh cluster2 --gpus 64 --gpus-per-node 8 --gpu-mem 64 --partition gpu \
    --slurm-user lab --shared-account --sbatch-args "--qos=labqos" --max-gpus 8 --as-owner
```

Each cluster is polled every 30 s with one ssh call that runs:

- the per-GPU probe (`gpu_probe`, below);
- `squeue -h [-p PARTITION] -o '%i|%u|%T|%b|%M|%l|%j|%k|%r|%S'`;
- `sinfo -h [-p PARTITION] -o '%T'`;
- load, memory and disk from `/proc` and `df`;
- `date +%z` for the cluster's time zone.

If the server *is* the login node (its hostname is in `hostnames`), the script runs locally without ssh.

## Per-GPU status (`gpu_probe`)

The default probe tries a `gpus` command, then `nvidia-smi --query-gpu=...` on the login node. On many clusters login nodes have no GPUs, so you only get job-level information (still enough to schedule). To get per-GPU utilization, point `gpu_probe` at any command that prints one GPU per line, in either format:

```
0  87%  20480/24564  65C  300W  job 1234 (alice)        # utilization, used/total MiB, temp, power, holder
0, 87, 20480, 24564, 65, 300.5, NVIDIA A100-SXM4-80GB   # nvidia-smi csv: index, util, used, total, temp, power, name
```

For example, on a single-node cluster where the login node is the compute node, the nvidia-smi default just works.

## How submission works

`gpool sbatch [--host X] [-g N] [--cd DIR] -m "..." -- [sbatch args] job.sh`:

1. picks a cluster with `Pool.candidates`. It skips clusters that are down or drained, that have too few GPUs per node or too little VRAM, that exceed `max_hours`, that are yielding to `yield_to` users, or that would exceed your `max_gpus`. It prefers clusters where the job starts now, then the lower `priority`;
2. creates a lease, then runs `sbatch --parsable --gres=gpu:N [--partition=P] ARGS` over ssh from the machine where you ran `gpool sbatch`;
3. records the job id. The lease follows the job (pending → running → done) and ends when the job leaves the queue.

Agents can also `gpool claim --kind slurm` first and `gpool sbatch --lease ID` later.
