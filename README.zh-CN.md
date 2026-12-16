# gpool：给你和你的编程 Agent 用的 GPU 资源池

[English](README.md)

你手上有几台 GPU 机器：一台工作站、一台游戏机，也许还有一个 Slurm 集群的账号。同时还有好几个 AI Agent（Claude Code、Codex……）在上面跑实验。没人协调的话，Agent 会互相抢卡，会跑到你正在打游戏的那张卡上，还会留下没人用的占卡。

gpool 把所有 GPU 合成一个池子。Agent 用租约申请 GPU，没卡就排队，汇报进度，并且能读到你的备注和即时消息。你在网页面板上看全局、定规则。游戏机只在你不用 GPU 时借出，你一开游戏，几秒内就收回。

![面板](docs/img/dashboard-zh.png)

- **一个 Python 文件，零依赖**：`gpool.py`（Python 3.8+，只用标准库）同时是服务器、节点守护和命令行。
- **为 Agent 设计**：Agent 读一遍就会用的命令（`gpool guide`）、明确的退出码、处处可用的 `--json`、Claude Code 技能，以及一个把你的消息送进 Agent 上下文的 hook。这个仓库本身也是让 Agent 来安装和定制的，见 [AGENTS.md](AGENTS.md)。
- **混合硬件**：普通 Linux GPU 机器、通过 WSL 接入的 Windows 游戏机（只在你不用时借出）、通过 ssh 接入的 Slurm 集群，都在同一个队列里。
- **主人说了算**：按机器设策略、调整排队顺序、Agent 必须遵守的备注、能收到回复的即时消息、"让这个任务停下"、告警。
- **好用的面板**：每张卡的实时曲线和进程表（像 nvitop）、12 小时时间线、任务进度和指标曲线（像一个小号 W&B）、24 小时统计。中英文、深浅色，手机上也能看。

## 30 秒试用（不需要 GPU）

```bash
git clone https://github.com/RefrainTC/MyComputePool && cd MyComputePool
python3 gpool.py demo --lang zh   # 然后打开 http://127.0.0.1:8650/?token=demo
```

demo 在临时目录里跑一个带示例数据的假资源池，不碰你机器上的任何东西。

## 安装

每台机器需要 Linux（或 WSL）和 Python 3.8+，机器之间要能互相访问（局域网、VPN 或 Tailscale）。不需要 sudo，也不需要 Docker。

**1. 选一台一直开着的机器当服务器**，运行：

```bash
git clone https://github.com/RefrainTC/MyComputePool && cd MyComputePool
./install.sh server --lang zh
```

它会把 `gpool` 装到 `~/.local`，以 systemd 用户服务的方式在 8642 端口启动服务器；如果这台机器有 GPU，也会把它加进池子。然后：

```bash
gpool login-link                 # 在浏览器里打开一次打印出来的链接，之后浏览器会记住登录
gpool join                       # 打印给其他机器用的安装命令，复制粘贴即可
```

**2. 加机器**：用 `gpool join` 打印的命令（面板的"添加机器"里也有）：

| 什么机器 | 在哪儿运行 | 命令（来自 `gpool join`） |
|---|---|---|
| 有 NVIDIA GPU 的 Linux 机器 | 那台机器上 | `curl -fsSL http://服务器:8642/install.sh \| bash -s -- node --server http://服务器:8642 --token AGENT_TOKEN` |
| Windows 游戏机 | 那台电脑的 WSL 里 | `... \| bash -s -- desktop --server ... --token ... --owner-token ...` |
| 笔记本 / 登录节点（只要命令行） | 那台机器上 | `... \| bash -s -- client --server ... --token ...` |
| Slurm 集群 | 服务器上 | `gpool host add cluster1 --slurm --ssh cluster1 --gpus 8 --gpu-mem 80` |

新的 GPU 节点会自己加入，启动后几秒就出现在面板上。Slurm 需要服务器能免密 `ssh <别名>` 到登录节点，见 [docs/slurm.md](docs/slurm.md)。

**3. Agent**：`install.sh` 在发现 `~/.claude` 或 `~/.codex` 的机器上会顺便装好 Agent 集成：

- Claude Code 技能（`gpu-pool`），以及 `~/.claude/CLAUDE.md` / `~/.codex/AGENTS.md` 里的一行提示，让 Agent 用 gpool；
- 一个 Claude Code hook，把你的即时消息送进正在运行的会话。

其他 Agent：告诉它们碰 GPU 之前先运行 `gpool guide`。

`gpool doctor` 检查本机的安装和连接；`./install.sh update` 更新；`./install.sh uninstall [--purge]` 卸载。

