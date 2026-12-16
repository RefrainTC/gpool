# 小贴士

[English](tips.md)

每天用 gpool 攒下来的经验。大部分讲的是 gpool 周边的机器和网络，这往往是最花时间才能弄顺的部分。

- [网络](#网络)：Tailscale、游戏机、防火墙、在家和在外
- [登录和手机](#登录和手机)
- [Linux 机器](#linux-机器)
- [Slurm 集群](#slurm-集群)
- [游戏机](#游戏机)
- [和 Agent 一起工作](#和-agent-一起工作)

## 网络

### 机器不在同一个网络时，用 Tailscale

常见的情况：工作站在实验室，游戏机在家，集群的登录节点在学校防火墙后面。[Tailscale](https://tailscale.com) 能把它们连成一个像局域网一样的网络。在每台机器上安装，用同一个账号登录，每台机器就有了一个固定地址（`100.x.y.z`）和一个名字，能穿过 NAT 和大多数防火墙互相访问，不用开任何端口。个人使用有免费套餐。

之后凡是 gpool 要填服务器地址的地方，填服务器在 Tailscale 里的名字：

```bash
curl -fsSL http://workstation:8642/install.sh | bash -s -- node --server http://workstation:8642 --token "$AGENT_TOKEN"
```

短名字需要打开 MagicDNS，新账号默认就是开的。否则用服务器上 `tailscale ip -4` 给出的地址。

Tailscale 上的流量是加密的（底层是 WireGuard）。这一点很重要，因为 gpool 自己没有 TLS，在普通网络上它的 token 是明文传输的。

ZeroTier、自己搭的 WireGuard、学校或公司的 VPN 也都可以。gpool 只要求各台机器能连到服务器的端口。

### 游戏机上装 Windows 版 Tailscale，不要装在 WSL 里

WSL 的网络走 Windows，所以 WSL 里的 gpool 节点会通过 Windows 上的 Tailscale 连到服务器。Tailscale [不建议](https://tailscale.com/kb/1295/install-windows-wsl2)在 WSL 里再装一份：两边都装的话，WSL 的流量可能会出问题。

### 连不上服务器？

在出问题的机器上运行 `curl http://SERVER:8642/api/ping`。如果超时，问题在网络或防火墙，不在 gpool。服务器上用 ufw 的话，只在需要的网络上开放端口，比如只对 Tailscale 开放：

```bash
sudo ufw allow in on tailscale0 to any port 8642 proto tcp
```

### 在家和在外

`~/.config/gpool/client.json` 可以写多个服务器地址，按顺序尝试。笔记本有时和服务器在同一个局域网，就把局域网地址写在前面（更快），Tailscale 名字写在后面（在哪儿都能用）：

```json
"servers": ["http://192.168.1.20:8642", "http://workstation:8642"]
```

## 登录和手机

浏览器第一次打开面板时，会要求输入**密码或 token**。最省事的是密码：

- 在已经登录的浏览器里（就是你打开过 `gpool login-link` 链接的那个）打开 **设置** 设一个，或者
- 在服务器上运行 `gpool password`，在那里输入。

之后在任何设备上输入这个密码就行。浏览器会记住登录一年，所以在手机上把页面添加到主屏幕，打开就像一个 App。手机也装上 Tailscale，在哪儿都能看。

没设密码、手边也没有已登录的浏览器？在服务器上运行 `gpool login-link`，打开它打印的链接。这个链接里带着主人 token（它也在服务器的 `~/.config/gpool/server.json` 里），只发给你自己。

## Linux 机器

- **退出登录后服务就停了**，除非打开了 linger。`install.sh` 会尝试打开；如果它警告没打开，运行一次 `sudo loginctl enable-linger $USER`。
- **ssh 里提示 `gpool: command not found`。** 非交互的 ssh 会话往往不会执行 `~/.bashrc` 里把 `~/.local/bin` 加进 `PATH` 的那部分。直接调用 `~/.local/bin/gpool`，或者把设置 `PATH` 的那一行挪到"非交互就 return"的判断之前。
- **检查一台机器**：运行 `gpool doctor`。它会检查配置、服务器、token、节点服务和 Agent 集成，并告诉你该修什么。

## Slurm 集群

### 让 ssh 到登录节点又快又安静

服务器每 30 秒通过 ssh 查询一次集群状态。在 `~/.ssh/config` 里给它配一个别名，带上密钥和连接复用，这样只需要登录一次，而不是每 30 秒登录一次：

```
Host cluster1
    HostName login.cluster1.example.edu
    User alice
    IdentityFile ~/.ssh/id_ed25519
    ControlMaster auto
    ControlPath ~/.ssh/cm-%C
    ControlPersist 10m
    ServerAliveInterval 30
```

`gpool sbatch` 从它运行的那台机器提交，所以每台有 Agent 提交作业的机器也需要同样的别名（在集群自己的登录节点上会直接提交）。逐台检查一下，下面这条必须不问密码就能输出：

```bash
ssh -o BatchMode=yes cluster1 squeue | head -3
```

### 告诉 gpool 你在集群上的用户名

gpool 按用户名在集群队列里找你的作业，"最多 2 张卡"这类限制也按这些作业统计。如果你在集群上的用户名和服务器上的不一样，设置一下：`gpool config slurm_user=alice`。

### 在共享集群上做个好邻居

如果集群是和组里共用的，把你的限制告诉 gpool，它会在每次 `sbatch` 之前检查：

```bash
gpool policy cluster1 max_gpus=2 yield_to=bob    # 最多 2 张卡；bob 有作业排队时不提交
```

Agent 会看到"让路：bob 有作业在排队"，然后去别的地方，不用你一个个去提醒。也让它们写一个实在的 `--time`：时间短的作业更容易排上，gpool 也用它来估计什么时候有卡空出来。

## 游戏机

- **别让它睡眠。** 睡眠的电脑会连同上面跑的任务一起掉出资源池。在 Windows 电源设置里把睡眠设成"从不"，至少插着电时如此；关屏幕没关系。想借出一整晚，在面板上点"借出到明早 8 点"。
- **告诉它什么算你在用。** 面板会列出最近用过 GPU 的 Windows 程序。把一个标成"算我在用"（它没认出来的游戏），或者"忽略"（不该让 Agent 停下的程序）。规则详见 [desktop-lending.md](desktop-lending.md)。
- **数据放在 WSL 里面**，放在 Linux 的 home 目录下，别放在 `/mnt/c` 下。跨 Windows 边界读文件慢得多。
- **WSL 默认只拿 Windows 一半的内存。** 如果加载数据时内存不够，在 `%UserProfile%\.wslconfig` 里调大上限（WSL 重启后生效）：

  ```ini
  [wsl2]
  memory=48GB
  ```

- **RTX 50 系列需要较新的 PyTorch**（为 CUDA 12.8 或更新版本编译）。老版本会报 `sm_120` 相关的错。这类事情写成这台机器上的备注，每个 Agent 在这里开工前都会读到：

  ```bash
  gpool note --host desktop "用 torch-2.7 环境；老版本 torch 不支持这张卡（sm_120）"
  ```

- **按 `GPOOL_GPU_MEM_GB` 估算显存**，而不是按卡的总显存。游戏机借出时，gpool 默认给 Windows 留 3 GB，这个变量已经扣掉了。

## 和 Agent 一起工作

- **留备注，别反复叮嘱。** conda 环境、数据集路径、"评测放到 ws 上跑"、"游戏机上不跑超过 8 小时的任务"：写在资源池、某台机器、某张卡或某个项目上的备注，每个申请或查看那个资源的 Agent 都会看到。
- **让 Agent 报预计完成时间。** 排队任务什么时候能开始，是根据正在跑的任务的预计完成时间估出来的。申请时加 `--hours`，运行中调用 `gpool update --eta 2h`，否则队列只能显示"暂时估不出"。
- **借来的游戏机上跑的长任务都要能续跑。** 加 `--requeue`，checkpoint 存在以 `$GPOOL_JOB_ID` 命名的目录里（重跑时它不变），参考 [examples/resumable_train.py](../examples/resumable_train.py)。不能被打断的任务加 `--no-preempt`，这样就不会被分到主人可能收回的卡上。
- **Agent 可能重试时，加 `--key`。** 同一个项目里同样的 key，前一份还在运行或排队时，不会再起第二份。
- **限制失控的扫参。** `gpool config max_gpus_per_project=4` 防止一个项目占满整个池子。
- **给 Agent 起名字。** 设置 `GPOOL_AGENT=eval-agent`（或者加 `--who`），面板上就能分清谁是谁。不设的话，gpool 用机器名和 tmux 会话名。
- **在有卡的那台机器上用 tmux 跑 Agent**，这样 ssh 断了也不会让任务跑到一半就被杀掉。
- **消息会立刻送到 Claude Code**（在它下一次调用工具之后），靠的是那个 hook。Codex 和其他 Agent 会在下一次运行 gpool 命令时看到。
