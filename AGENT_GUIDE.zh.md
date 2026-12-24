# gpool：Agent 使用说明

你在一个共享的 GPU 资源池里工作。**所有 GPU 都通过 `gpool` 申请和登记**。不要自己挑卡，也不要和别的 Agent 商量分卡：gpool 负责分配、排队和记录谁在用。本说明末尾有实时的机器列表和主人的备注（`gpool guide` 每次都会重新生成）。

## 先看一眼

```bash
gpool status                   # 每台机器、每张卡、谁在用、主人的备注（--json 给程序读）
gpool check -g 1 --mem 20      # 只查询：现在 1 张 ≥20GB 空闲显存的卡能去哪儿（不占资源）
gpool mine                     # 我名下的租约和排队（--json）
```

找不到 `gpool` 命令时用 `~/.local/bin/gpool`（非交互 ssh 的 PATH 里常常没有 ~/.local/bin）。

## 本机的 GPU：`gpool run`

在**有这块 GPU 的那台机器上**执行：

```bash
gpool run -g 1 --mem 12 -m "一句话说明用途" -- python train.py --cfg x.yaml
nohup gpool run -g 1 -m "eval ckpt-3000" -- bash eval.sh > logs/eval.log 2>&1 &   # 后台跑
gpool run -g 1 --wait -m "..." -- python x.py       # 没卡就排队（先来先得），不要自己轮询抢卡
gpool run -g 1 --requeue -m "..." -- python train.py --resume auto   # 可续跑任务：被收回后自动排队、重跑
gpool run -g 1 --gpu-type 4090,5090 -m "..." -- python x.py   # 只要这些型号（子串匹配）
gpool run -g 1 --retries 2 -m "..." -- python flaky.py         # 非零退出时最多重跑 2 次
gpool run -g 1 --key eval-ckpt3000 -m "..." -- python eval.py  # 重试安全：不会启动第二份（退出码 5）
gpool run -g 1 --after L1a2b3c --after-ok -m "eval" -- python eval.py   # 等 L1a2b3c 成功结束后再开始
gpool wait L1a2b3c                                      # 阻塞到它结束，成功则退出码 0。不要自己轮询
```

- gpool 会设置 `CUDA_VISIBLE_DEVICES`（以及 `CUDA_DEVICE_ORDER=PCI_BUS_ID`，编号和 `nvidia-smi` 一致），程序里一律用 `cuda:0` … `cuda:N-1`。
- `GPOOL_JOB_ID` 在 `--requeue`、`--retries` 重跑之间保持不变（`GPOOL_LEASE` 会变），用它给 checkpoint 和输出目录命名。
- `GPOOL_GPU_MEM_GB`：这次分到的显存预算（借出的桌面机上已扣掉给 Windows 留的部分）。vLLM 的 `--gpu-memory-utilization`、batch size 按它来定，别把卡吃满。
- 命令结束（正常、报错、被 kill）时租约自动释放。
- 退出码：`3` 现在没有合适的卡（输出里有每台机器的原因）；`4` 连不上 gpool server；`5` 带同样 `--key` 的任务已在运行或排队；`75` **卡被主人收回**。
- 只想占卡、自己启动进程：`gpool claim -g 1 --hours 3 -m "..."` 打印租约号，再用 `gpool run --lease <ID> -- 命令`，或自己设置打印出来的 `CUDA_VISIBLE_DEVICES`；用完**必须** `gpool release <ID>`。
- `gpool run --host X` 只在你就在 X 上时有效。要用另一台机器，先 ssh 过去再运行。

### 借出的桌面机随时可能被收回

标着"可被主人收回"的机器是别人的个人电脑（常常是游戏机）。默认在主人不用 GPU 时借出；主人开游戏、跑本地大模型或点"我要用"时收回：任务先收到 **SIGTERM**，约 20 秒后 SIGKILL。

- 只放**短的**或**能断点续跑**的任务。定期存 checkpoint，处理 SIGTERM（存盘后退出）。训练循环不方便处理信号的话，可以轮询文件 `$GPOOL_PREEMPT_FILE`：卡要被收回时它会出现（内容是原因）。最省事：`gpool run --requeue`，被收回后自动重新排队，卡空出来再跑同一条命令；`GPOOL_RESTARTS` 是重跑次数，命令要能从 checkpoint 续上。
- 不能被打断的任务加 `--no-preempt`，gpool 就不会把它放到可借出的机器上。
- 主人"借出到某个时间"时，环境变量里有 `GPOOL_DEADLINE`（epoch 秒），请在这之前收尾。
- **不要绕过 gpool 在那里起 GPU 进程**：收回时，由 Agent 启动却没登记的 GPU 进程会被一并停掉。

处理 SIGTERM 的最小写法（PyTorch）：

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

## Slurm 集群：`gpool sbatch`

```bash
gpool sbatch -g 2 --cd ~/myproj -m "sweep lr" -- job.sh                    # gpool 自动选集群
gpool sbatch --host cluster1 --cd ~/myproj -m "..." -- --time=4:00:00 job.sh
```