## Agent 怎么用

```bash
gpool guide                                               # 规则 + 实时机器列表 + 你的备注
gpool status                                              # 谁在用什么（--json 给程序读）
gpool run -g 1 --mem 12 -m "eval ckpt-3000" -- python eval.py     # 申请、运行、结束自动释放
gpool run -g 1 --wait -m "..." -- python x.py             # 没卡就排队
gpool run -g 1 --requeue -m "..." -- python train.py --resume auto  # 卡被收回后自动重跑
gpool run -g 1 --after L1a2b3c --key eval-3000 -- python eval.py     # 任务串联；重试不会重复启动
gpool wait L1a2b3c                                        # 阻塞等它结束，不用轮询
gpool sbatch -g 2 --cd ~/proj -m "sweep" -- job.sh        # Slurm，按你的策略选集群
gpool update --eta 2h -p "epoch 3/10" --metric loss=0.31  # 进度、预计结束、指标曲线
gpool inbox / gpool reply <id> "..."                      # 看你的消息、回复你
```

退出码固定：`3` 现在没有合适的卡（输出里逐台说明原因），`4` 连不上服务器，`5` `--key` 重复，`75` 卡被收回。完整的 Agent 说明见 [AGENT_GUIDE.zh.md](AGENT_GUIDE.zh.md)。

## 你怎么用

- **面板**：`http://服务器:8642`。点一张卡、一台机器或一个任务，进入详情页。右上角"设置"里有策略、借出规则、语言和"添加机器"。
- **备注和消息**：点任何东西旁边的对话气泡（全局、机器、卡、项目、任务、Agent）。*备注*会在 Agent 申请或查看那个资源时显示给它；*消息*会立刻推给正在用它的 Agent，Agent 可以回复。命令行：`gpool note`、`gpool tell`。
- **排队和任务**：调整或移出排队，让某个任务停下，释放租约，广播"这台机器空着"。
- **策略**：`gpool policy cluster1 max_gpus=2 yield_to=bob`、优先级、给 Windows 预留的显存、单次租约最长时间。见 [docs/configuration.md](docs/configuration.md)。
- **游戏机**：任务栏托盘图标显示是否在借出。三种模式：*我在用*（立刻收回）、*自动*（不打游戏、不跑本地大模型就借出）、*借出*。Agent 会先收到 SIGTERM，有一段宽限时间。见 [docs/desktop-lending.md](docs/desktop-lending.md)。

## 工作原理

```
                ┌──────────────── 服务器（gpool server，:8642）─────────────────┐
  网页面板 ────▶│ 租约 · 排队 · 策略 · 备注/消息 · 历史（JSON 文件）             │◀── ssh：squeue/sinfo ── Slurm 集群
  Agent（命令行）▶│                                                               │
                └────────▲───────────────────────▲──────────────────────────────┘
                         │ 每 5 秒上报            │ 上报 + Windows 活动
                  gpool node（Linux）      gpool node（游戏机的 WSL）+ 托盘
```

节点每 5 秒上报 nvidia-smi 和各进程的信息，并负责执行收回。`gpool run` 给租约发心跳、设置 `CUDA_VISIBLE_DEVICES`、转发 SIGTERM，结束时释放。状态保存在服务器的 `~/.config/gpool/pool.json`（配置）和 `~/.local/state/gpool/`（租约、事件、24 小时历史）。详见 [docs/architecture.md](docs/architecture.md)。

## 安全

有两个 token，都在服务器首次启动时生成，存在 `~/.config/gpool/server.json`：

- **主人 token**：改模式、策略和机器，发备注和消息。
- **Agent token**：申请 GPU、汇报进度。

Agent 所在的机器只拿到 Agent token。网页把 token 放在 HttpOnly、SameSite=Strict 的 cookie 里。gpool 没有 TLS，只适合可信网络（局域网、VPN、Tailscale）。**不要把 8642 端口暴露到公网。** `gpool join` 打印的命令里带着 token，只发给你自己的机器。

## 定制

所有代码都在一个可读的文件里，测试就是行为说明（`python3 -m unittest discover -s tests`）。[docs/architecture.md](docs/architecture.md#ideas-borrowed-and-what-was-left-out) 列出了哪些设计借鉴自 Slurm、HTCondor、dstack、pueue 等成熟工具，哪些是有意不做的。[AGENTS.md](AGENTS.md) 给要修改 gpool 的 Agent 准备了代码地图：策略、调度、面板、安装脚本分别在哪里，改完怎么验证。

## 许可证

MIT
