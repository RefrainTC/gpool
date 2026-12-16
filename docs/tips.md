# Tips

[中文](tips.zh-CN.md)

Advice from running gpool every day. Most of it is about the machines and networks around gpool, the part that usually takes the longest to get right.

- [Networking](#networking): Tailscale, the gaming PC, firewalls, home and away
- [Logging in, and your phone](#logging-in-and-your-phone)
- [Linux machines](#linux-machines)
- [Slurm clusters](#slurm-clusters)
- [The gaming PC](#the-gaming-pc)
- [Working with agents](#working-with-agents)

## Networking

### Use Tailscale when your machines aren't on one network

A common setup: the workstation is in the lab, the gaming PC is at home, and the cluster login node sits behind the campus firewall. [Tailscale](https://tailscale.com) connects them as if they were on one LAN. Install it on each machine and sign in with the same account. Every machine then gets a fixed address (`100.x.y.z`) and a name, and they reach each other through NAT and most firewalls without opening any ports. There is a free plan for personal use.

Then use the server's Tailscale name wherever gpool asks for a server:

```bash
curl -fsSL http://workstation:8642/install.sh | bash -s -- node --server http://workstation:8642 --token "$AGENT_TOKEN"
```

The short name works when MagicDNS is on, which is the default for new accounts. Otherwise use the address from `tailscale ip -4` on the server.

Traffic over Tailscale is encrypted (it's WireGuard underneath). That matters here because gpool itself has no TLS, so on a plain network its tokens travel in clear text.

ZeroTier, a WireGuard setup of your own, or your institution's VPN work too. gpool only needs the machines to reach the server's port.

### On the gaming PC, install Tailscale for Windows, not inside WSL

WSL goes out through the Windows network, so the gpool node in WSL reaches the server through Tailscale on Windows. Tailscale [recommends against](https://tailscale.com/kb/1295/install-windows-wsl2) also running it inside WSL: with both, traffic from WSL can break.

### Can't reach the server?

Test from the machine that fails: `curl http://SERVER:8642/api/ping`. If that times out, it's the network or a firewall, not gpool. With ufw on the server, open the port only where you need it, for example only over Tailscale:

```bash
sudo ufw allow in on tailscale0 to any port 8642 proto tcp
```

### Home and away

`~/.config/gpool/client.json` takes a list of servers and tries them in order. On a laptop that is sometimes on the same LAN as the server, put the LAN address first (faster) and the Tailscale name second (works anywhere):

```json
"servers": ["http://192.168.1.20:8642", "http://workstation:8642"]
```

## Logging in, and your phone

The first time a browser opens the dashboard, it asks for a **password or a token**. The easiest is a password:

- set one under **Settings** in a browser that is already logged in (the one you opened `gpool login-link` in), or
- run `gpool password` on the server and type it there.

Then type that password on any device. The browser remembers the login for a year, so on a phone add the page to your home screen and it opens like an app. With Tailscale on the phone, that works from anywhere.

No password set and no logged-in browser? Run `gpool login-link` on the server and open the link it prints. The link contains the owner token, which also sits in `~/.config/gpool/server.json` on the server. Send it only to yourself.

## Linux machines

- **Services stop when you log out** unless lingering is on. `install.sh` tries to turn it on; if it warns that it couldn't, run `sudo loginctl enable-linger $USER` once.
- **`gpool: command not found` over ssh.** Non-interactive ssh sessions often don't read the part of `~/.bashrc` that adds `~/.local/bin` to `PATH`. Call `~/.local/bin/gpool`, or move the `PATH` line above the "if not interactive, return" check in `~/.bashrc`.
- **Check a machine** with `gpool doctor`. It tests the config, the server, the token, the node service and the agent integration, and says what to fix.

## Slurm clusters

### Make ssh to the login node fast and quiet

The server asks each cluster for its state every 30 seconds over ssh. Give it an alias in `~/.ssh/config`, with a key and connection reuse, so it logs in once instead of every 30 seconds:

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

`gpool sbatch` submits from the machine it runs on, so every machine where agents submit jobs needs the same alias too (a login node of the cluster itself submits directly). Check each one; it must print without asking for a password:

```bash
ssh -o BatchMode=yes cluster1 squeue | head -3
```

### Tell gpool your user name there

gpool finds your jobs in the cluster's queue by user name, and limits like "at most 2 GPUs" count those jobs. If your name on the cluster differs from your name on the server, set it: `gpool config slurm_user=alice`.

### Be a good neighbor on shared clusters

If you share a cluster with your group, tell gpool your limits and it checks them before every `sbatch`:

```bash
gpool policy cluster1 max_gpus=2 yield_to=bob    # at most 2 GPUs; don't submit while bob has jobs waiting
```

Agents then see "yielding: bob has jobs waiting" and go elsewhere, instead of you having to remind each of them. Ask them to set an honest `--time` too: shorter limits start sooner, and gpool uses them to estimate when GPUs free up.

## The gaming PC

- **Don't let it sleep.** A sleeping PC drops out of the pool together with whatever runs on it. Set sleep to "Never" in Windows' power settings, at least while plugged in; letting the screen turn off is fine. To lend it overnight, press "Lend until 08:00" on the dashboard.
- **Teach it what counts as you using it.** The dashboard lists the Windows apps that used the GPU recently. Mark one "Counts as mine" (a game it didn't recognize) or "Ignore" (something that shouldn't stop agents). [desktop-lending.md](desktop-lending.md) explains the rules.
- **Keep data inside WSL**, in your Linux home directory, not under `/mnt/c`. Reading files across the Windows boundary is much slower.
- **WSL gets half of Windows' memory by default.** If data loading runs out of memory, raise the limit in `%UserProfile%\.wslconfig` (it applies after WSL restarts):

  ```ini
  [wsl2]
  memory=48GB
  ```

- **RTX 50-series cards need a recent PyTorch** (built for CUDA 12.8 or newer). Older builds fail with an error about `sm_120`. Put things like this in a note on the machine, and every agent reads it before it starts there:

  ```bash
  gpool note --host desktop "Use the torch-2.7 env; older torch doesn't support this GPU (sm_120)"
  ```

- **Size jobs from `GPOOL_GPU_MEM_GB`**, not from the card's full memory. While the PC is lent, gpool keeps 3 GB free for Windows by default, and the variable already accounts for that.

## Working with agents

- **Write notes instead of repeating yourself.** Conda environments, dataset paths, "evals go to ws", "nothing longer than 8 hours on the gaming PC": a note on the pool, a machine, a GPU or a project is shown to every agent that claims or checks that resource.
- **Ask for ETAs.** gpool estimates when a queued task will start from the ETAs of the running ones. Pass `--hours` when claiming and call `gpool update --eta 2h` while running, or the queue can only say "no estimate yet".
- **Anything long on a lent PC should resume.** Run it with `--requeue` and save checkpoints under `$GPOOL_JOB_ID`, which stays the same across reruns, as in [examples/resumable_train.py](../examples/resumable_train.py). For a job that can't be interrupted, use `--no-preempt` so it never lands on a GPU the owner can take back.
- **Use `--key` when an agent might retry.** The same key in the same project never starts a second copy while the first is running or queued.
- **Cap a runaway sweep.** `gpool config max_gpus_per_project=4` stops one project from taking the whole pool.
- **Name your agents.** Set `GPOOL_AGENT=eval-agent` (or pass `--who`) so the dashboard tells you who is who. Without it, gpool uses the machine name and the tmux session name.
- **Run agents in tmux** on the machine with the GPUs, so a dropped ssh connection doesn't kill them halfway through a job.
- **Messages reach Claude Code right away** (after its next tool call) through the hook. Codex and other agents see them the next time they run a gpool command.