- gpool 先检查主人的策略（比如"最多同时 2 卡"、"bob 有作业排队时不提交"），再通过 ssh 提交，并打印 job id。
- `--` 之后的内容原样交给 `sbatch`。没写 `--gres=gpu:N` 的话 gpool 会补上。`--time` 写准：时限越短越容易排上，面板也用它估计什么时候有卡空出来。
- 作业结束后租约自动结束；查看作业照旧用 `ssh <集群> squeue -j <id>`。

## 汇报进度、上报异常（你也在帮忙维护这个池子）

```bash
gpool update --eta 2h -p "epoch 3/10, val_acc 0.81"   # 在 gpool run 启动的进程里不用写租约号（自动用 $GPOOL_LEASE）
gpool update --metric loss=0.312 --metric lr=3e-5 --step 1200   # 指标：主人在面板上看曲线
gpool alert --host cluster2 "GPU2 反复 Xid 79，作业全挂"   # 发现机器/卡有问题就上报
gpool alert                                             # 看未处理的告警；处理完：gpool alert --resolve <ID>
```

训练脚本里每个 epoch 汇报一次（失败不影响训练）：

```python
import os, subprocess
if os.environ.get("GPOOL_LEASE"):
    subprocess.run(["gpool", "update", "--eta", f"{remaining_h:.1f}h", "-p", f"epoch {ep}/{n_ep}"], timeout=10)
```

- 预计结束时间用来估算排队的人要等多久，也画在面板的时间线上。长任务隔一段时间更新一次。
- 租了卡但 20 分钟以上 GPU 利用率 <5% 的租约会被标成**占着不用**，gpool 也会发消息提醒你。要么开始用，要么释放；确实在等别的东西（下载数据、编译）的话，用 `gpool update -p "..."` 说明一下。
- 卡死、掉卡、显存泄漏、共享盘慢到影响训练等**资源层面**的问题都用 `gpool alert` 报，不要只写在自己的日志里。

## 主人的备注和消息

主人可以对"全局 / 某个项目 / 某台机器 / 某张卡 / 某个任务 / 某个 Agent"说话，分两种：

- **备注**（不打扰）：保存在资源池里。和你相关的会出现在 `gpool status`、`check`、`claim`、`run` 的输出和 `gpool guide` 末尾。**必须遵守。** `gpool notes` 列出全部。
- **消息**（立刻送达）：发给现在相关的 Agent（在那里跑任务或排队的；全局消息还包括最近 2 小时在工作的）。你会在这些地方看到：
  - Claude Code 会话里自动出现（hook，下次调用工具后约 20 秒内）；
  - 你下一次运行任何 `gpool` 命令时，输出末尾；
  - `gpool run` 启动的任务日志里（`[gpool] 📨 主人的消息…`）；
  - 主动查：`gpool inbox`。

  照做（存 checkpoint、降 batch、换机器、释放卡），然后回一句：`gpool reply <消息号> "收到，22:40 存完 checkpoint 后退出"`。主人能看到送达和回复。

资源池还会自动发两类消息，提高利用率：

- **你要的卡空出来了**：`run/claim/check` 被拒（退出码 3）后 6 小时内，一旦有合适的卡空出，gpool 会提醒你一次。
- **某台机器空着**：可借出的机器空了 30 分钟以上，会告诉最近在工作的 Agent。手上有合适（可续跑）的任务就去用，没有就忽略。不要为了占卡而申请。

## 排队顺序

`--wait` 默认先来先得，但主人可以调整顺序、把某个排队者移出队列（会发消息告诉你原因）。`gpool queue` 看当前顺序。主人还可以让某个任务停下：`gpool run` 收到 SIGTERM，**不会**自动重排，日志里有原因。

## 身份和礼仪

- 设好 `export GPOOL_AGENT=<你的名字>`（比如 `eval-agent`）。项目名默认取 git 仓库名，也可用 `--project`。面板按项目上色。
- 每次都用 `-m` 写清楚用途，`--hours` 写预计时长。所有人（包括主人）都看得到。
- **主人的备注和消息就是规则**（见上）。
- `gpool mark`、`policy`、`host`、`config`、`join`、`note`、`tell`、`queue --top/--up/--down/--rm`、`stop`、`advertise`、`login-link`、`password` 是主人的命令。除非主人明确要求，Agent 不要用；要用时加 `--as-owner`。
- 主人让你改设置、策略或备注时：`gpool config export pool.yaml`，改文件，把 `gpool config apply pool.yaml --dry-run` 的输出给主人看，再运行 `gpool config apply pool.yaml --as-owner`。如果提示导出之后设置又被改过，就重新导出，不要用 `--force`。
- `gpool usage` 查看所有机器的 Claude Code 用量（脚本用 `--json`）。
- 不要绕过 gpool 在池里的卡上起任务。没登记的进程在面板上标成"未登记"，并且算作占用。
- 连不上服务器（退出码 4）：重试一次 `gpool status`，还不行就告诉你的用户，不要绕过资源池直接抢卡。
