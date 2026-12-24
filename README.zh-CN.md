<div align="center">

<img src="docs/img/logo.svg" width="96" alt="gpool logo">

# gpool

**给你和你的编程 Agent 用的 GPU 资源池**

把工作站、游戏机和 Slurm 集群账号放进同一个队列。<br>
Agent 用一套读一遍就会的命令申请 GPU，你在网页面板上看全局、定规则。

[![CI](https://github.com/RefrainTC/gpool/actions/workflows/ci.yml/badge.svg)](https://github.com/RefrainTC/gpool/actions/workflows/ci.yml)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-3776ab?logo=python&logoColor=white)](#安装)
[![零依赖](https://img.shields.io/badge/dependencies-none-2ea44f)](gpool.py)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Agents: Claude Code and Codex](https://img.shields.io/badge/agents-Claude%20Code%20%C2%B7%20Codex-d97757)](AGENT_GUIDE.zh.md)

[试用](#不需要-gpu-也能试) · [安装](#安装) · [小贴士](#小贴士) · [Agent 说明](AGENT_GUIDE.zh.md) · [文档](#文档) · [更新记录](CHANGELOG.md) · [English](README.md)

</div>

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/dashboard-zh-dark.png">
  <img alt="gpool 面板：给 Agent 的备注、借给一个任务的游戏机、资源池统计，以及工作站和游戏机的实时 GPU 曲线" src="docs/img/dashboard-zh.png">
</picture>
<p align="center"><sub>主人没在用游戏机，所以它借出去了。工作站有一张卡上跑着不是 gpool 启动的进程，这张卡按"忙"算。</sub></p>

## 为什么做这个

你手上有几台 GPU 机器：一台工作站、一台游戏机，也许还有一两个 Slurm 集群的账号。好几个 Agent（Claude Code、Codex、你自己写的脚本）在上面跑实验。没人协调的话，它们会互相抢卡，把任务跑到你正在打游戏的那张卡上，占着卡不用；每来一个新 Agent，你还得重新讲一遍有哪些机器、怎么用。

gpool 让每张卡同一时间只有一个主人。Agent 申请 GPU，没有合适的卡就排队，跑的时候汇报进度，并遵守你的备注。你在一个页面上看到所有东西。它每天都在一台工作站、一台游戏机和两个 Slurm 集群（共 11 张卡）上用着，同时有好几个 Agent 在干活。

<table>
<tr>
<td width="50%" valign="top">

**什么卡都能放进一个队列**<br>
工作站、游戏机、Slurm 账号都行。只有一台机器、几个 Agent 共用，也值得装。

</td>
<td width="50%" valign="top">

**游戏机闲时借出，几秒收回**<br>
你不在的时候 Agent 用它。你一开游戏或本地大模型，卡就收回来；能续跑的任务之后会自己接着跑。

</td>
</tr>
<tr>
<td valign="top">

**为编程 Agent 设计**<br>
`gpool guide` 让 Agent 读一遍就会用。你的消息会直接出现在正在运行的 Claude Code 会话里，Agent 也能回复。

</td>
<td valign="top">

**一个页面看全局，手机也行**<br>
每张卡的实时曲线、过去和预计的时间线、带进度和预计完成时间的任务、24 小时统计。

</td>
</tr>
<tr>
<td valign="top">

**在共享集群上守规矩**<br>
"最多 2 张卡""bob 有作业排队时不提交"这类规则，每次 `sbatch` 前都会检查。

</td>
<td valign="top">

**一个文件，不用操心**<br>
Python 3.8+ 标准库。不需要 root、Docker 或数据库。重启服务器不影响正在跑的任务。

</td>
</tr>
</table>

### Agent 看到的是什么样

<img src="docs/img/terminal-zh.png" alt="Agent 运行 gpool check：cluster1 有空卡，其他机器各自说明为什么不行，后面附上主人的备注；接着 gpool run --wait 把任务排进队列，并给出预计等待时间">

每个"不行"都有理由，每次回答都附上主人的备注，排队的任务也会告诉你大概还要等多久。

## 不需要 GPU 也能试

```bash
git clone https://github.com/RefrainTC/gpool && cd gpool
python3 gpool.py demo --lang zh    # 然后打开 http://127.0.0.1:8650/?token=demo
```

演示用的是一个虚构的资源池，数据放在临时目录里，不会动你机器上的任何东西。

## 面板一览

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/timeline-zh-dark.png">
  <img alt="过去 12 小时每张卡的时间线，“现在”之后半透明的部分是预计的占用" src="docs/img/timeline-zh.png">
</picture>
<p align="center"><sub><b>时间线。</b>谁在什么时候用了哪张卡；"现在"之后是正在跑和排队的任务预计什么时候结束。</sub></p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/tasks-zh-dark.png">
  <img alt="带进度和预计完成时间的任务、排队，以及备注与消息卡片里 Agent 的回复" src="docs/img/tasks-zh.png">
</picture>
<p align="center"><sub><b>任务、排队、备注和消息。</b>调整排队顺序，让任务停下，留下 Agent 必须遵守的备注，发消息并查看回复。</sub></p>

<table>
<tr>
<td width="33%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/gpu-detail-zh-dark.png"><img alt="GPU 详情页" src="docs/img/gpu-detail-zh.png"></picture><br><sub><b>一张卡：</b>实时和 1/6/24 小时曲线、频率、功耗、进程</sub></td>
<td width="33%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/task-detail-zh-dark.png"><img alt="任务详情页" src="docs/img/task-detail-zh.png"></picture><br><sub><b>一个任务：</b>进度日志、指标曲线、运行期间的 GPU</sub></td>
<td width="33%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/img/host-detail-zh-dark.png"><img alt="机器详情页" src="docs/img/host-detail-zh.png"></picture><br><sub><b>一台机器：</b>CPU、内存、磁盘、每张卡</sub></td>
</tr>
</table>

<table>
<tr>
<td width="240" align="center"><img src="docs/img/mobile-zh.png" width="200" alt="手机上的面板"></td>
<td valign="middle">

**手机上也能看**

- 每张卡在干什么，任务跑完了还是失败了
- 把游戏机收回来，或者借出到明早
- 给 Agent 留备注、发消息

用你设置的密码登录（[怎么设](#3-在手机和其他浏览器上登录)）。装了 Tailscale，在哪儿都能打开。

</td>
</tr>
</table>

<details>
<summary><b>更多：Slurm 集群、过去 24 小时</b></summary>
<br>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/clusters-zh-dark.png">
  <img alt="两个 Slurm 集群：每张卡的占用、其他用户的作业和主人设的限制" src="docs/img/clusters-zh.png">
</picture>
<p align="center"><sub>Slurm 集群和你自己的机器放在一起看，附带你的限制和其他用户的作业。</sub></p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/stats-zh-dark.png">
  <img alt="过去 24 小时：占用率、空闲卡时、能耗、按机器和项目的用量、Agent 动态" src="docs/img/stats-zh.png">
</picture>
<p align="center"><sub>过去 24 小时：占用率、空闲卡时、能耗、按机器和按项目的用量，以及每个 Agent 做了什么。</sub></p>
</details>

### 所有机器的 Claude Code 用量

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/usage-zh-dark.png">
  <img alt="三台机器的 Claude Code 用量：费用、token、按天堆叠的柱状图，以及按机器和按模型的表格" src="docs/img/usage-zh.png">
</picture>

ccusage 一次只能看一台机器。运行 `gpool config usage_minutes=60` 后，每个节点会上报自己的数字，合计和单台都能看。[详细说明](docs/configuration.md#claude-code-usage-gpool-usage)。

## 安装

每台机器需要 Linux（或 WSL2）和 Python 3.8+，并且能通过网络连到服务器。

> [!TIP]
> **不想手动装？** 把这个仓库交给你的编程 Agent，说一句"帮我在我的机器上装好 gpool"。[AGENTS.md](AGENTS.md) 会告诉它该问你什么、该运行什么、怎么检查结果。

### 1. 服务器

挑一台一直开着的机器，不需要有 GPU。

```bash
git clone https://github.com/RefrainTC/gpool && cd gpool
./install.sh server --lang zh
gpool login-link                 # 在浏览器里打开它打印的链接，之后浏览器会记住登录
```

这会把 `gpool` 装到 `~/.local`，以 systemd 用户服务的形式在 8642 端口启动服务器；如果这台机器有 GPU，也会把它们加进来。

**只有一台机器？那就装完了。** 这台机器上的 Agent 现在就能用。

### 2. 加更多机器

在服务器上运行 `gpool join`，或者在面板上打开 设置 → 添加机器。它会给出每类机器的安装命令，token 已经填好，例如：

```bash
curl -fsSL http://SERVER:8642/install.sh | bash -s -- node --server http://SERVER:8642 --token "$AGENT_TOKEN"
```

| 机器 | 角色 | 作用 |
|---|---|---|
| 带 NVIDIA GPU 的 Linux 机器 | `node` | 每 5 秒上报 GPU 状态，执行收回。启动后自己出现在面板上。 |
| Windows 游戏机 | `desktop`，在 WSL 里运行 | 同上，另有托盘图标和桌面快捷方式。只在你不用 GPU 时借出。 |
| 没有 GPU 的笔记本或登录节点 | `client` | 只装命令行，给你和你的 Agent 用。 |
| Slurm 集群 | 在服务器上运行 `gpool host add cluster1 --slurm --ssh cluster1 --gpus 8` | 每 30 秒通过 ssh 查询一次。Agent 用 `gpool sbatch` 提交。见 [docs/slurm.md](docs/slurm.md)。 |

> [!TIP]
> **机器不在一个地方？** 比如工作站在实验室，游戏机在家。在每台机器上装 [Tailscale](https://tailscale.com)，用同一个账号登录，它们就能像在同一个局域网里一样按名字互相访问（`http://workstation:8642`），不用做端口转发，也不需要公网 IP，流量是加密的。个人使用免费。游戏机上装 Windows 版，不要装在 WSL 里。[小贴士里有更多](docs/tips.zh-CN.md#网络)。

### 3. 在手机和其他浏览器上登录

面板地址是 `http://SERVER:8642`。还没登录过的浏览器会要求输入密码或 token。设一次密码就行：在已经登录的浏览器里打开"设置"，或者在服务器上运行 `gpool password`。之后在任何设备上输这个密码即可。没设密码的话，就打开 `gpool login-link` 打印的链接。

### 4. Agent

`install.sh` 发现 Claude Code 时，会装一个技能，在 `~/.claude/CLAUDE.md` 里加一行，再装一个 hook，把你的消息送进正在运行的会话。发现 Codex 时，会在 `~/.codex/AGENTS.md` 里加同样一行。其他 Agent：让它在碰 GPU 之前先运行 `gpool guide`。

`gpool doctor` 检查一台机器，并告诉你该修什么。`./install.sh update` 更新，`./install.sh uninstall` 卸载。

## 怎么用

### Agent

```bash
gpool guide                                           # 规则、机器和你的备注：先读这个
gpool check -g 2 --mem 20                             # 哪里放得下，其他地方为什么不行

gpool run -g 1 -m "eval ckpt-3000" -- python eval.py  # 申请、运行、结束自动释放
gpool run -g 1 --wait --requeue -- python train.py    # 排队；卡被收回后重新排队再跑
gpool run -g 1 --after L1a2b3c -- python eval.py      # 等另一个任务结束再开始
gpool run -g 1 --key eval-3000 -- python eval.py      # 重试也安全：不会跑两份
gpool sbatch -g 2 --cd ~/proj -- job.sh               # Slurm，按你的限制挑集群
gpool wait L1a2b3c                                    # 阻塞到它结束，不用轮询

gpool update --eta 2h -p "epoch 3/10" --metric loss=0.31   # 进度、预计完成时间、指标曲线
gpool inbox; gpool reply <id> "收到"                  # 你的消息，以及 Agent 的回复
```

> [!NOTE]
> `gpool run` 在你调用它的那台机器上运行命令。想用别的机器上的卡，先用 `gpool check` 看哪里有空，再到那台机器上运行 `gpool run`。`gpool sbatch` 可以在任何能 ssh 到集群的机器上提交。

脚本可以根据退出码行动；`status`、`check`、`claim`、`mine`、`wait`、`inbox` 都支持 `--json`：

| 退出码 | 含义 |
|:-:|---|
| `3` | 现在没有合适的卡。输出里逐台机器说明原因。 |
| `4` | 连不上服务器。 |
| `5` | 带同样 `--key` 的任务已经在运行或排队。 |
| `75` | 卡被收回了。加了 `--requeue` 的话，`gpool run` 会重新排队，而不是退出。 |

[examples/](examples) 里有一个卡被收回后能续跑的训练循环，和一个先训练后评测的脚本。Agent 需要知道的都在 [AGENT_GUIDE.zh.md](AGENT_GUIDE.zh.md)。

### 你

主要用面板：

- 点一张卡、一台机器或一个任务，打开它的详情页。右上角的"设置"里有策略、借出规则、语言、登录密码和"添加机器"。
- 顶栏的 **广播** 对所有 Agent 说话。机器、卡、任务、Agent 旁边的小按钮只对那一个说。
- 两种说法任选：**备注** 在 Agent 申请或查看那个资源时显示；**消息** 立刻送到正在用它的 Agent。回复出现在"备注与消息"里。

也有几个命令，写脚本或者正好开着终端时用：

```bash
gpool policy cluster2 max_gpus=2 yield_to=bob   # 给一台机器或一个集群设限制
gpool config max_gpus_per_project=4             # 别让一个扫参数的任务占满整个池子
gpool note --host desktop "用 torch-2.7 环境"
gpool tell --project llm-eval "这个 epoch 跑完先暂停"
gpool queue                                     # 用 --top / --up / --down / --rm 调整顺序
gpool stop <任务>
gpool config export pool.yaml                   # 所有设置和备注导出成一个文件；改完运行 gpool config apply pool.yaml
gpool usage                                     # 所有机器的 Claude Code 用量：合计和各台
```

想让 Agent 帮你改设置，也用这个 YAML 文件：它改文件，给你看 `gpool config apply pool.yaml --dry-run` 的结果，你同意后再应用。

所有设置见 [docs/configuration.md](docs/configuration.md)。

## 小贴士

每天用下来的经验。更多见 [docs/tips.zh-CN.md](docs/tips.zh-CN.md)。

<details>
<summary><b>没听说过 Tailscale？机器不在同一个网络时就用它</b></summary>

[Tailscale](https://tailscale.com) 把你的机器放进同一个私有网络，不管它们在哪儿：实验室、家里、咖啡馆 Wi-Fi 上的笔记本。在每台机器上安装，用同一个账号登录。每台机器会有一个名字和一个固定的 `100.x.y.z` 地址，能穿过 NAT 和大多数防火墙，不用开任何端口。之后凡是 gpool 要填服务器地址的地方，填 `http://workstation:8642` 就行。个人使用免费。

- Windows 游戏机上只在 Windows 里装，不要在 WSL 里再装一份。
- 笔记本有时在实验室局域网里，可以在 `~/.config/gpool/client.json` 里写两个地址：`"servers": ["http://192.168.1.20:8642", "http://workstation:8642"]`，gpool 会按顺序尝试。
- ZeroTier、自己搭的 WireGuard、学校或公司的 VPN 也都可以。
</details>

<details>
<summary><b>在手机上登录</b></summary>

设一次面板密码（"设置"里，或者在服务器上运行 `gpool password`），然后在手机上输入。手机会保持登录一年；把页面添加到主屏幕，打开就像一个 App。手机也装上 Tailscale，在哪儿都能看。
</details>

<details>
<summary><b>Linux 机器：退出登录后服务停了、ssh 里提示 <code>gpool: command not found</code></b></summary>

- 没开 linger 的话，退出登录时用户服务会停。`install.sh` 会尝试打开；如果它报了警告，运行一次 `sudo loginctl enable-linger $USER`。
- 非交互的 ssh 往往不会执行 `~/.bashrc` 里把 `~/.local/bin` 加进 `PATH` 的那一行。可以直接调用 `~/.local/bin/gpool`，或者把那一行挪到"非交互就 return"的判断之前。
- 连不上服务器？在出问题的机器上运行 `curl http://SERVER:8642/api/ping`。超时的话就是网络或防火墙的问题。
</details>

<details>
<summary><b>游戏机</b></summary>

- 别让 Windows 睡眠，否则游戏机会连同上面跑的任务一起掉出资源池。关屏幕没关系。想借出一整晚，点"借出到明早 8 点"。
- 面板会列出最近用过 GPU 的 Windows 程序。可以把一个标成"算我在用"（它没认出来的游戏），或者"忽略"（不该让 Agent 停下的程序）。
- 数据集放在 WSL 里面，别放在 `/mnt/c` 下，那里慢得多。WSL 内存不够的话，调大 `%UserProfile%\.wslconfig` 里的 `memory=`。
- RTX 50 系列需要为 CUDA 12.8 或更新版本编译的 PyTorch。在这台机器上留个备注，每个 Agent 都会看到。
</details>

<details>
<summary><b>Slurm 集群</b></summary>

- 服务器通过 ssh 查询集群状态，`gpool sbatch` 则从它运行的那台机器通过 ssh 提交。这些机器都需要一个免密码的 ssh 别名：`ssh -o BatchMode=yes cluster1 squeue`。打开连接复用（`ControlMaster`）会快很多。
- 如果你在集群上的用户名和服务器上的不一样，设置 `gpool config slurm_user=alice`。`max_gpus` 这类限制按这个名字统计你的作业。
- 让 Agent 写一个实在的 `--time`。时间短的作业更容易排上，gpool 也用它来估计什么时候有卡空出来。
</details>

<details>
<summary><b>和 Agent 一起工作</b></summary>

- 与其反复叮嘱，不如留个备注：conda 环境、数据集路径、"评测放到 ws 上跑"。每个申请或查看那台机器、那张卡、那个项目的 Agent 都会看到。
- 让 Agent 报预计完成时间（`--hours`、`gpool update --eta`），排队的预估就是靠这些算出来的。
- 游戏机上跑的长任务要存 checkpoint，并加 `--requeue`。checkpoint 按 `$GPOOL_JOB_ID` 命名，重跑时它不变。不能被打断的任务加 `--no-preempt`。
- 给 Agent 起名字（`GPOOL_AGENT=eval-agent`），并在有卡的那台机器上用 tmux 跑。
</details>

## 工作原理

```mermaid
flowchart LR
  subgraph you [你]
    dash[网页面板，手机也能看]
    tray[游戏机上的托盘图标]
  end
  subgraph agents [Agent]
    cc[Claude Code]
    other[Codex、脚本]
  end
  server[("gpool 服务器<br>租约 · 排队 · 策略<br>备注 · 历史")]
  n1["gpool node<br>Linux GPU 机器"]
  n2["gpool node<br>游戏机上的 WSL"]
  slurm[Slurm 集群]
  dash --> server
  tray --> server
  cc -- "命令行和 hook" --> server
  other -- 命令行 --> server
  n1 -- "每 5 秒 nvidia-smi" --> server
  n2 -- "GPU 和 Windows 活动" --> server
  server -- "ssh: squeue, sinfo" --> slurm
  agents -. "ssh: sbatch" .-> slurm
```

服务器把租约、排队和策略存在 JSON 文件里。每个节点每 5 秒上报一次 `nvidia-smi` 和各进程的数据，并负责执行收回。`gpool run` 给自己的租约发心跳，卡被收回时把 SIGTERM 转给任务。详见 [docs/architecture.md](docs/architecture.md)。

## 和其他工具比

| | gpool | nvitop、gpustat | task-spooler、pueue | Slurm |
|---|:-:|:-:|:-:|:-:|
| 范围 | 几台机器加几个集群 | 一台机器 | 一台机器 | 一个集群 |
| 谁在用哪张卡 | ✓ 所有机器 | ✓ | — | ✓ |
| 排队 | ✓ 跨机器 | — | ✓ | ✓ |
| 游戏机只在你不用时借出 | ✓ | — | — | — |
| 为编程 Agent 设计（指南、hook、消息） | ✓ | — | — | — |
| 安装 | 一个 Python 文件，不用 root | pip | 一个软件包 | root，每个节点一个守护进程 |
| 强制隔离 | —（靠自觉） | — | — | ✓ cgroups |

gpool 不是用来替代 Slurm 的。它替你往集群提交作业，并把集群和你自己的机器放进同一个队列。有些想法来自上面这些工具，[docs/architecture.md](docs/architecture.md#ideas-borrowed-and-what-was-left-out) 写了借鉴了哪些、哪些是故意没做的。

## 安全

> [!WARNING]
> gpool 没有 TLS，只适合在可信网络里用：局域网、VPN 或 Tailscale。能看到流量的人就能读到 token。不要把 8642 端口暴露到公网。

服务器会在 `~/.config/gpool/server.json` 里生成两个 token。主人 token 能切换模式、改策略和机器、发备注和消息。Agent token 只能申请 GPU、汇报进度，Agent 所在的机器只会拿到这一个。如果设了面板密码，用它登录的浏览器拥有主人权限；服务器只保存加盐的哈希，同一个地址连续输错 10 次会被暂时拒绝。`gpool join` 打印的命令里带着 token，只发给你自己的机器。报告安全问题请看 [SECURITY.md](SECURITY.md)。

## 常见问题

<details>
<summary><b>一定要有 Slurm 或游戏机吗？</b></summary>

不用，怎么组合都行。最简单的情况是一台工作站给几个 Agent 共用：在它上面运行 `./install.sh server` 就完事了。
</details>

<details>
<summary><b>什么能阻止 Agent 不打招呼就用卡？</b></summary>

没有硬性限制。gpool 靠协作：Agent 被告知要用它（指南、技能、`CLAUDE.md` 里的一行），它们也确实会用。不是 gpool 启动的 GPU 进程会显示为"未登记占用"，那张卡按"忙"算。你收回游戏机时，这类由 Claude Code 或 Codex 启动的进程也会被停掉。
</details>

<details>
<summary><b>服务器挂了会怎样？</b></summary>

正在跑的任务继续跑，新的申请会以退出码 4 失败。租约、排队和历史都在 JSON 文件里，重启后接着用。
</details>

<details>
<summary><b>支持 AMD 或苹果的 GPU 吗？不用 WSL 的 Windows 呢？</b></summary>

暂时不支持。节点读的是 `nvidia-smi`，游戏机上的节点跑在 WSL2 里。节点部分的代码很短（`gpool.py` 里的 `query_gpus`），想加别的后端可以从这里改。
</details>

<details>
<summary><b>能管多少台机器？</b></summary>

它是为几台机器设计的：一个服务器进程，状态存在 JSON 文件里，每个节点每 5 秒发一个小 HTTP 请求。日常在 11 张卡上用着，几十台应该没问题。上百台的话，请用正经的调度器。
</details>

## 文档

- [AGENT_GUIDE.zh.md](AGENT_GUIDE.zh.md)：给使用资源池的 Agent 看（`gpool guide` 打印的内容）
- [AGENTS.md](AGENTS.md)：给负责安装或修改 gpool 的 Agent 看，附代码地图
- [docs/tips.zh-CN.md](docs/tips.zh-CN.md)：网络、手机、Slurm、游戏机、和 Agent 一起工作
- [docs/configuration.md](docs/configuration.md)：资源池设置、机器策略、借出规则、环境变量
- [docs/desktop-lending.md](docs/desktop-lending.md)：游戏机怎么判断你在用它
- [docs/slurm.md](docs/slurm.md)：添加集群、查询哪些信息、策略
- [docs/architecture.md](docs/architecture.md)：租约、调度、持久化、HTTP API、相关工作
- [examples/](examples)：能续跑的训练循环，以及先训练后评测的脚本

## 参与贡献

欢迎提 issue 和 pull request。整个项目就是一个能读懂的文件，测试描述了它的行为：`python3 -m unittest discover -s tests`。基本规则见 [CONTRIBUTING.md](CONTRIBUTING.md)（只用标准库、兼容 Python 3.8、每条文字都要中英两份）。如果让 Agent 来改，先让它读 [AGENTS.md](AGENTS.md)。

## 许可证

[MIT](LICENSE)
