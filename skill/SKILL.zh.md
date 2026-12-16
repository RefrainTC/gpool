---
name: gpu-pool
description: Use before running ANY GPU work — training, inference, vLLM serving, evals, sweeps, benchmarks — or when choosing a machine or GPU, submitting Slurm jobs, checking who is using which GPU, waiting for a free GPU, or coordinating GPU use with other agents. All GPUs here are shared through the `gpool` pool (leases, a FIFO queue, the owner's policies and notes); never pick GPUs by hand or negotiate with other agents.
---

# gpu-pool（gpool）

这里所有的 GPU 都在资源池 gpool 里。**第一次用之前先运行 `gpool guide`**：完整规则、每台机器的实时状态和主人的备注（备注必须遵守）。

最常用：

```bash
gpool status                                             # 谁在用哪张卡、排队、告警
gpool check -g 1 --mem 20                                # 现在能去哪（不占资源）
gpool run -g 1 --mem 12 -m "用途" -- python train.py      # 本机 GPU：申请→运行→结束自动释放
gpool run -g 1 --wait -m "用途" -- bash eval.sh           # 没卡就排队（先来先得）
gpool run -g 1 --requeue -m "用途" -- python train.py --resume auto   # 被收回后自动排队重跑
gpool run -g 1 --key 名字 --after 租约 -m "用途" -- python eval.py      # 重试不重复启动；等某个租约结束再开始
gpool wait 租约                                           # 阻塞到它结束（成功则退出码 0），不要自己轮询
gpool mine                                               # 我名下的租约/排队
gpool sbatch -g 2 --cd ~/proj -m "用途" -- job.sh         # Slurm：按策略自动选集群
gpool update --eta 2h -p "epoch 3/10"                    # 汇报进度/预计结束（gpool run 的进程里自动带租约号）
gpool update --metric loss=0.31 --step 1200              # 记指标，主人在面板上看曲线
gpool alert --host 机器 "问题描述"                         # 上报资源异常
gpool inbox                                              # 主人发给我的消息；gpool reply <消息号> "…" 回复
```

要点：
- 可借出的桌面机随时可能被收回（SIGTERM → 约 20 秒后 SIGKILL，`gpool run` 退出码 75）。只放能断点续跑的任务，配 `--requeue`；不能被打断就加 `--no-preempt`。显存预算看 `$GPOOL_GPU_MEM_GB`。
- **主人的消息和备注必须照做**。消息会出现在你的会话里（hook）、gpool 命令的输出里和 `gpool run` 的任务日志里；处理后用 `gpool reply <消息号> "…"` 回一句。
- 退出码 5：带同样 `--key` 的任务已经在运行或排队，等它就好，不要再起一份。
- 申请被拒（退出码 3）后，合适的卡空出来时 gpool 会发消息提醒你。确实还需要再申请。
- `gpool mark/policy/host/config/join/note/tell/queue --top…/stop/advertise/password` 是主人的命令，除非主人明确要求（届时加 `--as-owner`），Agent 不要用。
- `export GPOOL_AGENT=<你的名字>`；每次用 `-m` 写清楚用途，`--hours` 写预计时长。
- 非交互 ssh 找不到命令时用 `~/.local/bin/gpool`。连不上服务器（退出码 4）：重试一次，再告诉你的用户；不要绕过资源池直接抢卡。
