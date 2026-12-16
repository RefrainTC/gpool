<div align="center">

<img src="docs/img/logo.svg" width="96" alt="gpool logo">

# gpool

**给你和你的编程 Agent 用的 GPU 资源池**

把工作站、游戏机和 Slurm 集群账号放进同一个队列。<br>
Agent 用一套读一遍就会的命令申请 GPU，你在网页面板上看全局、定规则。

[![CI](https://github.com/RefrainTC/MyComputePool/actions/workflows/ci.yml/badge.svg)](https://github.com/RefrainTC/MyComputePool/actions/workflows/ci.yml)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-3776ab?logo=python&logoColor=white)](#安装)
[![零依赖](https://img.shields.io/badge/dependencies-none-2ea44f)](gpool.py)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Agents: Claude Code and Codex](https://img.shields.io/badge/agents-Claude%20Code%20%C2%B7%20Codex-d97757)](AGENT_GUIDE.zh.md)

[试用](#不需要-gpu-也能试) · [安装](#安装) · [Agent 说明](AGENT_GUIDE.zh.md) · [文档](#文档) · [更新记录](CHANGELOG.md) · [English](README.md)

</div>

<br>

![gpool 面板：借给 Agent 的游戏机、工作站的两张卡和两个 Slurm 集群](docs/img/dashboard-zh.png)

## 为什么做这个

你手上有几台 GPU 机器：一台工作站、一台游戏机，也许还有一两个 Slurm 集群的账号。同时还有好几个 AI Agent（Claude Code、Codex、你自己写的脚本）在上面跑实验。没人协调的话，Agent 会互相抢卡，会把任务跑到你正在打游戏的那张卡上，还会占着卡不用。每来一个新 Agent，你都得重新给它讲一遍有哪些机器、能怎么用。

gpool 让每张卡同一时间只有一个主人。Agent 申请 GPU，拿到租约；没有合适的卡就排队；跑的时候汇报进度，也能读到你的备注和消息。你在一个页面上看到所有东西，策略由你定。游戏机只在你不用 GPU 时借出去，你一开游戏，几秒内就收回。

它每天都在一个 11 张卡的混合资源池上用着（两台工作站加两个 Slurm 集群），同时有好几个 Agent 在干活。

## 功能

**给 Agent**

- `gpool guide` 打印规则、实时的机器列表和你的备注，读一遍就能上手。
- `gpool run -g 1 -- python train.py` 申请卡、设置 `CUDA_VISIBLE_DEVICES`、发心跳、转发信号，命令结束自动释放。
- `--wait` 排队，`--after` 串联任务，`gpool wait` 阻塞等待，`--retries` 失败重跑。加了 `--key` 的命令重试时，只要前一份还在运行或排队，就不会再起一份。
- 退出码固定；`status`、`check`、`claim`、`mine`、`wait`、`inbox` 都支持 `--json`，脚本和 Agent 能直接根据结果行动。
- Claude Code 技能和 hook：你的消息会出现在正在运行的会话里，Agent 用 `gpool reply` 回复。

**给你**

- 网页面板：每张卡的实时曲线和进程表、过去和预计的时间线、任务进度和指标曲线、24 小时统计。深浅色、中英文，手机上也能看。
- 通过 WSL 借出 Windows 游戏机，托盘图标显示状态。"自动"模式下，只要你没在打游戏或跑本地大模型就借出，看视频不算。
- 通过 ssh 接入 Slurm 集群。gpool 先检查你的策略（比如"最多 2 张卡"或"bob 有作业排队时不要提交"），再执行 `sbatch`。
- Agent 必须遵守的备注、能收到回复的即时消息、调整排队顺序、"让这个任务停下"、告警、按项目限制卡数。

**刻意做得很小**

- 一个 Python 文件，只用标准库，Python 3.8+。不需要 root、Docker 或数据库。
- 状态就是几个 JSON 文件。重启服务器不影响正在跑的任务。

## 不需要 GPU 也能试

```bash
git clone https://github.com/RefrainTC/MyComputePool && cd MyComputePool
python3 gpool.py demo --lang zh    # 然后打开 http://127.0.0.1:8650/?token=demo
```

demo 在临时目录里跑一个虚构的资源池，不碰你机器上的任何东西。

## 安装

每台机器需要 Linux（或 WSL2）和 Python 3.8+，机器之间要能互相访问（局域网、VPN 或 Tailscale）。

**1. 选一台一直开着的机器当服务器**，它不需要有 GPU。

```bash
git clone https://github.com/RefrainTC/MyComputePool && cd MyComputePool
./install.sh server --lang zh
gpool login-link                 # 在浏览器里打开一次打印出来的链接，之后浏览器会记住登录
gpool join                       # 打印给各类机器用的安装命令
```

它会把 `gpool` 装到 `~/.local`，以 systemd 用户服务的方式在 8642 端口启动服务器；如果这台机器有 GPU，也会把它加进池子。

**2. 加机器**：用 `gpool join` 打印的命令，面板的"添加机器"里也有。

| 什么机器 | 在哪儿运行 | 命令 |
|---|---|---|
| 有 NVIDIA GPU 的 Linux 机器 | 那台机器上 | `curl -fsSL http://服务器:8642/install.sh \| bash -s -- node --server http://服务器:8642 --token AGENT_TOKEN` |
| Windows 游戏机 | 那台电脑的 WSL 里 | `... \| bash -s -- desktop --server ... --token ... --owner-token ...` |
| 笔记本或登录节点（只要命令行） | 那台机器上 | `... \| bash -s -- client --server ... --token ...` |
| Slurm 集群 | 服务器上 | `gpool host add cluster1 --slurm --ssh cluster1 --gpus 8 --gpu-mem 80` |

GPU 节点会自己加入，启动后几秒就出现在面板上。Slurm 需要服务器能免密 `ssh` 到登录节点，见 [docs/slurm.md](docs/slurm.md)。

**3. Agent**：`install.sh` 在发现 `~/.claude` 或 `~/.codex` 的机器上会装好 Claude Code 技能、`CLAUDE.md` / `AGENTS.md` 里的一行提示，以及消息 hook。其他 Agent：告诉它碰 GPU 之前先运行 `gpool guide`。

`gpool doctor` 检查一台机器的安装；`./install.sh update` 更新，`./install.sh uninstall` 卸载。

> [!TIP]
> 不想自己动手的话，把这个仓库交给你的编程 Agent，说一句"帮我在我的机器上装好 gpool"。[AGENTS.md](AGENTS.md) 告诉它该问你什么、运行什么、怎么验证。

## 怎么用

**Agent** 常用的就这几条：

```bash
gpool status                                                # 谁在用什么（--json 给程序读）
gpool run -g 1 --mem 12 -m "eval ckpt-3000" -- python eval.py   # 申请、运行、结束自动释放
gpool run -g 1 --wait --requeue -m "train" -- python train.py   # 排队；被收回后从 checkpoint 自动重跑
gpool run -g 1 --after L1a2b3c --key eval-3000 -- python eval.py  # 等另一个任务结束再开始；不会重复启动
gpool wait L1a2b3c                                          # 阻塞等它结束，不用轮询
gpool sbatch -g 2 --cd ~/proj -m "sweep" -- job.sh          # Slurm，按你的策略选集群
gpool update --eta 2h -p "epoch 3/10" --metric loss=0.31    # 进度、预计结束时间、指标曲线
gpool inbox / gpool reply <id> "..."                        # 看你的消息、回复你
```

退出码：`3` 现在没有合适的卡（输出里逐台说明原因），`4` 连不上服务器，`5` 带同样 `--key` 的任务已在运行，`75` 卡被收回。[examples/](examples) 里有一个被收回后能续跑的训练循环，和一个先训练再评测的脚本。完整的 Agent 说明见 [AGENT_GUIDE.zh.md](AGENT_GUIDE.zh.md)。

**你**主要用面板 `http://服务器:8642`：

- 点一张卡、一台机器或一个任务，进入详情页。右上角"设置"里有策略、借出规则、语言和"添加机器"。
- 任何东西（全局、机器、卡、项目、任务、Agent）旁边都有对话气泡，用来写备注或发消息。备注在 Agent 申请或查看那个资源时显示给它；消息会立刻推给正在用它的 Agent，Agent 可以回复。
- 命令行：`gpool policy cluster2 max_gpus=2 yield_to=bob`、`gpool note`、`gpool tell`、`gpool queue`、`gpool stop`。见 [docs/configuration.md](docs/configuration.md)。

## 截图

<table>
  <tr>
    <td width="50%"><img src="docs/img/gpu-detail.png" alt="单张卡的详情页"><br><sub>单张卡：实时和 1/6/24 小时曲线、频率、功耗、进程</sub></td>
    <td width="50%"><img src="docs/img/task-detail.png" alt="任务详情页"><br><sub>单个任务：进度记录、指标曲线、运行期间的 GPU</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/img/host-detail.png" alt="机器详情页"><br><sub>单台机器：CPU、内存、磁盘、每张卡</sub></td>
    <td width="50%" align="center"><img src="docs/img/mobile.png" width="230" alt="手机上的面板"><br><sub>手机上</sub></td>
  </tr>
</table>

## 工作原理

```mermaid
flowchart LR
  subgraph you [你]
    dash[网页面板]
    tray[游戏机上的托盘图标]
  end
  subgraph agents [Agent]
    cc[Claude Code]
    other[Codex、脚本]
  end
  server[("gpool 服务器<br>租约 · 排队 · 策略<br>备注 · 历史")]
  n1["gpool node<br>Linux GPU 机器"]
  n2["gpool node<br>游戏机的 WSL"]
  slurm[Slurm 集群]
  dash --> server
  tray --> server
  cc -- "命令行和 hook" --> server
  other -- 命令行 --> server
  n1 -- "每 5 秒上报 nvidia-smi" --> server
  n2 -- "GPU + Windows 活动" --> server
  server -- "ssh：squeue、sinfo、sbatch" --> slurm
```

服务器把租约、排队和策略存在 JSON 文件里。每个节点每 5 秒上报一次 `nvidia-smi` 和各进程的信息，并负责执行收回。`gpool run` 给租约发心跳，卡被收回时把 SIGTERM 转给任务。详见 [docs/architecture.md](docs/architecture.md)。

## 和其他工具比

| | gpool | nvitop、gpustat | task-spooler、pueue | Slurm |
|---|---|---|---|---|
| 范围 | 几台机器加集群 | 一台机器 | 一台机器 | 一个集群 |
| 谁在用哪张卡 | 有，所有机器 | 有 | 没有 | 有 |
| 排队 | 有，跨机器 | 没有 | 有 | 有 |
| 只在你不用时借出游戏机 | 有 | 没有 | 没有 | 没有 |
| 为编程 Agent 设计（说明、hook、消息） | 是 | 否 | 否 | 否 |
| 安装 | 一个 Python 文件，不要 root | pip | 一个软件包 | 要 root，每个节点一个守护进程 |
| 强制隔离 | 不，靠大家配合 | 否 | 否 | 是，cgroups |

gpool 不替代 Slurm：它替你往集群提交作业，并把集群和你自己的机器放进同一个队列。有几处设计借鉴了这些工具，[docs/architecture.md](docs/architecture.md#ideas-borrowed-and-what-was-left-out) 列出了借鉴了什么、哪些是有意不做的。

## 常见问题

<details>
<summary><b>一定要有 Slurm 或游戏机吗？</b></summary>

不用，怎么组合都行。最简单的情况是一台工作站给几个 Agent 共用：在它上面运行 `./install.sh server` 就好了。
</details>

<details>
<summary><b>怎么防止 Agent 不打招呼就用卡？</b></summary>

没有硬性限制，gpool 靠的是配合：Agent 被告知要通过 gpool（说明、技能、`CLAUDE.md` 里的一行），它们也会照做。不是 gpool 启动的 GPU 进程会在面板上显示为"未登记占用"，那张卡算作忙。在借出的游戏机上，你收回 GPU 时，Agent 启动却没登记的进程会被一并停掉。
</details>

<details>
<summary><b>服务器挂了会怎样？</b></summary>

正在跑的任务继续跑，新的申请会失败（退出码 4）。租约、排队和历史都在 JSON 文件里，重启后接着用。
</details>

<details>
<summary><b>支持 AMD 或苹果的 GPU 吗？没有 WSL 的 Windows 呢？</b></summary>

暂时不支持。节点读的是 `nvidia-smi`，游戏机节点跑在 WSL2 里。节点部分的代码很短（`gpool.py` 里的 `query_gpus`），想加别的后端可以从那里改。
</details>

<details>
<summary><b>能管多少台机器？</b></summary>

它是给几台机器设计的：一个服务器进程，状态存在 JSON 文件里，每个节点每 5 秒发一个小的 HTTP 请求。每天在 11 张卡上用着，几十张应该没问题。上百张的话，请用正经的调度系统。
</details>

<details>
<summary><b>能放到公网上吗？</b></summary>

不能，它没有 TLS。请用局域网、VPN 或 Tailscale，见[安全](#安全)。
</details>

## 安全

有两个 token，都在服务器首次启动时生成，存在 `~/.config/gpool/server.json`。主人 token 能改模式、策略和机器，能发备注和消息；Agent token 只能申请 GPU、汇报进度，Agent 所在的机器只拿到这一个。网页把 token 放在 HttpOnly、SameSite=Strict 的 cookie 里。

gpool 没有 TLS，只适合可信网络，不要把 8642 端口暴露到公网。`gpool join` 打印的命令里带着 token，只发给你自己的机器。报告安全问题见 [SECURITY.md](SECURITY.md)。

## 文档

- [AGENT_GUIDE.zh.md](AGENT_GUIDE.zh.md)：给使用资源池的 Agent（就是 `gpool guide` 打印的内容）
- [AGENTS.md](AGENTS.md)：给要安装或修改 gpool 的 Agent，含代码地图
- [docs/configuration.md](docs/configuration.md)：资源池设置、机器策略、借出规则
- [docs/desktop-lending.md](docs/desktop-lending.md)：游戏机怎么判断你在用它
- [docs/slurm.md](docs/slurm.md)：接入集群、轮询什么、策略
- [docs/architecture.md](docs/architecture.md)：租约、调度、持久化、HTTP API、借鉴的工具
- [examples/](examples)：能续跑的训练循环、先训练再评测的脚本

（`docs/` 下的文档目前只有英文。）

## 参与贡献

欢迎提 issue 和 PR。所有代码都在一个可读的文件里，测试就是行为说明：`python3 -m unittest discover -s tests`。[CONTRIBUTING.md](CONTRIBUTING.md) 写了几条基本规矩（只用标准库、兼容 Python 3.8、每条文字都要中英双语）。如果是 Agent 来改，先让它读 [AGENTS.md](AGENTS.md)。

## 许可证

[MIT](LICENSE)
