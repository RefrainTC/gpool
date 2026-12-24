#!/usr/bin/env python3
"""gpool: a self-hosted GPU pool shared by you and your AI agents.

One file, Python 3.8+ standard library only, three roles:
  gpool server   scheduler + web dashboard (one always-on Linux machine)
  gpool node     daemon on every local GPU machine: reports GPUs/processes, enforces preemption
  gpool <cmd>    client for humans and agents: status / run / claim / sbatch / guide / ...

Humans: README.md.  AI agents: AGENTS.md (setup + customization) and `gpool guide` (usage).
Every user-facing string is written as tr("English", "中文"); keep both when you edit.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import getpass
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "0.4.0"
REPO_URL = "https://github.com/RefrainTC/gpool"
APP_DIR = Path(__file__).resolve().parent
CONF_DIR = Path(os.environ.get("GPOOL_CONF_DIR", str(Path.home() / ".config" / "gpool")))
STATE_DIR = Path(os.environ.get("GPOOL_STATE_DIR", str(Path.home() / ".local" / "state" / "gpool")))
DEFAULT_PORT = 8642

ACTIVE = ("active", "preempting", "submitting", "queued", "running")
EXIT_NO_RESOURCE = 3
EXIT_UNREACHABLE = 4
EXIT_DUPLICATE = 5        # a task with this --key is already running or queued
EXIT_PREEMPTED = 75

HB_INTERVAL = 15          # gpool run heartbeat interval (s)
HB_TTL = 150              # a heartbeat lease expires after this long without a heartbeat
NODE_STALE = 40           # a node is offline after this long without a report
WIN_STALE = 60            # a Windows sample older than this is ignored
SLURM_POLL = 30           # Slurm polling interval
PW_ITER = 200_000         # PBKDF2 rounds for the dashboard password
LOGIN_FAILS, LOGIN_WINDOW = 10, 600   # this many wrong passwords from one address in this many seconds: refuse for a while
SUBMIT_TTL = 600          # a Slurm lease must be submitted within this long
WAITER_TTL = 90           # a queued client that stops polling is dropped after this long
USERS_SHOWN = 6            # `gpool status` lists at most this many Slurm users per cluster
IDLE_WARN = 20 * 60       # leased GPUs below 5% util for this long are flagged "idle"
OFFLINE_END = 5 * 60      # leases on a node that has been offline this long are ended
GAME_CONFIRM = 15         # "heavy 3D" must last this long before it counts as the owner using the GPU
AGENT_ACTIVE = 2 * 3600   # agents seen within this window count as "working" (global broadcasts reach them)
IDLE_AD_GAP = 3 * 3600    # minimum gap between two automatic "this machine is idle" broadcasts per host
DEMAND_TTL = 6 * 3600     # after a refused claim, remind the agent when matching GPUs free up within this window
LIVE_KEEP = 240           # live points kept per GPU/host (local: 5 s each = 20 min)
NOTE_SCOPES = ("global", "host", "gpu", "project", "lease")
HIST_STEP = 60            # history sampling interval (s)
HIST_KEEP = 24 * 3600     # history retention
N_SLOTS = 8               # project color slots (fixed order: a color follows its project)
BUSY_MEM_MB = 1500        # an unregistered process using this much VRAM makes the GPU "busy"

# Windows processes whose GPU use never counts as "the owner is using the GPU"
WIN_IGNORE = {"vmwp", "vmmem", "vmmemwsl", "dwm", "csrss", "system", "idle", "explorer",
              "searchhost", "shellexperiencehost", "startmenuexperiencehost", "textinputhost",
              "lockapp", "shellhost", "applicationframehost", "widgets", "msedgewebview2",
              "crossdeviceresume", "nvcontainer", "nvidia overlay", "gamepp", "wallpaper32",
              "wallpaper64", "ctfmon", "phoneexperiencehost"}


# ----------------------------------------------------------------------------
# Language. The server uses pool.json "lang"; the CLI uses $GPOOL_LANG, client.json "lang",
# then the server's language (X-Gpool-Lang header), then the locale.
# ----------------------------------------------------------------------------

LANG = "en"
_LANG_FIXED = [False]


def tr(en: str, zh: str) -> str:
    """Pick the string for the current language. Both versions stay side by side in the code."""
    return zh if LANG == "zh" else en


def set_lang(v, fixed=False) -> str:
    global LANG
    LANG = "zh" if str(v or "").lower().startswith("zh") else "en"
    if fixed:
        _LANG_FIXED[0] = True
    return LANG


def locale_lang():
    for k in ("LC_ALL", "LC_MESSAGES", "LANG"):
        v = os.environ.get(k)
        if v:
            return "zh" if v.lower().startswith("zh") else "en"
    return "en"


def now() -> float:
    return time.time()


def fmt_dur(sec) -> str:
    if sec is None:
        return "-"
    sec = int(max(0, sec))
    if sec < 90:
        return f"{sec}s"
    if sec < 5400:
        return f"{sec // 60}m"
    if sec < 172800:
        return f"{sec / 3600:.1f}h"
    return f"{sec / 86400:.1f}d"


def fmt_clock(ts) -> str:
    if not ts:
        return "-"
    return time.strftime("%m-%d %H:%M", time.localtime(ts))


def new_id(prefix: str) -> str:
    return prefix + secrets.token_hex(3)


def atomic_write_json(path: Path, data, private=False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    if private:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# ----------------------------------------------------------------------------
# Default configuration (written to ~/.config/gpool/pool.json on the server's first start;
# change it later in the dashboard settings or with `gpool host ...` / `gpool config ...`).
# ----------------------------------------------------------------------------

# Video players / recorders: watching video uses NVDEC and must not block agents
DEFAULT_IGNORE_NAMES = ["potplayermini64", "potplayermini", "potplayer", "vlc", "mpv", "mpc-hc64", "mpc-be64",
                        "mpc-hc", "mpc-be", "wmplayer", "video.ui", "microsoft.media.player", "kmplayer",
                        "smplayer", "obs64", "wallpaper_engine", "lively"]
# A fullscreen browser is usually video: the fullscreen rule skips browsers (heavy 3D in a browser still counts)
BROWSERS = {"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc"}

# Lending settings of a desktop whose GPU the owner lends to agents when not using it (Windows + WSL)
DEFAULT_OWNER = {
    "mode": "auto",            # owner = I'm using it | auto = automatic | lent = lent out
    "until": None,             # at this time (epoch s) switch to `then`
    "then": "auto",
    "lend_when": "gpu",        # auto lends when: gpu = you're not using the GPU heavily; idle = you've been away idle_minutes
    "idle_minutes": 10,
    "preempt_on_game": True,   # reclaim when you start using the GPU (games, local LLMs, ...)
    "preempt_when_active": False,  # lend_when=idle only: reclaim as soon as you touch keyboard/mouse
    "game_util": 30,           # any Windows program at >= this 3D % means you're using the GPU
    "fullscreen_util": 10,     # a fullscreen foreground program (not a browser) at >= this 3D % means you're playing
    "game_names": [],          # these processes always count as you using the GPU (without .exe)
    "ignore_names": list(DEFAULT_IGNORE_NAMES),  # these never count
    "game_cooldown_minutes": 5,
    "grace_seconds": 20,       # on reclaim: SIGTERM first, SIGKILL after this long
    "vram_reserve_gb": 3,      # VRAM kept free for the Windows desktop / video while lent
    "kill_unmanaged": "agents",  # on reclaim, WSL GPU processes not started via gpool: agents | all | none
}

DEFAULT_POOL = {
    "lang": "en",              # language of the dashboard default and of everything agents read
    "owner_name": "",          # shown as the author of your notes and messages
    "slurm_user": "",          # your user name on Slurm clusters (default: the server's user)
    "auto_add_nodes": True,    # a node reporting from an unknown machine is added as a local host
    "max_gpus_per_project": None,  # one project may hold at most this many GPUs at once (local + Slurm); None = no cap
    "keep_messages_days": 7,   # messages you sent are deleted after this long
    "keep_auto_messages_hours": 24,  # automatic reminders ("this machine is idle", ...) are deleted after this long
    "usage_minutes": None,     # nodes report Claude Code usage (from ccusage) this often; None = off
    "notes": [],               # [{id, scope: global|host|gpu|project|lease, target, text, by, ts, expires}]
    "hosts": {},
}

HOST_DEFAULTS = {
    "local": {"kind": "local", "label": "", "ssh": "", "aliases": [], "hostnames": [], "enabled": True,
              "priority": 1, "gpus_allowed": None, "preemptible": False, "max_lease_hours": 72, "notes": ""},
    "slurm": {"kind": "slurm", "label": "", "ssh": "", "aliases": [], "hostnames": [], "enabled": True,
              "priority": 5, "gpus_total": 4, "gpu_mem_gb": 24, "gpu_name": "", "max_gpus": None, "yield_to": [],
              "max_hours": 168, "partition": "", "gpu_probe": "", "disk_path": "", "tz_hours": None, "notes": "",
              "slurm_user": "", "shared_account": False, "sbatch_args": ""},
}
LEND_SETTINGS = {"preemptible": True, "max_lease_hours": 24, "idle_notify_minutes": 30, "priority": 2}


def clean_host_id(name: str) -> str:
    hid = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "").strip()).strip("-.").lower()[:40]
    if not hid:
        raise ValueError(tr("empty machine name", "机器名为空"))
    return hid


def new_host(name, kind="local", lend=False, **opts) -> dict:
    """A host entry for pool.json with every field filled in."""
    if kind not in HOST_DEFAULTS:
        raise ValueError(tr("kind must be local or slurm", "kind 只能是 local 或 slurm"))
    h = json.loads(json.dumps(HOST_DEFAULTS[kind]))
    for k, v in opts.items():
        if v is not None:
            h[k] = v
    if kind == "slurm" and not h.get("ssh"):
        h["ssh"] = name
    if lend and kind == "local":
        h.update(LEND_SETTINGS)
        h["owner"] = json.loads(json.dumps(DEFAULT_OWNER))
    return h


def set_lending(h: dict, on: bool):
    """Turn "lend this desktop's GPU when the owner isn't using it" on or off for a local host."""
    if on:
        for k, v in LEND_SETTINGS.items():
            if k != "priority" or "owner" not in h:
                h[k] = v
        h.setdefault("owner", json.loads(json.dumps(DEFAULT_OWNER)))
    else:
        h.pop("owner", None)
        h["preemptible"] = False
        h["idle_notify_minutes"] = None


# Policy fields that the dashboard / CLI may change, with their types
POLICY_FIELDS = {
    "label": str, "enabled": bool, "priority": int, "gpus_allowed": "intlist_or_none",
    "preemptible": bool, "max_lease_hours": float, "notes": str, "max_gpus": "int_or_none",
    "yield_to": "strlist", "max_hours": float, "ssh": str, "idle_notify_minutes": "int_or_none",
    "aliases": "strlist", "hostnames": "strlist", "gpus_total": int, "gpu_mem_gb": float, "gpu_name": str,
    "partition": str, "gpu_probe": str, "disk_path": str, "tz_hours": "float_or_none",
    "slurm_user": str, "shared_account": bool, "sbatch_args": str,
}
OWNER_FIELDS = {
    "lend_when": "choice:gpu,idle", "idle_minutes": float, "preempt_on_game": bool,
    "preempt_when_active": bool, "game_util": float, "fullscreen_util": float,
    "game_names": "strlist", "ignore_names": "strlist", "game_cooldown_minutes": float,
    "grace_seconds": float, "vram_reserve_gb": float, "kill_unmanaged": "choice:agents,all,none",
}
POOL_FIELDS = {"lang": "choice:en,zh", "owner_name": str, "slurm_user": str, "auto_add_nodes": bool,
               "max_gpus_per_project": "int_or_none", "keep_messages_days": "positive",
               "keep_auto_messages_hours": "positive", "usage_minutes": "int_or_none"}


def coerce(kind, v):
    if kind is bool:
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on", "是", "y")
        return bool(v)
    if kind is int:
        return int(v)
    if kind is float:
        return float(v)
    if kind is str:
        return str(v)
    if kind == "positive":
        v = float(v)
        if not 0 < v < 1e6:
            raise ValueError(tr("must be a positive number", "必须是正数"))
        return int(v) if v == int(v) else v
    if kind == "int_or_none":
        return None if v in (None, "", "none", "null", "不限") else int(v)
    if kind == "float_or_none":
        return None if v in (None, "", "none", "null", "auto") else float(v)
    if kind == "intlist_or_none":
        if v in (None, "", "none", "null", "all", "全部"):
            return None
        if isinstance(v, str):
            v = [x for x in re.split(r"[,\s]+", v) if x]
        return [int(x) for x in v]
    if isinstance(kind, str) and kind.startswith("choice:"):
        opts = kind[7:].split(",")
        if str(v) not in opts:
            raise ValueError(tr(f"must be one of {'/'.join(opts)}", f"只能是 {'/'.join(opts)}"))
        return str(v)
    if kind == "strlist":   # comma/newline separated (process names may contain spaces, e.g. "LM Studio")
        if v in (None, ""):
            return []
        if isinstance(v, str):
            v = re.split(r"[,，;；\n]+", v)
        out = []
        for x in v:
            x = str(x).strip()
            if x and x not in out:
                out.append(x)
        return out
    raise ValueError(kind)


# ----------------------------------------------------------------------------
# A small YAML subset, so the settings file needs no third-party package. Block mappings and lists, [a, b], quoted
# and plain scalars, | and > text, comments. Anything else is an error with a line number, never a guess.
# ----------------------------------------------------------------------------
_YAML_PLAIN = re.compile(r"^[^\s\-?:,\[\]{}#&*!|>'\"%@`=~][^\n\r\t]*$")
_YAML_WORDS = {"null", "true", "false", "yes", "no", "on", "off", "y", "n", "none"}
_YAML_NUM = re.compile(r"^[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?$")
_YAML_KEY = re.compile(r"""^("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s"'#\[\]{}&*!|>%@`,][^:]*?)\s*:(?:\s+(.*))?$""")


def _yaml_scalar(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    v = str(v)
    if _YAML_PLAIN.match(v) and v == v.strip() and v.lower() not in _YAML_WORDS and ": " not in v and " #" not in v \
            and not v.endswith(":") and not v[0].isdigit() and not any(c in v for c in "[]{},"):
        return v
    return json.dumps(v, ensure_ascii=False)


def yaml_dump(v, ind=0):
    pad, out = "  " * ind, []
    items = [(_yaml_scalar(k) + ":", x) for k, x in v.items()] if isinstance(v, dict) else [("-", x) for x in v]
    for head, x in items:
        if isinstance(x, dict) and x:
            body = yaml_dump(x, ind + 1)
            out.append(f"{pad}- {body.lstrip()}" if head == "-" else f"{pad}{head}\n{body}")
        elif isinstance(x, (list, tuple)) and any(isinstance(y, (dict, list)) for y in x):
            out.append(f"{pad}{head}\n{yaml_dump(x, ind + 1)}")
        elif isinstance(x, (list, tuple)):
            out.append(f"{pad}{head} [{', '.join(_yaml_scalar(y) for y in x)}]\n")
        elif isinstance(x, dict):
            out.append(f"{pad}{head} {{}}\n")
        elif isinstance(x, str) and "\n" in x and x == x.strip() and "\r" not in x and "\t" not in x:
            out.append(f"{pad}{head} |-\n" + "".join(f"{pad}  {ln}\n" if ln else "\n" for ln in x.split("\n")))
        else:
            out.append(f"{pad}{head} {_yaml_scalar(x)}\n")
    return "".join(out)


def yaml_load(text):
    raw = str(text).lstrip("\ufeff").splitlines()
    pos = [0]

    def bad(n, en, zh):
        raise ValueError(tr(f"YAML line {n + 1}: {en}", f"YAML 第 {n + 1} 行：{zh}"))

    def strip_comment(x):
        q = None
        i = 0
        while i < len(x):
            c = x[i]
            if q:
                if c == "\\" and q == '"':
                    i += 1
                elif c == q:
                    q = None
            elif c in "\"'" and (i == 0 or x[i - 1] in " [,:-"):
                q = c
            elif c == "#" and (i == 0 or x[i - 1] in " \t"):
                return x[:i].rstrip()
            i += 1
        return x.rstrip()

    def peek():
        """(indent, content) of the next line that has content, or None."""
        while pos[0] < len(raw):
            ln = raw[pos[0]]
            body = strip_comment(ln.lstrip(" "))
            if body and body != "---":
                if body[0] == "\t":
                    bad(pos[0], "use spaces, not tabs, for indentation", "缩进要用空格，不能用 Tab")
                return len(ln) - len(ln.lstrip(" ")), body
            pos[0] += 1
        return None

    def scalar(x, n):
        x = x.strip()
        if x[:1] == '"':
            try:
                v = json.loads(x)
            except ValueError:
                bad(n, "bad double-quoted text", "双引号文本有误")
            return v
        if x[:1] == "'":
            if not re.match(r"^'(?:[^']|'')*'$", x):
                bad(n, "bad single-quoted text", "单引号文本有误")
            return x[1:-1].replace("''", "'")
        if x[:1] == "[":
            if x[-1:] != "]":
                bad(n, "write a [list] on one line", "[列表] 要写在一行里")
            parts = re.findall(r"""\s*("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^,\[\]{}"']+)\s*(?:,|$)""", x[1:-1])
            if re.sub(r"""\s*("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^,\[\]{}"']+)\s*(?:,|$)""", "", x[1:-1]).strip():
                bad(n, "cannot read this list", "看不懂这个列表")
            return [scalar(y, n) for y in parts if y.strip()]
        if x == "{}":
            return {}
        if x[:1] in ("{", "&", "*", "!", "%", "@", "`"):
            bad(n, f"'{x[0]}' is not supported here; quote the text", f"这里不支持 '{x[0]}'；文本请加引号")
        if ": " in x or x.endswith(":"):
            bad(n, "text with ': ' needs quotes", "含有 ': ' 的文本要加引号")
        low = x.lower()
        if low in ("", "~", "null"):
            return None
        if low in ("true", "false"):
            return low == "true"
        if _YAML_NUM.match(x):
            return int(x) if re.match(r"^[-+]?\d+$", x) else float(x)
        return x

    def block_text(style, parent, n):
        if not re.match(r"^[|>][-+]?$", style):
            bad(n, "cannot read this text block", "看不懂这个文本块")
        lines, ind = [], None
        while pos[0] < len(raw):
            ln = raw[pos[0]]
            k = len(ln) - len(ln.lstrip(" "))
            if ln.strip():
                if k <= parent:
                    break
                ind = k if ind is None else ind
                if k < ind:
                    bad(pos[0], "wrong indentation", "缩进不对")
            lines.append(ln[ind or 0:] if ln.strip() else "")
            pos[0] += 1
        while lines and not lines[-1]:
            lines.pop()
        txt = "\n".join(lines) if style[0] == "|" else re.sub(r"(?<!\n)\n(?!\n)", " ", "\n".join(lines))
        return txt if style.endswith("-") or not txt else txt + "\n"

    def value(rest, ind, n, in_map):
        if rest is None or rest == "":
            nx = peek()
            if nx and (nx[0] > ind or (in_map and nx[0] == ind and re.match(r"^-(\s|$)", nx[1]))):
                return node(nx[0])
            return None
        if rest[0] in "|>":
            return block_text(rest, ind, n)
        v = scalar(rest, n)
        nx = peek()
        if nx and nx[0] > ind:
            bad(pos[0], "unexpected indentation (use | for text of several lines)", "多余的缩进（多行文本请用 |）")
        return v

    def node(ind):
        first = peek()[1]
        if re.match(r"^-(\s|$)", first):
            out = []
            while True:
                nx = peek()
                if not nx or nx[0] < ind or (nx[0] == ind and not re.match(r"^-(\s|$)", nx[1])):
                    return out
                if nx[0] != ind:
                    bad(pos[0], "wrong indentation", "缩进不对")
                n, body = pos[0], nx[1][1:]
                rest = body.strip()
                if rest and rest[0] not in "\"'[{|>" and _YAML_KEY.match(rest) or re.match(r"^([\"']).*\1\s*:(\s|$)", rest):
                    k = ind + 1 + len(body) - len(body.lstrip())   # "- key: v" starts a mapping: re-read it as one
                    raw[n] = " " * k + raw[n][k:]
                    out.append(node(k))
                else:
                    pos[0] += 1
                    out.append(value(rest, ind, n, False))
        out = {}
        while True:
            nx = peek()
            if not nx or nx[0] < ind:
                return out
            n = pos[0]
            if nx[0] != ind:
                bad(n, "wrong indentation", "缩进不对")
            m = _YAML_KEY.match(nx[1])
            if not m:
                bad(n, "expected 'key: value'", "应该是 '键: 值'")
            k = scalar(m.group(1), n) if m.group(1)[0] in "\"'" else m.group(1).strip()
            if k in out:
                bad(n, f"'{k}' appears twice", f"'{k}' 重复了")
            pos[0] += 1
            out[k] = value(m.group(2), ind, n, True)

    nx = peek()
    if not nx:
        return {}
    v = node(nx[0])
    if peek():
        bad(pos[0], "wrong indentation", "缩进不对")
    return v


# ----------------------------------------------------------------------------
# Claude Code usage: every machine runs its own ccusage and reports days × models; the server adds them up
# ----------------------------------------------------------------------------
USAGE_KEYS = ("in", "out", "cw", "cr", "cost")   # input, output, cache write, cache read tokens; US dollars
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def find_ccusage():
    """(command, PATH) for ccusage. Never downloads anything: it has to be installed, or left in npx's cache."""
    home = Path.home()
    dirs = [str(home / ".local/bin"), str(home / ".bun/bin"), str(home / ".npm-global/bin"), "/opt/homebrew/bin", "/usr/local/bin"]
    dirs += sorted((str(p) for p in home.glob(".nvm/versions/node/*/bin")), reverse=True)
    path = os.pathsep.join([os.environ.get("PATH", "")] + dirs)
    conf = load_client_conf().get("ccusage")
    if conf:
        return (conf if isinstance(conf, list) else shlex.split(str(conf))), path
    exe = shutil.which("ccusage", path=path)
    if not exe:
        cached = sorted(home.glob(".npm/_npx/*/node_modules/.bin/ccusage"), key=lambda p: p.stat().st_mtime)
        exe = str(cached[-1]) if cached else None
    return ([exe] if exe else None), path


def claude_dirs(home=None, win_users=Path("/mnt/c/Users")):
    """Every Claude Code data directory of this machine: ~/.claude, the ones for other accounts (~/.claude-work), and inside
    WSL also those of the Windows side. "claude_dirs" in client.json replaces the list. ccusage counts a message once even
    if two directories hold it."""
    conf = load_client_conf().get("claude_dirs")
    if conf:
        return [str(Path(p).expanduser()) for p in ([conf] if isinstance(conf, str) else conf)]
    home = home or Path.home()
    cand = [Path(p).expanduser() for p in os.environ.get("CLAUDE_CONFIG_DIR", "").split(",") if p.strip()]
    cand += [home / ".claude", home / ".config/claude"] + sorted(home.glob(".claude-*"))
    if is_wsl():
        cand += sorted(win_users.glob("*/.claude"))
    out, seen = [], set()
    for d in cand:
        try:
            real = (d / "projects").resolve()
            if real in seen or not real.is_dir() or "," in str(d):
                continue
        except OSError:   # another Windows user's directory
            continue
        seen.add(real)
        out.append(str(d))
    return out


def parse_ccusage(d):
    """`ccusage claude daily --json --breakdown` → {day: {model: {in, out, cw, cr, cost[, unpriced]}}}"""
    days = {}
    for r in d.get("daily") or []:
        day = str(r.get("date") or r.get("period") or "")
        if not DAY_RE.match(day):
            continue
        rows = r.get("modelBreakdowns") or [dict(r, modelName=tr("(all models)", "（全部模型）"), cost=r.get("totalCost"))]
        for m in rows:
            e = days.setdefault(day, {}).setdefault(str(m.get("modelName") or "?"), dict.fromkeys(USAGE_KEYS, 0))
            for k, src in (("in", "inputTokens"), ("out", "outputTokens"), ("cw", "cacheCreationTokens"),
                           ("cr", "cacheReadTokens"), ("cost", "cost")):
                e[k] += m.get(src) or 0
            if m.get("missingPricing") or (not m.get("cost") and (m.get("outputTokens") or 0) > 0):
                e["unpriced"] = True
    return days


def collect_usage(since_days=None, timeout=300):
    cmd, path = find_ccusage()
    if not cmd:
        raise RuntimeError(tr("ccusage not found: install it with `npm install -g ccusage`, or set \"ccusage\" in client.json",
                              "没找到 ccusage：用 `npm install -g ccusage` 安装，或在 client.json 里写 \"ccusage\""))
    args = ["daily", "--json", "--breakdown"]
    if since_days:
        args += ["--since", time.strftime("%Y%m%d", time.localtime(now() - since_days * 86400))]
    err, env = "", dict(os.environ, PATH=path, NO_COLOR="1")
    dirs = claude_dirs()
    if dirs:
        env["CLAUDE_CONFIG_DIR"] = ",".join(dirs)
    for pre in (["claude"], []):   # ccusage 18 and older has no `claude` subcommand (it only knows Claude Code)
        r = subprocess.run(cmd + pre + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, env=env,
                           preexec_fn=(lambda: os.nice(10)) if hasattr(os, "nice") else None)
        if r.returncode == 0:
            try:
                return parse_ccusage(json.loads(r.stdout.decode("utf-8", "replace")))
            except ValueError:
                err = "not JSON"
        else:
            err = r.stderr.decode("utf-8", "replace").strip()[-200:]
    raise RuntimeError(f"ccusage: {err}")


def usage_loop(c, args, minutes):
    """Runs in the node daemon. `minutes` is a one-item list the main loop keeps in step with the pool's usage_minutes."""
    last, full, said = 0, False, None
    while True:
        m = minutes[0]
        if m and now() - last >= m * 60:
            last = now()
            try:
                days = collect_usage(3 if full else None)
                r = c.post("/api/usage", {"host": args.host, "hostname": socket.gethostname(), "days": days}, timeout=20)
                full = full or bool(r.get("ok"))
                msg = None if r.get("ok") else str(r.get("error"))
            except Exception as e:
                msg = str(e)
            if msg != said:
                print(f"[node] usage: {msg or 'reported'}", flush=True)
                said = msg
        time.sleep(15)


# ----------------------------------------------------------------------------
# Pure logic: may a lendable desktop be lent right now, must it be reclaimed? (separate for tests)
# ----------------------------------------------------------------------------

def strip_exe(name) -> str:
    low = str(name).strip().lower()
    return low[:-4] if low.endswith(".exe") else low


def detect_game(win: dict | None, oc: dict):
    """From one Windows sample, decide whether the owner is using the GPU. Returns (program, 3D %, why) or None.

    why: name = on the "counts as me" list; util = any program with high 3D load; fullscreen = fullscreen
    foreground program with 3D load; steam = Steam reports a running game and something uses 3D.
    Programs on the ignore list (video players, ...) never count.
    """
    if not win:
        return None
    ignore = WIN_IGNORE | {strip_exe(n) for n in (oc.get("ignore_names") or [])}
    names = {strip_exe(n) for n in (oc.get("game_names") or [])}
    fg = strip_exe(win.get("fg") or "")
    fs = bool(win.get("fs"))
    steam = bool(win.get("steam_app"))
    hi, lo = float(oc.get("game_util", 30)), float(oc.get("fullscreen_util", 10))
    best = None
    for p in win.get("procs") or []:
        name = str(p.get("name") or "")
        low = strip_exe(name)
        util = float(p.get("util") or 0)
        if low in names:
            why = "name"
        elif low in ignore:
            continue
        elif fs and low == fg and low not in BROWSERS and util >= lo:
            why = "fullscreen"
        elif steam and util >= lo:
            why = "steam"
        elif util >= hi:
            why = "util"
        else:
            continue
        if best is None or util > best[1]:
            best = (name, util, why)
    return best


def track_seen_apps(rt: dict, win: dict | None, t: float):
    """Remember Windows programs that used the GPU in the last 24 h (the dashboard can mark them "counts as me"/"ignore")."""
    seen = rt.setdefault("seen", {})
    for p in (win or {}).get("procs") or []:
        low = strip_exe(p.get("name") or "")
        util = float(p.get("util") or 0)
        if not low or low in WIN_IGNORE or util < 5:
            continue
        e = seen.setdefault(low, {"name": p.get("name"), "max_util": 0, "first": t})
        e["max_util"] = max(e["max_util"], util)
        e["util"] = util
        e["last"] = t
    for k in [k for k, e in seen.items() if t - e.get("last", t) > 86400]:
        del seen[k]


def owner_state(oc: dict, rt: dict, win: dict | None, win_age: float | None, t: float) -> dict:
    """Return {accept: may take new work, preempt: reclaim running work, reason, game}.

    rt keeps detection state across calls (game_first, game_last, game_name, seen) and is updated.
    """
    fresh = win is not None and win_age is not None and win_age <= WIN_STALE
    game = detect_game(win, oc) if fresh else None
    if fresh and rt.get("seen_ts") != win.get("ts"):
        track_seen_apps(rt, win, t)
        rt["seen_ts"] = win.get("ts")
    if game:
        if not rt.get("game_first"):
            rt["game_first"] = t
        rt["game_name"], rt["game_util"], rt["game_why"] = game
    else:
        rt["game_first"] = None
    # name list / fullscreen / Steam are strong signals and apply at once; 3D load alone must last
    # GAME_CONFIRM seconds so a short spike does not reclaim the GPU
    game_on = bool(game) and (game[2] != "util" or t - rt["game_first"] >= GAME_CONFIRM)
    if game_on:
        rt["game_last"] = t
    cooling = (not game_on and rt.get("game_last")
               and t - rt["game_last"] < float(oc.get("game_cooldown_minutes", 5)) * 60)

    mode = oc.get("mode", "auto")
    out = {"accept": False, "preempt": False, "reason": "", "game": None, "mode": mode,
           "idle_s": (win or {}).get("idle_s") if fresh else None, "win_ok": fresh,
           "fg": (win or {}).get("fg") if fresh else None}
    if game_on:
        out["game"] = {"name": rt.get("game_name"), "util": rt.get("game_util"), "why": rt.get("game_why")}
    if mode == "owner":
        out.update(reason=tr("you set \"I'm using it\"", "你锁定了“我在用”"), preempt=True)
        return out
    why_txt = {"name": tr("on your list", "在你的名单里"), "util": tr("high 3D load", "3D 占用高"),
               "fullscreen": tr("fullscreen", "全屏运行"), "steam": tr("Steam game", "Steam 游戏")}
    if game_on and oc.get("preempt_on_game", True):
        out.update(reason=tr(f"you are using the GPU: {rt.get('game_name')} "
                             f"({why_txt.get(rt.get('game_why'), '')}, 3D {rt.get('game_util', 0):.0f}%)",
                             f"检测到你在用 GPU：{rt.get('game_name')}"
                             f"（{why_txt.get(rt.get('game_why'), '')}，3D {rt.get('game_util', 0):.0f}%）"),
                   preempt=True)
        return out
    if cooling:
        left = float(oc.get("game_cooldown_minutes", 5)) * 60 - (t - rt["game_last"])
        out.update(reason=tr(f"you just stopped using the GPU; cooling down ({fmt_dur(left)} left)",
                             f"你刚停用 GPU，冷却中（还剩 {fmt_dur(left)}）"))
        return out
    if mode == "lent":
        out.update(accept=True, reason=tr("you lent it out", "你手动借出了"))
        return out
    # auto
    if not fresh:
        out.update(reason=tr("no Windows status (sampler offline); auto mode does not lend for now",
                             "读不到 Windows 状态（采样器离线），自动模式下暂不借出"))
        return out
    idle = float(win.get("idle_s") or 0)
    if oc.get("lend_when", "gpu") == "gpu":
        out.update(accept=True, reason=tr("you're not gaming or using the GPU, so it's lent",
                                          "你没在打游戏或用 GPU，自动借出"))
        return out
    need = float(oc.get("idle_minutes", 10)) * 60
    if idle >= need:
        out.update(accept=True, reason=tr(f"you've been away {fmt_dur(idle)}, so it's lent",
                                          f"你已离开 {fmt_dur(idle)}，自动借出"))
    else:
        out.update(reason=tr(f"you're at the computer (last input {fmt_dur(idle)} ago; lends after {fmt_dur(need)} idle)",
                             f"你在用电脑（{fmt_dur(idle)} 前有操作；空闲满 {fmt_dur(need)} 后借出）"),
                   preempt=bool(oc.get("preempt_when_active")))
    return out


# ----------------------------------------------------------------------------
# Scheduler
# ----------------------------------------------------------------------------

def gpu_why(g, taken, mem_mb) -> str:
    if g["state"] == "leased":
        return tr("leased", "已租出")
    if g["state"] == "unmanaged":
        return tr("used by an unregistered process", "被未登记进程占用")
    if g["state"] == "reserved":
        return tr("not open to the pool", "不对池开放")
    if g["state"] == "owner":
        return tr(f"the owner is using it ({g.get('owner_by')})", f"主人在用（{g.get('owner_by')}）")
    if g["index"] in taken:
        return tr("held for someone earlier in the queue", "留给排在前面的人")
    return tr(f"free VRAM {g['free_mb'] / 1024:.1f}GB < needed {mem_mb / 1024:.0f}GB",
              f"空闲显存 {g['free_mb'] / 1024:.1f}GB < 需要 {mem_mb / 1024:.0f}GB")


def msg_leases(r):
    """All leases tied to one message recipient (one agent may hold several)."""
    return [x for x in [r.get("lease")] + list(r.get("leases") or []) if x]


class Pool:
    def __init__(self, conf_dir: Path, state_dir: Path):
        self.lock = threading.RLock()
        self.conf_dir, self.state_dir = conf_dir, state_dir
        self.conf_path = conf_dir / "pool.json"
        self.server_conf_path = conf_dir / "server.json"
        self.state_path = state_dir / "leases.json"
        self.events_path = state_dir / "events.jsonl"
        self.conf = self._load_conf()
        set_lang(self.conf.get("lang"))
        self.server_conf = self._load_server_conf()
        self.leases: dict = {}
        self.waiters: list = []
        self.nodes: dict = {}      # host -> {"ts", "report"}
        self.slurm: dict = {}      # host -> {"ts", "ok", "err", ...}
        self.rt: dict = collections.defaultdict(dict)
        self.owner_cache: dict = {}
        self.owner_evented: dict = {}
        self.node_online: dict = {}
        self.events = collections.deque(maxlen=400)
        self.alerts: dict = {}     # id -> {id, key, msg, by, host, ts, auto}
        self.gpu_active: dict = {} # (host, idx) -> last time util was >= 5%; in memory only, so idle time
        self.boot = now()          # is counted from server start at most (a restart must not make every lease look idle)
        self.offline_since: dict = {}
        self.history: dict = {}    # "host/idx" -> [[ts, util, mem_used, mem_total, label, temp, power], ...]
        self.hist_meta: dict = {}  # "host/idx" -> {"host", "index", "name"}
        self.last_hist = 0.0
        self.projects: dict = {}   # project -> {"slot": 0..7 or None, "last": ts}
        self.history_path = state_dir / "history.json"
        self.live: dict = {}         # "host/idx" -> deque[[ts, util, mem_used, temp, power]]
        self.host_live: dict = {}    # host -> deque[[ts, cpu, mem_used, mem_total, load1]]
        self.host_history: dict = {} # host -> [[ts, cpu, mem_used, mem_total, load1]] (per minute)
        self.messages: list = []     # instant messages from the owner to agents
        self.agents: dict = {}       # recently seen agents: key -> {holder, session, project, origin, kind, first, last}
        self.demands: dict = {}      # refused claims: remind the agent when matching GPUs free up
        self.free_since: dict = {}   # host -> since when the whole machine is free and lendable
        self.idle_notified: dict = {}
        self.stats_cache = (0, None)
        self.removed_waiters: set = set()
        self.usage_path = state_dir / "usage.json"
        self.usage: dict = {}        # machine -> {"ts", "hostname", "days": {day: {model: {in, out, cw, cr, cost}}}}
        self._agents_dirty = 0.0
        self._load_state()
        self._load_history()
        self._load_events()
        try:
            self.usage = json.loads(self.usage_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass
        except Exception:   # keep the damaged file: the next report would overwrite the history in it
            traceback.print_exc()
            self.usage_path.replace(self.usage_path.with_suffix(".damaged"))

    # ---------- persistence ----------
    def _load_conf(self):
        if self.conf_path.exists():
            conf = json.loads(self.conf_path.read_text(encoding="utf-8"))
        else:
            conf = json.loads(json.dumps(DEFAULT_POOL))
            atomic_write_json(self.conf_path, conf)
        migrated = False
        for k, v in DEFAULT_POOL.items():
            if k not in conf:
                conf[k] = json.loads(json.dumps(v))
                migrated = True
        for h in conf.get("hosts", {}).values():
            for k, v in HOST_DEFAULTS.get(h.get("kind"), {}).items():
                h.setdefault(k, json.loads(json.dumps(v)))
            if h.get("kind") == "slurm" and not h.get("gpu_name") and guess_gpu_name(h.get("label")):
                h["gpu_name"] = guess_gpu_name(h.get("label"))
                migrated = True
            if "owner" in h:
                oc = h["owner"]
                if isinstance(oc.get("kill_unmanaged"), bool):   # older versions used a boolean
                    oc["kill_unmanaged"] = "all" if oc["kill_unmanaged"] else "agents"
                for k, v in DEFAULT_OWNER.items():
                    oc.setdefault(k, v)
                if "idle_notify_minutes" not in h:   # tell agents when a lendable desktop sits idle 30 min
                    h["idle_notify_minutes"] = 30
                    migrated = True
        if not isinstance(conf.get("notes"), list) or conf.get("pool_notes"):   # old format: one text blob per scope
            conf["notes"] = conf["notes"] if isinstance(conf.get("notes"), list) else []
            by = conf.get("owner_name") or "owner"
            if conf.get("pool_notes"):
                conf["notes"].append({"id": new_id("N"), "scope": "global", "target": "", "text": conf["pool_notes"],
                                      "by": by, "ts": now(), "expires": None})
            for hid, h in conf.get("hosts", {}).items():
                if h.get("notes"):
                    conf["notes"].append({"id": new_id("N"), "scope": "host", "target": hid, "text": h["notes"],
                                          "by": by, "ts": now(), "expires": None})
                    h["notes"] = ""
            conf["pool_notes"] = ""
            migrated = True
        if migrated:
            atomic_write_json(self.conf_path, conf)
        return conf

    def _load_server_conf(self):
        if self.server_conf_path.exists():
            sc = json.loads(self.server_conf_path.read_text(encoding="utf-8"))
        else:
            sc = {"token": secrets.token_urlsafe(18), "port": DEFAULT_PORT}
        if not sc.get("agent_token") or not self.server_conf_path.exists():
            # token = owner (modes, policies, notes); agent_token = agents (claim, report). Agents only ever get
            # the agent token, so they cannot lend a desktop to themselves or change the rules.
            sc.setdefault("agent_token", secrets.token_urlsafe(18))
            atomic_write_json(self.server_conf_path, sc, private=True)
        return sc

    def set_password(self, pw):
        """The owner's dashboard password (for phones and other browsers). Only a salted PBKDF2 hash is kept, in
        server.json; an empty password removes it. Logging in with it gives the same cookie as the owner token."""
        pw = str(pw or "")
        with self.lock:
            if pw and len(pw) < 8:
                return {"ok": False, "error": tr("use at least 8 characters", "密码至少 8 个字符")}
            if pw:
                salt = secrets.token_bytes(16)
                h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, PW_ITER)
                self.server_conf["password"] = {"salt": salt.hex(), "hash": h.hex(), "iter": PW_ITER}
            else:
                self.server_conf.pop("password", None)
            atomic_write_json(self.server_conf_path, self.server_conf, private=True)
            self.event("config", tr("dashboard password set", "设置了面板密码") if pw
                       else tr("dashboard password removed", "删除了面板密码"))
            return {"ok": True, "password_set": bool(pw)}

    def check_password(self, pw):
        p = self.server_conf.get("password")
        if not p or not pw:
            return False
        h = hashlib.pbkdf2_hmac("sha256", str(pw).encode(), bytes.fromhex(p["salt"]), int(p.get("iter") or PW_ITER))
        return hmac.compare_digest(h.hex(), p["hash"])

    def owner_name(self):
        return self.conf.get("owner_name") or tr("owner", "主人")

    def slurm_user(self):
        return self.conf.get("slurm_user") or getpass.getuser()

    def host_slurm_user(self, hid):
        """The user name jobs run as on this cluster: the cluster's own slurm_user, else the pool's."""
        return (self.hosts.get(hid) or {}).get("slurm_user") or self.slurm_user()

    def mine_test(self, hid):
        """A function job -> True if the job counts as yours on this cluster. On a shared account
        (several people submit as one Slurm user) only the jobs gpool submitted count."""
        user = self.host_slurm_user(hid)
        if not (self.hosts.get(hid) or {}).get("shared_account"):
            return lambda j: j.get("user") == user
        ids = {l["jobid"] for l in self.leases.values() if l.get("host") == hid and l.get("jobid")}
        return lambda j: j.get("user") == user and j.get("id") in ids

    def other_user_label(self, user):
        """Someone else's job, shown by Slurm user. On a shared account that name can be yours: mark it."""
        return f"{user} (shared)" if user == self.slurm_user() else user

    def _load_state(self):
        if self.state_path.exists():
            try:
                d = json.loads(self.state_path.read_text(encoding="utf-8"))
                self.leases = d.get("leases", {})
                self.alerts = d.get("alerts", {})
                self.projects = d.get("projects", {})
                self.messages = d.get("messages", [])
                self.agents = d.get("agents", {})
                self.waiters = d.get("waiters", [])
                for w in self.waiters:   # after a restart, give queued clients time to come back
                    w["seen"] = now()
                    w.setdefault("order", w["created"])
                known = {l.get("project") for l in self.leases.values()}
                self.projects = {k: v for k, v in self.projects.items() if k in known}
            except Exception:
                self.leases = {}

    def _load_events(self):
        if self.events_path.exists():
            try:
                lines = self.events_path.read_text(encoding="utf-8").splitlines()[-400:]
                for ln in lines:
                    self.events.append(json.loads(ln))
            except Exception:
                pass

    def save_conf(self):
        atomic_write_json(self.conf_path, self.conf)

    def save_state(self):
        atomic_write_json(self.state_path, {"leases": self.leases, "alerts": self.alerts,
                                            "projects": self.projects, "messages": self.messages,
                                            "agents": self.agents, "waiters": self.waiters})

    def _load_history(self):
        try:
            d = json.loads(self.history_path.read_text(encoding="utf-8"))
            cut = now() - HIST_KEEP
            self.history = {k: [p for p in v if p[0] >= cut] for k, v in d.get("history", {}).items()}
            self.hist_meta = d.get("meta", {})
            self.host_history = {k: [p for p in v if p[0] >= cut] for k, v in d.get("hosts", {}).items()}
        except Exception:
            pass

    def save_history(self):
        try:
            atomic_write_json(self.history_path, {"history": self.history, "meta": self.hist_meta,
                                                  "hosts": self.host_history})
        except Exception:
            traceback.print_exc()

    # ---------- project color slots: smallest free slot on first sight, freed after 7 idle days ----------
    def project_seen(self, proj, t=None):
        if not proj:
            return
        t = t or now()
        e = self.projects.get(proj)
        if e is None:
            for k in [k for k, v in self.projects.items() if t - v.get("last", t) > 7 * 86400]:
                del self.projects[k]
            used = {v.get("slot") for v in self.projects.values()}
            free = [i for i in range(N_SLOTS) if i not in used]
            e = self.projects[proj] = {"slot": free[0] if free else None, "first": t}
        e["last"] = t

    # ---------- GPU history (one point per minute, for the timeline and charts) ----------
    def _slurm_lease(self, host, jobid):
        for l in self.leases.values():
            if l.get("jobid") == jobid and l["host"] == host:
                return l
        return None

    def record_history(self, t):
        me = self.slurm_user()
        for l in self.active_leases():
            self.project_seen(l.get("project"), t)
        for hid, h in self.hosts.items():
            if h["kind"] == "local":
                gpus = self.local_gpu_view(hid)
                if gpus is None:
                    continue
                for g in gpus:
                    if g["state"] == "leased":
                        l = self.leases.get(g["holders"][0], {})
                        label = f"L|{l.get('project') or '?'}|{l.get('holder', '')}|{l.get('purpose', '')}"
                        self.project_seen(l.get("project"), t)
                    elif g["state"] == "unmanaged":
                        u = g["unmanaged"][0] if g["unmanaged"] else {}
                        label = f"U|{u.get('kind') or '?'}|{(u.get('cmd') or '')[:80]}"
                    elif g["state"] == "owner":
                        label = f"O|{g.get('owner_by') or ''}"
                    else:
                        label = ""
                    key = f"{hid}/{g['index']}"
                    self.hist_meta[key] = {"host": hid, "index": g["index"], "name": g.get("name")}
                    self.history.setdefault(key, []).append(
                        [int(t), g.get("util", 0), g.get("mem_used", 0), g.get("mem_total", 0), label,
                         g.get("temp"), g.get("power")])
                sy = (self.node_report(hid) or {}).get("sys") or {}
                if sy.get("mem_total"):
                    self.host_history.setdefault(hid, []).append(
                        [int(t), sy.get("cpu"), sy.get("mem_used"), sy.get("mem_total"), (sy.get("load") or [None])[0]])
            else:
                s = self.slurm.get(hid) or {}
                if not s.get("ok") or now() - s.get("ts", 0) > 3 * SLURM_POLL:
                    continue
                jobs = {j["id"]: j for j in s.get("jobs", [])}
                mine = self.mine_test(hid)
                for g in s.get("gpus", []):
                    j = jobs.get(g.get("job"))
                    l = self._slurm_lease(hid, j["id"]) if j else None
                    if l:   # labels say `me` (the pool's user) even where the cluster user name differs
                        label = f"S|{l.get('project') or '?'}|{me}|{l.get('purpose') or j.get('name', '')}|{j['id']}"
                    elif j and mine(j):   # your own job that did not go through gpool: "unregistered"
                        label = f"U|slurm|{j.get('name', '')} (job {j['id']})"
                    elif j:
                        u = self.other_user_label(j["user"])
                        label = f"S|{u}|{u}|{j.get('name', '')}|{j['id']}"
                    else:
                        label = ""
                    key = f"{hid}/{g['index']}"
                    self.hist_meta[key] = {"host": hid, "index": g["index"], "name": g.get("name") or h.get("gpu_name") or "GPU"}
                    self.history.setdefault(key, []).append(
                        [int(t), g.get("util", 0), g.get("mem_used", 0), g.get("mem_total", 0), label,
                         g.get("temp"), g.get("power")])
                sy = s.get("sys") or {}
                if sy.get("mem_total"):
                    self.host_history.setdefault(hid, []).append(
                        [int(t), sy.get("cpu"), sy.get("mem_used"), sy.get("mem_total"), (sy.get("load") or [None])[0]])
        cut = t - HIST_KEEP
        for store in (self.history, self.host_history):
            for k in list(store):
                v = store[k]
                if v and v[0][0] < cut:
                    store[k] = [p for p in v if p[0] >= cut]

    def history_view(self, hours=12):
        """Downsample into time buckets (about 360 points per GPU): [bucket start, avg util, max VRAM, label index]."""
        hours = max(0.5, min(float(hours), HIST_KEEP / 3600))
        cut = now() - hours * 3600
        step = max(HIST_STEP, int(hours * 3600 / 360) // HIST_STEP * HIST_STEP)
        labels, idx = [], {}
        out = []
        order = list(self.hosts)
        for key in sorted(self.history, key=lambda k: (order.index(k.split("/")[0]) if k.split("/")[0] in order
                                                       else 99, int(k.split("/")[1]) if k.split("/")[1].isdigit() else 0)):
            if key.split("/")[0] not in self.hosts:
                continue
            buckets = {}
            for p in self.history[key]:
                ts, u, m, mt, lab = p[:5]
                if ts < cut:
                    continue
                b = buckets.setdefault(int(ts // step * step), [0, 0, 0, lab, [], []])
                b[0] += u or 0
                b[1] += 1
                b[2] = max(b[2], m or 0)
                b[3] = lab
                if len(p) > 5 and p[5] is not None:
                    b[4].append(p[5])
                if len(p) > 6 and p[6] is not None:
                    b[5].append(p[6])
            pts = []
            for bt in sorted(buckets):
                su, n, m, lab, tp, pw = buckets[bt]
                if lab not in idx:
                    idx[lab] = len(labels)
                    labels.append(lab)
                pts.append([bt, round(su / n), m, idx[lab], round(sum(tp) / len(tp)) if tp else None,
                            round(sum(pw) / len(pw)) if pw else None])
            v = self.history[key]
            out.append(dict(self.hist_meta.get(key, {}), key=key, mem_total=(v[-1][3] if v else 0), points=pts))
        return {"step": step, "hours": hours, "labels": labels, "gpus": out, "now": now()}

    def event(self, kind, msg, host=None, lease=None):
        e = {"ts": now(), "kind": kind, "msg": msg, "host": host, "lease": lease}
        self.events.append(e)
        try:
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.events_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
            if self.events_path.stat().st_size > 4_000_000:
                lines = self.events_path.read_text(encoding="utf-8").splitlines()[-2000:]
                self.events_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception:
            pass

    # ---------- helpers ----------
    @property
    def hosts(self) -> dict:
        return self.conf["hosts"]

    def resolve_host(self, name: str | None):
        if not name:
            return None
        low = name.lower()
        for hid, h in self.hosts.items():
            if low == hid.lower() or low in [a.lower() for a in h.get("aliases", [])]:
                return hid
        for hid, h in self.hosts.items():
            if low in [a.lower() for a in h.get("hostnames", [])]:
                return hid
        return None

    def host_of_hostname(self, hostname: str | None):
        if not hostname:
            return None
        low = hostname.lower()
        for hid, h in self.hosts.items():
            if low == hid.lower() or low in [a.lower() for a in h.get("hostnames", [])]:
                return hid
        return None

    def active_leases(self, host=None):
        return [l for l in self.leases.values()
                if l["status"] in ACTIVE and (host is None or l["host"] == host)]

    def node_report(self, host):
        n = self.nodes.get(host)
        if not n or now() - n["ts"] > NODE_STALE:
            return None
        return n["report"]

    def win_sample(self, host):
        rep = self.node_report(host)
        if not rep or not rep.get("windows"):
            return None, None
        w = rep["windows"]
        recv = (self.nodes.get(host) or {}).get("ts", now())
        if w.get("age") is not None:
            return w, float(w["age"]) + (now() - recv)
        return w, (now() - w.get("ts", 0)) if w.get("ts") else None

    def owner_of(self, host, t=None):
        h = self.hosts[host]
        oc = h.get("owner")
        if not oc:
            return None
        win, age = self.win_sample(host)
        st = owner_state(oc, self.rt[host], win, age, t or now())
        self.owner_cache[host] = st
        return st

    # ---------- local GPU view ----------
    def local_gpu_view(self, host):
        """Per GPU: VRAM, utilization, and who holds it (lease / unregistered process / free)."""
        rep = self.node_report(host)
        if not rep:
            return None
        h = self.hosts[host]
        allowed = h.get("gpus_allowed")
        leases = self.active_leases(host)
        active_ids = {l["id"] for l in leases}
        gpus = []
        wsl = rep.get("wsl")
        for g in rep.get("gpus", []):
            idx = g["index"]
            holders = [l for l in leases if idx in (l.get("gpus") or [])]
            unmanaged = []
            if wsl is not None:
                for p in wsl.get("procs", []):
                    if p.get("lease") in active_ids:
                        continue
                    unmanaged.append(p)
            else:
                for p in g.get("procs", []):
                    if p.get("lease") in active_ids:
                        continue
                    if (p.get("mem_mb") or 0) >= 256:
                        unmanaged.append(p)
                if not g.get("procs_known", True) and not holders and g.get("mem_used", 0) >= BUSY_MEM_MB:
                    unmanaged.append({"pid": None, "cmd": tr("(unknown process)", "(未知进程)"), "mem_mb": g.get("mem_used")})
            reserve = float((h.get("owner") or {}).get("vram_reserve_gb") or 0) * 1024
            free_mb = max(0, (g.get("mem_total") or 0) - (g.get("mem_used") or 0) - reserve)
            state = "free"
            if holders:
                state = "leased"
            elif unmanaged:
                state = "unmanaged"
            if allowed is not None and idx not in allowed:
                state = "reserved" if state == "free" else state
            owner_by = None
            if state == "free" and h.get("owner"):
                st = self.owner_cache.get(host) or {}
                if st.get("game") or st.get("preempt"):
                    state = "owner"
                    owner_by = (st.get("game") or {}).get("name") or self.owner_name()
            gpus.append(dict(g, state=state, holders=[l["id"] for l in holders],
                             unmanaged=unmanaged, free_mb=free_mb, owner_by=owner_by))
        return gpus

    # ---------- Slurm view ----------
    def slurm_view(self, host):
        s = self.slurm.get(host)
        h = self.hosts[host]
        total = int(h.get("gpus_total") or len((s or {}).get("gpus") or []) or 1)
        if not s or not s.get("ok"):
            return None
        me = self.slurm_user()
        jobs = s.get("jobs", [])
        alloc = sum(j["gpus"] for j in jobs if j["state"] == "RUNNING")
        pend = sum(j["gpus"] for j in jobs if j["state"] == "PENDING")
        node_state = (s.get("node_state") or "").lower()
        down = any(k in node_state for k in ("drain", "down", "fail", "maint"))
        idle = 0 if down else max(0, total - alloc)
        mine = self.mine_test(host)
        my_jobs = [j for j in jobs if mine(j)]
        my_gpus = sum(j["gpus"] for j in my_jobs)
        seen = {j["id"] for j in jobs}
        # gpool jobs just submitted that Slurm has not listed yet count too
        inflight = 0
        for l in self.active_leases(host):
            if l.get("jobid") and l["jobid"] in seen:
                continue
            if l["status"] in ("submitting", "queued", "running"):
                inflight += l.get("n", 1)
        users = collections.defaultdict(lambda: {"running": 0, "pending": 0})
        for j in jobs:   # keyed by the pool's user name for your jobs, so the dashboard sees them as yours
            u = me if mine(j) else self.other_user_label(j["user"])
            users[u]["running" if j["state"] == "RUNNING" else "pending"] += j["gpus"]
        t = now()
        jmap = {j["id"]: j for j in jobs}
        gview = []
        for g in s.get("gpus", []):
            g = dict(g)
            j = jmap.get(g.get("job"))
            if j:
                g["end_ts"] = j.get("end_ts")
                g["name"] = j.get("name")   # the job name (the UI shows it on the tile)
                last = max(j.get("start_ts") or 0, self.boot, self.gpu_active.get((host, g["index"], g.get("job")), 0))
                g["idle_for"] = (t - last) if last else None
                g["idle_warn"] = bool(g["idle_for"] and g["idle_for"] > IDLE_WARN and mine(j))
                g["user"] = me if mine(j) else self.other_user_label(j["user"])
            g["gpu_name"] = h.get("gpu_name") or "GPU"
            gview.append(g)
        ends = sorted(j["end_ts"] for j in jobs if j["state"] == "RUNNING" and j.get("end_ts"))
        return {"total": total, "alloc": alloc, "pending": pend, "idle": idle, "down": down,
                "node_state": s.get("node_state"), "effective_idle": max(0, idle - pend - inflight),
                "my_gpus": my_gpus + inflight, "users": dict(users), "jobs": jobs,
                "next_free_ts": ends[0] if ends and idle == 0 else None,
                "gpus": gview, "ts": s["ts"]}

    # ---------- scheduling ----------
    def candidates(self, req: dict, reserved: dict):
        """Return (feasible placements sorted by preference, why each host is not usable)."""
        n = int(req.get("gpus", 1))
        mem_mb = float(req.get("mem_gb") or 0) * 1024
        want = req.get("hosts") or []
        kinds = req.get("kinds") or ["local", "slurm"]
        allow_pre = req.get("allow_preemptible", True)
        est = req.get("est_hours")
        types = [str(x).lower() for x in req.get("gpu_type") or [] if str(x).strip()]
        type_ok = lambda name: not types or any(x in str(name or "").lower() for x in types)
        out, why = [], {}
        cap, proj = self.conf.get("max_gpus_per_project"), req.get("project")
        if cap is not None and proj:
            held = sum(len(l.get("gpus") or []) if l["kind"] == "local" else int(l.get("n") or 0)
                       for l in self.active_leases() if l.get("project") == proj)
            held += sum(x for k, v in reserved.items() if k == "_proj" for (p, x) in v if p == proj)
            if held + n > int(cap):
                msg = tr(f"project {proj} may hold at most {cap} GPUs at once and already holds {held}",
                         f"项目 {proj} 同时最多 {cap} 张卡，已经占了 {held} 张")
                return [], {hid: msg for hid in self.hosts if (not want or hid in want)}
        for hid, h in self.hosts.items():
            if want and hid not in want:
                continue
            if h.get("kind") not in kinds:
                continue
            if not h.get("enabled", True):
                why[hid] = tr("disabled by policy", "已在策略中停用")
                continue
            if types and h["kind"] == "slurm" and not type_ok(h.get("gpu_name") or h.get("label")):
                why[hid] = tr(f"GPU type {h.get('gpu_name') or 'unknown'} doesn't match {','.join(types)}",
                              f"显卡型号 {h.get('gpu_name') or '未知'} 不符合 {','.join(types)}")
                continue
            if h["kind"] == "local":
                if h.get("preemptible") and not allow_pre:
                    why[hid] = tr("the owner may reclaim it at any time and you asked for --no-preempt",
                                  "可被主人收回，而你要求 --no-preempt")
                    continue
                gpus = self.local_gpu_view(hid)
                if gpus is None:
                    why[hid] = tr("node offline (gpool node is not reporting)", "节点离线（gpool node 没在上报）")
                    continue
                if h.get("owner"):
                    st = self.owner_of(hid)
                    if not st["accept"]:
                        why[hid] = st["reason"]
                        continue
                if est and h.get("max_lease_hours") and float(est) > float(h["max_lease_hours"]):
                    why[hid] = tr(f"at most {h['max_lease_hours']}h per lease, you asked for {est}h",
                                  f"单次最长 {h['max_lease_hours']}h，你申请了 {est}h")
                    continue
                taken = reserved.get(hid, set())
                if types and not any(type_ok(g.get("name")) for g in gpus):
                    why[hid] = tr(f"no GPU of type {','.join(types)} here", f"这里没有 {','.join(types)} 型号的卡")
                    continue
                free = [g for g in gpus if g["state"] == "free" and g["index"] not in taken
                        and g["free_mb"] >= mem_mb and type_ok(g.get("name"))]
                if len(free) < n:
                    busy = [f"GPU{g['index']} {gpu_why(g, taken, mem_mb)}" for g in gpus if g not in free]
                    why[hid] = tr(f"needs {n} free GPU(s) with enough VRAM, has {len(free)} (" + "; ".join(busy) + ")",
                                  f"需要 {n} 张空闲且显存够的卡，只有 {len(free)} 张（" + "，".join(busy) + "）")
                    continue
                free.sort(key=lambda g: g["free_mb"])  # use the tightest fit first
                pick = free[:n]
                waste = min(g["free_mb"] for g in pick) - mem_mb
                out.append({"host": hid, "kind": "local", "gpus": [g["index"] for g in pick],
                            "gpu_names": [g.get("name") for g in pick],
                            "mem_budget_mb": min(g["free_mb"] for g in pick),
                            "score": (0, 1 if h.get("preemptible") else 0, h.get("priority", 9), waste)})
            else:
                sv = self.slurm_view(hid)
                if sv is None:
                    err = (self.slurm.get(hid) or {}).get("err") or tr("no Slurm status yet", "还没拿到 Slurm 状态")
                    why[hid] = tr(f"Slurm status unknown: {err}", f"Slurm 状态未知：{err}")
                    continue
                if sv["down"]:
                    why[hid] = tr(f"node state {sv['node_state']} (drain/down)", f"节点状态 {sv['node_state']}（drain/down）")
                    continue
                per_job = int(h.get("gpus_per_node") or sv["total"])
                if n > per_job:
                    why[hid] = tr(f"at most {per_job} GPUs per job", f"一个作业最多 {per_job} 卡")
                    continue
                if mem_mb > float(h.get("gpu_mem_gb") or 0) * 1024 > 0:
                    why[hid] = tr(f"only {h.get('gpu_mem_gb')}GB per GPU", f"单卡显存只有 {h.get('gpu_mem_gb')}GB")
                    continue
                if est and h.get("max_hours") and float(est) > float(h["max_hours"]):
                    why[hid] = tr(f"at most {h['max_hours']}h", f"最长 {h['max_hours']}h")
                    continue
                yt = [u for u in h.get("yield_to") or [] if sv["users"].get(u, {}).get("pending", 0) > 0]
                if yt:
                    why[hid] = tr(f"yielding: {','.join(yt)} has jobs waiting", f"让路：{','.join(yt)} 有作业在排队")
                    continue
                cap = h.get("max_gpus")
                extra = sum(x for (hh, x) in reserved.get("_slurm", []) if hh == hid)
                if cap is not None and sv["my_gpus"] + extra + n > int(cap):
                    why[hid] = tr(f"cap {cap} GPUs, you already hold/queue {sv['my_gpus'] + extra}",
                                  f"上限 {cap} 卡，你已占/排队 {sv['my_gpus'] + extra} 卡")
                    continue
                now_ok = sv["effective_idle"] - extra >= n
                out.append({"host": hid, "kind": "slurm", "gpus": [], "n": n,
                            "starts_now": now_ok,
                            "queue_note": tr("GPUs are free, it should start right away", "有空卡，应该马上开跑") if now_ok else
                            tr(f"will wait in the Slurm queue ({sv['idle']} free, {sv['pending']} GPUs queued ahead)",
                               f"会在 Slurm 里排队（空卡 {sv['idle']}，前面排队 {sv['pending']} 卡）"),
                            "score": (0 if now_ok else 1, 0, h.get("priority", 9),
                                      sv["pending"] + sv["alloc"])})
        out.sort(key=lambda c: c["score"])
        return out, why

    def _reserve(self, reserved, cand, project=None):
        if cand["kind"] == "local":
            reserved.setdefault(cand["host"], set()).update(cand["gpus"])
        else:
            reserved.setdefault("_slurm", []).append((cand["host"], cand["n"]))
        if project:   # for max_gpus_per_project: GPUs promised to earlier waiters of the same project
            reserved.setdefault("_proj", []).append((project, len(cand["gpus"]) if cand["kind"] == "local" else cand["n"]))

    def claim(self, req: dict) -> dict:
        with self.lock:
            t = now()
            self.housekeep(t)
            wid = req.get("waiter_id")
            if wid and wid in self.removed_waiters:
                return {"ok": False, "queued": False, "removed": True, "why": {},
                        "error": tr("the owner removed you from the queue (see `gpool inbox` for why)",
                                    "主人把你移出了排队（gpool inbox 看原因）")}
            key = req.get("key")
            if key:
                same = [l for l in self.active_leases() if l.get("key") == key and l.get("project") == req.get("project")]
                if same:
                    return {"ok": True, "duplicate": True, "lease": self.lease_public(same[0]),
                            "notes": self.lease_notes(same[0])}
                if not wid:
                    other = next((x for x in self.waiters if x["req"].get("key") == key
                                  and x["req"].get("project") == req.get("project")), None)
                    if other:
                        return {"ok": False, "queued": False, "duplicate": True, "waiter_id": other["id"], "why": {},
                                "error": tr(f"a request with --key {key} is already queued ({other['id']})",
                                            f"带 --key {key} 的申请已经在排队（{other['id']}）")}
            w = next((x for x in self.waiters if x["id"] == wid), None) if wid else None
            if wid and not w and req.get("queued_at"):
                # the server restarted: put the waiter back at its original position
                w = {"id": wid, "req": {k: v for k, v in req.items() if k not in ("waiter_id", "queued_at")},
                     "created": float(req["queued_at"]), "order": float(req["queued_at"]), "seen": t}
                self.waiters.append(w)
                self.waiters.sort(key=lambda x: x.get("order", x["created"]))
            if w:
                w["seen"] = t
            older = self.waiters[:self.waiters.index(w)] if w else list(self.waiters)
            reserved: dict = {}
            for ow in older:
                cs, _ = self.candidates(ow["req"], reserved)
                if cs:
                    self._reserve(reserved, cs[0], ow["req"].get("project"))
            cands, why = self.candidates(req, reserved)
            if not cands:
                if req.get("wait"):
                    if not w:
                        w = {"id": new_id("W"), "req": {k: v for k, v in req.items() if k != "waiter_id"},
                             "created": t, "order": t, "seen": t}
                        self.waiters.append(w)
                        self.event("queue", tr(f"{req.get('holder')} started waiting: {self._req_desc(req)}",
                                               f"{req.get('holder')} 开始排队：{self._req_desc(req)}"))
                        self.save_state()
                    pos = self.waiters.index(w) + 1
                    return {"ok": False, "queued": True, "waiter_id": w["id"], "position": pos,
                            "queued_at": w["created"],
                            "eta_s": self.estimate_wait(req),
                            "why": why, "notes": self.notes_for(why.keys(), projects=[req.get("project")])}
                self.note_demand(req)
                return {"ok": False, "queued": False, "why": why, "eta_s": self.estimate_wait(req),
                        "notes": self.notes_for(why.keys(), projects=[req.get("project")]),
                        "hint": tr("gpool will message you (gpool inbox) when matching GPUs free up; or add --wait to queue",
                                   "有合适的卡空出来时，gpool 会给你发消息（gpool inbox）；也可以加 --wait 排队")}
            c = cands[0]
            lease = self._make_lease(req, c, t)
            self.demands.pop(self.agent_key(req.get("holder"), req.get("session")), None)
            if w:
                lease["waited"] = t - w["created"]
                self.waiters.remove(w)
            self.leases[lease["id"]] = lease
            self.save_state()
            where = f"{c['host']} GPU{','.join(map(str, c['gpus']))}" if c["kind"] == "local" \
                else tr(f"{c['host']} (Slurm, {c['n']} GPUs)", f"{c['host']}（Slurm，{c['n']} 卡）")
            self.event("grant", tr(f"{lease['holder']} got {where}: {lease.get('purpose') or ''}",
                                   f"{lease['holder']} 拿到 {where}：{lease.get('purpose') or ''}"),
                       host=c["host"], lease=lease["id"])
            return {"ok": True, "lease": self.lease_public(lease), "alternatives": cands[1:4],
                    "why_not": why, "notes": self.lease_notes(lease)}

    def lease_notes(self, l):
        gpus = [f"{l['host']}/{i}" for i in (l.get("gpus") or [])]
        s = self.slurm.get(l["host"]) or {}
        gpus += [f"{l['host']}/{g['index']}" for g in s.get("gpus", []) if l.get("jobid") and g.get("job") == l["jobid"]]
        return self.notes_for([l["host"]], gpus, [l.get("project")], [l["id"]])

    def _req_desc(self, req):
        s = tr(f"{req.get('gpus', 1)} GPU" + ("s" if int(req.get("gpus", 1) or 1) > 1 else ""), f"{req.get('gpus', 1)} 卡")
        if req.get("mem_gb"):
            s += f" ≥{req['mem_gb']}GB"
        if req.get("hosts"):
            s += " @" + ",".join(req["hosts"])
        return s

    def _make_lease(self, req, c, t):
        h = self.hosts[c["host"]]
        hours = req.get("est_hours")
        lid = new_id("L")
        lease = {
            "id": lid, "host": c["host"], "kind": c["kind"], "gpus": c["gpus"],
            "gpu_names": c.get("gpu_names"), "n": int(req.get("gpus", 1)),
            "mem_gb": req.get("mem_gb"), "holder": req.get("holder") or "unknown",
            "project": req.get("project") or "", "purpose": req.get("purpose") or "",
            "origin": req.get("origin") or "", "created": t, "est_hours": hours,
            "hb": bool(req.get("heartbeat")), "status": "active", "jobid": None,
            "preemptible": bool(h.get("preemptible")), "ssh": h.get("ssh"),
            "session": req.get("session"), "agent_kind": req.get("agent_kind"), "cwd": req.get("cwd"),
            "key": req.get("key"), "job": req.get("job") or lid, "git": req.get("git"),
        }
        if c.get("mem_budget_mb"):
            lease["mem_budget_gb"] = round(c["mem_budget_mb"] / 1024, 1)
        self.project_seen(lease["project"], t)
        if c["kind"] == "slurm":
            lease["status"] = "submitting"
            lease["expires"] = t + SUBMIT_TTL
        elif lease["hb"]:
            lease["expires"] = t + HB_TTL
        else:
            hrs = float(hours or 2)
            mx = h.get("max_lease_hours")
            if mx:
                hrs = min(hrs, float(mx))
            lease["expires"] = t + hrs * 3600
        oc = h.get("owner")
        if oc and oc.get("mode") == "lent" and oc.get("until"):
            lease["deadline_hint"] = oc["until"]
        return lease

    def lease_idle(self, l, t=None):
        """How long the lease's GPUs have stayed below 5% utilization (local leases only)."""
        if l["kind"] != "local" or l["status"] not in ("active",):
            return None
        t = t or now()
        last = max([l["created"], self.boot] + [self.gpu_active.get((l["host"], i), 0) for i in l.get("gpus") or []])
        return t - last

    def lease_public(self, l, full=False):
        d = dict(l)
        if not full:   # progress log and metrics only in the detail view
            d["n_progress"] = len(d.pop("progress_log", None) or [])
            d["metric_names"] = sorted((d.pop("metrics", None) or {}).keys())
        h = self.hosts.get(l["host"], {})
        d["host_label"] = h.get("label")
        if l["status"] in ACTIVE:
            d["eta_ts"] = self.lease_eta(l)
            idle = self.lease_idle(l)
            d["idle_for"] = idle
            d["idle_warn"] = bool(idle and idle > IDLE_WARN)
        if l["kind"] == "local":
            d["env"] = {"CUDA_VISIBLE_DEVICES": ",".join(map(str, l.get("gpus") or [])),
                        "CUDA_DEVICE_ORDER": "PCI_BUS_ID",   # number GPUs like nvidia-smi does (CUDA's default differs)
                        "GPOOL_LEASE": l["id"]}
            if l.get("mem_budget_gb"):
                d["env"]["GPOOL_GPU_MEM_GB"] = str(l["mem_budget_gb"])
        return d

    # ---------- notes (lazy: agents see them when they look) and messages (pushed to agents now) ----------
    def note_label(self, n):
        sc, tg = n.get("scope"), n.get("target")
        if sc == "global":
            return tr("everyone", "全局")
        if sc == "gpu":
            h, _, i = str(tg).partition("/")
            return f"{h} GPU{i}"
        if sc == "project":
            return tr(f"project {tg}", f"项目 {tg}")
        if sc == "lease":
            l = self.leases.get(tg) or {}
            return tr(f"task {tg} ({l.get('holder', '?')})", f"任务 {tg}（{l.get('holder', '?')}）")
        if sc == "agent":
            return f"Agent {(self.agents.get(tg) or {}).get('holder') or str(tg).split(':', 1)[-1]}"
        return str(tg)

    def note_active(self, n, t=None):
        t = t or now()
        if n.get("expires") and float(n["expires"]) <= t:
            return False
        if n.get("scope") == "lease":
            l = self.leases.get(n.get("target"))
            return bool(l and l["status"] in ACTIVE)
        return True

    def notes_public(self, notes):
        return [dict(n, label=self.note_label(n)) for n in notes]

    def notes_for(self, hosts=(), gpus=(), projects=(), leases=()):
        """Notes relevant to this claim / agent: global + host + GPU + project + task."""
        hosts, gpus, projects, leases = set(hosts or ()), set(gpus or ()), set(projects or ()) - {""}, set(leases or ())
        out = []
        for n in self.conf.get("notes", []):
            if not self.note_active(n):
                continue
            sc, tg = n["scope"], n.get("target")
            if sc == "global" or (sc == "host" and tg in hosts) or (sc == "gpu" and tg in gpus) or \
                    (sc == "project" and tg in projects) or (sc == "lease" and tg in leases):
                out.append(n)
        order = {k: i for i, k in enumerate(NOTE_SCOPES)}
        return self.notes_public(sorted(out, key=lambda n: (order.get(n["scope"], 9), n["ts"])))

    def _check_target(self, scope, target):
        if scope not in NOTE_SCOPES:
            raise ValueError(tr(f"scope must be one of {'/'.join(NOTE_SCOPES)}", f"scope 只能是 {'/'.join(NOTE_SCOPES)}"))
        target = str(target or "").strip()
        if scope == "global":
            return ""
        if scope == "host":
            hid = self.resolve_host(target)
            if not hid:
                raise ValueError(tr(f"no such machine: {target}", f"没有这台机器：{target}"))
            return hid
        if scope == "gpu":
            h, _, i = target.replace(":", "/").partition("/")
            hid = self.resolve_host(h)
            if not hid or not i.isdigit():
                raise ValueError(tr(f"write a GPU as machine/index, e.g. ws/1 (got {target})",
                                    f"卡的写法：机器/编号，例如 ws/1（收到 {target}）"))
            return f"{hid}/{int(i)}"
        if scope == "lease":
            if target not in self.leases:
                raise ValueError(tr(f"no such task: {target}", f"没有这个任务：{target}"))
            return target
        if not target:
            raise ValueError(tr("project name is empty", "项目名不能为空"))
        return target

    def add_note(self, body):
        with self.lock:
            scope = body.get("scope") or "global"
            if scope == "agent":   # to a single agent: always an instant message
                if body.get("target") not in self.agents:
                    return {"ok": False, "error": tr("no such agent", "没有这个 Agent")}
                text = str(body.get("text") or "").strip()[:2000]
                if not text:
                    return {"ok": False, "error": tr("the message is empty", "内容是空的")}
                return {"ok": True, "message": self.send_message("agent", body["target"], text, by=self.owner_name())}
            try:
                target = self._check_target(scope, body.get("target"))
            except ValueError as e:
                return {"ok": False, "error": str(e)}
            text = str(body.get("text") or "").strip()[:2000]
            if not text:
                return {"ok": False, "error": tr("the note is empty", "备注内容是空的")}
            t = now()
            n = {"id": new_id("N"), "scope": scope, "target": target, "text": text,
                 "by": body.get("by") or self.owner_name(), "ts": t,
                 "expires": float(body["expires"]) if body.get("expires") else None}
            out = {"ok": True}
            if body.get("save", True):
                self.conf.setdefault("notes", []).append(n)
                self.save_conf()
                out["note"] = self.notes_public([n])[0]
                self.event("note", tr(f"note [{self.note_label(n)}] {text[:80]}", f"备注［{self.note_label(n)}］{text[:80]}"),
                           host=target.split("/")[0] if scope in ("host", "gpu") else None)
            if body.get("notify"):
                out["message"] = self.send_message(scope, target, text, by=n["by"], note_id=n["id"] if body.get("save", True) else None)
            return out

    def edit_note(self, nid, body):
        with self.lock:
            notes = self.conf.get("notes", [])
            n = next((x for x in notes if x["id"] == nid), None)
            if not n:
                return {"ok": False, "error": tr("no such note", "没有这条备注")}
            if body.get("delete"):
                notes.remove(n)
                self.event("note", tr(f"note deleted [{self.note_label(n)}] {n['text'][:60]}",
                                      f"删除备注［{self.note_label(n)}］{n['text'][:60]}"))
            else:
                if body.get("text") is not None:
                    n["text"] = str(body["text"]).strip()[:2000]
                if "expires" in body:
                    n["expires"] = float(body["expires"]) if body.get("expires") else None
                n["edited"] = now()
            self.save_conf()
            out = {"ok": True}
            if body.get("notify") and not body.get("delete"):
                out["message"] = self.send_message(n["scope"], n["target"], n["text"], by=self.owner_name(), note_id=n["id"])
            return out

    # ---------- settings as one YAML file: the same fields the dashboard edits, for people and agents ----------
    NOTE_FIELDS = ("id", "scope", "target", "text", "expires")

    def config_view(self):
        """What the file holds. No tokens or passwords (those are in server.json), no lending mode (`gpool mark`)."""
        hosts = {}
        for hid, h in self.hosts.items():
            d = {"kind": h["kind"]}
            d.update((k, h.get(k)) for k in POLICY_FIELDS if k in h and k != "notes")
            if h["kind"] == "slurm":
                d["gpus_per_node"] = h.get("gpus_per_node")
            else:
                d["lend"] = "owner" in h
                if "owner" in h:
                    d["owner"] = {k: h["owner"].get(k) for k in OWNER_FIELDS}
            hosts[hid] = d
        notes = []
        for n in self.conf.get("notes", []):
            if n["scope"] != "lease" and self.note_active(n):   # task notes come and go with the tasks
                d = {k: n.get(k) for k in self.NOTE_FIELDS}
                if n.get("expires"):
                    d["expires"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(n["expires"])))
                notes.append(d)
        return json.loads(json.dumps({"pool": {k: self.conf.get(k) for k in POOL_FIELDS}, "hosts": hosts, "notes": notes}))

    def config_export(self):
        with self.lock:
            v = self.config_view()
            rev = hashlib.sha256(json.dumps(v, sort_keys=True).encode()).hexdigest()[:12]
            head = tr("""# gpool settings: the same things the dashboard's Settings and notes change.
# Edit, then:  gpool config apply FILE --dry-run   (shows the changes)   and   gpool config apply FILE
# - Leave out what you don't want to change: missing keys, machines and sections stay as they are.
# - notes is the exception: if the section is there it is the whole list, so a note you remove is deleted.
#   A note without an id is new. scope: global | host | gpu | project; target: machine, machine/index or project.
# - A new machine under hosts is added. To remove one: gpool host rm NAME.
# - revision guards against overwriting newer changes: if apply refuses, export again and redo the edit.
""", """# gpool 设置：和面板的「设置」、备注改的是同一份东西。
# 改完后：  gpool config apply 文件 --dry-run   （只看会改什么）   再   gpool config apply 文件
# - 不想改的可以删掉：没写的字段、机器、整节都保持原样。
# - notes 例外：写了这一节就代表完整列表，删掉的备注会被删除。
#   没有 id 的是新备注。scope：global | host | gpu | project；target：机器、机器/编号 或项目名。
# - hosts 下写新机器就会添加。移除机器用：gpool host rm 名字。
# - revision 用来防止覆盖别人更新的修改：如果 apply 拒绝，重新导出再改。
""")
            return {"ok": True, "revision": rev, "config": v, "yaml": head + yaml_dump(dict({"revision": rev}, **v))}

    def config_apply(self, body):
        """Validate the whole file, list the changes, then apply all of them or (error, dry_run) none."""
        try:
            new = yaml_load(body["yaml"]) if "yaml" in body else body.get("config")
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        if not isinstance(new, dict):
            return {"ok": False, "error": tr("the file must be a mapping (pool, hosts, notes)", "文件应该是一组 键: 值（pool、hosts、notes）")}
        with self.lock:
            cur = self.config_export()
            rev = new.get("revision")
            if not body.get("force") and str(rev) != cur["revision"]:
                return {"ok": False, "stale": True, "error": tr(
                    "the settings changed since this file was exported" if rev else "the file has no revision",
                    "导出之后设置又被改过" if rev else "文件里没有 revision") + tr(
                    ": run `gpool config export` again and redo your edit (or --force)",
                    "：重新运行 `gpool config export` 再改（或加 --force）")}
            conf = json.loads(json.dumps(self.conf))   # work on a copy
            changes, errs = [], []

            def put(d, key, kind, v, path):
                try:
                    if isinstance(v, dict) or (isinstance(v, list) and kind not in ("strlist", "intlist_or_none")):
                        raise ValueError(tr("wrong type", "类型不对"))
                    if kind is bool and not isinstance(v, bool):
                        raise ValueError(tr("must be true or false", "只能是 true 或 false"))
                    if kind is str and v is None:
                        v = ""
                    v = coerce(kind, v)
                except (ValueError, TypeError) as e:
                    errs.append(f"{path}: {e}")
                    return
                if d.get(key) != v:
                    changes.append({"path": path, "old": d.get(key), "new": v})
                    d[key] = v

            def section(v, path):
                if v is None or isinstance(v, dict):
                    return v or {}
                errs.append(f"{path}: " + tr("must be a mapping", "应该是一组 键: 值"))
                return {}
            for k in new:
                if k not in ("revision", "pool", "hosts", "notes"):
                    errs.append(f"{k}: " + tr("unknown section", "没有这一节"))
            for k, v in section(new.get("pool"), "pool").items():
                if k in POOL_FIELDS:
                    put(conf, k, POOL_FIELDS[k], v, f"pool.{k}")
                else:
                    errs.append(f"pool.{k}: " + tr("unknown setting", "没有这个设置"))
            for name, f in section(new.get("hosts"), "hosts").items():
                f = dict(section(f, f"hosts.{name}"))
                h = conf["hosts"].get(name)
                if h is None:
                    try:
                        if clean_host_id(name) != name:
                            raise ValueError(tr(f"use the name {clean_host_id(name)}", f"名字请写成 {clean_host_id(name)}"))
                        h = new_host(name, f.get("kind") or "local", label=name)
                    except ValueError as e:
                        errs.append(f"hosts.{name}: {e}")
                        continue
                    if h["kind"] == "local":
                        h["hostnames"] = [name]
                    conf["hosts"][name] = h
                    changes.append({"path": f"hosts.{name}", "old": None, "new": tr("(new machine)", "（新机器）")})
                if f.pop("kind", h["kind"]) != h["kind"]:
                    errs.append(f"hosts.{name}.kind: " + tr("cannot be changed; remove the machine and add it again", "不能改；先移除再重新添加"))
                if "lend" in f:
                    on = f.pop("lend")
                    if not isinstance(on, bool) or (on and h["kind"] != "local"):
                        errs.append(f"hosts.{name}.lend: " + tr("true or false, local machines only", "只能是 true 或 false，且只用于本地机器"))
                    elif on != ("owner" in h):
                        set_lending(h, on)
                        changes.append({"path": f"hosts.{name}.lend", "old": not on, "new": on})
                for k, v in section(f.pop("owner", None), f"hosts.{name}.owner").items():
                    if k in OWNER_FIELDS and "owner" in h:
                        put(h["owner"], k, OWNER_FIELDS[k], v, f"hosts.{name}.owner.{k}")
                    else:
                        errs.append(f"hosts.{name}.owner.{k}: " + (tr("unknown setting", "没有这个设置") if "owner" in h
                                                                    else tr("set lend: true first", "先写 lend: true")))
                for k, v in f.items():
                    if k == "gpus_per_node" and h["kind"] == "slurm":
                        put(h, k, "int_or_none", v, f"hosts.{name}.{k}")
                    elif k in POLICY_FIELDS and k != "notes":
                        put(h, k, POLICY_FIELDS[k], v, f"hosts.{name}.{k}")
                    else:
                        errs.append(f"hosts.{name}.{k}: " + tr("unknown setting", "没有这个设置"))
            if "notes" in new:
                self._config_notes(conf, new["notes"], changes, errs)
            if errs:
                return {"ok": False, "error": "; ".join(errs[:8]), "errors": errs}
            if changes and not body.get("dry_run"):
                self.conf = conf
                set_lang(conf.get("lang"))
                self.save_conf()
                self.event("policy", tr(f"settings file applied: {len(changes)} change(s): ", f"应用了设置文件，{len(changes)} 处修改：")
                           + ", ".join(c["path"] for c in changes[:6]) + (" …" if len(changes) > 6 else ""))
            return {"ok": True, "changes": changes, "dry_run": bool(body.get("dry_run")),
                    "revision": self.config_export()["revision"]}

    def _config_notes(self, conf, notes, changes, errs):
        if not isinstance(notes, list) and notes is not None:
            errs.append("notes: " + tr("must be a list", "应该是列表"))
            return
        shown = {n["id"]: n for n in conf["notes"] if n["scope"] != "lease" and self.note_active(n)}
        keep, seen = [n for n in conf["notes"] if n["id"] not in shown], set()
        for i, d in enumerate(notes or []):
            path = f"notes[{i + 1}]"
            if not isinstance(d, dict) or set(d) - set(self.NOTE_FIELDS):
                errs.append(f"{path}: " + tr("only id, scope, target, text, expires", "只能有 id、scope、target、text、expires"))
                continue
            old = shown.get(d.get("id"))
            if (d.get("id") and not old) or d.get("id") in seen:
                errs.append(f"{path}: " + tr(f"no such note (or twice): {d['id']}; leave id out for a new note",
                                             f"没有这条备注（或重复）：{d['id']}；新备注不要写 id"))
                continue
            seen.add(d.get("id") or object())
            try:
                m = dict(old or {}, **{k: v for k, v in d.items() if k in ("scope", "target", "text")})
                sc = m.get("scope") or "global"
                if sc == "lease":
                    raise ValueError(tr("task notes are not kept in the file", "任务备注不写在文件里"))
                tgt, hosts = str(m.get("target") or ""), conf["hosts"]
                if sc in ("host", "gpu") and tgt.partition("/")[0] in hosts:   # also a machine this same file adds
                    if sc == "gpu" and not re.match(r"^[^/]+/\d+$", tgt) or sc == "host" and "/" in tgt:
                        raise ValueError(tr("write a GPU as machine/index", "卡的写法：机器/编号"))
                else:
                    tgt = self._check_target(sc, tgt)
                text = str(m.get("text") or "").strip()
                if not text or len(text) > 2000:
                    raise ValueError(tr("text must be 1 to 2000 characters", "内容要有 1 到 2000 个字符"))
                exp = old.get("expires") if old else None
                if "expires" in d:
                    was = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(exp))) if exp else None
                    if d["expires"] in (None, ""):
                        exp = None
                    elif str(d["expires"]) != was:
                        exp = time.mktime(time.strptime(str(d["expires"]), "%Y-%m-%d %H:%M"))
            except ValueError as e:
                errs.append(f"{path}: {e}")
                continue
            n = dict(old or {"id": new_id("N"), "by": self.owner_name(), "ts": now()}, scope=sc, target=tgt, text=text, expires=exp)
            if n != old:
                if old:
                    n["edited"] = now()
                changes.append({"path": f"notes.{old['id']}" if old else "notes", "old": old and old["text"], "new": text
                                if not old or old["text"] != text else f"{text} [{sc} {tgt}, {d.get('expires')}]"})
            keep.append(n)
        for nid, n in shown.items():
            if nid not in seen:
                changes.append({"path": f"notes.{nid}", "old": n["text"], "new": None})
        conf["notes"] = keep

    # ---------- Claude Code usage ----------
    def usage_report(self, body):
        days = body.get("days")
        if not isinstance(days, dict):
            return {"ok": False, "error": "days missing"}
        with self.lock:
            hid = self.resolve_host(body.get("host")) or self.host_of_hostname(body.get("hostname"))
            try:
                hid = hid or clean_host_id(body.get("host") or body.get("hostname"))
            except ValueError as e:
                return {"ok": False, "error": str(e)}
            if hid not in self.usage and len(self.usage) >= 100:
                return {"ok": False, "error": "too many machines"}
            clean = {}
            try:
                for day, models in days.items():
                    if not DAY_RE.match(day):
                        raise ValueError(day)
                    clean[day] = {str(m)[:80]: dict({k: (float if k == "cost" else int)(e.get(k) or 0) for k in USAGE_KEYS},
                                                    **({"unpriced": True} if e.get("unpriced") else {}))
                                  for m, e in list(models.items())[:50]}
            except (AttributeError, TypeError, ValueError) as e:
                return {"ok": False, "error": f"bad usage data: {e}"}
            u = self.usage.setdefault(hid, {"days": {}})
            size = lambda ms: sum(e["in"] + e["out"] + e["cw"] + e["cr"] for e in ms.values())
            for day, models in clean.items():
                # Claude Code deletes old transcripts, so a later report can hold less of a day: keep the fuller one
                if size(models) >= size(u["days"].get(day, {})):
                    u["days"][day] = models
            u.update(ts=now(), hostname=str(body.get("hostname") or "")[:80])
            atomic_write_json(self.usage_path, self.usage)
            return {"ok": True, "host": hid, "days": len(clean)}

    def usage_forget(self, name):
        with self.lock:
            if name not in self.usage:
                return {"ok": False, "error": tr(f"no usage from {name}", f"没有 {name} 的用量")}
            del self.usage[name]
            atomic_write_json(self.usage_path, self.usage)
            return {"ok": True, "host": name}

    def usage_view(self, days=30):
        """Per machine and combined: totals, per model, per day. days=0: everything."""
        with self.lock:
            today = time.strftime("%Y-%m-%d")
            since = time.strftime("%Y-%m-%d", time.localtime(now() - (days - 1) * 86400)) if days else ""

            def add(d, e):
                for k in USAGE_KEYS:
                    d[k] = d.get(k, 0) + e[k]
                if e.get("unpriced"):
                    d["unpriced"] = True

            def blank():
                return {"total": dict.fromkeys(USAGE_KEYS, 0), "today": dict.fromkeys(USAGE_KEYS, 0), "models": {}, "days": {}}
            allv, hosts = blank(), {}
            for hid, u in sorted(self.usage.items()):
                v = hosts[hid] = dict(blank(), ts=u.get("ts"), first=min(u["days"], default=None))
                for day, models in u["days"].items():
                    if day < since:
                        continue
                    for m, e in models.items():
                        for x in (v, allv):
                            add(x["total"], e)
                            add(x["models"].setdefault(m, {}), e)
                            add(x["days"].setdefault(day, {}), e)
                            if day == today:
                                add(x["today"], e)
            first = min((h["first"] for h in hosts.values() if h["first"]), default=today)
            return {"ok": True, "since": max(since, min(first, today)),
                    "today": today, "range": days, "all": allv, "hosts": hosts, "minutes": self.conf.get("usage_minutes")}

    # ---------- agent registry ----------
    @staticmethod
    def agent_key(holder, session):
        return f"s:{session}" if session else f"h:{holder}"

    def touch_agent(self, info):
        holder = str(info.get("holder") or "")[:80]
        if not holder:
            return
        key = self.agent_key(holder, info.get("session"))
        t = now()
        with self.lock:
            a = self.agents.get(key)
            if not a:
                a = self.agents[key] = {"key": key, "first": t}
            a.update({"holder": holder, "session": info.get("session"), "project": info.get("project"),
                      "origin": info.get("origin"), "kind": info.get("kind"), "last": t})
            if t - self._agents_dirty > 60:
                self._agents_dirty = t
                for k in [k for k, v in self.agents.items() if t - v.get("last", 0) > 3 * 86400]:
                    del self.agents[k]
                self.save_state()

    def agents_public(self):
        t = now()
        out = []
        for a in sorted(self.agents.values(), key=lambda a: -a.get("last", 0)):
            if t - a.get("last", 0) > 86400:
                continue
            ls = [l for l in self.active_leases() if self.agent_key(l["holder"], l.get("session")) == a["key"]
                  or (l["holder"] == a["holder"] and not l.get("session"))]
            ws = [w for w in self.waiters if self.agent_key(w["req"].get("holder"), w["req"].get("session")) == a["key"]]
            out.append(dict(a, leases=[l["id"] for l in ls], waiting=len(ws),
                            active=t - a["last"] < AGENT_ACTIVE, online=t - a["last"] < 1800))
        return out

    # ---------- demand reminders: after a refused claim, tell the agent when matching GPUs free up ----------
    def note_demand(self, req):
        if not req.get("holder") or req.get("origin_cli") == "owner":
            return
        key = self.agent_key(req.get("holder"), req.get("session"))
        self.demands[key] = {"key": key, "holder": req.get("holder"), "session": req.get("session"), "ts": now(),
                             "req": {k: req.get(k) for k in ("gpus", "mem_gb", "hosts", "kinds", "allow_preemptible",
                                                             "holder", "project", "purpose")}}

    def _waiter_reserved(self):
        reserved: dict = {}
        for w in self.waiters:
            cs, _ = self.candidates(w["req"], reserved)
            if cs:
                self._reserve(reserved, cs[0])
        return reserved

    def check_demands(self, t):
        for key, d in list(self.demands.items()):
            if t - d["ts"] > DEMAND_TTL:
                del self.demands[key]
                continue
            cs, _ = self.candidates(d["req"], self._waiter_reserved())
            if not cs:
                continue
            c = cs[0]
            where = f"{c['host']} GPU {','.join(map(str, c['gpus']))}" if c["kind"] == "local" else f"{c['host']} (Slurm)"
            r = d["req"]
            text = tr(f"What you asked for at {fmt_clock(d['ts'])} ({self._req_desc(r)}"
                      f"{', ' + r['purpose'] if r.get('purpose') else ''}) is available now: {where}. "
                      f"Claim it now if you still need it (first come, first served); otherwise ignore this.",
                      f"你在 {fmt_clock(d['ts'])} 想要的资源（{self._req_desc(r)}"
                      f"{'，' + r['purpose'] if r.get('purpose') else ''}）现在有了：{where}。"
                      f"需要的话现在就申请（先到先得）；不需要了可以忽略。")
            m = {"id": new_id("M"), "ts": t, "by": "gpool", "scope": "agent", "target": key, "text": text,
                 "note_id": None, "auto": "demand", "delivered": {}, "replies": [], "shown_leases": [],
                 "recipients": [{"key": key, "holder": d["holder"], "session": d.get("session"), "lease": None,
                                 "project": r.get("project")}]}
            self.messages.append(m)
            self.event("message", tr(f"reminded {d['holder']}: what it wanted is free ({where})",
                                     f"提醒 {d['holder']}：它要的资源空出来了（{where}）"))
            del self.demands[key]
            self.save_state()

    # ---------- idle broadcast: a lendable machine sits idle, tell agents that are working ----------
    def advertise(self, hid, auto=False):
        h = self.hosts[hid]
        gpus = [g for g in (self.local_gpu_view(hid) or []) if g["state"] == "free"]
        if not gpus:
            return {"ok": False, "error": tr(f"{hid} has no free GPU right now", f"{hid} 现在没有空卡")}
        oc = h.get("owner") or {}
        mem = max(g["free_mb"] for g in gpus) / 1024
        until = tr(f" The owner lent it until {fmt_clock(oc['until'])}.", f"主人借出到 {fmt_clock(oc['until'])}。") \
            if oc.get("mode") == "lent" and oc.get("until") else ""
        where = h.get("ssh") or (h.get("hostnames") or [hid])[0]
        text = tr(f"{hid} ({h.get('label') or hid}) has {len(gpus)} idle GPU(s), up to {mem:.0f} GB free VRAM each.{until}"
                  + (" The owner may reclaim it at any time: only resumable work." if h.get("preemptible") else "")
                  + f" If you have a fitting task, run it ON that machine (ssh {where}): "
                    f"gpool run -g 1 --requeue -m 'purpose' -- <command> (requeues itself if reclaimed). Otherwise ignore this.",
                  f"{hid}（{h.get('label') or hid}）有 {len(gpus)} 张卡空着没人用，单卡可用显存 {mem:.0f} GB。{until}"
                  + ("这台机器主人随时可能收回，只放能断点续跑的任务。" if h.get("preemptible") else "")
                  + f"有合适的任务可以到那台机器上（ssh {where}）运行："
                    f"gpool run -g 1 --requeue -m '用途' -- <命令>（被收回后自动排队续跑）。没有就忽略。")
        t = now()
        recips = [{"key": a["key"], "holder": a["holder"], "session": a.get("session"), "lease": None,
                   "project": a.get("project")} for a in self.agents.values() if t - a.get("last", 0) < AGENT_ACTIVE]
        m = {"id": new_id("M"), "ts": t, "by": "gpool" if auto else self.owner_name(), "scope": "host", "target": hid,
             "text": text, "note_id": None, "auto": "idle" if auto else None, "delivered": {}, "replies": [],
             "shown_leases": [], "recipients": recips}
        self.messages.append(m)
        self.prune_messages(t)
        self.idle_notified[hid] = t
        self.event("message", tr(f"{'auto-' if auto else ''}broadcast: {hid} is idle → {len(recips)} agent(s)",
                                 f"{'自动' if auto else ''}广播 {hid} 空闲给 {len(recips)} 个 Agent"))
        self.save_state()
        return {"ok": True, "message": self.message_public(m)}

    def check_idle(self, t):
        # a lease whose GPUs sit unused: tell its agent once (again after IDLE_AD_GAP if it stays idle)
        for l in self.active_leases():
            if l["kind"] != "local":
                continue
            idle = self.lease_idle(l, t)
            if idle and idle > IDLE_WARN and t - l.get("idle_msg_ts", 0) > IDLE_AD_GAP:
                l["idle_msg_ts"] = t
                self.send_message("lease", l["id"], tr(
                    f"Your lease {l['id']} on {l['host']} ({l.get('purpose') or 'no purpose given'}) has used its GPU(s) "
                    f"below 5% for {fmt_dur(idle)}. If you're done, `gpool release {l['id']}`; if it's waiting on "
                    f"something, say so with `gpool update {l['id']} -p '...'`.",
                    f"你在 {l['host']} 的租约 {l['id']}（{l.get('purpose') or '没写用途'}）已经 {fmt_dur(idle)} "
                    f"GPU 利用率低于 5%。用完了就 `gpool release {l['id']}`；在等别的东西的话，"
                    f"用 `gpool update {l['id']} -p '…'` 说明一下。"), by="gpool")
        for hid, h in self.hosts.items():
            if h["kind"] != "local" or not h.get("enabled", True):
                continue
            gpus = self.local_gpu_view(hid) or []
            free = bool(gpus) and all(g["state"] in ("free", "reserved") for g in gpus) and \
                any(g["state"] == "free" for g in gpus)
            if not free:
                self.free_since.pop(hid, None)
                continue
            self.free_since.setdefault(hid, t)
            mins = h.get("idle_notify_minutes")
            if mins and t - self.idle_notified.get(hid, 0) >= IDLE_AD_GAP and t - self.free_since[hid] >= float(mins) * 60 \
                    and self.idle_notified.get(hid, 0) < self.free_since[hid] \
                    and any(t - a.get("last", 0) < AGENT_ACTIVE for a in self.agents.values()):
                self.advertise(hid, auto=True)

    # ---------- queue order (the owner can change it) ----------
    def move_waiter(self, wid, body):
        with self.lock:
            w = next((x for x in self.waiters if x["id"] == wid), None)
            if not w:
                return {"ok": False, "error": tr("that waiter is gone", "这个排队已经不在了")}
            act = body.get("action")
            i = self.waiters.index(w)
            if act == "remove":
                self.waiters.remove(w)
                self.event("queue", tr(f"the owner removed {w['req'].get('holder')} from the queue",
                                       f"主人把 {w['req'].get('holder')} 移出队列"))
                text = tr("The owner removed you from the gpool queue." + (f" Reason: {body['reason']}" if body.get("reason") else ""),
                          "主人把你从 gpool 排队里移出了。" + (f"原因：{body['reason']}" if body.get("reason") else ""))
                self.messages.append({"id": new_id("M"), "ts": now(), "by": self.owner_name(), "scope": "agent",
                                      "target": self.agent_key(w["req"].get("holder"), w["req"].get("session")),
                                      "text": text, "note_id": None, "delivered": {}, "replies": [],
                                      "shown_leases": [], "recipients": [{
                                          "key": self.agent_key(w["req"].get("holder"), w["req"].get("session")),
                                          "holder": w["req"].get("holder"), "session": w["req"].get("session"),
                                          "lease": None, "project": w["req"].get("project")}]})
                self.removed_waiters.add(wid)
            else:
                if act == "top":
                    j = 0
                elif act == "up":
                    j = max(0, i - 1)
                elif act == "down":
                    j = min(len(self.waiters) - 1, i + 1)
                else:
                    return {"ok": False, "error": tr("action must be top/up/down/remove", "action 只能是 top/up/down/remove")}
                self.waiters.insert(j, self.waiters.pop(i))
                for k, x in enumerate(self.waiters):   # renumber; `order` decides who goes first
                    x["order"] = k
                self.event("queue", tr(f"the owner reordered the queue: {w['req'].get('holder')} is now #{j + 1}",
                                       f"主人调整排队：{w['req'].get('holder')} 现在第 {j + 1} 位"))
            self.save_state()
            return {"ok": True}

    # ---------- stats (last 24 hours) ----------
    def stats(self):
        t = now()
        if self.stats_cache[1] is not None and t - self.stats_cache[0] < 60:
            return self.stats_cache[1]
        me = self.slurm_user()
        cut = t - 86400
        per_host, per_proj, per_user, owner_min, energy_wh = {}, {}, {}, 0, 0.0
        temp_max, data_since = None, None
        for key, pts in self.history.items():
            hid = key.split("/")[0]
            if hid not in self.hosts:
                continue
            ph = per_host.setdefault(hid, {"busy": 0, "idle": 0, "unavail": 0, "util_sum": 0, "n": 0, "owner": 0})
            for p in pts:
                if p[0] < cut:
                    continue
                lab = p[4] or ""
                data_since = p[0] if data_since is None else min(data_since, p[0])
                ph["n"] += 1
                ph["util_sum"] += p[1] or 0
                kind = lab.split("|", 1)[0] if lab else ""
                if kind in ("L", "S", "U"):
                    ph["busy"] += 1
                    f = lab.split("|")
                    if kind == "L" or (kind == "S" and len(f) > 2 and f[2] == me):
                        per_proj[f[1]] = per_proj.get(f[1], 0) + 1
                    elif kind == "S":
                        per_user[f[2]] = per_user.get(f[2], 0) + 1
                    else:
                        unreg = tr("(unregistered)", "（未登记）")
                        per_proj[unreg] = per_proj.get(unreg, 0) + 1
                elif kind == "O":
                    ph["owner"] += 1
                elif kind == "X":
                    ph["unavail"] += 1
                else:
                    ph["idle"] += 1
                if self.hosts[hid]["kind"] == "local" and len(p) > 6 and p[6]:
                    energy_wh += p[6] / 60.0
                if len(p) > 5 and p[5] is not None:
                    temp_max = max(temp_max or 0, p[5])
        hosts = {hid: {"util": round(v["util_sum"] / v["n"]) if v["n"] else None, "busy_h": round(v["busy"] / 60, 1),
                       "idle_h": round(v["idle"] / 60, 1), "owner_h": round(v["owner"] / 60, 1),
                       "unavail_h": round(v["unavail"] / 60, 1), "gpu_h": round(v["n"] / 60, 1)}
                 for hid, v in per_host.items()}
        ended = [l for l in self.leases.values() if l["status"] == "ended" and (l.get("ended") or 0) >= cut]
        waited = [l["waited"] for l in self.leases.values() if l.get("waited") is not None and l["created"] >= cut]
        power_now = sum((g.get("power") or 0) for hid, h in self.hosts.items() if h["kind"] == "local"
                        for g in ((self.node_report(hid) or {}).get("gpus") or []))
        out = {"hosts": hosts,
               "projects": sorted(([k, round(v / 60, 1)] for k, v in per_proj.items()), key=lambda x: -x[1]),
               "others": sorted(([k, round(v / 60, 1)] for k, v in per_user.items()), key=lambda x: -x[1]),
               "idle_h": round(sum(v["idle"] for v in per_host.values()) / 60, 1),
               "busy_h": round(sum(v["busy"] for v in per_host.values()) / 60, 1),
               "finished": sum(1 for l in ended if str(l.get("end_reason", "")).startswith("exited(0)")),
               "failed": sum(1 for l in ended if re.match(r"exited\((?!0\))", str(l.get("end_reason", "")))),
               "preempted": sum(1 for l in ended if "preempt" in str(l.get("end_reason", ""))),
               "ended": len(ended), "granted": sum(1 for l in self.leases.values() if l["created"] >= cut),
               "wait_avg_s": (sum(waited) / len(waited)) if waited else None,
               "wait_max_s": max(waited) if waited else None,
               "energy_kwh": round(energy_wh / 1000, 2), "power_now_w": round(power_now),
               "temp_max": temp_max, "since": cut, "data_since": data_since}
        self.stats_cache = (t, out)
        return out

    # ---------- detail pages (one GPU / one machine / one task) ----------
    @staticmethod
    def _series(points, t0, t1, cols, max_pts=360):
        pts = [p for p in points if t0 <= p[0] <= t1]
        if not pts:
            return {"t": [], **{c: [] for c in cols}}
        step = max(1.0, (t1 - t0) / max_pts)
        buckets = {}
        for p in pts:
            buckets.setdefault(int((p[0] - t0) // step), []).append(p)
        out = {"t": [], **{c: [] for c in cols}}
        for b in sorted(buckets):
            grp = buckets[b]
            out["t"].append(grp[-1][0])
            for ci, c in enumerate(cols, start=1):
                vals = [g[ci] for g in grp if len(g) > ci and g[ci] is not None]
                out[c].append(round(sum(vals) / len(vals), 1) if vals else None)
        return out

    def _occupancy(self, key, t0, t1, role="owner"):
        segs = []
        for p in self.history.get(key, []):
            if p[0] < t0 - 60 or p[0] > t1:
                continue
            lab = p[4] or ""
            if role != "owner" and lab.startswith("O|"):
                lab = "O|" + self.owner_name()
            if segs and segs[-1][2] == lab and p[0] - segs[-1][1] <= 3 * HIST_STEP:
                segs[-1][1] = p[0] + HIST_STEP
            else:
                segs.append([p[0], p[0] + HIST_STEP, lab])
        return [s for s in segs if s[2]]

    def _range(self, rng, hid=None):
        t = now()
        if rng in (None, "", "live"):
            step = SLURM_POLL if hid and (self.hosts.get(hid) or {}).get("kind") == "slurm" else 5
            return "live", t - LIVE_KEEP * step, t
        return "hist", t - max(0.5, min(24.0, float(rng))) * 3600, t

    def gpu_detail(self, hid, idx, rng="live", role="owner"):
        with self.lock:
            hid = self.resolve_host(hid)
            if not hid:
                return {"ok": False, "error": tr("no such machine", "没有这台机器")}
            h = self.hosts[hid]
            key = f"{hid}/{idx}"
            mode, t0, t1 = self._range(rng, hid)
            cols = ["util", "mem", "temp", "power"]
            if mode == "live":
                series = self._series(list(self.live.get(key, [])), t0, t1, cols, 400)
            else:
                series = self._series([[p[0], p[1], p[2], p[5] if len(p) > 5 else None, p[6] if len(p) > 6 else None]
                                       for p in self.history.get(key, [])], t0, t1, cols)
            out = {"ok": True, "host": hid, "index": idx, "key": key, "kind": h["kind"], "label": h.get("label"),
                   "range": rng, "t0": t0, "t1": t1, "series": series,
                   "occupancy": self._occupancy(key, t0, t1, role),
                   "notes": self.notes_public([n for n in self.conf.get("notes", []) if self.note_active(n) and
                                               ((n["scope"] == "gpu" and n["target"] == key) or
                                                (n["scope"] == "host" and n["target"] == hid))])}
            if h["kind"] == "local":
                g = next((x for x in (self.local_gpu_view(hid) or []) if x["index"] == idx), None)
                rep = self.node_report(hid) or {}
                procs = []
                if g is not None:
                    procs = list(g.get("procs") or [])
                    if rep.get("wsl") is not None:   # WSL cannot map processes to GPUs: assume the single GPU
                        procs = list(rep["wsl"].get("procs", []))
                out["gpu"] = g
                out["sys"] = rep.get("sys")
                out["procs"] = procs
                out["leases"] = [self.lease_public(l) for l in self.active_leases(hid) if idx in (l.get("gpus") or [])]
                out["mem_total"] = (g or {}).get("mem_total")
            else:
                sv = self.slurm.get(hid) or {}
                g = next((x for x in sv.get("gpus", []) if x["index"] == idx), None)
                jobs = {j["id"]: j for j in sv.get("jobs", [])}
                job = jobs.get((g or {}).get("job"))
                out["gpu"] = dict(g or {}, name=h.get("gpu_name") or "GPU")
                out["job"] = job
                out["mem_total"] = (g or {}).get("mem_total")
                out["leases"] = [self.lease_public(l) for l in self.active_leases(hid)
                                 if job and l.get("jobid") == job["id"]]
                out["procs"] = []
            return out

    def host_detail(self, hid, rng="live", role="owner"):
        with self.lock:
            hid = self.resolve_host(hid)
            if not hid:
                return {"ok": False, "error": tr("no such machine", "没有这台机器")}
            h = self.hosts[hid]
            mode, t0, t1 = self._range(rng, hid)
            cols = ["cpu", "mem", "mem_total", "load"]
            src = list(self.host_live.get(hid, [])) if mode == "live" else self.host_history.get(hid, [])
            out = {"ok": True, "host": hid, "kind": h["kind"], "label": h.get("label"), "range": rng, "t0": t0, "t1": t1,
                   "series": self._series(src, t0, t1, cols, 400),
                   "notes": self.notes_public([n for n in self.conf.get("notes", []) if self.note_active(n) and
                                               n["scope"] in ("host", "gpu") and str(n["target"]).split("/")[0] == hid]),
                   "stats": (self.stats()["hosts"].get(hid))}
            gser = {}
            for key in [k for k in set(self.history) | set(self.live) if k.split("/")[0] == hid]:
                if mode == "live":
                    gser[key] = self._series(list(self.live.get(key, [])), t0, t1, ["util", "mem"], 200)
                else:
                    gser[key] = self._series([[p[0], p[1], p[2]] for p in self.history.get(key, [])], t0, t1,
                                             ["util", "mem"], 200)
            out["gpu_series"] = gser
            if h["kind"] == "local":
                rep = self.node_report(hid) or {}
                out["sys"] = rep.get("sys")
                out["gpus"] = self.local_gpu_view(hid)
            else:
                sv = self.slurm.get(hid) or {}
                out["sys"] = {k: v for k, v in (sv.get("sys") or {}).items() if not k.startswith("_")}
                out["jobs"] = sv.get("jobs", [])
                out["gpus"] = sv.get("gpus", [])
            return out

    def lease_detail(self, lid, role="owner"):
        with self.lock:
            l = self.leases.get(lid)
            if not l:
                return {"ok": False, "error": tr("no such task", "没有这个任务")}
            t1 = l.get("ended") or now()
            t0 = l["created"]
            keys = [f"{l['host']}/{i}" for i in (l.get("gpus") or [])]
            sv = self.slurm.get(l["host"]) or {}
            if l.get("jobid"):
                keys += [f"{l['host']}/{g['index']}" for g in sv.get("gpus", []) if g.get("job") == l["jobid"]]
            gser = {}
            for key in keys:
                if t1 - t0 < LIVE_KEEP * 5 and l["status"] in ACTIVE and key in self.live:
                    gser[key] = self._series(list(self.live[key]), t0, t1, ["util", "mem", "temp", "power"], 300)
                else:
                    gser[key] = self._series([[p[0], p[1], p[2], p[5] if len(p) > 5 else None,
                                               p[6] if len(p) > 6 else None] for p in self.history.get(key, [])],
                                             t0, t1, ["util", "mem", "temp", "power"], 300)
            msgs = [self.message_public(m) for m in self.messages
                    if (m["scope"] == "lease" and m["target"] == lid) or any(lid in msg_leases(r) for r in m["recipients"])]
            return {"ok": True, "lease": self.lease_public(l, full=True), "gpu_series": gser,
                    "notes": self.lease_notes(l), "messages": msgs if role == "owner" else []}

    def recipients(self, scope, target):
        """Who gets an instant message: agents running or queued in this scope right now."""
        rs = {}

        def add(holder, session, lease=None, project=None):
            # count each agent once: a record without a session merges into its session record (lease ids kept for task logs)
            extra = []
            if not session:
                same = next((r for r in rs.values() if r["holder"] == holder), None)
                if same:
                    if lease and lease not in msg_leases(same):
                        same.setdefault("leases", []).append(lease)
                    return
            elif f"h:{holder}" in rs:
                extra = [x for x in msg_leases(rs.pop(f"h:{holder}")) if x != lease]
            key = f"s:{session}" if session else f"h:{holder}"
            if key not in rs:
                rs[key] = {"key": key, "holder": holder, "session": session, "lease": lease, "project": project}
            elif lease and lease not in msg_leases(rs[key]):
                rs[key].setdefault("leases", []).append(lease)
            if extra:
                rs[key].setdefault("leases", []).extend(x for x in extra if x not in msg_leases(rs[key]))
        gpu_jobs = {}
        if scope == "gpu":
            h, _, i = target.partition("/")
            s = self.slurm.get(h) or {}
            gpu_jobs = {g.get("job") for g in s.get("gpus", []) if str(g.get("index")) == i and g.get("job")}
        for l in self.active_leases():
            hit = scope == "global" or \
                (scope == "host" and l["host"] == target) or \
                (scope == "project" and l.get("project") == target) or \
                (scope == "lease" and l["id"] == target) or \
                (scope == "gpu" and ((l["kind"] == "local" and l["host"] == target.split("/")[0]
                                      and int(target.split("/")[1]) in (l.get("gpus") or []))
                                     or (l["host"] == target.split("/")[0] and l.get("jobid") and l["jobid"] in gpu_jobs)))
            if hit:
                add(l["holder"], l.get("session"), l["id"], l.get("project"))
        if scope == "global":   # a global broadcast also reaches agents working recently without a GPU
            t = now()
            for a in self.agents.values():
                if t - a.get("last", 0) < AGENT_ACTIVE:
                    add(a["holder"], a.get("session"), None, a.get("project"))
        if scope == "agent":
            a = self.agents.get(target) or {}
            add(a.get("holder") or target.split(":", 1)[-1], a.get("session"), None, a.get("project"))
        if scope in ("global", "host", "project"):
            for w in self.waiters:
                r = w["req"]
                if scope == "global" or (scope == "host" and (not r.get("hosts") or target in r["hosts"])) \
                        or (scope == "project" and r.get("project") == target):
                    add(r.get("holder"), r.get("session"), None, r.get("project"))
        return list(rs.values())

    def prune_messages(self, t):
        """Old messages go. So do automatic reminders that a newer one of the same kind about the same thing replaces:
        an agent back from a break should not read ten outdated "this machine is idle". Replied-to ones stay."""
        keep_h = float(self.conf.get("keep_auto_messages_hours") or 24)
        keep_d = float(self.conf.get("keep_messages_days") or 7)
        seen, out = set(), []
        for m in reversed(self.messages):
            auto = m.get("by") == "gpool"
            if m["ts"] < t - (keep_h * 3600 if auto else keep_d * 86400):
                continue
            if auto and not m.get("replies") and (m.get("auto") or m["scope"]) != "demand":
                key = (m.get("auto") or m["scope"], m["scope"], m.get("target"))
                if key in seen:
                    continue
                seen.add(key)
            out.append(m)
        out = out[:300][::-1]
        if len(out) == len(self.messages):
            return False
        self.messages = out
        return True

    def delete_messages(self, ids=None, auto=False):
        with self.lock:
            n = len(self.messages)
            self.messages = [m for m in self.messages if not (m["id"] in (ids or ()) or (auto and m.get("by") == "gpool"))]
            self.save_state()
            return {"ok": True, "deleted": n - len(self.messages)}

    def send_message(self, scope, target, text, by=None, note_id=None):
        t = now()
        by = by or self.owner_name()
        if scope == "agent" and target not in self.agents:
            raise ValueError(tr("no such agent", "没有这个 Agent"))
        m = {"id": new_id("M"), "ts": t, "by": by, "scope": scope, "target": target, "text": text,
             "note_id": note_id, "recipients": self.recipients(scope, target), "delivered": {},
             "replies": [], "shown_leases": []}
        self.messages.append(m)
        self.prune_messages(t)
        who = tr(", ", "、").join(r["holder"] for r in m["recipients"]) or tr("(no matching agent right now)", "（现在没有相关 Agent 在跑）")
        self.event("message", tr(f"message [{self.note_label(m)}] to {who}: {text[:60]}", f"发消息［{self.note_label(m)}］给 {who}：{text[:60]}"))
        self.save_state()
        return self.message_public(m)

    def message_public(self, m):
        d = dict(m, label=self.note_label(m))
        d["n_delivered"] = sum(1 for r in m["recipients"] if r["key"] in m["delivered"])
        return d

    def inbox(self, holder, session=None, via="cli", mark=True):
        """Messages this agent has not received yet (marked delivered when returned)."""
        with self.lock:
            out = []
            for m in self.messages:
                if m.get("by") == "gpool" and m["scope"] == "lease" and \
                        (self.leases.get(m["target"]) or {}).get("status") not in ACTIVE:
                    continue   # an automatic note about a lease that has ended since: stale, don't deliver
                for r in m["recipients"]:
                    if r["key"] in m["delivered"]:
                        continue
                    if (session and r.get("session") == session) or \
                            (r.get("holder") == holder and (not r.get("session") or not session)):
                        if mark:
                            m["delivered"][r["key"]] = {"ts": now(), "via": via, "holder": holder}
                        out.append({"id": m["id"], "ts": m["ts"], "label": self.note_label(m), "text": m["text"],
                                    "lease": r.get("lease"), "scope": m["scope"], "target": m["target"]})
                        break
            if out and mark:
                self.save_state()
                self.event("message", tr(f"{holder} received {len(out)} message(s) ({via})", f"{holder} 收到 {len(out)} 条消息（{via}）"))
            return {"ok": True, "messages": out}

    def reply_message(self, mid, body):
        with self.lock:
            m = next((x for x in self.messages if x["id"] == mid), None)
            if not m:
                return {"ok": False, "error": tr("no such message", "没有这条消息")}
            text = str(body.get("text") or "").strip()[:1000]
            if not text:
                return {"ok": False, "error": tr("the reply is empty", "回复是空的")}
            m["replies"].append({"ts": now(), "holder": body.get("holder") or "?", "text": text})
            self.event("reply", tr(f"{body.get('holder')} replied [{self.note_label(m)}]: {text[:80]}",
                                   f"{body.get('holder')} 回复［{self.note_label(m)}］：{text[:80]}"))
            self.save_state()
            return {"ok": True}

    def lease_messages(self, lid):
        """Returned with heartbeats to `gpool run`: messages for this task (printed into the task log)."""
        out = []
        for m in self.messages:
            if lid in m.get("shown_leases", []):
                continue
            if any(lid in msg_leases(r) for r in m["recipients"]):
                m.setdefault("shown_leases", []).append(lid)
                out.append({"id": m["id"], "label": self.note_label(m), "text": m["text"]})
        return out

    def end_lease(self, l, reason, t=None):
        if l["status"] not in ACTIVE:
            return
        l["status"] = "ended"
        l["end_reason"] = reason
        l["ended"] = t or now()
        self.event("end", tr(f"{l['holder']}'s lease on {l['host']} ended: {reason}", f"{l['holder']} 在 {l['host']} 的租约结束：{reason}"),
                   host=l["host"], lease=l["id"])

    # ---------- alerts ----------
    def raise_alert(self, key, msg, host=None, by="gpool", auto=True):
        """One alert per key; automatic alerts are withdrawn by clear_alert when the condition clears."""
        for a in self.alerts.values():
            if a["key"] == key:
                a["msg"] = msg
                return a
        a = {"id": new_id("A"), "key": key, "msg": msg, "host": host, "by": by, "ts": now(), "auto": auto}
        self.alerts[a["id"]] = a
        self.event("alert", f"⚠ {msg}（{by}）", host=host)
        self.save_state()
        return a

    def clear_alert(self, key):
        for aid, a in list(self.alerts.items()):
            if a["key"] == key:
                del self.alerts[aid]
                self.event("alert", tr(f"recovered: {a['msg']}", f"已恢复：{a['msg']}"), host=a.get("host"))
                self.save_state()

    def resolve_alert(self, aid, body):
        with self.lock:
            a = self.alerts.pop(aid, None)
            if not a:
                return {"ok": False, "error": "no such alert"}
            self.event("alert", tr(f"resolved: {a['msg']} ({body.get('by') or '?'})", f"已处理：{a['msg']}（{body.get('by') or '?'}）"),
                       host=a.get("host"))
            self.save_state()
            return {"ok": True}

    def add_alert(self, body):
        with self.lock:
            msg = str(body.get("msg") or "").strip()
            if not msg:
                return {"ok": False, "error": tr("msg is empty", "msg 为空")}
            host = self.resolve_host(body.get("host")) if body.get("host") else None
            a = self.raise_alert(f"manual:{new_id('')}", msg, host=host, by=body.get("by") or "agent", auto=False)
            return {"ok": True, "alert": a}

    # ---------- progress / ETA ----------
    def update_lease(self, lid, body):
        with self.lock:
            l = self.leases.get(lid)
            if not l or l["status"] not in ACTIVE:
                return {"ok": False, "error": tr("no such lease, or it has ended", "租约不存在或已结束")}
            t = now()
            if body.get("eta_hours") is not None:
                l["eta"] = t + float(body["eta_hours"]) * 3600
            if body.get("progress") is not None:
                l["progress"] = str(body["progress"])[:200]
                l["progress_ts"] = t
            if body.get("purpose"):
                l["purpose"] = str(body["purpose"])[:200]
            if body.get("progress") is not None or body.get("eta_hours") is not None:
                log = l.setdefault("progress_log", [])
                entry = [t, l.get("progress"), l.get("eta")]
                if not log or log[-1][1:] != entry[1:]:
                    log.append(entry)
                del log[:-300]
            for k, v in (body.get("metrics") or {}).items():   # lightweight metrics (like wandb.log)
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    continue
                k = str(k)[:40]
                ms = l.setdefault("metrics", {})
                if k not in ms and len(ms) >= 20:
                    continue
                pts = ms.setdefault(k, [])
                pts.append([body.get("step") if body.get("step") is not None else None, v, t])
                if len(pts) > 1500:
                    del pts[1:-1:2]   # too many points: drop every other one, keep both ends
            self.save_state()
            return {"ok": True, "lease": self.lease_public(l)}

    def lease_eta(self, l):
        if l.get("eta"):
            return l["eta"]
        if l.get("est_hours"):
            return l["created"] + float(l["est_hours"]) * 3600
        if l["kind"] == "slurm" and l.get("jobid"):
            s = self.slurm.get(l["host"]) or {}
            j = next((j for j in s.get("jobs", []) if j["id"] == l["jobid"]), None)
            if j:
                return j.get("end_ts")
        if not l.get("hb") and l.get("expires"):
            return l["expires"]
        return None

    def estimate_wait(self, req):
        """Rough estimate: from the ETAs of running leases, when could N GPUs be free at the earliest?"""
        n = int(req.get("gpus", 1))
        mem_mb = float(req.get("mem_gb") or 0) * 1024
        want = req.get("hosts") or []
        t = now()
        best = None
        for hid, h in self.hosts.items():
            if h.get("kind") != "local" or not h.get("enabled", True) or (want and hid not in want):
                continue
            if h.get("preemptible") and not req.get("allow_preemptible", True):
                continue
            if h.get("owner") and not (self.owner_cache.get(hid) or {}).get("accept"):
                continue
            gpus = self.local_gpu_view(hid)
            if not gpus:
                continue
            times = []
            for g in gpus:
                if g["state"] == "reserved" or g.get("mem_total", 0) < mem_mb:
                    continue
                if g["state"] == "free":
                    times.append(t)
                elif g["state"] == "leased":
                    ets = [self.lease_eta(self.leases[x]) for x in g["holders"] if x in self.leases]
                    if ets and all(ets):
                        times.append(max(ets))
            times.sort()
            if len(times) >= n:
                cand = times[n - 1]
                best = cand if best is None else min(best, cand)
        return None if best is None else max(0, best - t)

    # ---------- periodic housekeeping ----------
    def housekeep(self, t=None):
        t = t or now()
        with self.lock:
            changed = False
            for hid, h in self.hosts.items():
                oc = h.get("owner")
                if oc and oc.get("until") and t >= float(oc["until"]):
                    old = oc["mode"]
                    oc["mode"] = oc.get("then") or "auto"
                    oc["until"] = None
                    self.event("mode", tr(f"{hid}: scheduled switch {old} → {oc['mode']}", f"{hid}: 定时切换 {old} → {oc['mode']}"), host=hid)
                    self.save_conf()
                # node online/offline
                if h.get("kind") == "local":
                    on = self.node_report(hid) is not None
                    if self.node_online.get(hid) is not None and self.node_online[hid] != on:
                        self.event("node", tr(f"{hid} node {'online' if on else 'offline'}", f"{hid} 节点{'上线' if on else '离线'}"), host=hid)
                    self.node_online[hid] = on
                    if on:
                        self.offline_since.pop(hid, None)
                        self.clear_alert(f"offline:{hid}")
                        rep = self.node_report(hid)
                        for g in rep.get("gpus", []):
                            if (g.get("util") or 0) >= 5:
                                self.gpu_active[(hid, g["index"])] = t
                    else:
                        since = self.offline_since.setdefault(hid, t)
                        if t - since > OFFLINE_END:
                            for l in self.active_leases(hid):
                                self.end_lease(l, tr("node offline (machine off or gpool node stopped)",
                                                     "节点离线（机器关机或 gpool node 停了）"), t)
                                changed = True
                            if h.get("alert_offline", not h.get("preemptible")) and self.nodes.get(hid):
                                self.raise_alert(f"offline:{hid}", tr(f"gpool node on {hid} has been offline for {fmt_dur(t - since)}",
                                                                      f"{hid} 的 gpool node 已离线 {fmt_dur(t - since)}"), hid)
                else:
                    s = self.slurm.get(hid) or {}
                    if s and not s.get("ok") and t - s.get("ts", t) > 600:
                        self.raise_alert(f"slurm:{hid}", tr(f"no Slurm status from {hid} for {fmt_dur(t - s.get('ts', t))}: {s.get('err')}",
                                                            f"{hid} 的 Slurm 状态已 {fmt_dur(t - s.get('ts', t))} 拿不到：{s.get('err')}"), hid)
                    elif s.get("ok"):
                        self.clear_alert(f"slurm:{hid}")
                        ns = (s.get("node_state") or "").lower()
                        if any(k in ns for k in ("drain", "down", "fail")):
                            self.raise_alert(f"drain:{hid}", tr(f"{hid} node state {s.get('node_state')} (see `sinfo -R`)",
                                                                f"{hid} 节点状态 {s.get('node_state')}（sinfo -R 看原因）"), hid)
                        else:
                            self.clear_alert(f"drain:{hid}")
                        for g in s.get("gpus", []):
                            if g.get("util", 0) >= 5:
                                self.gpu_active[(hid, g["index"], g.get("job"))] = t
                if oc:
                    prev = self.owner_evented.get(hid, {})
                    st = self.owner_of(hid, t)
                    self.owner_evented[hid] = st
                    gname = lambda x: (x.get("game") or {}).get("name")
                    if gname(prev) != gname(st):
                        if st.get("game"):
                            self.event("game", tr(f"{hid}: you are using the GPU ({st['game']['name']})",
                                                  f"{hid}: 检测到你在用 GPU（{st['game']['name']}）"), host=hid)
                        else:
                            self.event("game", tr(f"{hid}: you stopped using the GPU", f"{hid}: 你停止使用 GPU"), host=hid)
                    if prev.get("accept") != st["accept"] and prev:
                        self.event("owner", tr(f"{hid}: {'lendable' if st['accept'] else 'not lendable'} — {st['reason']}",
                                               f"{hid}: {'可借用' if st['accept'] else '不可借用'} — {st['reason']}"), host=hid)
                    if st["preempt"]:
                        grace = float(oc.get("grace_seconds", 20))
                        for l in self.active_leases(hid):
                            if l["status"] == "active":
                                l["status"] = "preempting"
                                l["preempt_at"] = t
                                l["preempt_deadline"] = t + grace
                                l["preempt_reason"] = st["reason"]
                                self.event("preempt", tr(f"reclaiming {l['holder']}'s lease on {hid}: {st['reason']}",
                                                         f"收回 {l['holder']} 的 {hid} 租约：{st['reason']}"), host=hid, lease=l["id"])
                                changed = True
            for l in list(self.leases.values()):
                if l["status"] == "preempting" and t > l.get("preempt_deadline", t) + 60:
                    self.end_lease(l, "preempted", t)
                    changed = True
                elif l["status"] in ("active",) and l.get("expires") and t > l["expires"]:
                    self.end_lease(l, "expired (" + (tr("heartbeat timed out", "心跳超时或到期") if l.get("hb") else tr("time is up", "到期")) + ")", t)
                    changed = True
                elif l["status"] == "submitting" and t > l.get("expires", t):
                    self.end_lease(l, "expired (" + tr("claimed but never submitted with sbatch", "申请后没有提交 sbatch") + ")", t)
                    changed = True
                elif l["status"] in ("queued", "running") and l.get("jobid"):
                    s = self.slurm.get(l["host"])
                    if s and s.get("ok") and s["ts"] > l.get("submitted", 0) + 5:
                        job = next((j for j in s.get("jobs", []) if j["id"] == l["jobid"]), None)
                        if job is None:
                            self.end_lease(l, tr("Slurm job finished", "Slurm 作业已结束"), t)
                        else:
                            st = "running" if job["state"] == "RUNNING" else "queued"
                            if st != l["status"]:
                                l["status"] = st
                        changed = True
                if l["status"] == "ended" and t - l.get("ended", t) > 48 * 3600:
                    del self.leases[l["id"]]
                    changed = True
            notes = self.conf.get("notes", [])
            keep = [n for n in notes if self.note_active(n, t) or
                    (n.get("scope") == "lease" and n.get("target") in self.leases and
                     t - (self.leases[n["target"]].get("ended") or t) < 86400)]
            if len(keep) != len(notes):
                self.conf["notes"] = keep
                self.save_conf()
            if self.prune_messages(t):
                changed = True
            if t - self.last_hist >= HIST_STEP:
                self.last_hist = t
                try:
                    self.check_demands(t)
                    self.check_idle(t)
                except Exception:
                    traceback.print_exc()
                try:
                    self.record_history(t)
                    if int(t / HIST_STEP) % 10 == 0:
                        self.save_history()
                except Exception:
                    traceback.print_exc()
            before = len(self.waiters)
            self.waiters = [w for w in self.waiters if t - w["seen"] <= WAITER_TTL]
            if len(self.waiters) != before:
                changed = True
            if changed:
                self.save_state()

    # ---------- API actions ----------
    def heartbeat(self, lid, body):
        with self.lock:
            l = self.leases.get(lid)
            if not l:
                return {"ok": False, "error": "no such lease", "action": "stop"}
            t = now()
            if l["status"] == "ended":
                if l.get("end_reason", "").startswith("expired") and l["kind"] == "local":
                    # expired because of a network blip: revive it as long as nobody took the GPUs
                    clash = [x for x in self.active_leases(l["host"])
                             if set(x.get("gpus") or []) & set(l.get("gpus") or [])]
                    if not clash:
                        l["status"] = "active"
                        l.pop("end_reason", None)
                        self.event("revive", tr(f"{l['holder']}'s lease revived after heartbeats resumed", f"{l['holder']} 的租约在心跳恢复后续上"),
                                   host=l["host"], lease=lid)
                    else:
                        return {"ok": False, "status": "ended", "action": "stop",
                                "reason": tr("the lease expired and the GPUs were taken", "租约已过期且卡已被别人租走")}
                else:
                    return {"ok": True, "status": "ended", "action": "stop", "reason": l.get("end_reason")}
            if body.get("pid"):
                l["pid"] = body["pid"]
                l["pgid"] = body.get("pgid")
                l["run_host"] = body.get("hostname")
                l["cmd"] = body.get("cmd")
                l["hb"] = True
            if l["hb"] and l["status"] == "active":
                l["expires"] = t + HB_TTL
            l["last_hb"] = t
            self.save_state()
            msgs = self.lease_messages(lid)
            if msgs:
                self.save_state()
            if l["status"] == "preempting":
                return {"ok": True, "status": "preempting", "action": "preempt", "messages": msgs,
                        "no_requeue": bool(l.get("no_requeue")),
                        "grace": max(1, l["preempt_deadline"] - t), "reason": l.get("preempt_reason")}
            return {"ok": True, "status": l["status"], "action": "none", "expires": l.get("expires"), "messages": msgs}

    def release(self, lid, body):
        with self.lock:
            l = self.leases.get(lid)
            if not l:
                return {"ok": False, "error": "no such lease"}
            reason = body.get("reason") or "released"
            if l["status"] == "preempting":
                reason = "preempted (" + tr("exited", "已退出") + ")"
            self.end_lease(l, reason)
            l["exit_code"] = body.get("exit_code")
            self.save_state()
            return {"ok": True}

    def stop_lease(self, lid, body):
        """The owner stops a task: local tasks go through the reclaim path (SIGTERM → grace → SIGKILL, no requeue);
        Slurm jobs are scancel'ed."""
        with self.lock:
            l = self.leases.get(lid)
            if not l or l["status"] not in ACTIVE:
                return {"ok": False, "error": tr("no such task, or it has ended", "任务不存在或已结束")}
            why = str(body.get("reason") or tr("stopped by the owner", "主人手动停止"))[:200]
            t = now()
            if l["kind"] == "local":
                if not l.get("pid"):
                    self.end_lease(l, f"released ({why})", t)
                else:
                    l["status"] = "preempting"
                    l["preempt_at"] = t
                    l["preempt_deadline"] = t + float(body.get("grace") or 30)
                    l["preempt_reason"] = why
                    l["no_requeue"] = True
                self.event("preempt", tr(f"the owner stopped {l['holder']}'s task: {why}", f"主人停止 {l['holder']} 的任务：{why}"),
                           host=l["host"], lease=lid)
                self.save_state()
                return {"ok": True}
            job = l.get("jobid")
            h = self.hosts.get(l["host"]) or {}
        if job:   # ssh outside the lock
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", h["ssh"], "scancel", str(job)],
                               capture_output=True, text=True, timeout=30)
            if r.returncode != 0:
                return {"ok": False, "error": tr("scancel failed: ", "scancel 失败：") + (r.stderr or r.stdout).strip()[:200]}
        with self.lock:
            self.end_lease(l, f"cancelled ({why})")
            self.event("preempt", tr(f"the owner cancelled {l['holder']}'s Slurm job {job or ''}: {why}",
                                     f"主人取消 {l['holder']} 的 Slurm 作业 {job or ''}：{why}"), host=l["host"], lease=lid)
            self.save_state()
        return {"ok": True}

    def extend(self, lid, body):
        with self.lock:
            l = self.leases.get(lid)
            if not l or l["status"] not in ACTIVE:
                return {"ok": False, "error": tr("no such lease, or it has ended", "租约不存在或已结束")}
            hrs = float(body.get("hours", 1))
            l["expires"] = max(l.get("expires") or now(), now()) + hrs * 3600
            self.save_state()
            return {"ok": True, "expires": l["expires"]}

    def set_slurm_job(self, lid, body):
        with self.lock:
            l = self.leases.get(lid)
            if not l:
                return {"ok": False, "error": "no such lease"}
            l["jobid"] = str(body["jobid"])
            l["status"] = "queued"
            l["submitted"] = now()
            l.pop("expires", None)
            self.event("submit", tr(f"{l['holder']} submitted job {l['jobid']} on {l['host']}", f"{l['holder']} 在 {l['host']} 提交了作业 {l['jobid']}"),
                       host=l["host"], lease=lid)
            self.save_state()
            return {"ok": True}

    def set_mode(self, host, body):
        with self.lock:
            hid = self.resolve_host(host)
            if not hid or "owner" not in self.hosts[hid]:
                return {"ok": False, "error": tr(f"{host} is not a lendable desktop (turn it on with `gpool host lend {host} on`)",
                                                 f"{host} 不是可借出的桌面机（用 `gpool host lend {host} on` 打开）")}
            oc = self.hosts[hid]["owner"]
            mode = body.get("mode")
            if mode not in ("owner", "auto", "lent"):
                return {"ok": False, "error": tr("mode must be owner / auto / lent", "mode 只能是 owner / auto / lent")}
            oc["mode"] = mode
            oc["until"] = float(body["until"]) if body.get("until") else None
            oc["then"] = body.get("then") or ("auto" if mode != "auto" else "auto")
            names = mode_names()
            msg = tr(f"{hid}: switched to \"{names[mode]}\"", f"{hid}: 切换为「{names[mode]}」")
            if oc["until"]:
                msg += tr(f", becomes \"{names.get(oc['then'], oc['then'])}\" at {fmt_clock(oc['until'])}",
                          f"，{fmt_clock(oc['until'])} 后变为「{names.get(oc['then'], oc['then'])}」")
            self.event("mode", msg + f"（{body.get('by') or '?'}）", host=hid)
            self.save_conf()
            self.housekeep()
            return {"ok": True, "owner": oc, "state": self.owner_cache.get(hid)}

    def set_policy(self, host, body):
        with self.lock:
            if host == "*":
                if "pool_notes" in body:   # old API: replace the global note text
                    self._replace_notes("global", "", body["pool_notes"])
                self.save_conf()
                return {"ok": True}
            hid = self.resolve_host(host)
            if not hid:
                return {"ok": False, "error": tr(f"no such machine: {host}", f"没有这台机器：{host}")}
            h = self.hosts[hid]
            body = dict(body)
            if "notes" in body:   # old API: replace this machine's note text
                self._replace_notes("host", hid, body.pop("notes"))
                if not body:
                    self.save_conf()
                    return {"ok": True, "host": h}
            changed = []
            if "lend" in body:
                if h["kind"] != "local":
                    return {"ok": False, "error": tr("only local machines can be lent", "只有本地机器可以借出")}
                on = coerce(bool, body.pop("lend"))
                set_lending(h, on)
                changed.append("lend=" + ("on" if on else "off"))
            upd = []   # validate everything first, then apply together
            try:
                for k, v in body.items():
                    if k in POLICY_FIELDS:
                        upd.append((h, k, coerce(POLICY_FIELDS[k], v)))
                    elif k.startswith("owner.") and "owner" in h and k[6:] in OWNER_FIELDS:
                        upd.append((h["owner"], k[6:], coerce(OWNER_FIELDS[k[6:]], v)))
            except (ValueError, TypeError) as e:
                return {"ok": False, "error": f"{k}: {e}"}
            for d, k, v in upd:
                d[k] = v
            changed += [("owner." if d is not h else "") + k for d, k, _ in upd]
            if not changed:
                return {"ok": False, "error": tr("no recognized field", "没有可识别的字段"), "fields": list(POLICY_FIELDS) +
                        ["lend"] + ["owner." + k for k in OWNER_FIELDS]}
            self.event("policy", tr(f"{hid}: changed {', '.join(changed)}", f"{hid}: 修改了 {', '.join(changed)}"), host=hid)
            self.save_conf()
            return {"ok": True, "host": h}

    def set_pool(self, body):
        """Pool-wide settings: lang, owner_name, slurm_user, auto_add_nodes."""
        with self.lock:
            upd = {}
            try:
                for k, v in body.items():
                    if k in POOL_FIELDS:
                        upd[k] = coerce(POOL_FIELDS[k], v)
            except (ValueError, TypeError) as e:
                return {"ok": False, "error": f"{k}: {e}"}
            if not upd:
                return {"ok": False, "error": tr("no recognized field", "没有可识别的字段"), "fields": list(POOL_FIELDS)}
            self.conf.update(upd)
            if "lang" in upd:
                set_lang(upd["lang"])
            self.event("policy", tr(f"pool settings changed: {', '.join(upd)}", f"修改了资源池设置：{', '.join(upd)}"))
            self.save_conf()
            return {"ok": True, "pool": {k: self.conf.get(k) for k in POOL_FIELDS}}

    def add_host(self, body):
        """Add a machine: kind local (a GPU machine running `gpool node`) or slurm (a cluster reached over ssh)."""
        with self.lock:
            try:
                hid = clean_host_id(body.get("name"))
                kind = body.get("kind") or "local"
                if hid in self.hosts:
                    raise ValueError(tr(f"{hid} already exists", f"{hid} 已经存在"))
                opts = {}
                for k in ("label", "ssh", "gpu_name", "partition", "gpu_probe", "disk_path", "slurm_user", "sbatch_args"):
                    if body.get(k):
                        opts[k] = str(body[k])
                if body.get("shared_account"):
                    opts["shared_account"] = coerce(bool, body["shared_account"])
                for k in ("aliases", "hostnames", "yield_to"):
                    if body.get(k):
                        opts[k] = coerce("strlist", body[k])
                for k, typ in (("gpus_total", int), ("gpus_per_node", int), ("gpu_mem_gb", float), ("max_gpus", int),
                               ("priority", int), ("max_hours", float), ("max_lease_hours", float)):
                    if body.get(k) not in (None, ""):
                        opts[k] = typ(body[k])
                h = new_host(hid, kind, lend=coerce(bool, body.get("lend") or False), **opts)
                if kind == "slurm" and not h.get("gpu_name"):
                    h["gpu_name"] = guess_gpu_name(h.get("label"))
            except (ValueError, TypeError) as e:
                return {"ok": False, "error": str(e)}
            if kind == "local" and not h["hostnames"]:
                h["hostnames"] = [str(body.get("name"))]
            h["label"] = h["label"] or hid
            self.hosts[hid] = h
            self.event("policy", tr(f"machine added: {hid} ({kind})", f"添加机器：{hid}（{kind}）"), host=hid)
            self.save_conf()
            return {"ok": True, "host": hid, "conf": h}

    def remove_host(self, name):
        with self.lock:
            hid = self.resolve_host(name)
            if not hid:
                return {"ok": False, "error": tr(f"no such machine: {name}", f"没有这台机器：{name}")}
            for l in self.active_leases(hid):
                self.end_lease(l, tr("machine removed from the pool", "机器已移出资源池"))
            del self.hosts[hid]
            for store in (self.nodes, self.slurm, self.node_online, self.free_since, self.offline_since):
                store.pop(hid, None)
            self.conf["notes"] = [n for n in self.conf.get("notes", [])
                                  if not (n["scope"] in ("host", "gpu") and str(n.get("target")).split("/")[0] == hid)]
            for k in [k for k in self.alerts if self.alerts[k].get("host") == hid]:
                del self.alerts[k]
            self.event("policy", tr(f"machine removed: {hid}", f"移除机器：{hid}"))
            self.save_conf()
            self.save_state()
            return {"ok": True, "host": hid}

    def _auto_add(self, body):
        """A node reported in from a machine the pool does not know: add it as a local host."""
        hn = str(body.get("hostname") or "")
        name = body.get("host") or hn
        try:
            hid = base = clean_host_id(name)
        except ValueError:
            return None
        k = 2
        while hid in self.hosts:
            hid = f"{base}-{k}"
            k += 1
        gpus = body.get("gpus") or []
        label = hid
        if gpus:
            names = [g.get("name") or "GPU" for g in gpus]
            same = len(set(names)) == 1
            mem = round((gpus[0].get("mem_total") or 0) / 1024)
            label = f"{hid} · " + (f"{len(gpus)}× {names[0]} {mem}GB" if same else ", ".join(names))
        h = new_host(hid, "local", lend=bool(body.get("lend")), label=label, hostnames=[hn] if hn else [])
        self.hosts[hid] = h
        self.event("node", tr(f"new machine joined: {hid} ({label})", f"新机器加入：{hid}（{label}）"), host=hid)
        self.save_conf()
        return hid

    def join_info(self, base):
        """Copy-paste commands that add other machines to this pool (owner only: they contain tokens)."""
        b = base.rstrip("/")
        u = urllib.parse.urlparse(b)
        if u.hostname in ("127.0.0.1", "localhost", "::1"):
            ips = lan_ips()
            if ips:
                b = f"{u.scheme}://{ips[0]}:{u.port or DEFAULT_PORT}"
        at, ot = self.server_conf["agent_token"], self.server_conf["token"]
        inst = f"curl -fsSL {b}/install.sh | bash -s --"
        items = [
            {"id": "node", "title": tr("Add a Linux machine with NVIDIA GPUs", "加入一台有 NVIDIA GPU 的 Linux 机器"),
             "desc": tr("Run it on that machine. Its GPUs join the pool and it shows up here within seconds.",
                        "在那台机器上运行。它的 GPU 会加入资源池，几秒后出现在这里。"),
             "cmd": f"{inst} node --server {b} --token {at}"},
            {"id": "desktop", "title": tr("Lend a Windows gaming PC (run inside WSL)", "借出 Windows 游戏机（在 WSL 里运行）"),
             "desc": tr("Agents use its GPU while you're not gaming; it is reclaimed within seconds when you start a game "
                        "or a local LLM. Adds a tray icon and desktop shortcuts.",
                        "你不玩游戏时借给 Agent；开游戏或本地大模型时几秒内收回。会装托盘图标和桌面快捷方式。"),
             "cmd": f"{inst} desktop --server {b} --token {at} --owner-token {ot}"},
            {"id": "client", "title": tr("Let agents on another machine use the pool", "让另一台机器上的 Agent 使用资源池"),
             "desc": tr("Command line only, no GPUs of its own (a laptop, a Slurm login node, ...).",
                        "只装命令行，不贡献 GPU（笔记本、Slurm 登录节点等）。"),
             "cmd": f"{inst} client --server {b} --token {at}"},
            {"id": "slurm", "title": tr("Add a Slurm cluster", "加入一个 Slurm 集群"),
             "desc": tr("Run it on this server, which must reach the cluster with `ssh <alias>` without a password.",
                        "在这台服务器上运行；它需要能免密 `ssh <别名>` 到集群。"),
             "cmd": "gpool host add <name> --slurm --ssh <alias> --gpus <total GPUs> --gpu-mem <GB per GPU>"},
        ]
        return {"ok": True, "urls": [b], "items": items}

    def _replace_notes(self, scope, target, text):
        notes = [n for n in self.conf.get("notes", []) if not (n["scope"] == scope and n.get("target") == target)]
        text = str(text or "").strip()
        if text:
            notes.append({"id": new_id("N"), "scope": scope, "target": target, "text": text, "by": self.owner_name(),
                          "ts": now(), "expires": None})
        self.conf["notes"] = notes
        self.event("note", tr(f"note [{self.note_label({'scope': scope, 'target': target})}] updated",
                              f"备注［{self.note_label({'scope': scope, 'target': target})}］已更新"))

    def node_report_in(self, body):
        with self.lock:
            hid = self.resolve_host(body.get("host")) or self.host_of_hostname(body.get("hostname"))
            if not hid and self.conf.get("auto_add_nodes", True):
                hid = self._auto_add(body)
            if not hid:
                return {"ok": False, "error": tr(f"unknown node {body.get('host') or body.get('hostname')}: "
                                                 f"add it with `gpool host add`", f"未知节点 {body.get('host') or body.get('hostname')}："
                                                 f"先用 `gpool host add` 添加")}
            if self.hosts[hid]["kind"] != "local":
                return {"ok": False, "error": tr(f"{hid} is a Slurm host, not a node", f"{hid} 是 Slurm 集群，不是节点")}
            t = now()
            self.nodes[hid] = {"ts": t, "report": body}
            for g in body.get("gpus", []):
                self.live.setdefault(f"{hid}/{g['index']}", collections.deque(maxlen=LIVE_KEEP)).append(
                    [t, g.get("util"), g.get("mem_used"), g.get("temp"), g.get("power")])
            sy = body.get("sys") or {}
            if sy.get("mem_total"):
                self.host_live.setdefault(hid, collections.deque(maxlen=LIVE_KEEP)).append(
                    [t, sy.get("cpu"), sy.get("mem_used"), sy.get("mem_total"), (sy.get("load") or [None])[0]])
            self.housekeep()
            kill = []
            for l in self.active_leases(hid):
                if l["status"] == "preempting":
                    kill.append({"lease": l["id"], "pgid": l.get("pgid"), "pid": l.get("pid"),
                                 "run_host": l.get("run_host"),
                                 "deadline_in": l["preempt_deadline"] - now()})
            st = self.owner_cache.get(hid)
            oc = self.hosts[hid].get("owner") or {}
            ku = None
            mode = oc.get("kill_unmanaged") or "none"
            if st and st.get("preempt") and mode in ("agents", "all"):
                ku = {"mode": mode, "grace": float(oc.get("grace_seconds", 20)), "reason": st["reason"]}
            return {"ok": True, "host": hid, "kill": kill, "kill_unmanaged": ku, "usage_minutes": self.conf.get("usage_minutes")}

    # ---------- status snapshot ----------
    def brief(self, host):
        """Compact status for the Windows tray app."""
        with self.lock:
            hid = self.resolve_host(host)
            if not hid:
                return {"ok": False, "error": "no such host"}
            h = self.hosts[hid]
            st = self.owner_of(hid) if h.get("owner") else None
            ls = [{"holder": l["holder"], "project": l["project"], "purpose": l.get("purpose"),
                   "status": l["status"], "eta": self.lease_eta(l), "since": l["created"]}
                  for l in self.active_leases(hid)]
            return {"ok": True, "host": hid, "online": self.node_report(hid) is not None,
                    "owner": h.get("owner"), "state": st, "leases": ls, "now": now()}

    def snapshot(self, role="owner"):
        with self.lock:
            self.housekeep()
            t = now()
            hosts = []
            for hid, h in self.hosts.items():
                d = {"id": hid, **{k: v for k, v in h.items()}}
                if h["kind"] == "local":
                    d["gpus"] = self.local_gpu_view(hid)
                    d["online"] = d["gpus"] is not None
                    rep = self.node_report(hid)
                    d["node_ts"] = (self.nodes.get(hid) or {}).get("ts")
                    if rep:
                        d["node_error"] = rep.get("error")
                        d["wsl"] = rep.get("wsl") is not None
                        w = rep.get("windows")
                        if w and role == "owner":
                            _, age = self.win_sample(hid)
                            d["windows"] = {"idle_s": w.get("idle_s"), "fg": w.get("fg"), "fs": w.get("fs"),
                                            "steam_app": w.get("steam_app"), "age": age,
                                            "procs": (w.get("procs") or [])[:12]}
                    if h.get("owner"):
                        st = dict(self.owner_of(hid, t))
                        if role == "owner":
                            seen = self.rt[hid].get("seen", {})
                            d["seen_apps"] = sorted(({"key": k, **v} for k, v in seen.items()),
                                                    key=lambda e: -e.get("last", 0))[:15]
                        else:   # agents need not know which program the owner is running
                            st = {"accept": st["accept"], "preempt": st["preempt"], "mode": st["mode"],
                                  "reason": tr("the owner is using this machine", "主人正在用这台机器") if not st["accept"]
                                  else tr("lendable", "可借用")}
                        d["owner_state"] = st
                else:
                    d["slurm"] = self.slurm_view(hid)
                    s = self.slurm.get(hid) or {}
                    d["online"] = bool(s.get("ok"))
                    d["slurm_error"] = s.get("err")
                    d["slurm_ts"] = s.get("ts")
                d["leases"] = [l["id"] for l in self.active_leases(hid)]
                hosts.append(d)
            leases = sorted(self.leases.values(), key=lambda l: -l["created"])
            return {
                **{k: self.conf.get(k) for k in POOL_FIELDS},
                "version": VERSION, "now": t, "pool_notes": self.conf.get("pool_notes", ""),
                "slurm_user": self.slurm_user(), "lang": LANG, "owner_name": self.conf.get("owner_name") or "",
                "auto_add_nodes": self.conf.get("auto_add_nodes", True),
                "hosts": hosts,
                "leases": [self.lease_public(l) for l in leases if l["status"] in ACTIVE],
                "recent": [self.lease_public(l) for l in leases if l["status"] not in ACTIVE][:30],
                "waiters": [{"id": w["id"], "created": w["created"], "holder": w["req"].get("holder"),
                             "session": w["req"].get("session"), "host_pref": w["req"].get("hosts"),
                             "project": w["req"].get("project"), "purpose": w["req"].get("purpose"),
                             "desc": self._req_desc(w["req"]), "eta_s": self.estimate_wait(w["req"])}
                            for w in self.waiters],
                "alerts": sorted(self.alerts.values(), key=lambda a: -a["ts"]),
                "events": list(self.events)[-80:][::-1],
                "lan": lan_ips(), "role": role,
                "password_set": bool(self.server_conf.get("password")) if role == "owner" else None,
                "projects": {k: v.get("slot") for k, v in self.projects.items()},
                "notes": self.notes_public([n for n in self.conf.get("notes", []) if self.note_active(n, t)]),
                "messages": [self.message_public(m) for m in self.messages[-40:][::-1]] if role == "owner" else [],
                "agents": self.agents_public() if role == "owner" else [],
                "free_since": {k: v for k, v in self.free_since.items()},
            }


def lan_ips():
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=3).stdout.split()
        return [ip for ip in out if ":" not in ip and not ip.startswith(("172.17.", "172.18.", "10.200."))]
    except Exception:
        return []


# ---------- Slurm polling ----------
# A "slurm" host is a cluster (or one partition of it) the server reaches with `ssh <alias>`. Every SLURM_POLL
# seconds the server runs one small shell script there: per-GPU status (optional), squeue, sinfo, load/memory.

# Output of an optional per-GPU helper (set `gpu_probe`), one GPU per line:
#   "0  87%  20480/24564  65C  300W  job 1234 (alice)"
GPUS_LINE = re.compile(r"^\s*(\d+)\s+(\d+)%\s+(\d+)/(\d+)\s+(\d+)C\s+(\d+)W\s+(.*)$")
DEFAULT_GPU_PROBE = ("gpus 2>/dev/null || nvidia-smi --query-gpu=index,utilization.gpu,memory.used,memory.total,"
                     "temperature.gpu,power.draw,name --format=csv,noheader,nounits 2>/dev/null")


def parse_gres(s: str) -> int:
    m = re.search(r"gpu(?::[\w.-]+)?:(\d+)", s or "")
    return int(m.group(1)) if m else 0


def parse_slurm_time(s, tz_hours=0.0):
    """squeue %S (the cluster's local time) -> epoch seconds."""
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)", s or "")
    if not m:
        return None
    import calendar
    y, mo, d, H, M, S = map(int, m.groups())
    return calendar.timegm((y, mo, d, H, M, S, 0, 0, 0)) - tz_hours * 3600


def parse_limit(s):
    """'2:50:00' / '1-00:00:00' / '40:00' -> seconds."""
    m = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)", (s or "").strip())
    if not m:
        return None
    d, h, mi, se = (int(x) if x else 0 for x in m.groups())
    if m.group(2) is None:   # 'MM:SS'
        return d * 86400 + mi * 60 + se
    return d * 86400 + h * 3600 + mi * 60 + se


def parse_tz(s):
    m = re.fullmatch(r"\s*([+-])(\d\d)(\d\d)\s*", s or "")
    if not m:
        return None
    v = int(m.group(2)) + int(m.group(3)) / 60
    return v if m.group(1) == "+" else -v


def slurm_script(h: dict) -> str:
    part = h.get("partition")
    pf = f" -p {shlex.quote(part)}" if part else ""
    disk = h.get("disk_path")
    disk = shlex.quote(disk) if disk else '"$HOME"'
    return ("{ " + (h.get("gpu_probe") or DEFAULT_GPU_PROBE) + "; } 2>/dev/null; echo '@@SQ'; "
            f"squeue -h{pf} -o '%i|%u|%T|%b|%M|%l|%j|%k|%r|%S'; echo '@@SI'; "
            f"sinfo -h{pf} -o '%T' | head -1; echo '@@SYS'; cat /proc/loadavg; head -1 /proc/stat; "
            "grep -E '^(MemTotal|MemAvailable|SwapTotal|SwapFree):' /proc/meminfo; nproc; cut -d' ' -f1 /proc/uptime; "
            f"df -Pk {disk} 2>/dev/null | tail -1; echo '@@TZ'; date +%z")


GPU_NAME_RE = re.compile(r"\b((?:RTX|GTX|TITAN|Quadro|Tesla)\s?(?:PRO\s?)?[A-Z]?\d{3,4}(?:\s?(?:Ti|SUPER))?|[ABHL]\d{2,3}[A-Z]?|L40S?|MI\d{3}X?)\b", re.I)


def guess_gpu_name(label):
    """'cluster1 · 4× RTX 4090 24GB' -> 'RTX 4090' (for Slurm hosts whose probe doesn't report the model)."""
    m = GPU_NAME_RE.search(label or "")
    return m.group(1) if m else ""


def parse_gpu_lines(txt):
    gpus = []
    for ln in txt.splitlines():
        m = GPUS_LINE.match(ln)
        if m:
            held = m.group(7).strip()
            jm = re.match(r"job (\d+) \((\S+)\)", held)
            gpus.append({"index": int(m.group(1)), "util": int(m.group(2)), "mem_used": int(m.group(3)),
                         "mem_total": int(m.group(4)), "temp": int(m.group(5)), "power": int(m.group(6)),
                         "job": jm.group(1) if jm else None, "user": jm.group(2) if jm else None})
            continue
        f = [x.strip() for x in ln.split(",")]
        if len(f) >= 6 and f[0].isdigit():   # nvidia-smi CSV (no job mapping)
            num = lambda x: int(float(x)) if re.fullmatch(r"[\d.]+", x or "") else None
            g = {"index": int(f[0]), "util": num(f[1]) or 0, "mem_used": num(f[2]) or 0, "mem_total": num(f[3]) or 0,
                 "temp": num(f[4]), "power": num(f[5]), "job": None, "user": None}
            if len(f) > 6 and f[6]:
                g["model"] = f[6].replace("NVIDIA GeForce ", "").replace("NVIDIA ", "")
            gpus.append(g)
    return gpus


def poll_slurm_host(h: dict, timeout=25):
    remote = slurm_script(h)
    hn = socket.gethostname().lower()
    if hn in [x.lower() for x in h.get("hostnames", [])]:
        cmd = ["bash", "-c", remote]
    else:
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", h["ssh"], remote]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0 and "@@SQ" not in r.stdout:
        msg = (r.stderr or r.stdout).strip().splitlines()
        raise RuntimeError(msg[-1] if msg else f"ssh rc={r.returncode}")
    out = r.stdout
    part_gpus, rest = out.split("@@SQ", 1)
    part_sq, part_si = rest.split("@@SI", 1)
    part_si, _, part_sys = part_si.partition("@@SYS")
    part_sys, _, part_tz = part_sys.partition("@@TZ")
    gpus = parse_gpu_lines(part_gpus)
    tz = h.get("tz_hours")
    if tz is None:
        tz = parse_tz(part_tz)
    if tz is None:
        tz = -time.timezone / 3600
    jobs = []
    for ln in part_sq.strip().splitlines():
        f = ln.split("|")
        if len(f) < 10:
            continue
        if f[2] not in ("RUNNING", "PENDING", "CONFIGURING", "COMPLETING"):
            continue
        state = "RUNNING" if f[2] in ("RUNNING", "CONFIGURING", "COMPLETING") else "PENDING"
        start_ts = parse_slurm_time(f[9], float(tz))
        lim = parse_limit(f[5])
        jobs.append({"id": f[0], "user": f[1], "state": state, "gpus": parse_gres(f[3]),
                     "elapsed": f[4], "limit": f[5], "name": f[6], "comment": f[7],
                     "reason": f[8], "start_ts": start_ts,
                     "end_ts": (start_ts + lim) if (start_ts and lim) else None})
    return {"gpus": gpus, "jobs": jobs, "node_state": part_si.strip(), "sys_raw": parse_remote_sys(part_sys)}


def parse_remote_sys(txt):
    """System metrics of a Slurm login/compute node (CPU % needs the previous /proc/stat; see slurm_loop)."""
    out = {}
    try:
        lines = [x for x in txt.strip().splitlines() if x.strip()]
        la = lines[0].split()
        out["load"] = [float(x) for x in la[:3]]
        out["cpu_ticks"] = [int(x) for x in lines[1].split()[1:]]
        mi = {}
        for ln in lines[2:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                mi[k] = int(v.split()[0]) // 1024
            elif ln.strip().isdigit() and "cores" not in out:
                out["cores"] = int(ln)
            elif re.fullmatch(r"[\d.]+", ln.strip()):
                out["uptime"] = float(ln)
            elif ln.startswith("/"):
                f = ln.split()
                out["disk_total"], out["disk_free"] = int(f[1]) // (1 << 20), int(f[3]) // (1 << 20)
                out["disk_path"] = f[5]
        out["mem_total"] = mi.get("MemTotal")
        out["mem_used"] = mi["MemTotal"] - mi.get("MemAvailable", 0) if "MemTotal" in mi else None
        out["swap_used"] = mi.get("SwapTotal", 0) - mi.get("SwapFree", 0)
    except Exception:
        pass
    return out


def _poll_one(item):
    hid, h = item
    try:
        return hid, h, poll_slurm_host(h), None
    except Exception as e:
        return hid, h, None, e


def slurm_loop(pool: Pool, stop: threading.Event):
    while not stop.is_set():
        slurm_poll_once(pool)
        try:
            pool.housekeep()
        except Exception:
            traceback.print_exc()
        stop.wait(SLURM_POLL)


def slurm_poll_once(pool: Pool):
    """Poll every cluster at the same time, so one that hangs (VPN down, slow login node) can't delay the rest."""
    todo = [(hid, h) for hid, h in list(pool.hosts.items()) if h.get("kind") == "slurm" and h.get("enabled", True)]
    polled = []
    if todo:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(todo)) as ex:
            polled = list(ex.map(_poll_one, todo))
    for hid, h, data, err in polled:
        try:
            if err is not None:
                raise err
            with pool.lock:
                if hid not in pool.hosts:
                    continue
                prev = pool.slurm.get(hid) or {}
                if prev and not prev.get("ok"):
                    pool.event("node", tr(f"{hid} Slurm status is back", f"{hid} Slurm 状态恢复"), host=hid)
                sy = data.pop("sys_raw", {}) or {}
                ticks = sy.pop("cpu_ticks", None)
                pt = (prev.get("sys") or {}).get("_ticks")
                if ticks and pt and len(ticks) >= 5:
                    idle = (ticks[3] + ticks[4]) - (pt[3] + pt[4])
                    tot = sum(ticks[:8]) - sum(pt[:8])
                    if tot > 0:
                        sy["cpu"] = round(100 * (1 - idle / tot), 1)
                sy["_ticks"] = ticks
                t = now()
                pool.slurm[hid] = {"ts": t, "ok": True, "err": None, "sys": sy, **data}
                if not h.get("gpu_name"):
                    model = next((g.get("model") for g in data.get("gpus", []) if g.get("model")), None)
                    if model:
                        h["gpu_name"] = model
                for g in data.get("gpus", []):
                    pool.live.setdefault(f"{hid}/{g['index']}", collections.deque(maxlen=LIVE_KEEP)).append(
                        [t, g.get("util"), g.get("mem_used"), g.get("temp"), g.get("power")])
                if sy.get("mem_total"):
                    pool.host_live.setdefault(hid, collections.deque(maxlen=LIVE_KEEP)).append(
                        [t, sy.get("cpu"), sy.get("mem_used"), sy.get("mem_total"), (sy.get("load") or [None])[0]])
        except Exception as e:
            with pool.lock:
                prev = pool.slurm.get(hid) or {}
                if prev.get("ok", True):
                    pool.event("node", tr(f"{hid}: cannot get Slurm status: {e}", f"{hid} Slurm 状态获取失败：{e}"), host=hid)
                pool.slurm[hid] = {**prev, "ok": False, "err": str(e)[:200], "err_ts": now()}


def housekeep_loop(pool: Pool, stop: threading.Event):
    while not stop.is_set():
        try:
            pool.housekeep()
        except Exception:
            traceback.print_exc()
        stop.wait(5)


# ---------- the app as a tarball, so `curl .../install.sh | bash` works without git ----------

APP_FILES = ["gpool.py", "install.sh", "AGENT_GUIDE.md", "AGENT_GUIDE.zh.md", "LICENSE", "README.md",
             "web", "win", "hooks", "scripts", "skill"]
_TARBALL: dict = {}


def app_tarball() -> bytes:
    stamp = max((p.stat().st_mtime for name in APP_FILES for p in
                 ([APP_DIR / name] if (APP_DIR / name).is_file() else (APP_DIR / name).rglob("*"))
                 if p.exists()), default=0)
    if _TARBALL.get("stamp") != stamp:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name in APP_FILES:
                p = APP_DIR / name
                if p.exists():
                    tf.add(str(p), arcname=f"gpool/{name}",
                           filter=lambda ti: None if "__pycache__" in ti.name or ti.name.endswith(".pyc") else ti)
        _TARBALL.update(stamp=stamp, data=buf.getvalue())
    return _TARBALL["data"]


# ---------- HTTP ----------

OWNER_ONLY = re.compile(r"^/api/(hosts(/[\w.*-]+/(mode|policy|advertise))?|notes(/\w+)?|messages(/delete)?|usage/forget|config|waiters/\w+/move"
                        r"|lease/\w+/stop|pool|join|password)$")
MAX_BODY = 1 << 20


def make_handler(pool: Pool):
    tokens = {pool.server_conf["token"]: "owner", pool.server_conf["agent_token"]: "agent"}
    login_fails, fails_lock = {}, threading.Lock()   # client address -> times of recent wrong passwords

    class H(BaseHTTPRequestHandler):
        server_version = "gpool/" + VERSION

        def log_message(self, fmt, *a):
            if os.environ.get("GPOOL_HTTP_LOG"):
                sys.stderr.write("%s %s\n" % (self.address_string(), fmt % a))

        def _send(self, code, obj=None, ctype="application/json; charset=utf-8", raw=None, headers=None):
            body = raw if raw is not None else json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Gpool-Lang", LANG)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            if getattr(self, "_inbox_n", 0):
                self.send_header("X-Gpool-Inbox", str(self._inbox_n))
            self.end_headers()
            self.wfile.write(body)

        def _cookie_token(self):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "gpool_token":
                    return urllib.parse.unquote(v)
            return None

        def _role(self):
            return tokens.get(self.headers.get("X-Gpool-Token") or "") or tokens.get(self._cookie_token() or "")

        def _base(self):
            return "http://" + (self.headers.get("Host") or f"127.0.0.1:{pool.server_conf.get('port', DEFAULT_PORT)}")

        def _touch(self):
            """CLI requests from agents carry an identity: register the agent as working, deliver its messages."""
            holder = self.headers.get("X-Gpool-Holder")
            if holder:
                dec = lambda k: urllib.parse.unquote(self.headers.get(k) or "") or None
                pool.touch_agent({"holder": urllib.parse.unquote(holder), "session": dec("X-Gpool-Session"),
                                  "project": dec("X-Gpool-Project"), "origin": dec("X-Gpool-Origin"),
                                  "kind": dec("X-Gpool-Kind")})
                self._inbox_n = len(pool.inbox(urllib.parse.unquote(holder), dec("X-Gpool-Session"),
                                               mark=False)["messages"])

        @staticmethod
        def _cookie(tok):
            return (f"gpool_token={urllib.parse.quote(tok)}; Path=/; Max-Age=31536000; "
                    "HttpOnly; SameSite=Strict")

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            path, q = u.path, urllib.parse.parse_qs(u.query)
            try:
                if path in ("/", "/index.html"):
                    tok = (q.get("token") or [None])[0]
                    if tok and tok in tokens:   # bookmark/shortcut with a token: swap it for an HttpOnly cookie
                        return self._send(302, raw=b"", headers={"Set-Cookie": self._cookie(tok), "Location": "/"})
                    return self._send(200, raw=(APP_DIR / "web" / "index.html").read_bytes(),
                                      ctype="text/html; charset=utf-8")
                if path == "/api/ping":
                    return self._send(200, {"ok": True, "version": VERSION})
                if path == "/install.sh":   # public: the installer has no secrets
                    return self._send(200, raw=(APP_DIR / "install.sh").read_bytes(), ctype="text/x-shellscript; charset=utf-8")
                if path == "/dl/gpool.tar.gz":
                    return self._send(200, raw=app_tarball(), ctype="application/gzip")
                role = self._role()
                if not role:
                    return self._send(401, {"ok": False, "error": tr("token required", "需要 token"), "login": True})
                self._touch()
                rng = (q.get("range") or ["live"])[0]
                m = re.match(r"^/api/gpu/([\w.-]+)/(\d+)$", path)
                if m:
                    return self._send(200, pool.gpu_detail(m.group(1), int(m.group(2)), rng, role))
                m = re.match(r"^/api/host/([\w.-]+)$", path)
                if m:
                    return self._send(200, pool.host_detail(m.group(1), rng, role))
                if path == "/api/stats":
                    with pool.lock:
                        return self._send(200, pool.stats())
                if path == "/api/config":
                    return self._send(200, pool.config_export())
                if path == "/api/usage":
                    return self._send(200, pool.usage_view(max(0, min(3660, int((q.get("days") or ["30"])[0])))))
                if path == "/api/notes":
                    with pool.lock:
                        return self._send(200, {"ok": True, "notes": pool.notes_public(
                            [n for n in pool.conf.get("notes", []) if pool.note_active(n)])})
                if path == "/api/status":
                    snap = pool.snapshot(role)
                    if role != "owner":
                        for e in snap["events"]:
                            if e.get("kind") == "game":
                                e["msg"] = tr(f"{e.get('host')}: the owner started/stopped using the GPU",
                                              f"{e.get('host')}: 主人开始/停止使用 GPU")
                    return self._send(200, snap)
                if path == "/api/history":
                    hours = min(48.0, float((q.get("hours") or ["12"])[0]))
                    with pool.lock:
                        return self._send(200, pool.history_view(hours))
                if path in ("/api/guide", "/guide"):
                    return self._send(200, raw=render_guide(pool).encode(), ctype="text/plain; charset=utf-8")
                if path == "/api/whoami":
                    hn = (q.get("hostname") or [""])[0]
                    return self._send(200, {"host": pool.host_of_hostname(hn), "hostname": hn, "role": role,
                                            "version": VERSION, "lang": LANG})
                if path == "/api/join":
                    if role != "owner":
                        return self._send(403, {"ok": False, "error": tr("owner only", "只有主人能看")})
                    with pool.lock:
                        return self._send(200, pool.join_info(self._base()))
                m = re.match(r"^/api/hosts/([\w.-]+)/brief$", path)
                if m:
                    return self._send(200, pool.brief(m.group(1)))
                m = re.match(r"^/api/lease/(\w+)$", path)
                if m:
                    if (q.get("full") or [""])[0]:
                        d = pool.lease_detail(m.group(1), role)
                        return self._send(200 if d.get("ok") else 404, d)
                    l = pool.leases.get(m.group(1))
                    return self._send(200 if l else 404, {"ok": bool(l), "lease": pool.lease_public(l) if l else None})
                return self._send(404, {"ok": False, "error": "not found"})
            except Exception as e:
                traceback.print_exc()
                return self._send(500, {"ok": False, "error": str(e)})

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > MAX_BODY:
                    return self._send(413, {"ok": False, "error": "body too large"})
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                if path == "/api/login":   # the dashboard password, or a token
                    ip, t = self.client_address[0], time.time()
                    with fails_lock:
                        recent = [x for x in login_fails.get(ip, []) if t - x < LOGIN_WINDOW]
                        login_fails[ip] = recent
                    if len(recent) >= LOGIN_FAILS:
                        return self._send(429, {"ok": False, "error": tr(
                            f"too many wrong attempts: try again in {fmt_dur(LOGIN_WINDOW - (t - recent[0]))}",
                            f"错误次数太多：{fmt_dur(LOGIN_WINDOW - (t - recent[0]))}后再试")})
                    secret = str(body.get("password") or body.get("token") or "")
                    tok = secret.strip() if secret.strip() in tokens else None
                    if not tok and pool.check_password(secret):
                        tok = pool.server_conf["token"]
                    if not tok:
                        with fails_lock:
                            login_fails.setdefault(ip, []).append(t)
                        return self._send(401, {"ok": False, "error": tr("wrong password or token", "密码或 token 不对")})
                    with fails_lock:
                        login_fails.pop(ip, None)
                    return self._send(200, {"ok": True, "role": tokens[tok]}, headers={"Set-Cookie": self._cookie(tok)})
                if path == "/api/logout":
                    return self._send(200, {"ok": True}, headers={
                        "Set-Cookie": "gpool_token=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"})
                role = self._role()
                if not role:
                    return self._send(401, {"ok": False, "error": tr("token required (~/.config/gpool/client.json)",
                                                                      "需要 token（~/.config/gpool/client.json）"), "login": True})
                origin = self.headers.get("Origin")
                if not self.headers.get("X-Gpool-Token") and origin and \
                        urllib.parse.urlparse(origin).netloc != self.headers.get("Host"):
                    return self._send(403, {"ok": False, "error": tr("cross-site request refused", "跨站请求被拒绝")})
                if OWNER_ONLY.match(path) and role != "owner":
                    return self._send(403, {"ok": False, "error": tr(
                        "only the owner can do this (modes, policies, machines, notes, messages, queue order)",
                        "只有主人能做这个（改模式/策略、机器、备注、发消息、调整排队）")})
                self._touch()
                if path == "/api/notes":
                    return self._send(200, pool.add_note(body))
                m = re.match(r"^/api/notes/(\w+)$", path)
                if m:
                    return self._send(200, pool.edit_note(m.group(1), body))
                if path == "/api/messages":
                    return self._send(200, pool.add_note(dict(body, save=False, notify=True))
                                      if body.get("scope") != "agent" else pool.add_note(body))
                if path == "/api/messages/delete":
                    return self._send(200, pool.delete_messages(body.get("ids"), bool(body.get("auto"))))
                if path == "/api/config":
                    return self._send(200, pool.config_apply(body))
                if path == "/api/usage":
                    return self._send(200, pool.usage_report(body))
                if path == "/api/usage/forget":
                    return self._send(200, pool.usage_forget(body.get("host")))
                if path == "/api/inbox":
                    return self._send(200, pool.inbox(body.get("holder") or "?", body.get("session"),
                                                      via=body.get("via") or "cli", mark=body.get("mark", True)))
                m = re.match(r"^/api/messages/(\w+)/reply$", path)
                if m:
                    return self._send(200, pool.reply_message(m.group(1), body))
                m = re.match(r"^/api/waiters/(\w+)/move$", path)
                if m:
                    return self._send(200, pool.move_waiter(m.group(1), body))
                m = re.match(r"^/api/hosts/([\w.-]+)/advertise$", path)
                if m:
                    with pool.lock:
                        hid = pool.resolve_host(m.group(1))
                        return self._send(200, pool.advertise(hid) if hid else
                                          {"ok": False, "error": tr("no such machine", "没有这台机器")})
                m = re.match(r"^/api/lease/(\w+)/stop$", path)
                if m:
                    return self._send(200, pool.stop_lease(m.group(1), body))
                if path == "/api/pool":
                    return self._send(200, pool.set_pool(body))
                if path == "/api/password":
                    return self._send(200, pool.set_password(body.get("password")))
                if path == "/api/hosts":
                    if body.get("action") == "remove":
                        return self._send(200, pool.remove_host(body.get("name")))
                    return self._send(200, pool.add_host(body))
                if path == "/api/claim":
                    return self._send(200, pool.claim(body))
                if path == "/api/check":
                    with pool.lock:
                        cs, why = pool.candidates(body, {})
                    return self._send(200, {"ok": bool(cs), "candidates": cs, "why": why,
                                            "notes": pool.notes_for(list(pool.hosts))})
                if path == "/api/node/report":
                    return self._send(200, pool.node_report_in(body))
                m = re.match(r"^/api/lease/(\w+)/(heartbeat|release|extend|slurm|update)$", path)
                if m:
                    fn = {"heartbeat": pool.heartbeat, "release": pool.release, "extend": pool.extend,
                          "slurm": pool.set_slurm_job, "update": pool.update_lease}[m.group(2)]
                    return self._send(200, fn(m.group(1), body))
                if path == "/api/alert":
                    return self._send(200, pool.add_alert(body))
                m = re.match(r"^/api/alert/(\w+)/resolve$", path)
                if m:
                    return self._send(200, pool.resolve_alert(m.group(1), body))
                m = re.match(r"^/api/hosts/([\w.*-]+)/(mode|policy)$", path)
                if m:
                    fn = pool.set_mode if m.group(2) == "mode" else pool.set_policy
                    return self._send(200, fn(m.group(1), body))
                return self._send(404, {"ok": False, "error": "not found"})
            except ValueError as e:
                return self._send(400, {"ok": False, "error": str(e)})
            except Exception as e:
                traceback.print_exc()
                return self._send(500, {"ok": False, "error": str(e)})

    return H


def render_guide(pool: Pool | None) -> str:
    zh = APP_DIR / "AGENT_GUIDE.zh.md"
    path = zh if LANG == "zh" and zh.exists() else APP_DIR / "AGENT_GUIDE.md"
    text = path.read_text(encoding="utf-8")
    if pool is None:
        return text
    lines = ["", tr("## Machines and the owner's notes right now", "## 当前资源与主人的备注（实时）"), ""]
    with pool.lock:
        notes = [n for n in pool.conf.get("notes", []) if pool.note_active(n)]
        for n in notes:
            if n["scope"] in ("global", "project"):
                lines.append(tr(f"- Note ({pool.note_label(n)}): {n['text']}", f"- {pool.note_label(n)}备注：{n['text']}"))
        if not pool.hosts:
            lines.append(tr("- (no machines yet: the owner has not added any)", "- （还没有机器：主人还没添加）"))
        for hid, h in pool.hosts.items():
            flag = tr(" (disabled)", "（已停用）") if not h.get("enabled", True) else ""
            pol = []
            if h["kind"] == "slurm":
                if h.get("max_gpus") is not None:
                    pol.append(tr(f"at most {h['max_gpus']} GPUs at once (queued included)", f"最多同时 {h['max_gpus']} 卡（含排队）"))
                if h.get("yield_to"):
                    pol.append(tr(f"don't submit while {','.join(h['yield_to'])} has jobs waiting",
                                  f"{','.join(h['yield_to'])} 有排队作业时不提交"))
                if h.get("shared_account"):
                    pol.append(tr(f"shared account {pool.host_slurm_user(hid)}: other people's jobs run under the same name; "
                                  "only touch (scancel, scontrol) job ids gpool gave you",
                                  f"共用账号 {pool.host_slurm_user(hid)}：别人的作业也用这个名字；"
                                  "只能动（scancel、scontrol）gpool 给你的作业号"))
                if h.get("sbatch_args"):
                    pol.append(tr(f"gpool sbatch adds {h['sbatch_args']}", f"gpool sbatch 会自动加 {h['sbatch_args']}"))
            if h.get("preemptible"):
                pol.append(tr("the owner may reclaim it at any time", "可被主人随时收回"))
            if h.get("gpus_allowed") is not None:
                pol.append(tr(f"only GPUs {h['gpus_allowed']} are open", f"只开放 GPU {h['gpus_allowed']}"))
            how = "gpool sbatch" if h["kind"] == "slurm" else "gpool run"
            lines.append(tr(f"- **{hid}**{flag}: {h.get('label')}; use `{how}`; " + ("; ".join(pol) if pol else "no extra limits"),
                            f"- **{hid}**{flag}：{h.get('label')}；接入方式 `{how}`；" + ("；".join(pol) if pol else "无额外限制")))
            for n in notes:
                if n["scope"] in ("host", "gpu") and str(n["target"]).split("/")[0] == hid:
                    lines.append(tr(f"  - note ({pool.note_label(n)}): {n['text']}", f"  - 备注（{pool.note_label(n)}）：{n['text']}"))
    return text + "\n".join(lines) + "\n"


def cmd_server(args):
    pool = Pool(CONF_DIR, STATE_DIR)
    port = args.port or pool.server_conf.get("port", DEFAULT_PORT)
    stop = threading.Event()
    threading.Thread(target=slurm_loop, args=(pool, stop), daemon=True).start()
    threading.Thread(target=housekeep_loop, args=(pool, stop), daemon=True).start()
    srv = ThreadingHTTPServer((args.bind, port), make_handler(pool))
    srv.daemon_threads = True
    pool.event("server", tr(f"gpool server {VERSION} started on port {port}", f"gpool server {VERSION} 启动，端口 {port}"))
    print(f"gpool server {VERSION} on {args.bind}:{port}; conf={pool.conf_path}", flush=True)
    if not pool.hosts:
        print("no machines yet: run `gpool node` on a GPU machine, or `gpool host add ...`; `gpool join` prints the commands",
              flush=True)

    def bye(*_):
        stop.set()
        with pool.lock:
            pool.save_history()
        threading.Thread(target=srv.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, bye)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


# ----------------------------------------------------------------------------
# Client
# ----------------------------------------------------------------------------

class Client:
    def __init__(self):
        cfg = load_client_conf()
        env_url = os.environ.get("GPOOL_URL")
        self.servers = [env_url] if env_url else (cfg.get("servers") or [f"http://127.0.0.1:{DEFAULT_PORT}"])
        self.token = os.environ.get("GPOOL_TOKEN") or cfg.get("token") or ""
        self.dashboard = cfg.get("dashboard") or self.servers[0]
        self.owner_token = os.environ.get("GPOOL_OWNER_TOKEN") or cfg.get("owner_token")
        if not self.owner_token:   # on the server machine: read server.json directly
            try:
                self.owner_token = json.loads((CONF_DIR / "server.json").read_text(encoding="utf-8"))["token"]
            except Exception:
                self.owner_token = None
        if not self.token and self.owner_token and not in_agent():
            self.token = self.owner_token
        self.base = None

    def _req(self, method, path, body=None, timeout=10, owner=False):
        data = json.dumps(body).encode() if body is not None else None
        tok = (self.owner_token or self.token) if owner else self.token
        errs = []
        order = ([self.base] if self.base else []) + [s for s in self.servers if s != self.base]
        for base in order:
            req = urllib.request.Request(base.rstrip("/") + path, data=data, method=method)
            req.add_header("Content-Type", "application/json")
            if tok:
                req.add_header("X-Gpool-Token", tok)
            if self.identify:
                for k, v in agent_headers().items():
                    req.add_header(k, v)
            try:
                with urllib.request.urlopen(req, timeout=timeout if self.base == base else min(timeout, 4)) as r:
                    self.base = base
                    self._lang(r.headers)
                    try:
                        _INBOX[0] = int(r.headers.get("X-Gpool-Inbox") or 0)
                    except ValueError:
                        pass
                    raw = r.read()
                    ct = r.headers.get("Content-Type", "")
                    return json.loads(raw) if "json" in ct else raw.decode()
            except urllib.error.HTTPError as e:
                self.base = base
                self._lang(e.headers)
                try:
                    return json.loads(e.read())
                except Exception:
                    raise RuntimeError(f"HTTP {e.code}")
            except Exception as e:
                errs.append(f"{base}: {e}")
        raise ConnectionError(tr("cannot reach the gpool server: ", "连不上 gpool server：") + "; ".join(errs))

    @staticmethod
    def _lang(headers):
        if not _LANG_FIXED[0] and headers is not None and headers.get("X-Gpool-Lang"):
            set_lang(headers.get("X-Gpool-Lang"))

    identify = True

    def get(self, path, timeout=10):
        return self._req("GET", path, timeout=timeout)

    def post(self, path, body, timeout=10, owner=False):
        return self._req("POST", path, body, timeout=timeout, owner=owner)


def load_client_conf():
    p = CONF_DIR / "client.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception:
        return {}


def in_agent():
    """Are we running inside Claude Code / Codex (or another agent that sets GPOOL_AGENT)?"""
    return any(k == "CLAUDECODE" or k.startswith(("CLAUDE_CODE_", "CODEX_")) for k in os.environ)


SESSION_VARS = ("CLAUDE_CODE_SESSION_ID", "CODEX_SESSION_ID", "CODEX_THREAD_ID", "CODEX_COMPANION_SESSION_ID",
                "GPOOL_SESSION")
_INBOX = [0]        # how many undelivered messages the server has for this agent
_IDENT: dict = {}


def agent_session():
    return next((os.environ[k] for k in SESSION_VARS if os.environ.get(k)), None)


def agent_kind():
    if "CLAUDECODE" in os.environ or any(k.startswith("CLAUDE_CODE_") for k in os.environ):
        return "claude"
    if any(k.startswith("CODEX_") for k in os.environ):
        return "codex"
    return "agent" if os.environ.get("GPOOL_AGENT") else "human"


def agent_headers():
    """Agents send their identity so the server can list working agents and deliver messages. Humans don't."""
    if not (in_agent() or os.environ.get("GPOOL_AGENT") or _IDENT):   # _IDENT is preset by the inbox hook
        return {}
    if not _IDENT:
        holder, project = default_identity()
        q = lambda v: urllib.parse.quote(str(v or ""), safe="")
        _IDENT.update({"X-Gpool-Holder": q(holder), "X-Gpool-Project": q(project),
                       "X-Gpool-Origin": q(socket.gethostname()), "X-Gpool-Kind": agent_kind()})
        sess = agent_session()
        if sess:
            _IDENT["X-Gpool-Session"] = q(sess)
    return dict(_IDENT)


def owner_guard(args, what):
    if in_agent() and not getattr(args, "as_owner", False):
        raise SystemExit(tr(f"gpool {what}: this is the owner's command; agents must not use it on their own. "
                            f"If your user explicitly asked you to, run it again with --as-owner.",
                            f"gpool {what}：这是主人的操作，Agent 不要自己改。如果主人明确让你改，加 --as-owner 再执行。"))


USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def col(s, code):
    return f"\033[{code}m{s}\033[0m" if USE_COLOR else s


def default_identity():
    holder = os.environ.get("GPOOL_AGENT")
    if not holder:
        sess = ""
        if os.environ.get("TMUX"):
            try:
                sess = subprocess.run(["tmux", "display-message", "-p", "#S"], capture_output=True,
                                      text=True, timeout=2).stdout.strip()
            except Exception:
                pass
        holder = f"{socket.gethostname()}" + (f":{sess}" if sess else "")
    project = os.environ.get("GPOOL_PROJECT")
    if not project:
        try:
            top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                                 text=True, timeout=2).stdout.strip()
            project = os.path.basename(top) if top else os.path.basename(os.getcwd())
        except Exception:
            project = os.path.basename(os.getcwd())
    return holder, project


def build_req(args, kinds, hosts=None, heartbeat=False):
    holder, project = default_identity()
    hs = hosts if hosts is not None else (args.host or [])
    return {
        "gpus": args.gpus, "mem_gb": args.mem, "hosts": hs, "kinds": kinds,
        "allow_preemptible": not args.no_preempt, "est_hours": args.hours,
        "holder": args.who or holder, "project": args.project or project,
        "purpose": args.purpose or "", "origin": socket.gethostname(),
        "wait": bool(getattr(args, "wait", False)), "heartbeat": heartbeat,
        "session": agent_session(), "agent_kind": agent_kind(), "cwd": os.getcwd(),
        "key": getattr(args, "key", None), "gpu_type": split_list(getattr(args, "gpu_type", None)), "git": git_head(),
    }


def split_list(vals):
    return [x.strip() for v in vals or [] for x in str(v).split(",") if x.strip()]


def git_head():
    """The commit the task runs from, so a rerun or a postmortem knows which code it was."""
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=2)
        if out.returncode != 0:
            return None
        dirty = subprocess.run(["git", "status", "--porcelain", "-uno"], capture_output=True, text=True, timeout=2).stdout
        return out.stdout.strip() + ("-dirty" if dirty.strip() else "")
    except Exception:
        return None


def wait_leases(c: Client, ids, need_ok=False, timeout=None, quiet=False):
    """Block until these leases have ended (`--after`, `gpool wait`). Returns {id: lease}."""
    t0, done, shown = now(), {}, False
    ids = split_list(ids)
    while True:
        for lid in ids:
            if lid in done:
                continue
            r = c.get(f"/api/lease/{lid}")
            if not r.get("ok"):
                raise SystemExit(tr(f"gpool: no lease {lid}", f"gpool: 找不到租约 {lid}"))
            if r["lease"]["status"] not in ACTIVE:
                done[lid] = r["lease"]
        if len(done) == len(ids):
            break
        if not quiet and not shown:
            print(tr(f"[gpool] waiting for {', '.join(x for x in ids if x not in done)} to finish...",
                     f"[gpool] 等待 {', '.join(x for x in ids if x not in done)} 结束…"), file=sys.stderr, flush=True)
            shown = True
        if timeout and now() - t0 > timeout:
            raise SystemExit(tr("gpool: gave up waiting (--timeout)", "gpool: 等待超时（--timeout）"))
        time.sleep(10)
    if need_ok:
        bad = [l for l in done.values() if not lease_succeeded(l)]
        if bad:
            raise SystemExit(tr(f"gpool: not starting: {bad[0]['id']} did not succeed ({bad[0].get('end_reason')}). "
                                f"Use --after instead of --after-ok to start anyway.",
                                f"gpool: 不启动：{bad[0]['id']} 没有成功结束（{bad[0].get('end_reason')}）。"
                                f"不管成败都要启动的话，用 --after 代替 --after-ok。"))
    return done


def lease_succeeded(l):
    """For --after-ok: exit code 0, or a normal end where gpool sees no exit code (a Slurm job, `gpool release`)."""
    if l.get("exit_code") is not None:
        return l["exit_code"] == 0
    return str(l.get("end_reason") or "") in ("released", "Slurm job finished", "Slurm 作业已结束")


def cmd_wait(args):
    c = Client()
    done = wait_leases(c, args.lease, timeout=args.timeout, quiet=args.json)
    if args.json:
        print(json.dumps({"ok": True, "leases": list(done.values())}, ensure_ascii=False, indent=2))
    else:
        for l in done.values():
            code = "" if l.get("exit_code") is None else tr(f", exit code {l['exit_code']}", f"，退出码 {l['exit_code']}")
            print(f"{l['id']}: {l.get('end_reason')}{code}")
    sys.exit(0 if all(lease_succeeded(l) for l in done.values()) else 1)


def resolve_hosts(c: Client, names, st=None):
    if not names:
        return []
    st = st or c.get("/api/status")
    out = []
    for n in names:
        for part in n.split(","):
            low = part.strip().lower()
            hit = None
            for h in st["hosts"]:
                if low == h["id"].lower() or low in [a.lower() for a in h.get("aliases", [])] \
                        or low in [a.lower() for a in h.get("hostnames", [])]:
                    hit = h["id"]
            if not hit:
                raise SystemExit(tr(f"gpool: unknown machine {part} (known: {', '.join(h['id'] for h in st['hosts']) or 'none'})",
                                    f"gpool: 不认识的机器 {part}（可用：{', '.join(h['id'] for h in st['hosts']) or '无'}）"))
            out.append(hit)
    return out


def print_notes(notes, file=sys.stderr):
    if not notes:
        return
    print(tr("[gpool] ⚠ notes from the owner (you must follow them):", "[gpool] ⚠ 主人的备注（必须遵守）："), file=file)
    if isinstance(notes, dict):   # old servers
        notes = [{"label": tr("everyone", "全局") if k == "*" else k, "text": v} for k, v in notes.items()]
    for n in notes:
        print(f"   - [{n.get('label')}] {n.get('text')}", file=file)


def print_messages(msgs, file=sys.stderr):
    for m in msgs or []:
        print(col(tr(f"[gpool] 📨 message from the owner ({m.get('label')}, {fmt_clock(m.get('ts') or now())}): ",
                     f"[gpool] 📨 主人的消息（{m.get('label')}，{fmt_clock(m.get('ts') or now())}）："), "1;35")
              + f"{m.get('text')}", file=file)
        print(tr(f"         reply: gpool reply {m['id']} \"...\"", f"         回复：gpool reply {m['id']} \"…\""), file=file)


def flush_inbox():
    """At the end of a command: if the server holds messages for this agent, fetch and print them."""
    if not _INBOX[0]:
        return
    _INBOX[0] = 0
    try:
        holder, _ = default_identity()
        r = Client().post("/api/inbox", {"holder": holder, "session": agent_session(), "via": "cli"}, timeout=5)
        print_messages(r.get("messages"))
    except Exception:
        pass


def print_why(why, file=sys.stderr):
    for k, v in (why or {}).items():
        print(f"   · {k}: {v}", file=file)


def do_claim(c: Client, req: dict, wait_timeout=None, quiet=False):
    t0 = now()
    r = c.post("/api/claim", req)
    while not r.get("ok"):
        if r.get("duplicate"):
            print(f"gpool: {r.get('error')}", file=sys.stderr)
            sys.exit(EXIT_DUPLICATE)
        if r.get("error"):
            raise SystemExit(f"gpool: {r['error']}")
        if not r.get("queued"):
            if not quiet:
                print(tr("[gpool] no GPU matches right now:", "[gpool] 现在没有满足条件的 GPU："), file=sys.stderr)
                print_why(r.get("why"))
                print_notes(r.get("notes"))
                print(tr("[gpool] add --wait to queue, or try another --host / a smaller --mem. "
                         "You'll get a message (gpool inbox) when matching GPUs free up.",
                         "[gpool] 可以加 --wait 排队，或换 --host / 降低 --mem。有合适的卡空出来时会给你发消息（gpool inbox）。"),
                      file=sys.stderr)
            sys.exit(EXIT_NO_RESOURCE)
        if not quiet and (now() - t0 < 1 or int(now() - t0) % 300 < 10):
            eta = r.get("eta_s")
            print(tr(f"[gpool] queued (#{r['position']}, waited {fmt_dur(now() - t0)}, "
                     + (f"about {fmt_dur(eta)} to go)..." if eta is not None else "no estimate yet)..."),
                     f"[gpool] 排队中（第 {r['position']} 位，已等 {fmt_dur(now() - t0)}，"
                     + (f"预计还要 {fmt_dur(eta)}）…" if eta is not None else "暂时估不出还要多久）…")), file=sys.stderr)
            print_why(r.get("why"))
        if wait_timeout and now() - t0 > wait_timeout:
            print(tr("[gpool] gave up waiting (--wait-timeout)", "[gpool] 排队超时"), file=sys.stderr)
            sys.exit(EXIT_NO_RESOURCE)
        time.sleep(10)
        req["waiter_id"] = r["waiter_id"]
        req["queued_at"] = r.get("queued_at")
        r = None
        while r is None:   # server restart / network blip: keep the place in the queue via queued_at
            try:
                r = c.post("/api/claim", req)
            except ConnectionError as e:
                if wait_timeout and now() - t0 > wait_timeout:
                    raise
                if not quiet:
                    print(tr(f"[gpool] cannot reach the server, retrying in 30 s: {e}",
                             f"[gpool] 暂时连不上服务器，30 秒后重试：{e}"), file=sys.stderr)
                time.sleep(30)
    return r


def short_gpu(name):
    return re.sub(r"^NVIDIA (GeForce )?", "", str(name or ""))


def describe_lease(l):
    if l["kind"] == "local":
        names = l.get("gpu_names") or []
        return f"{l['host']} GPU {','.join(map(str, l['gpus']))}" + (f" ({short_gpu(names[0])})" if names else "")
    return tr(f"{l['host']} (Slurm, {l['n']} GPU)", f"{l['host']}（Slurm {l['n']} 卡）")


def cmd_claim(args):
    c = Client()
    hosts = resolve_hosts(c, args.host)
    kinds = ["local", "slurm"] if args.kind == "any" else [args.kind]
    req = build_req(args, kinds, hosts)
    if args.after:
        wait_leases(c, args.after, need_ok=args.after_ok, quiet=args.json)
    r = do_claim(c, req, args.wait_timeout, quiet=args.json)
    l = r["lease"]
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return
    if r.get("duplicate"):
        print(tr(f"[gpool] --key {args.key}: you already hold lease {l['id']}; reusing it",
                 f"[gpool] --key {args.key}：你已经有租约 {l['id']}，直接沿用"), file=sys.stderr)
    print(tr(f"[gpool] lease {l['id']}: {describe_lease(l)}, expires {fmt_clock(l.get('expires'))}",
             f"[gpool] 租约 {l['id']}：{describe_lease(l)}，到期 {fmt_clock(l.get('expires'))}"), file=sys.stderr)
    if l["kind"] == "local":
        print(tr(f"[gpool] on {l['host']} run: gpool run --lease {l['id']} -- <command>"
                 f"   (or set CUDA_VISIBLE_DEVICES={l['env']['CUDA_VISIBLE_DEVICES']} yourself and `gpool release {l['id']}` when done)",
                 f"[gpool] 在 {l['host']} 上运行：gpool run --lease {l['id']} -- <命令>"
                 f"   （或自行设置 CUDA_VISIBLE_DEVICES={l['env']['CUDA_VISIBLE_DEVICES']}，用完 gpool release {l['id']}）"),
              file=sys.stderr)
    else:
        print(tr(f"[gpool] submit with: gpool sbatch --lease {l['id']} -- <sbatch args> job.sh",
                 f"[gpool] 提交：gpool sbatch --lease {l['id']} -- <sbatch 参数> job.sh"), file=sys.stderr)
    if l.get("preemptible"):
        print(tr("[gpool] ⚠ the owner may reclaim this machine at any time: on SIGTERM, save and exit quickly.",
                 "[gpool] ⚠ 这台机器可能被主人随时收回：收到 SIGTERM 要尽快保存并退出。"), file=sys.stderr)
    print_notes(r.get("notes"))
    print(l["id"])


def cmd_check(args):
    c = Client()
    hosts = resolve_hosts(c, args.host)
    kinds = ["local", "slurm"] if args.kind == "any" else [args.kind]
    r = c.post("/api/check", build_req(args, kinds, hosts))
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return
    if r["candidates"]:
        print(tr("Possible (best first):", "可行（按推荐顺序）："))
        for x in r["candidates"]:
            extra = f"GPU {x['gpus']}" if x["kind"] == "local" else x.get("queue_note", "")
            print(f"  ✓ {x['host']}  {extra}")
    if r["why"]:
        print(tr("Not possible:", "不可行："))
        print_why(r["why"], file=sys.stdout)
    if not r["candidates"] and not r["why"]:
        print(tr("The pool has no machines yet.", "资源池里还没有机器。"))
    print_notes(r.get("notes"), file=sys.stdout)
    sys.exit(0 if r["candidates"] else EXIT_NO_RESOURCE)


def lease_file(lid):
    return STATE_DIR / "leases" / f"{lid}.json"


def run_once(c: Client, lease, cmd, hn, notes, restarts):
    """Run the command once on a lease. Returns (exit code, preempted?, stopped by the user?)."""
    lid = lease["id"]
    env = os.environ.copy()
    env.update(lease.get("env") or {})
    env["CUDA_VISIBLE_DEVICES"] = ",".join(map(str, lease["gpus"]))
    env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"   # GPU numbers as nvidia-smi and gpool count them
    env["GPOOL_LEASE"] = lid
    env["GPOOL_JOB_ID"] = lease.get("job") or lid   # stays the same across --requeue / --retries
    env["GPOOL_RESTARTS"] = str(restarts)
    pfile = STATE_DIR / "preempt" / lid
    env["GPOOL_PREEMPT_FILE"] = str(pfile)   # appears when the GPU is being reclaimed: checkpoint and exit
    if lease.get("deadline_hint"):
        env["GPOOL_DEADLINE"] = str(int(lease["deadline_hint"]))
    mem = tr(f", VRAM budget {lease['mem_budget_gb']}GB", f"，显存预算 {lease['mem_budget_gb']}GB") if lease.get("mem_budget_gb") else ""
    print(tr(f"[gpool] lease {lid}: {describe_lease(lease)}; CUDA_VISIBLE_DEVICES={env['CUDA_VISIBLE_DEVICES']}{mem}",
             f"[gpool] 租约 {lid}：{describe_lease(lease)}；CUDA_VISIBLE_DEVICES={env['CUDA_VISIBLE_DEVICES']}{mem}"),
          file=sys.stderr, flush=True)
    if lease.get("preemptible"):
        print(tr("[gpool] ⚠ the owner may reclaim this GPU at any time: on SIGTERM, save and exit within the grace period "
                 "(exit code 75 = reclaimed).",
                 "[gpool] ⚠ 这张卡会被主人随时收回：收到 SIGTERM 后请在宽限期内保存并退出（退出码 75=被收回）。"),
              file=sys.stderr, flush=True)
    print_notes(notes)
    sys.stderr.flush()
    child = subprocess.Popen(cmd, env=env, start_new_session=True)
    pgid = os.getpgid(child.pid)
    lf = lease_file(lid)
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text(json.dumps({"lease": lid, "pid": child.pid, "pgid": pgid, "cmd": cmd,
                              "started": now()}), encoding="utf-8")
    state = {"preempted": False, "kill_at": None, "user_stop": False}

    def hb(extra=None):
        body = {"hostname": hn}
        if extra:
            body.update(extra)
        try:
            return c.post(f"/api/lease/{lid}/heartbeat", body, timeout=8)
        except Exception as e:
            print(tr(f"[gpool] heartbeat failed (the task keeps running): {e}", f"[gpool] 心跳失败（继续运行）：{e}"),
                  file=sys.stderr, flush=True)
            return None

    def forward(sig, _frm):
        state["user_stop"] = True
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        if state["kill_at"] is None:
            state["kill_at"] = now() + 30
    for sg in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sg, forward)

    hb({"pid": child.pid, "pgid": pgid, "cmd": " ".join(shlex.quote(x) for x in cmd)[:300]})
    hb_every = 5 if lease.get("preemptible") else HB_INTERVAL
    last = now()
    rc = None
    while rc is None:
        try:
            rc = child.wait(timeout=1)
            break
        except subprocess.TimeoutExpired:
            pass
        t = now()
        if state["kill_at"] and t >= state["kill_at"]:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            state["kill_at"] = t + 3600
        if t - last >= hb_every:
            last = t
            r = hb()
            if r and r.get("messages"):
                print_messages(r["messages"])
            if r and r.get("action") == "preempt" and not state["preempted"]:
                state["preempted"] = True
                try:   # for training loops that poll a file instead of handling SIGTERM
                    pfile.parent.mkdir(parents=True, exist_ok=True)
                    pfile.write_text(str(r.get("reason") or "reclaimed"), encoding="utf-8")
                except Exception:
                    pass
                if r.get("no_requeue"):   # stopped by the owner: do not requeue
                    state["user_stop"] = True
                grace = float(r.get("grace") or 20)
                print(tr(f"[gpool] ⚠ GPU reclaimed ({r.get('reason')}): sending SIGTERM, SIGKILL in {grace:.0f}s",
                         f"[gpool] ⚠ GPU 被收回（{r.get('reason')}）：发送 SIGTERM，{grace:.0f}s 后强制结束"),
                      file=sys.stderr, flush=True)
                try:
                    os.killpg(pgid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                state["kill_at"] = t + grace
            elif r and r.get("action") == "stop" and not state["preempted"]:
                print(tr(f"[gpool] the server says the lease ended ({r.get('reason')}); the task keeps running unmanaged",
                         f"[gpool] 服务器说租约已结束（{r.get('reason')}），任务继续运行但不再受管"),
                      file=sys.stderr, flush=True)
    for sg in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sg, signal.SIG_DFL)
    try:   # the child exited: make sure its whole process group is gone too
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    reason = "preempted" if state["preempted"] else ("stopped" if state["user_stop"] else f"exited({rc})")
    try:
        c.post(f"/api/lease/{lid}/release", {"reason": reason, "exit_code": rc})
    except Exception as e:
        print(tr(f"[gpool] could not release the lease (the server will expire it): {e}",
                 f"[gpool] 释放租约失败（服务器会自动过期回收）：{e}"), file=sys.stderr)
    for f in (lf, pfile):
        try:
            f.unlink()
        except Exception:
            pass
    return rc, state["preempted"], state["user_stop"]


def cmd_run(args):
    if not args.cmd:
        raise SystemExit(tr("usage: gpool run [options] -- command args...", "用法：gpool run [选项] -- 命令 参数…"))
    cmd = args.cmd[1:] if args.cmd[0] == "--" else args.cmd
    c = Client()
    hn = socket.gethostname()
    me = c.get(f"/api/whoami?hostname={urllib.request.quote(hn)}")["host"]
    lease, notes = None, {}
    if args.lease:
        r = c.get(f"/api/lease/{args.lease}")
        if not r.get("ok"):
            raise SystemExit(tr(f"gpool: no lease {args.lease}", f"gpool: 找不到租约 {args.lease}"))
        lease = r["lease"]
        if lease["status"] not in ACTIVE:
            raise SystemExit(tr(f"gpool: lease {args.lease} has ended ({lease.get('end_reason')})",
                                f"gpool: 租约 {args.lease} 已结束（{lease.get('end_reason')}）"))
        if me and lease["host"] != me:
            raise SystemExit(tr(f"gpool: the lease is on {lease['host']} but this is {me}; run it on that machine",
                                f"gpool: 租约在 {lease['host']}，但这里是 {me}；请到那台机器上运行"))
    if args.host and not args.lease:
        st = c.get("/api/status")
        want = resolve_hosts(c, args.host, st)
        if me not in want:
            other = next((h for h in st["hosts"] if h["id"] == want[0]), {})
            where = other.get("ssh") or (other.get("hostnames") or [want[0]])[0]
            if other.get("kind") == "slurm":
                raise SystemExit(tr(f"gpool: {want[0]} is a Slurm cluster: submit with `gpool sbatch --host {want[0]} -- job.sh`",
                                    f"gpool: {want[0]} 是 Slurm 集群：用 `gpool sbatch --host {want[0]} -- job.sh` 提交"))
            raise SystemExit(tr(f"gpool run starts the command on THIS machine ({me or hn}). {want[0]} is another machine: "
                                f"run it there instead, e.g. `ssh {where}` and then the same gpool run command.",
                                f"gpool run 只在本机（{me or hn}）启动命令。{want[0]} 是另一台机器：请到那台机器上运行，"
                                f"例如先 `ssh {where}`，再执行同样的 gpool run 命令。"))
    if not me and not args.lease:
        raise SystemExit(tr(f"gpool: this machine ({hn}) is not in the pool (is `gpool node` running here?). "
                            f"For Slurm clusters use gpool sbatch.",
                            f"gpool: 这台机器（{hn}）不在资源池里（这里有没有运行 gpool node？）。Slurm 集群请用 gpool sbatch。"))
    if args.after:
        wait_leases(c, args.after, need_ok=args.after_ok)
    restarts, errors, job = 0, 0, None
    while True:
        if lease is None:
            req = build_req(args, ["local"], [me], heartbeat=True)
            if job:
                req["job"] = job
            if restarts:
                req["wait"] = True   # after a reclaim or a failure: queue until a GPU frees up again
            r = do_claim(c, req, args.wait_timeout)
            if r.get("duplicate"):
                l = r["lease"]
                print(tr(f"gpool: a task with --key {args.key} is already running as lease {l['id']} on {l['host']}; "
                         f"not starting it again (wait for it: gpool wait {l['id']})",
                         f"gpool: 带 --key {args.key} 的任务已经在运行（租约 {l['id']}，{l['host']}），不再重复启动"
                         f"（等它结束：gpool wait {l['id']}）"), file=sys.stderr)
                sys.exit(EXIT_DUPLICATE)
            lease, notes = r["lease"], r.get("notes")
        job = job or lease.get("job") or lease["id"]
        rc, preempted, user_stop = run_once(c, lease, cmd, hn, notes, restarts)
        lease = None
        if not preempted and not user_stop and rc not in (0, None) and errors < args.retries:
            errors += 1
            restarts += 1
            print(tr(f"[gpool] --retries: the command failed (exit code {rc}); running it again ({errors}/{args.retries})",
                     f"[gpool] --retries：命令失败（退出码 {rc}），第 {errors}/{args.retries} 次重跑"), file=sys.stderr, flush=True)
            time.sleep(10)
            continue
        if preempted and args.requeue and not user_stop and restarts < args.max_requeue:
            restarts += 1
            print(tr(f"[gpool] --requeue: queueing again (restart #{restarts}); the same command reruns when a GPU frees up "
                     f"(GPOOL_RESTARTS={restarts}: resume from your checkpoint)",
                     f"[gpool] --requeue：第 {restarts} 次重新排队，卡空出来后自动重跑同一条命令"
                     f"（环境变量 GPOOL_RESTARTS={restarts}，请从 checkpoint 续跑）"), file=sys.stderr, flush=True)
            time.sleep(5)
            continue
        if preempted:
            print(tr(f"[gpool] the task ended because the GPU was reclaimed (exit code {EXIT_PREEMPTED}). "
                     f"Resume from a checkpoint, or add --requeue next time to resume automatically.",
                     f"[gpool] 任务因 GPU 被收回而结束（退出码 {EXIT_PREEMPTED}）。请从 checkpoint 续跑，"
                     f"或下次加 --requeue 自动续跑。"), file=sys.stderr)
            sys.exit(EXIT_PREEMPTED)
        sys.exit(rc if rc is not None and rc >= 0 else 128 + (-rc if rc else 0))


def parse_sbatch_gpus(sargs):
    joined = " ".join(sargs)
    m = re.search(r"--gres[= ]gpu(?::[\w.-]+)?:(\d+)", joined)
    if m:
        return int(m.group(1))
    m = re.search(r"(?:--gpus|-G)[= ](?:[\w.-]+:)?(\d+)", joined)
    if m:
        return int(m.group(1))
    return None


def cmd_sbatch(args):
    sargs = list(args.sbatch_args)
    if sargs and sargs[0] == "--":
        sargs = sargs[1:]
    if not sargs:
        raise SystemExit(tr("usage: gpool sbatch [--host NAME] [--gpus N] [--cd DIR] -- [sbatch args] job.sh",
                            "用法：gpool sbatch [--host 机器] [--gpus N] [--cd 目录] -- [sbatch 参数] job.sh"))
    c = Client()
    n_in_args = parse_sbatch_gpus(sargs)
    if args.lease:
        r = c.get(f"/api/lease/{args.lease}")
        if not r.get("ok") or r["lease"]["kind"] != "slurm" or r["lease"]["status"] != "submitting":
            raise SystemExit(tr(f"gpool: lease {args.lease} cannot be used to submit", f"gpool: 租约 {args.lease} 不可用于提交"))
        lease = r["lease"]
        notes = {}
    else:
        if args.gpus_explicit is None and n_in_args:
            args.gpus = n_in_args
        hosts = resolve_hosts(c, args.host)
        if args.after:
            wait_leases(c, args.after, need_ok=args.after_ok)
        r = do_claim(c, build_req(args, ["slurm"], hosts), args.wait_timeout)
        if r.get("duplicate"):
            l = r["lease"]
            print(tr(f"gpool: a job with --key {args.key} is already active (lease {l['id']} on {l['host']}); not submitting again",
                     f"gpool: 带 --key {args.key} 的作业已经在跑（租约 {l['id']}，{l['host']}），不重复提交"), file=sys.stderr)
            sys.exit(EXIT_DUPLICATE)
        lease = r["lease"]
        notes = r.get("notes")
    n = lease["n"]
    if n_in_args is None:
        sargs = [f"--gres=gpu:{n}"] + sargs
    elif n_in_args != n:
        c.post(f"/api/lease/{lease['id']}/release", {"reason": "gpu count mismatch"})
        raise SystemExit(tr(f"gpool: your sbatch args ask for {n_in_args} GPUs but the lease is for {n}",
                            f"gpool: sbatch 参数里是 {n_in_args} 卡，但租约是 {n} 卡"))
    host = lease["host"]
    hostnames, ssh_alias, part, extra = [], host, "", []
    st = c.get("/api/status")
    for h in st["hosts"]:
        if h["id"] == host:
            hostnames = [x.lower() for x in h.get("hostnames", [])]
            ssh_alias = h.get("ssh") or host
            part = h.get("partition") or ""
            extra = shlex.split(h.get("sbatch_args") or "")
    if part and not any(x.startswith(("-p", "--partition")) for x in sargs):
        sargs = [f"--partition={part}"] + sargs
    sargs = extra + sargs   # the cluster's own arguments (e.g. --qos) first, so the agent's can override them
    inner = "sbatch --parsable " + " ".join(shlex.quote(x) for x in sargs)
    if args.cd:
        inner = f"cd {shlex.quote(args.cd)} && " + inner
    if socket.gethostname().lower() in hostnames:
        cmd = ["bash", "-lc", inner]
    else:
        cmd = ["ssh", "-o", "BatchMode=yes", ssh_alias, inner]
    print(f"[gpool] {tr('lease', '租约')} {lease['id']} → {host}: {inner}", file=sys.stderr, flush=True)
    p = subprocess.run(cmd, capture_output=True, text=True)
    out = p.stdout.strip()
    m = re.search(r"^(\d+)", out.splitlines()[-1] if out else "")
    if p.returncode != 0 or not m:
        c.post(f"/api/lease/{lease['id']}/release", {"reason": "sbatch failed"})
        sys.stderr.write(p.stderr)
        raise SystemExit(tr(f"gpool: sbatch failed (rc={p.returncode}) {out}", f"gpool: sbatch 失败（rc={p.returncode}）{out}"))
    jobid = m.group(1)
    c.post(f"/api/lease/{lease['id']}/slurm", {"jobid": jobid})
    print_notes(notes)
    print(tr(f"[gpool] submitted job {jobid} on {host} (check: ssh {ssh_alias} squeue -j {jobid})",
             f"[gpool] 已提交 {host} 作业 {jobid}（查看：ssh {ssh_alias} squeue -j {jobid}）"), file=sys.stderr)
    print(jobid)


def cmd_release(args):
    c = Client()
    for lid in args.lease:
        r = c.post(f"/api/lease/{lid}/release", {"reason": args.reason or "released"})
        print(f"{lid}: {tr('released', '已释放') if r.get('ok') else r.get('error')}")
        try:
            lease_file(lid).unlink()
        except Exception:
            pass


def cmd_update(args):
    lid = args.lease or os.environ.get("GPOOL_LEASE")
    if not lid:
        raise SystemExit(tr("gpool update: needs a lease id (inside `gpool run` it uses $GPOOL_LEASE)",
                            "gpool update：需要租约号（在 gpool run 启动的进程里，自动用 $GPOOL_LEASE）"))
    body = {}
    if args.eta:
        body["eta_hours"] = parse_hours(args.eta)
    if args.progress is not None:
        body["progress"] = args.progress
    if args.purpose:
        body["purpose"] = args.purpose
    if args.metric:
        body["metrics"] = {}
        for kv in args.metric:
            k, _, v = kv.partition("=")
            body["metrics"][k.strip()] = v.strip()
        if args.step is not None:
            body["step"] = args.step
    try:
        r = Client().post(f"/api/lease/{lid}/update", body, timeout=5)
    except Exception as e:
        print(tr(f"gpool update failed (your task is not affected): {e}", f"gpool update 失败（不影响任务）：{e}"), file=sys.stderr)
        return
    if not r.get("ok"):
        print(f"gpool update: {r.get('error')}", file=sys.stderr)


def parse_hours(s):
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([hm]?)\s*", str(s))
    if not m:
        raise SystemExit(tr("durations look like 2h / 90m / 1.5", "时长格式：2h / 90m / 1.5"))
    v = float(m.group(1))
    return v / 60 if m.group(2) == "m" else v


def cmd_alert(args):
    c = Client()
    if args.resolve:
        for aid in args.resolve:
            r = c.post(f"/api/alert/{aid}/resolve", {"by": default_identity()[0]})
            print(f"{aid}: {tr('resolved', '已处理') if r.get('ok') else r.get('error')}")
        return
    if not args.msg:
        st = c.get("/api/status")
        for a in st.get("alerts", []):
            print(f"{a['id']}  {fmt_clock(a['ts'])}  {a['msg']}  ({a['by']})")
        if not st.get("alerts"):
            print(tr("no open alerts", "没有未处理的告警"))
        return
    r = c.post("/api/alert", {"msg": " ".join(args.msg), "host": args.host, "by": args.who or default_identity()[0]})
    print(tr(f"reported {r['alert']['id']}", f"已上报 {r['alert']['id']}") if r.get("ok") else r.get("error"))


def cmd_extend(args):
    c = Client()
    r = c.post(f"/api/lease/{args.lease}/extend", {"hours": args.hours})
    print(tr(f"expires {fmt_clock(r['expires'])}", f"到期时间：{fmt_clock(r['expires'])}") if r.get("ok") else r.get("error"))


def parse_until(s):
    if not s:
        return None
    s = s.strip()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([hm])", s)
    if m:
        v = float(m.group(1))
        return now() + (v * 3600 if m.group(2) == "h" else v * 60)
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
    if m:
        lt = time.localtime()
        ts = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, int(m.group(1)), int(m.group(2)), 0, 0, 0, -1))
        if ts <= now():
            ts += 86400
        return ts
    raise SystemExit(tr("--until looks like 23:30 / 2h / 45m", "--until 格式：23:30 / 2h / 45m"))


MODE_ALIASES = {"owner": "owner", "busy": "owner", "mine": "owner", "use": "owner", "我在用": "owner",
                "auto": "auto", "自动": "auto", "lent": "lent", "free": "lent", "lend": "lent", "借出": "lent"}


def mode_names():
    return {"owner": tr("in use by me", "我在用"), "auto": tr("auto", "自动"), "lent": tr("lent out", "借出")}


def cmd_mark(args):
    mode = MODE_ALIASES.get(args.mode.lower(), MODE_ALIASES.get(args.mode))
    if not mode:
        raise SystemExit(tr("modes: owner (I'm using it) / auto / lent", "模式：owner(我在用) / auto(自动) / lent(借出)"))
    owner_guard(args, "mark")
    c = Client()
    body = {"mode": mode, "until": parse_until(args.until), "by": f"cli@{socket.gethostname()}"}
    if args.then:
        body["then"] = MODE_ALIASES.get(args.then, args.then)
    r = c.post(f"/api/hosts/{args.host}/mode", body, owner=True)
    if not r.get("ok"):
        raise SystemExit(r.get("error"))
    st = r.get("state") or {}
    print(f"{args.host}: {mode} → {tr('lendable', '可借用') if st.get('accept') else tr('not lendable', '不可借用')} "
          f"({st.get('reason', '')})")


def kv_body(kvs):
    body = {}
    for kv in kvs:
        if "=" not in kv:
            raise SystemExit(tr(f"expected key=value: {kv}", f"格式 key=value：{kv}"))
        k, v = kv.split("=", 1)
        body[k.strip()] = v
    return body


def cmd_policy(args):
    owner_guard(args, "policy")
    c = Client()
    body = kv_body(args.kv)
    if args.notes is not None:
        body["notes" if args.host != "*" else "pool_notes"] = args.notes
    r = c.post(f"/api/hosts/{args.host}/policy", body, owner=True)
    print(tr("saved", "已保存") if r.get("ok") else f"{tr('failed', '失败')}: {r.get('error')} {r.get('fields', '')}")


# ---------- machines and pool settings (owner) ----------

def cmd_host(args):
    c = Client()
    act = args.action
    if act in (None, "list", "ls"):
        st = c.get("/api/status")
        if args.json:
            print(json.dumps(st["hosts"], ensure_ascii=False, indent=2))
            return
        if not st["hosts"]:
            print(tr("No machines yet. Run `gpool join` to see how to add one.", "还没有机器。运行 `gpool join` 看怎么添加。"))
        for h in st["hosts"]:
            if h["kind"] == "local":
                state = tr("online", "在线") if h.get("online") else tr("offline", "离线")
                n = len(h.get("gpus") or [])
                extra = f"{n} GPU, {state}" + (tr(", lendable desktop", "，可借出的桌面机") if h.get("owner_state") else "")
            else:
                sv = h.get("slurm") or {}
                extra = f"Slurm via ssh {h.get('ssh')}, " + (f"{sv.get('idle')}/{sv.get('total')} " + tr("idle", "空闲")
                                                              if sv else tr("no status yet", "还没拿到状态"))
            al = f"  aliases={','.join(h['aliases'])}" if h.get("aliases") else ""
            print(f"{h['id']:<14} {h['kind']:<6} {h.get('label') or '':<34} {extra}{al}")
        return
    owner_guard(args, f"host {act}")
    if act == "add":
        if not args.name:
            raise SystemExit(tr("usage: gpool host add NAME [--slurm --ssh ALIAS --gpus N --gpu-mem GB]",
                                "用法：gpool host add 名字 [--slurm --ssh 别名 --gpus 卡数 --gpu-mem 显存GB]"))
        body = {"name": args.name, "kind": "slurm" if args.slurm else "local", "label": args.label, "ssh": args.ssh,
                "gpus_total": args.gpus, "gpus_per_node": args.gpus_per_node, "gpu_mem_gb": args.gpu_mem,
                "gpu_name": args.gpu_name, "partition": args.partition, "aliases": args.alias,
                "hostnames": args.hostname, "max_gpus": args.max_gpus, "yield_to": args.yield_to, "lend": args.lend,
                "slurm_user": args.slurm_user, "shared_account": args.shared_account, "sbatch_args": args.sbatch_args}
        r = c.post("/api/hosts", {k: v for k, v in body.items() if v is not None and v is not False and v != []}, owner=True)
        if not r.get("ok"):
            raise SystemExit(f"gpool host add: {r.get('error')}")
        print(tr(f"added {r['host']}", f"已添加 {r['host']}"))
        if args.slurm:
            print(tr(f"The server polls it every {SLURM_POLL}s with `ssh {r['conf']['ssh']}`; check with `gpool host` in a minute.",
                     f"服务器每 {SLURM_POLL} 秒用 `ssh {r['conf']['ssh']}` 轮询一次；一分钟后用 `gpool host` 看看。"))
        else:
            print(tr("Now run `gpool node` on that machine (see `gpool join`).", "接下来在那台机器上运行 gpool node（见 `gpool join`）。"))
        return
    if not args.name:
        raise SystemExit(tr(f"usage: gpool host {act} NAME ...", f"用法：gpool host {act} 机器 …"))
    if act in ("rm", "remove"):
        r = c.post("/api/hosts", {"action": "remove", "name": args.name}, owner=True)
        print(tr(f"removed {r['host']}", f"已移除 {r['host']}") if r.get("ok") else f"gpool host rm: {r.get('error')}")
        return
    if act == "lend":
        on = (args.kv[0].lower() if args.kv else "on") in ("on", "1", "true", "yes")
        r = c.post(f"/api/hosts/{args.name}/policy", {"lend": on}, owner=True)
        if not r.get("ok"):
            raise SystemExit(f"gpool host lend: {r.get('error')}")
        print(tr(f"{args.name}: lending {'on: agents get its GPU while you are not using it' if on else 'off'}",
                 f"{args.name}：借出{'已打开：你不用时 Agent 可以用它的 GPU' if on else '已关闭'}"))
        return
    if act == "set":
        r = c.post(f"/api/hosts/{args.name}/policy", kv_body(args.kv), owner=True)
        print(tr("saved", "已保存") if r.get("ok") else f"{tr('failed', '失败')}: {r.get('error')} {r.get('fields', '')}")
        return
    raise SystemExit(tr("gpool host list|add|rm|set|lend", "gpool host list|add|rm|set|lend"))


def write_client_conf(upd):
    p = CONF_DIR / "client.json"
    cfg = load_client_conf()
    cfg.update(upd)
    atomic_write_json(p, cfg, private=True)


def cmd_config_file(args):
    act, rest = args.kv[0], args.kv[1:]
    c = Client()
    if act == "export":
        r = c.get("/api/config")
        if not r.get("ok"):
            raise SystemExit(f"gpool config export: {r.get('error')}")
        out = json.dumps(dict({"revision": r["revision"]}, **r["config"]), ensure_ascii=False, indent=2) + "\n" if args.json else r["yaml"]
        if rest and rest[0] != "-":
            Path(rest[0]).expanduser().write_text(out, encoding="utf-8")
            print(tr(f"wrote {rest[0]}; edit it, then: gpool config apply {rest[0]} --dry-run",
                     f"已写入 {rest[0]}；改完后运行：gpool config apply {rest[0]} --dry-run"))
        else:
            sys.stdout.write(out)
        return
    if not rest:
        raise SystemExit(tr("usage: gpool config apply FILE [--dry-run]", "用法：gpool config apply 文件 [--dry-run]"))
    if not args.dry_run:
        owner_guard(args, "config apply")
    text = sys.stdin.read() if rest[0] == "-" else Path(rest[0]).expanduser().read_text(encoding="utf-8")
    r = c.post("/api/config", {"yaml": text, "dry_run": args.dry_run, "force": args.force}, owner=True)
    if not r.get("ok"):
        raise SystemExit("gpool config apply: " + tr("nothing was changed. ", "什么都没改。") + "\n  ".join([""] + (r.get("errors") or [str(r.get("error"))])))
    short = lambda v: tr("(none)", "（无）") if v is None else json.dumps(v, ensure_ascii=False)
    for ch in r["changes"]:
        print(f"  {ch['path']}: {short(ch['old'])} → {short(ch['new'])}")
    n = len(r["changes"])
    print(tr("no changes", "没有变化") if not n else tr(f"{n} change(s), not applied (dry run)", f"{n} 处修改，还没应用（dry run）") if args.dry_run
          else tr(f"applied {n} change(s)", f"已应用 {n} 处修改"))


def fmt_tok(n):
    for div, u in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= div:
            return f"{n / div:.1f}{u}"
    return str(int(n))


def cmd_usage(args):
    """Claude Code usage of all machines together and of each one."""
    c = Client()
    if args.action == "push":
        c.identify = False
        try:
            days = collect_usage()
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
            raise SystemExit(f"gpool usage push: {e}")
        r = c.post("/api/usage", {"host": args.host, "hostname": socket.gethostname(), "days": days}, timeout=20)
        if not r.get("ok"):
            raise SystemExit(f"gpool usage push: {r.get('error')}")
        print(tr(f"reported {r['days']} day(s) as {r['host']}", f"已上报 {r['days']} 天的用量，机器名 {r['host']}"))
        return
    if args.action == "forget":
        owner_guard(args, "usage forget")
        r = c.post("/api/usage/forget", {"host": args.host}, owner=True)
        print(tr(f"forgot the usage of {args.host}", f"已删除 {args.host} 的用量记录") if r.get("ok") else r.get("error"))
        return
    r = c.get(f"/api/usage?days={args.days}")
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return
    if not r["hosts"]:
        print(tr("No usage yet. On each machine: `gpool usage push`; or let the nodes do it: `gpool config usage_minutes=60`.",
                 "还没有用量数据。在每台机器上运行 `gpool usage push`；或让节点自动上报：`gpool config usage_minutes=60`。"))
        return
    if args.host and args.host not in r["hosts"]:
        raise SystemExit(tr(f"no usage from {args.host}; machines: ", f"没有 {args.host} 的用量；有数据的机器：") + ", ".join(r["hosts"]))

    def row(name, e, tail=""):
        usd = f"${e['cost']:,.2f}" + ("*" if e.get("unpriced") else "")
        return f"  {name:<30} {usd:>12} {fmt_tok(e['in']):>8} {fmt_tok(e['out']):>8} {fmt_tok(e['cw']):>8} {fmt_tok(e['cr']):>8}{tail}"
    head = f"  {'':<30} {'USD':>12} {'in':>8} {'out':>8} {'cache wr':>8} {'cache rd':>8}"
    views = [(args.host, r["hosts"][args.host])] if args.host else \
        [(tr("All machines", "全部机器"), r["all"])] + (list(r["hosts"].items()) if len(r["hosts"]) > 1 else [])
    for i, (name, v) in enumerate(views):
        when = tr(f", reported {fmt_dur(now() - v['ts'])} ago", f"，{fmt_dur(now() - v['ts'])}前上报") if v.get("ts") else ""
        print(col(tr(f"{name} · {r['since']} to {r['today']}{when}", f"{name} · {r['since']} 到 {r['today']}{when}"), "1"))
        print(head)
        for m, e in sorted(v["models"].items(), key=lambda x: -x[1]["cost"]):
            print(row(m, e))
        if args.daily:
            for d in sorted(v["days"]):
                print(row(d, v["days"][d]))
        print(row(tr("Total", "合计"), v["total"]) + ("\n" if i < len(views) - 1 else ""))
    print(tr("Cost is what the API would charge (ccusage's estimate), not your subscription bill.",
             "费用是按 API 价格折算的（ccusage 估算），不是订阅账单。")
          + (tr(" * some models have no price yet and count as $0.", " * 有的模型还没有价格，按 $0 计。") if r["all"]["total"].get("unpriced") else ""))


def cmd_config(args):
    if args.kv and args.kv[0] in ("export", "apply"):
        return cmd_config_file(args)
    if args.client:
        body = kv_body(args.kv)
        if "lang" in body:
            body["lang"] = set_lang(body["lang"], fixed=True)
        write_client_conf(body)
        print(tr(f"saved to {CONF_DIR / 'client.json'}", f"已写入 {CONF_DIR / 'client.json'}"))
        return
    c = Client()
    if not args.kv:
        st = c.get("/api/status")
        for k in POOL_FIELDS:
            print(f"{k} = {st.get(k)!r}")
        print(tr("(change with: gpool config key=value; this client only: gpool config --client lang=zh)",
                 "（修改：gpool config key=value；只改本机客户端：gpool config --client lang=zh）"))
        return
    owner_guard(args, "config")
    r = c.post("/api/pool", kv_body(args.kv), owner=True)
    if not r.get("ok"):
        raise SystemExit(f"gpool config: {r.get('error')} {r.get('fields', '')}")
    for k, v in r["pool"].items():
        print(f"{k} = {v!r}")


def cmd_join(args):
    owner_guard(args, "join")
    c = Client()
    r = c._req("GET", "/api/join", owner=True)
    if not r.get("ok"):
        raise SystemExit(tr("gpool join needs the owner token: run it on the server machine (or set GPOOL_OWNER_TOKEN). ",
                            "gpool join 需要主人 token：请在服务器那台机器上运行（或设置 GPOOL_OWNER_TOKEN）。") + str(r.get("error") or ""))
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return
    print(tr(f"Server: {', '.join(r['urls'])}   (commands contain tokens: don't post them publicly)",
             f"服务器：{', '.join(r['urls'])}   （命令里有 token，不要公开发出去）"))
    for it in r["items"]:
        print(f"\n## {it['title']}\n{it['desc']}\n\n    {it['cmd']}")


def cmd_mine(args):
    """Leases and queue entries held by me (this agent / this machine)."""
    c = Client()
    st = c.get("/api/status")
    holder, _ = default_identity()
    hn = socket.gethostname()
    who = args.who or holder
    mine = [l for l in st["leases"] if l["holder"] == who or (args.all_here and l.get("origin") == hn)]
    waits = [w for w in st["waiters"] if w["holder"] == who]
    if args.json:
        print(json.dumps({"holder": who, "leases": mine, "waiters": waits}, ensure_ascii=False, indent=2))
        return
    t = st["now"]
    if not mine and not waits:
        print(tr(f"{who} holds no lease", f"{who} 名下没有租约"))
        return
    for l in mine:
        eta = l.get("eta_ts")
        warn = col(tr(f"  ⚠ GPU unused for {fmt_dur(l['idle_for'])}: if you're done, gpool release {l['id']}",
                      f"  ⚠ 已 {fmt_dur(l['idle_for'])} 没用 GPU：不用就 gpool release {l['id']}"), "33") if l.get("idle_warn") else ""
        print(f"{col(l['id'], '1')} {l['status']:<10} {describe_lease(l)}  \"{l['purpose'][:40]}\" "
              + tr(f"running {fmt_dur(t - l['created'])}", f"已用 {fmt_dur(t - l['created'])}")
              + (tr(f", ETA {fmt_clock(eta)}", f"，预计 {fmt_clock(eta)} 结束") if eta else tr(", no ETA reported", "，没报预计结束时间"))
              + (tr(f", progress {l['progress'][:40]}", f"，进度 {l['progress'][:40]}") if l.get("progress") else "") + warn)
    for w in waits:
        print(tr(f"queued {w['desc']} \"{w['purpose'] or ''}\" waiting {fmt_dur(t - w['created'])}",
                 f"排队中 {w['desc']} 「{w['purpose'] or ''}」 已等 {fmt_dur(t - w['created'])}"))


def cmd_login_link(args):
    """For the owner: print a login link (the browser keeps the login; the address bar goes back to a clean URL)."""
    owner_guard(args, "login-link")
    c = Client()
    if not c.owner_token:
        raise SystemExit(tr("no owner token on this machine: run it on the server, or a machine installed with --owner-token",
                            "这台机器上没有主人 token：请在服务器上运行，或在用 --owner-token 安装过的机器上运行"))
    print(f"{c.dashboard.rstrip('/')}/?token={c.owner_token}")
    print(tr("Open it once; then bookmark ", "在浏览器里打开一次即可；之后收藏 ") + c.dashboard.rstrip("/") + "/", file=sys.stderr)
    print(tr("On a phone or another computer it's easier to log in with a password: set one with `gpool password`.",
             "在手机或别的电脑上，用密码登录更方便：先用 `gpool password` 设一个。"), file=sys.stderr)


def cmd_password(args):
    """For the owner: set a password for logging in to the dashboard (on a phone, say) instead of a token."""
    owner_guard(args, "password")
    c = Client()
    if args.clear:
        pw = ""
    elif not sys.stdin.isatty():   # scripts: the password on stdin
        pw = sys.stdin.readline().rstrip("\n")
    else:
        pw = getpass.getpass(tr("New dashboard password (at least 8 characters): ", "新的面板密码（至少 8 个字符）："))
        if pw != getpass.getpass(tr("Again: ", "再输一遍：")):
            raise SystemExit(tr("gpool password: the two entries differ; nothing changed",
                                "gpool password：两次输入不一样，没有改动"))
    if not args.clear and not pw:
        raise SystemExit(tr("gpool password: empty password; to remove the password use --clear",
                            "gpool password：密码是空的；要删除密码请用 --clear"))
    r = c.post("/api/password", {"password": pw}, owner=True)
    if not r.get("ok"):
        raise SystemExit(f"gpool password: {r.get('error')}")
    dash = c.dashboard.rstrip("/") + "/"
    print(tr(f"Password set. Open {dash} on any device and log in with it.",
             f"密码已设置。在任何设备上打开 {dash}，输入密码即可登录。") if pw
          else tr("Password removed: the dashboard accepts only tokens now.", "密码已删除：面板现在只接受 token 登录。"))


def cmd_guide(args):
    try:
        print(Client().get("/api/guide"))
    except Exception:
        print(render_guide(None))
        print(tr("\n(the gpool server is unreachable right now; this is the offline copy)", "\n（gpool server 暂时连不上，以上是离线版说明）"))


def cmd_events(args):
    st = Client().get("/api/status")
    if args.json:
        print(json.dumps(st["events"][: args.n], ensure_ascii=False, indent=2))
        return
    for e in st["events"][: args.n][::-1]:
        print(f"{fmt_clock(e['ts'])}  {e['kind']:<8} {e['msg']}")


def note_target(args):
    if getattr(args, "agent", None):
        return "agent", args.agent
    if args.gpu:
        return "gpu", args.gpu
    if args.lease:
        return "lease", args.lease
    if args.project:
        return "project", args.project
    if args.host:
        return "host", args.host
    return "global", ""


def cmd_note(args):
    c = Client()
    if args.rm:
        owner_guard(args, "note --rm")
        for nid in args.rm:
            r = c.post(f"/api/notes/{nid}", {"delete": True}, owner=True)
            print(tr(f"deleted {nid}", f"已删除 {nid}") if r.get("ok") else f"{tr('failed', '失败')}: {r.get('error')}")
        return
    if not args.text:
        return cmd_notes(args)
    owner_guard(args, "note")
    scope, target = note_target(args)
    body = {"scope": scope, "target": target, "text": " ".join(args.text), "notify": args.notify}
    if args.until:
        body["expires"] = parse_until(args.until)
    r = c.post("/api/notes", body, owner=True)
    if not r.get("ok"):
        raise SystemExit(f"gpool note: {r.get('error')}")
    n = r["note"]
    print(tr(f"note {n['id']} [{n['label']}] {n['text']}", f"已加备注 {n['id']}［{n['label']}］{n['text']}")
          + (tr(f" (until {fmt_clock(n['expires'])})", f"（到 {fmt_clock(n['expires'])}）") if n.get("expires") else ""))
    if r.get("message"):
        m = r["message"]
        print(tr(f"and told {len(m['recipients'])} agent(s): ", f"并通知了 {len(m['recipients'])} 个 Agent：")
              + tr(", ", "、").join(x["holder"] for x in m["recipients"]))


def cmd_notes(args):
    r = Client().get("/api/notes")
    if getattr(args, "json", False):
        print(json.dumps(r["notes"], ensure_ascii=False, indent=2))
        return
    if not r["notes"]:
        print(tr("(no notes)", "（没有备注）"))
    for n in r["notes"]:
        exp = tr(f"  until {fmt_clock(n['expires'])}", f"  到 {fmt_clock(n['expires'])}") if n.get("expires") else ""
        print(f"{n['id']}  [{n['label']}] {n['text']}{exp}")


def cmd_tell(args):
    owner_guard(args, "tell")
    scope, target = note_target(args)
    r = Client().post("/api/messages", {"scope": scope, "target": target, "text": " ".join(args.text)}, owner=True)
    if not r.get("ok"):
        raise SystemExit(f"gpool tell: {r.get('error')}")
    m = r["message"]
    who = tr(", ", "、").join(x["holder"] for x in m["recipients"])
    print(tr(f"sent {m['id']} [{m['label']}] → {len(m['recipients'])} agent(s)" + (f": {who}" if who else " (no matching agent right now)"),
             f"已发出 {m['id']}［{m['label']}］→ {len(m['recipients'])} 个 Agent" + (f"：{who}" if who else "（现在没有相关 Agent）")))


def cmd_inbox(args):
    holder, project = default_identity()
    if args.hook:
        return inbox_hook(holder, project)
    r = Client().post("/api/inbox", {"holder": args.who or holder, "session": agent_session(), "via": "cli"})
    if args.json:
        print(json.dumps(r.get("messages", []), ensure_ascii=False, indent=2))
        return
    if not r.get("messages"):
        print(tr("(no new messages)", "（没有新消息）"))
    print_messages(r.get("messages"), file=sys.stdout)


def inbox_hook(holder, project):
    """Claude Code PostToolUse hook: put the owner's instant messages into the agent's context. Silent on any error."""
    ev = {}
    if not os.environ.get("GPOOL_HOOK_SESSION"):
        try:
            raw = sys.stdin.read() if not sys.stdin.isatty() else ""
            ev = json.loads(raw) if raw.strip().startswith("{") else {}
        except Exception:
            ev = {}
    sess = os.environ.get("GPOOL_HOOK_SESSION") or ev.get("session_id") or agent_session()
    if not sess:
        return
    down = STATE_DIR / "hook-down"
    try:
        if down.exists() and now() - down.stat().st_mtime < 120:
            return
    except Exception:
        pass
    cwd = os.environ.get("GPOOL_HOOK_CWD") or ev.get("cwd") or os.getcwd()
    if not os.environ.get("GPOOL_PROJECT"):
        try:
            top = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True,
                                 text=True, timeout=2).stdout.strip()
            project = os.path.basename(top or cwd)
        except Exception:
            project = os.path.basename(cwd)
    _IDENT.clear()
    q = lambda v: urllib.parse.quote(str(v or ""), safe="")
    _IDENT.update({"X-Gpool-Holder": q(holder), "X-Gpool-Project": q(project), "X-Gpool-Session": q(sess),
                   "X-Gpool-Origin": q(socket.gethostname()), "X-Gpool-Kind": "claude"})
    try:
        r = Client().post("/api/inbox", {"holder": holder, "session": sess, "via": "hook"}, timeout=3)
    except Exception:
        try:
            down.parent.mkdir(parents=True, exist_ok=True)
            down.touch()
        except Exception:
            pass
        return
    msgs = r.get("messages") or []
    if not msgs:
        return
    lines = [tr("[gpool GPU pool: instant message(s) from the owner. Read them and adjust what you're doing "
                "(ignore them if they don't concern you)]",
                "【GPU 资源池 gpool：主人发来的即时消息，请读一下并据此调整（与你无关可忽略）】")]
    for m in msgs:
        lines.append(f"- ({m['label']}, {fmt_clock(m['ts'])}) {m['text']}")
    lines.append(tr(f"To answer the owner: gpool reply <message id> \"...\" (ids: {', '.join(m['id'] for m in msgs)}).",
                    f"需要回复主人时：gpool reply <消息号> \"…\"（消息号：{', '.join(m['id'] for m in msgs)}）。"))
    print(json.dumps({"hookSpecificOutput": {"hookEventName": ev.get("hook_event_name") or "PostToolUse",
                                             "additionalContext": "\n".join(lines)},
                      "systemMessage": tr(f"gpool: passed {len(msgs)} message(s) to this agent",
                                          f"gpool：转给这个 Agent {len(msgs)} 条消息")}, ensure_ascii=False))


def cmd_reply(args):
    holder, _ = default_identity()
    r = Client().post(f"/api/messages/{args.id}/reply", {"holder": args.who or holder, "text": " ".join(args.text)})
    print(tr("replied", "已回复") if r.get("ok") else f"{tr('failed', '失败')}: {r.get('error')}")


def cmd_queue(args):
    c = Client()
    if not args.waiter:
        st = c.get("/api/status")
        if not st["waiters"]:
            print(tr("(nobody is queued)", "（没有人在排队）"))
        for i, w in enumerate(st["waiters"], 1):
            print(f"{i}. {w['id']}  {w['holder']}  {w['desc']}  {w.get('purpose') or ''}  "
                  + tr(f"waiting {fmt_dur(st['now'] - w['created'])}", f"排了 {fmt_dur(st['now'] - w['created'])}"))
        return
    owner_guard(args, "queue")
    act = "top" if args.top else "up" if args.up else "down" if args.down else "remove" if args.rm else None
    if not act:
        raise SystemExit(tr("gpool queue <waiter id> --top|--up|--down|--rm", "gpool queue <排队号> --top|--up|--down|--rm"))
    r = c.post(f"/api/waiters/{args.waiter}/move", {"action": act, "reason": args.reason}, owner=True)
    print(tr("done", "好了") if r.get("ok") else f"{tr('failed', '失败')}: {r.get('error')}")


def cmd_stop(args):
    owner_guard(args, "stop")
    r = Client().post(f"/api/lease/{args.lease}/stop", {"reason": args.reason}, owner=True)
    print(tr("stopping it (local task: SIGTERM, 30 s grace; Slurm job: scancel)",
             "已让它停下（本地任务 SIGTERM，宽限 30 秒；Slurm 作业已 scancel）") if r.get("ok")
          else f"{tr('failed', '失败')}: {r.get('error')}")


def cmd_advertise(args):
    owner_guard(args, "advertise")
    r = Client().post(f"/api/hosts/{args.host}/advertise", {}, owner=True)
    if not r.get("ok"):
        raise SystemExit(f"{tr('failed', '失败')}: {r.get('error')}")
    print(tr(f"broadcast to {len(r['message']['recipients'])} recently active agent(s)",
             f"已广播给 {len(r['message']['recipients'])} 个最近在工作的 Agent"))


def cmd_agents(args):
    st = Client().get("/api/status")
    for a in st.get("agents", []):
        flag = "●" if a["online"] else ("○" if a["active"] else " ")
        print(f"{flag} {a['holder']:<24} {a.get('project') or '':<18} {a.get('kind') or '':<7} "
              f"{tr(fmt_dur(st['now'] - a['last']) + ' ago', fmt_dur(st['now'] - a['last']) + '前')}  {a['key']}")
    if not st.get("agents"):
        print(tr("(no agent in the last 24 hours; only the owner token can see them)", "（最近 24 小时没有 Agent 来过；只有主人 token 能看）"))


def cmd_status(args):
    c = Client()
    st = c.get("/api/status")
    if args.json:
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return
    t = st["now"]
    lease_by = {l["id"]: l for l in st["leases"]}
    print(tr("GPU pool", "GPU 资源池") + f"  {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))}")
    for a in st.get("alerts", []):
        print(col(tr(f"⚠ alert {a['id']}: {a['msg']} ({a['by']}, {fmt_clock(a['ts'])})",
                     f"⚠ 告警 {a['id']}：{a['msg']}（{a['by']}，{fmt_clock(a['ts'])}）"), "31"))
    for n in st.get("notes", []):
        if n["scope"] in ("global", "project"):
            print(col(tr(f"note [{n['label']}] ", f"备注［{n['label']}］"), "33") + n["text"])
    if not st["hosts"]:
        print(tr("\nNo machines yet. The owner can run `gpool join` to see how to add them.",
                 "\n还没有机器。主人可以运行 `gpool join` 看怎么添加。"))
    for h in st["hosts"]:
        head = f"\n■ {col(h['id'], '1')}  {h.get('label', '')}"
        if not h.get("enabled", True):
            head += tr("  [disabled]", "  [已停用]")
        print(head)
        if h["kind"] == "local":
            if h.get("owner_state"):
                o = h["owner_state"]
                print(tr("  owner mode: ", "  主人模式：") + mode_names()[o["mode"]] + " → "
                      + (col(tr("✅ lendable", "✅ 可借用"), "32") if o["accept"] else col(tr("⛔ not lendable", "⛔ 不可借用"), "31"))
                      + (f"  {o['reason']}" if o["reason"] not in ("lendable", "可借用") else ""))
            if not h.get("online"):
                print(tr("  ⚠ node offline (gpool node is not reporting)", "  ⚠ 节点离线（gpool node 没在上报）"))
                continue
            for g in h["gpus"]:
                who = tr("free", "空闲")
                if g["state"] == "leased":
                    ls = [lease_by.get(x) for x in g["holders"]]
                    who = tr("; ", "；").join(f"{l['id']} {l['holder']}/{l['project']} {l['purpose'][:30]}"
                                             + (tr(" [reclaiming]", " [收回中]") if l["status"] == "preempting" else "")
                                             for l in ls if l)
                elif g["state"] == "unmanaged":
                    kinds = {"agent": tr("agent", "Agent 启动"), "human": tr("manual", "手动"),
                             "protect": tr("protected", "受保护"), "other-user": tr("other user", "其他用户")}
                    who = col(tr("unregistered: ", "未登记进程："), "33") + tr(", ", "，").join(
                        f"[{kinds.get(p.get('kind'), '?')}] " + (str(p.get("cmd") or "?")[:40]) for p in g["unmanaged"][:2])
                elif g["state"] == "reserved":
                    who = tr("not open to the pool", "不对池开放")
                elif g["state"] == "owner":
                    who = col(tr(f"the owner is using it ({g.get('owner_by')})", f"主人在用（{g.get('owner_by')}）"), "35")
                elif g["state"] == "free":
                    who = col(tr("free", "空闲"), "32")
                print(f"  GPU{g['index']} {short_gpu(g.get('name'))[:16]:<16} {g.get('util', 0):>3}%  "
                      f"{g.get('mem_used', 0) / 1024:5.1f}/{g.get('mem_total', 0) / 1024:4.1f}GB  {who}")
        else:
            sv = h.get("slurm")
            if not sv:
                print(tr(f"  ⚠ Slurm status unknown: {h.get('slurm_error')}", f"  ⚠ Slurm 状态未知：{h.get('slurm_error')}"))
                continue
            me = st.get("slurm_user")
            ranked = sorted(sv["users"].items(), key=lambda kv: (kv[0] != me, -(kv[1]["running"] + kv[1]["pending"])))
            us = tr(", ", "，").join(tr(f"{u} {v['running']} running/{v['pending']} pending", f"{u} 跑{v['running']}/排{v['pending']}")
                                    for u, v in ranked[:USERS_SHOWN]) or tr("no jobs", "无作业")
            if len(ranked) > USERS_SHOWN:   # a big shared cluster has dozens of users
                us += tr(f", {len(ranked) - USERS_SHOWN} more users", f"，另有 {len(ranked) - USERS_SHOWN} 个用户")
            nf = tr(f"; a GPU frees up by {fmt_clock(sv['next_free_ts'])} at the latest (time limits)",
                    f"；最早 {fmt_clock(sv['next_free_ts'])} 有卡空出（按时限上限）") if sv.get("next_free_ts") else ""
            print(tr(f"  idle {sv['idle']}/{sv['total']} ({sv['effective_idle']} after pending jobs); {us}; node {sv['node_state']}{nf}",
                     f"  空卡 {sv['idle']}/{sv['total']}（扣除排队后 {sv['effective_idle']}）；{us}；节点 {sv['node_state']}{nf}"))
            for g in sv["gpus"]:
                if g.get("idle_warn"):
                    print(tr(f"  ⚠ GPU{g['index']}: job {g['job']} ({g.get('name')}) below 5% for {fmt_dur(g['idle_for'])}",
                             f"  ⚠ GPU{g['index']} 的作业 {g['job']}（{g.get('name')}）已 {fmt_dur(g['idle_for'])} 利用率 <5%"))
            pol = []
            if h.get("max_gpus") is not None:
                pol.append(tr(f"limit {h['max_gpus']} GPUs (you have {sv['my_gpus']})", f"上限 {h['max_gpus']} 卡（你现在 {sv['my_gpus']}）"))
            if h.get("yield_to"):
                pol.append(tr(f"yields to {','.join(h['yield_to'])}", f"给 {','.join(h['yield_to'])} 让路"))
            if h.get("shared_account"):
                pol.append(tr(f"shared account {h.get('slurm_user') or me}: only gpool's jobs count as yours",
                              f"共用账号 {h.get('slurm_user') or me}：只有 gpool 提交的作业算你的"))
            if h.get("sbatch_args"):
                pol.append(tr(f"sbatch adds {h['sbatch_args']}", f"sbatch 自动加 {h['sbatch_args']}"))
            if pol:
                print(tr("  policy: ", "  策略：") + tr("; ", "；").join(pol))
        for n in st.get("notes", []):
            if n["scope"] in ("host", "gpu") and str(n["target"]).split("/")[0] == h["id"]:
                print(col(tr(f"  note [{n['label']}] ", f"  备注［{n['label']}］"), "33") + n["text"])
    if st["leases"]:
        print(tr("\nLeases:", "\n租约："))
        for l in st["leases"]:
            eta = l.get("eta_ts")
            print(f"  {l['id']} {l['status']:<10} {describe_lease(l):<28} {l['holder']}/{l['project']} "
                  f"\"{l['purpose'][:40]}\" " + tr(f"running {fmt_dur(t - l['created'])}", f"已用 {fmt_dur(t - l['created'])}")
                  + (tr(f" ETA {fmt_clock(eta)}", f" 预计 {fmt_clock(eta)} 结束") if eta else "")
                  + (f" job {l['jobid']}" if l.get("jobid") else "")
                  + (tr(f"  progress: {l['progress'][:50]}", f"  进度：{l['progress'][:50]}") if l.get("progress") else "")
                  + (tr(f"  ⚠ GPU unused for {fmt_dur(l['idle_for'])}", f"  ⚠ 已 {fmt_dur(l['idle_for'])} 没用 GPU") if l.get("idle_warn") else ""))
    if st["waiters"]:
        print(tr("\nQueue:", "\n排队："))
        for i, w in enumerate(st["waiters"], 1):
            eta = w.get("eta_s")
            print(f"  {i}. {w['holder']}/{w['project']} {w['desc']} \"{w['purpose'] or ''}\" "
                  + tr(f"waiting {fmt_dur(t - w['created'])}, "
                       + (f"about {fmt_dur(eta)} to go" if eta is not None else "no estimate yet"),
                       f"已等 {fmt_dur(t - w['created'])}，"
                       + (f"预计还要 {fmt_dur(eta)}" if eta is not None else "暂时估不出还要多久")))


# ---------- gpool doctor: is this machine set up right? ----------

def cmd_doctor(args):
    ok_all = [True]

    def line(ok, what, fix=""):
        mark = col("✓", "32") if ok is True else (col("·", "33") if ok is None else col("✗", "31"))
        print(f" {mark} {what}" + (f"\n     → {fix}" if fix and ok is not True else ""))
        if ok is False:
            ok_all[0] = False
    print(f"gpool {VERSION}  ({APP_DIR / 'gpool.py'})")
    line(sys.version_info >= (3, 8), f"Python {sys.version.split()[0]}", tr("needs Python 3.8+", "需要 Python 3.8+"))
    cfg = load_client_conf()
    srv_json = (CONF_DIR / "server.json").exists()
    line(bool(cfg) or srv_json, tr(f"config in {CONF_DIR}", f"配置在 {CONF_DIR}"),
         tr("run install.sh (client/node/server) first", "先运行 install.sh（client/node/server）"))
    c = Client()
    role, host, reach = None, None, False
    try:
        c.identify = False
        c.get("/api/ping", timeout=4)
        reach = True
        w = c.get(f"/api/whoami?hostname={urllib.parse.quote(socket.gethostname())}", timeout=4)
        role, host = w.get("role"), w.get("host")
    except Exception as e:
        line(False, tr(f"server reachable at {c.servers}", f"能连上服务器 {c.servers}"), str(e)[:200])
    if reach:
        line(True, tr(f"server reachable at {c.base}", f"能连上服务器 {c.base}"))
        line(bool(role), tr(f"token accepted (role: {role})", f"token 有效（角色：{role}）"),
             tr("put the agent token in ~/.config/gpool/client.json (\"token\")", "把 agent token 写进 ~/.config/gpool/client.json 的 \"token\""))
    smi = shutil.which("nvidia-smi")
    line(True if smi else None, tr("nvidia-smi found" if smi else "no nvidia-smi (fine for a client-only machine)",
                                   "找到 nvidia-smi" if smi else "没有 nvidia-smi（只当客户端的机器没关系）"))
    if smi and reach:
        line(bool(host), tr(f"this machine is in the pool as {host}" if host else "this machine has GPUs but is not in the pool",
                            f"这台机器在资源池里，名字 {host}" if host else "这台机器有 GPU，但不在资源池里"),
             tr("install.sh node (or start `gpool node`)", "运行 install.sh node（或启动 gpool node）"))
    for role in ("server", "node"):
        unit, st = f"gpool-{role}", None
        try:
            out = subprocess.run(["systemctl", "--user", "show", "-p", "LoadState,ActiveState", unit],
                                 capture_output=True, text=True, timeout=5)
            kv = dict(x.split("=", 1) for x in out.stdout.split() if "=" in x)
            if out.returncode == 0 and kv.get("LoadState") == "loaded":
                st = kv.get("ActiveState")
        except Exception:
            pass
        if st:
            line(st == "active", f"systemd --user {unit}: {st}", f"systemctl --user status {unit}; journalctl --user -u {unit} -n 50")
            continue
        try:
            running = subprocess.run(["pgrep", "-f", f"{APP_DIR}/(gpool.py {role}|scripts/run-{role}.sh)"],
                                     capture_output=True, timeout=5).returncode == 0
        except Exception:
            running = False
        if running:
            line(True, tr(f"gpool {role} is running (not under systemd)", f"gpool {role} 正在运行（不归 systemd 管）"))
        elif role == "node" and smi and host:
            line(None, tr("gpool node is not running on this machine", "这台机器上没有运行 gpool node"),
                 tr("install.sh node (or desktop)", "运行 install.sh node（或 desktop）"))
    skill = Path.home() / ".claude" / "skills" / "gpu-pool" / "SKILL.md"
    line(True if skill.exists() else None, tr("Claude Code skill installed" if skill.exists() else "Claude Code skill not installed",
                                              "已装 Claude Code 技能" if skill.exists() else "没装 Claude Code 技能"),
         "install.sh agents")
    try:
        hook = "gpool" in (Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8")
    except Exception:
        hook = False
    line(True if hook else None, tr("inbox hook in ~/.claude/settings.json" if hook else "no inbox hook in ~/.claude/settings.json",
                                    "~/.claude/settings.json 里有消息 hook" if hook else "~/.claude/settings.json 里没有消息 hook"),
         "install.sh agents")
    print(tr("all good" if ok_all[0] else "some checks failed", "一切正常" if ok_all[0] else "有检查没通过"))
    sys.exit(0 if ok_all[0] else 1)


# ---------- gpool demo: a fake pool with sample data, to try the dashboard without any GPU ----------

def demo_pool(d: Path, lang="en"):
    import random
    zh = lang == "zh"
    set_lang(lang)
    pool = Pool(d / "conf", d / "state")
    pool.server_conf.update(token="demo", agent_token="demo-agent")
    pool.conf.update(lang=lang, owner_name="Alice", slurm_user="alice")
    set_lang(lang)   # Pool() applied the default config's language
    H = pool.hosts
    H["ws"] = new_host("ws", label="ws · 2× RTX 5080 16GB", hostnames=["ws"])
    H["desktop"] = new_host("desktop", lend=True, label=tr("desktop · RTX 5090 32GB (gaming PC)", "desktop · RTX 5090 32GB（游戏机）"),
                            aliases=["5090"], hostnames=["DESKTOP-DEMO"])
    for name, lab in (("cluster1", "cluster1 · 4× RTX 4090 24GB (Slurm)"), ("cluster2", "cluster2 · 4× RTX 4090 24GB (Slurm)")):
        H[name] = new_host(name, "slurm", label=lab, gpu_name="RTX 4090", gpus_total=4, gpu_mem_gb=24)
    H["cluster2"].update(max_gpus=2, yield_to=["bob"])
    T = time.time()
    t_ = lambda en, cn: cn if zh else en
    pool.add_note({"scope": "host", "target": "cluster2", "text": t_(
        "Bob's group uses this one: at most 2 GPUs, and don't submit while Bob has jobs waiting.",
        "Bob 组常用这台：最多 2 张卡；Bob 有作业排队时不要提交。")})
    pool.add_note({"scope": "host", "target": "desktop", "text": t_(
        "Gaming PC: resumable jobs only. Use the torch-2.7 env (older torch lacks sm_120).",
        "游戏机：只放能断点续跑的任务；用 torch-2.7 环境（旧版 torch 不支持 sm_120）。")})
    pool.add_note({"scope": "global", "text": t_("Jobs longer than 8 hours go to cluster1 first.", "超过 8 小时的任务优先放 cluster1。")})
    pool.add_note({"scope": "gpu", "target": "cluster2/2", "text": t_("This GPU threw Xid 79 lately: no long jobs.",
                                                                    "这张卡最近偶尔 Xid 79，别放长任务"), "expires": T + 5 * 3600})
    pool.add_note({"scope": "project", "target": "llm-eval", "text": t_("Pin vllm 0.9 for all evals.", "eval 统一用 vllm 0.9，别升级")})
    SYS = {"cores": 32, "cpu": 23.5, "load": [6.2, 5.8, 5.1], "mem_total": 128 * 1024, "mem_used": 61 * 1024, "swap_used": 0,
           "disk_total": 3700, "disk_free": 812, "uptime": 9 * 86400, "cuda": "13.0", "driver": "580.00"}

    def gpu(i, used, total, util, name, procs=()):
        big = "5090" in name
        return {"index": i, "uuid": f"GPU-{i}a7c-demo", "name": name, "mem_total": total, "mem_used": used, "util": util,
                "temp": 38 + util * 0.4 + random.randint(-1, 1), "procs": list(procs), "procs_known": True,
                "power": (60 if not util else (575 if big else 360) * (0.3 + util / 140)) + random.randint(-8, 8),
                "power_limit": 575.0 if big else 360.0, "fan": 30 + util // 3, "clock_sm": 2700 if util else 210,
                "clock_mem": 14001 if util else 405, "clock_sm_max": 3090, "mem_util": util // 2, "pstate": "P2" if util else "P8",
                "pcie": "Gen5 x16", "enc": 0, "dec": 0, "driver": "580.00"}
    ids = {}
    vllm = "python -m vllm.entrypoints.openai.api_server --model Qwen3-8B --gpu-memory-utilization 0.9"
    win = {"idle_s": 12, "fg": "chrome", "fs": False, "steam_app": 0,
           "procs": [{"pid": 1, "name": "chrome", "util": 4, "vram_mb": 1200}, {"pid": 2, "name": "dwm", "util": 2, "vram_mb": 1300},
                     {"pid": 3, "name": "vlc", "util": 18, "vram_mb": 600}]}

    def reports():
        t = time.time()
        pool.node_report_in({"host": "ws", "hostname": "ws", "gpus": [
            gpu(0, 14800, 16303, 97, "NVIDIA GeForce RTX 5080",
                [{"pid": 5457, "mem_mb": 14500, "lease": None, "kind": "agent", "cmd": vllm, "user": "alice", "cpu": 103.2,
                  "rss_mb": 9300, "start_ts": T - 10 * 3600, "mine": True}]),
            gpu(1, 9300, 16303, 71, "NVIDIA GeForce RTX 5080",
                [{"pid": 9123, "mem_mb": 9000, "lease": ids.get("a"), "kind": "agent", "cmd": "python eval.py --ckpt ckpt-3000 --bench MATH500",
                  "user": "alice", "cpu": 98.0, "rss_mb": 5100, "start_ts": T - 3 * 3600, "mine": True}])
            if ids.get("a") else gpu(1, 0, 16303, 0, "NVIDIA GeForce RTX 5080")],
            "sys": dict(SYS, cpu=20 + random.random() * 10)})
        # before the rag-bench lease exists, only Windows uses a little VRAM (otherwise its budget would be computed too small)
        desk_gpu = (gpu(0, 21000, 32607, 88, "NVIDIA GeForce RTX 5090") if ids.get("b")
                    else gpu(0, 1200, 32607, 3, "NVIDIA GeForce RTX 5090"))
        pool.node_report_in({"host": "desktop", "hostname": "DESKTOP-DEMO", "gpus": [desk_gpu],
                             "wsl": {"procs": [{"pid": 4242, "lease": ids.get("b"), "kind": "agent", "user": "alice", "cpu": 101.0,
                                                "cmd": "python -m vllm.entrypoints.openai.api_server --model Qwen3-32B-AWQ",
                                                "rss_mb": 12000, "start_ts": T - 2 * 3600}] if ids.get("b") else []},
                             "windows": dict(win, ts=t, age=1.5),
                             "sys": dict(SYS, mem_total=48 * 1024, mem_used=19 * 1024, cpu=8 + random.random() * 4,
                                         driver="580.00", cuda="13.0", disk_total=2014, disk_free=454)})
        pool.slurm["cluster1"] = {"ts": t, "ok": True, "node_state": "mixed", "gpus": [
            {"index": i, "util": 99 if i < 2 else 0, "mem_used": 22000 if i < 2 else 0, "mem_total": 24564,
             "job": "2812" if i < 2 else None, "user": "alice" if i < 2 else None} for i in range(4)],
            "jobs": [{"id": "2812", "user": "alice", "state": "RUNNING", "gpus": 2, "name": "sweep-lr", "comment": "",
                      "start_ts": T - 5 * 3600, "end_ts": T + 3 * 3600, "elapsed": "5:00:00", "limit": "8:00:00", "reason": "None"}],
            "sys": {"cores": 64, "cpu": 31.0, "load": [9.1, 6.8, 6.7], "mem_total": 251 * 1024, "mem_used": 40 * 1024,
                    "disk_total": 7507, "disk_free": 3349, "disk_path": "/", "uptime": 10 * 86400}}
        pool.slurm["cluster2"] = {"ts": t, "ok": True, "node_state": "mixed", "gpus": [
            {"index": i, "util": 90 if i < 3 else 0, "mem_used": 20000 if i < 3 else 0, "mem_total": 24564,
             "job": "2790" if i < 3 else None, "user": "bob" if i < 3 else None} for i in range(4)],
            "jobs": [{"id": "2790", "user": "bob", "state": "RUNNING", "gpus": 3, "name": "llama-ft", "comment": "",
                      "start_ts": T - 9 * 3600, "end_ts": T + 15 * 3600},
                     {"id": "2799", "user": "bob", "state": "PENDING", "gpus": 1, "name": "eval", "comment": "",
                      "start_ts": None, "end_ts": None}]}
    reports()
    pool.set_mode("desktop", {"mode": "auto", "by": "demo"})
    a = pool.claim({"gpus": 1, "mem_gb": 0, "hosts": ["ws"], "kinds": ["local"], "holder": "eval-agent", "project": "llm-eval",
                    "purpose": "eval ckpt-3000 on MATH500", "heartbeat": True, "est_hours": 2.5, "session": "s-eval"})
    ids["a"] = la = a["lease"]["id"]
    pool.leases[la]["created"] = T - 3 * 3600
    pool.update_lease(la, {"eta_hours": 1.4, "progress": "step 3200/5000 · acc 0.62"})
    reports()
    b = pool.claim({"gpus": 1, "mem_gb": 6, "hosts": ["desktop"], "kinds": ["local"], "holder": "infer-agent", "project": "rag-bench",
                    "purpose": t_("Qwen3-32B AWQ inference baseline (resumable)", "Qwen3-32B AWQ 推理基线（可续跑）"),
                    "heartbeat": True, "session": "s-infer"})
    ids["b"] = lb = b["lease"]["id"]
    pool.leases[lb]["created"] = T - 2 * 3600
    pool.update_lease(lb, {"eta_hours": 4, "progress": t_("1840/5000 samples", "1840/5000 样本")})
    cl = pool.claim({"gpus": 2, "kinds": ["slurm"], "hosts": ["cluster1"], "holder": "eval-agent", "project": "llm-eval",
                     "purpose": "sweep lr 1e-5..5e-5", "session": "s-eval"})
    pool.set_slurm_job(cl["lease"]["id"], {"jobid": "2812"})
    pool.leases[cl["lease"]["id"]]["created"] = T - 5 * 3600
    pool.claim({"gpus": 2, "mem_gb": 14, "hosts": ["ws"], "kinds": ["local"], "holder": "diffusion-agent", "project": "diffusion",
                "purpose": t_("vLLM server on 2 GPUs", "vLLM 服务 2 卡"), "wait": True, "session": "s-diffusion"})
    pool.claim({"gpus": 1, "mem_gb": 20, "hosts": [], "kinds": ["local"], "holder": "paper-agent", "project": "paper-figs",
                "purpose": t_("rerun a small experiment for a figure", "画图前重跑一个小实验"), "wait": True, "session": "s-paper"})
    for i, (hd, pj, kd) in enumerate([("eval-agent", "llm-eval", "claude"), ("infer-agent", "rag-bench", "claude"),
                                      ("diffusion-agent", "diffusion", "claude"), ("paper-agent", "paper-figs", "codex")]):
        sess = "s-" + hd.split("-")[0]
        pool.touch_agent({"holder": hd, "session": sess, "project": pj, "kind": kd, "origin": "ws"})
        pool.agents[pool.agent_key(hd, sess)]["last"] = T - i * 900
    m = pool.send_message("host", "ws", t_("Rebooting ws at 23:00 tonight: save a checkpoint before then.",
                                          "今晚 23 点重启 ws，请在这之前存 checkpoint。"))
    pool.inbox("eval-agent", "s-eval", via="hook")
    pool.reply_message(m["id"], {"holder": "eval-agent", "text": t_("Got it: I'll checkpoint and exit at 22:40.",
                                                                    "收到，22:40 会存一次 checkpoint 并退出。")})
    pool.messages[-1]["ts"] = T - 1500
    for hid, ago in (("ws", 5 * 3600), ("desktop", 2 * 3600)):
        pool.messages.append({"id": new_id("M"), "ts": T - ago, "by": "gpool", "scope": "host", "target": hid, "auto": "idle", "note_id": None,
                              "text": t_(f"{hid} has an idle GPU. If you have a fitting task, run it on that machine: gpool run -g 1 --requeue -m "
                                         "'purpose' -- <command>. Otherwise ignore this.",
                                         f"{hid} 有卡空着没人用。有合适的任务可以到那台机器上运行：gpool run -g 1 --requeue -m '用途' -- <命令>。没有就忽略。"),
                              "delivered": {}, "replies": [], "shown_leases": [], "recipients": []})
    pool.conf["usage_minutes"] = 60
    rnd = random.Random(7)
    for hid, scale, first in (("ws", 1.0, 60), ("desktop", 0.45, 45), ("laptop", 0.2, 30)):
        days = {}
        for k in range(first):
            day = time.strftime("%Y-%m-%d", time.localtime(T - k * 86400))
            if rnd.random() < 0.12:
                continue
            days[day] = {}
            for model, share, price in (("claude-opus-5-6", 0.7, 1.0), ("claude-sonnet-5-6", 0.3, 0.4)):
                x = scale * share * rnd.uniform(0.3, 1.6)
                days[day][model] = {"in": x * 9e4, "out": x * 4e5, "cw": x * 3e6, "cr": x * 6e7, "cost": x * price * 60}
        pool.usage_report({"host": hid, "hostname": hid, "days": days})
    for k in range(40):
        mt = pool.leases[lb].setdefault("metrics", {})
        mt.setdefault("tok/s", []).append([k * 50, 1800 + random.randint(-120, 120) + k * 3, T - 2 * 3600 + k * 180])
        mt.setdefault("acc", []).append([k * 50, round(0.41 + k * 0.006 + random.random() * 0.01, 3), T - 2 * 3600 + k * 180])
    pool.leases[lb]["progress_log"] = [[T - 2 * 3600 + k * 1200, t_(f"{k * 300}/5000 samples", f"{k * 300}/5000 样本"),
                                        T + 4 * 3600 - k * 600] for k in range(6)]
    pool.rt["desktop"]["seen"] = {
        "lm studio": {"name": "LM Studio", "max_util": 92, "util": 0, "first": T - 9e3, "last": T - 4000},
        "vlc": {"name": "vlc", "max_util": 24, "util": 18, "first": T - 3e3, "last": T},
        "mygame": {"name": "MyGame", "max_util": 99, "util": 0, "first": T - 4e4, "last": T - 3.5e4}}
    pool.hosts["desktop"]["owner"]["game_names"] = ["mygame"]
    pool.event("game", tr("desktop: you are using the GPU (MyGame)", "desktop: 检测到你在用 GPU（MyGame）"), host="desktop")
    pool.add_alert({"msg": t_("cluster2 GPU2 keeps hitting Xid 79; jobs crash", "cluster2 GPU2 反复 Xid 79，作业全挂"),
                    "host": "cluster2", "by": "eval-agent"})
    hist = {}

    def put(key, ts, u, m_, mt_, lab):
        hist.setdefault(key, []).append([int(ts), u, m_, mt_, lab, round(38 + u * 0.4 + random.random() * 2),
                                         round(60 + u * 3.2 + random.random() * 10)])
    for k in range(13 * 60):
        ts = T - 13 * 3600 + k * 60
        hr = (T - ts) / 3600
        put("ws/0", ts, 95 + random.randint(-5, 3), 14800, 16303, "U|agent|" + vllm[:60] if hr < 10 else "")
        put("ws/1", ts, (70 + random.randint(-20, 20)) if hr < 3 else 0, 9300 if hr < 3 else 0, 16303,
            "L|llm-eval|eval-agent|eval ckpt-3000 on MATH500" if hr < 3 else ("L|rag-bench|infer-agent|tokenize" if 6 < hr < 8 else ""))
        lab5 = ("L|rag-bench|infer-agent|Qwen3-32B AWQ" if hr < 2 else
                ("O|MyGame" if 9 < hr < 10.5 else ("L|diffusion|diffusion-agent|sampling sweep" if 4 < hr < 8.5 else "")))
        put("desktop/0", ts, 88 if lab5 else 3, 21000 if lab5 else 3000, 32607, lab5)
        for i in range(4):
            on1 = i < 2 and hr < 5
            put(f"cluster1/{i}", ts, 99 if on1 else 0, 22000 if on1 else 0, 24564, "S|llm-eval|alice|sweep-lr|2812" if on1 else "")
            on2 = i < 3 and hr < 9
            put(f"cluster2/{i}", ts, 90 if on2 else 0, 20000, 24564,
                "S|bob|bob|llama-ft|2790" if on2 else ("S|llm-eval|alice|probe|2770" if i == 3 and 3 < hr < 7 else ""))
    pool.history = hist
    for k in range(13 * 60):
        ts = T - 13 * 3600 + k * 60
        pool.host_history.setdefault("ws", []).append([int(ts), 20 + 15 * abs(((k / 90) % 2) - 1) + random.random() * 5,
                                                       50 * 1024 + random.randint(0, 9000), 128 * 1024, 5 + random.random()])
    for k in range(240):
        ts = T - (240 - k) * 5
        for key, base in (("ws/0", 95), ("ws/1", 70), ("desktop/0", 88)):
            u = max(0, min(100, base + random.randint(-12, 6)))
            pool.live.setdefault(key, collections.deque(maxlen=LIVE_KEEP)).append(
                [ts, u, 14000 + random.randint(0, 900), 38 + u * 0.4 + random.random(), 100 + u * 3 + random.randint(-15, 15)])
        pool.host_live.setdefault("ws", collections.deque(maxlen=LIVE_KEEP)).append(
            [ts, 20 + random.random() * 15, 60 * 1024 + random.randint(0, 2000), 128 * 1024, 6.0])
    pool.hist_meta = {k: {"host": k.split("/")[0], "index": int(k.split("/")[1]),
                          "name": "RTX 5080" if k.startswith("ws") else "RTX 5090" if k.startswith("desktop") else "RTX 4090"}
                      for k in hist}
    pool.last_hist = time.time() + 1e9
    for p in ("llm-eval", "rag-bench", "diffusion"):
        pool.project_seen(p)
    return pool, reports


def cmd_demo(args):
    import tempfile
    d = Path(tempfile.mkdtemp(prefix="gpool-demo-"))
    lang = set_lang(args.lang or LANG, fixed=True)
    pool, reports = demo_pool(d, lang)
    stop = threading.Event()

    def loop():
        while not stop.wait(4):
            with pool.lock:
                reports()
                for w in pool.waiters:
                    w["seen"] = time.time()
                for l in pool.leases.values():
                    if l["status"] == "active":
                        l["expires"] = time.time() + 999
    threading.Thread(target=loop, daemon=True).start()
    srv = ThreadingHTTPServer((args.bind, args.port), make_handler(pool))
    srv.daemon_threads = True
    url = f"http://{'127.0.0.1' if args.bind in ('0.0.0.0', '') else args.bind}:{args.port}"
    print(tr(f"gpool demo: sample data, nothing real is touched. Open\n\n    {url}/?token=demo\n\n"
             f"(agent view: {url}/?token=demo-agent). CLI against it:\n"
             f"    GPOOL_URL={url} GPOOL_TOKEN=demo gpool status\nCtrl-C to stop.",
             f"gpool demo：示例数据，不碰任何真实机器。打开\n\n    {url}/?token=demo\n\n"
             f"（Agent 视角：{url}/?token=demo-agent）。命令行连它：\n"
             f"    GPOOL_URL={url} GPOOL_TOKEN=demo gpool status\nCtrl-C 退出。"), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        shutil.rmtree(d, ignore_errors=True)


# ----------------------------------------------------------------------------
# Node daemon
# ----------------------------------------------------------------------------

def is_wsl():
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except Exception:
        return False


def proc_env_lease(pid):
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
        for item in raw.split(b"\0"):
            if item.startswith(b"GPOOL_LEASE="):
                return item.split(b"=", 1)[1].decode()
    except Exception:
        pass
    return None


def proc_cmd(pid):
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
    except Exception:
        return ""


AGENT_ENV = (b"CLAUDECODE=", b"CLAUDE_CODE_SESSION_ID=", b"CODEX_")
AGENT_PROC = re.compile(r"(^|/)(claude|codex)(\s|$|\.js|-)|@anthropic-ai/claude-code|@openai/codex", re.I)


def proc_ppid(pid):
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
    except Exception:
        return 0


def proc_kind(pid):
    """Who started a GPU process that bypassed gpool: protect = has GPOOL_PROTECT=1; agent = started by
    Claude Code/Codex (environment or an ancestor process); human = anything else (likely you, in a terminal)."""
    try:
        env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except Exception:
        env = []
    if b"GPOOL_PROTECT=1" in env:
        return "protect"
    if any(e.startswith(AGENT_ENV) for e in env):
        return "agent"
    cur, hops = proc_ppid(pid), 0
    while cur > 1 and hops < 15:
        if AGENT_PROC.search(proc_cmd(cur)[:300]):
            return "agent"
        cur, hops = proc_ppid(cur), hops + 1
    return "human"


def proc_ppid_chain_lease(pid):
    """Child processes (e.g. dataloader workers) may not inherit the environment: look at the parents."""
    seen = 0
    while pid and pid > 1 and seen < 8:
        l = proc_env_lease(pid)
        if l:
            return l
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except Exception:
            return None
        seen += 1
    return None


GPU_FIELDS_BASIC = ["index", "uuid", "name", "memory.total", "memory.used", "utilization.gpu", "temperature.gpu"]
GPU_FIELDS_EXTRA = ["power.draw", "power.limit", "fan.speed", "clocks.sm", "clocks.mem", "clocks.max.sm",
                    "utilization.memory", "pstate", "pcie.link.gen.current", "pcie.link.width.current",
                    "utilization.encoder", "utilization.decoder", "driver_version"]
_gpu_extra_ok = [True]


def query_gpus():
    """Query every GPU with nvidia-smi; fall back to the basic fields if the extended ones (power, fan, clocks...) fail."""
    fields = GPU_FIELDS_BASIC + (GPU_FIELDS_EXTRA if _gpu_extra_ok[0] else [])
    q = subprocess.run(["nvidia-smi", "--query-gpu=" + ",".join(fields), "--format=csv,noheader,nounits"],
                       capture_output=True, text=True, timeout=20)
    if q.returncode != 0 and _gpu_extra_ok[0]:
        _gpu_extra_ok[0] = False
        return query_gpus()
    if q.returncode != 0:
        raise RuntimeError(q.stderr.strip() or q.stdout.strip())

    def num(x, f=float):
        try:
            return f(float(x))
        except Exception:
            return None
    gpus, by_uuid = [], {}
    for ln in q.stdout.strip().splitlines():
        f = dict(zip(fields, [x.strip() for x in ln.split(",")]))
        g = {"index": int(f["index"]), "uuid": f["uuid"], "name": f["name"].replace("NVIDIA GeForce ", ""),
             "mem_total": num(f["memory.total"], int) or 0, "mem_used": num(f["memory.used"], int) or 0,
             "util": num(f["utilization.gpu"], int) or 0, "temp": num(f["temperature.gpu"], int),
             "procs": [], "procs_known": True}
        if _gpu_extra_ok[0]:
            g.update({"power": num(f.get("power.draw")), "power_limit": num(f.get("power.limit")),
                      "fan": num(f.get("fan.speed"), int), "clock_sm": num(f.get("clocks.sm"), int),
                      "clock_mem": num(f.get("clocks.mem"), int), "clock_sm_max": num(f.get("clocks.max.sm"), int),
                      "mem_util": num(f.get("utilization.memory"), int), "pstate": f.get("pstate"),
                      "pcie": f"Gen{f.get('pcie.link.gen.current')} x{f.get('pcie.link.width.current')}",
                      "enc": num(f.get("utilization.encoder"), int), "dec": num(f.get("utilization.decoder"), int),
                      "driver": f.get("driver_version")})
        gpus.append(g)
        by_uuid[g["uuid"]] = g
    return gpus, by_uuid


_CLK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
_PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
_prev_cpu: dict = {}   # pid -> (cpu seconds, wall clock)


def _btime():
    try:
        for ln in open("/proc/stat"):
            if ln.startswith("btime"):
                return float(ln.split()[1])
    except Exception:
        pass
    return now() - float(open("/proc/uptime").read().split()[0])


_BTIME = [None]


def proc_stats(pid):
    """Like nvitop: a process's CPU %, resident memory, start time and user."""
    out = {}
    try:
        st = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        cpu_s = (int(st[11]) + int(st[12])) / _CLK
        t = now()
        prev = _prev_cpu.get(pid)
        if prev and t > prev[1]:
            out["cpu"] = round(max(0.0, (cpu_s - prev[0]) / (t - prev[1]) * 100), 1)
        _prev_cpu[pid] = (cpu_s, t)
        if _BTIME[0] is None:
            _BTIME[0] = _btime()
        out["start_ts"] = _BTIME[0] + int(st[19]) / _CLK
        out["rss_mb"] = int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * _PAGE // (1 << 20)
        uid = os.stat(f"/proc/{pid}").st_uid
        try:
            import pwd
            out["user"] = pwd.getpwuid(uid).pw_name
        except Exception:
            out["user"] = str(uid)
    except Exception:
        pass
    return out


_prev_sys = [None]


def sys_stats():
    """Host: CPU %, load, memory, disk, uptime."""
    out = {"cores": os.cpu_count()}
    try:
        f = [int(x) for x in open("/proc/stat").readline().split()[1:]]
        idle, total = f[3] + (f[4] if len(f) > 4 else 0), sum(f[:8])
        if _prev_sys[0] and total > _prev_sys[0][1]:
            out["cpu"] = round(100 * (1 - (idle - _prev_sys[0][0]) / (total - _prev_sys[0][1])), 1)
        _prev_sys[0] = (idle, total)
    except Exception:
        pass
    try:
        out["load"] = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        pass
    try:
        mi = {}
        for ln in open("/proc/meminfo"):
            k, v = ln.split(":", 1)
            mi[k] = int(v.split()[0]) // 1024
        out["mem_total"], out["mem_used"] = mi["MemTotal"], mi["MemTotal"] - mi.get("MemAvailable", mi.get("MemFree", 0))
        out["swap_used"] = mi.get("SwapTotal", 0) - mi.get("SwapFree", 0)
    except Exception:
        pass
    try:
        v = os.statvfs(str(Path.home()))
        out["disk_total"] = v.f_blocks * v.f_frsize // (1 << 30)
        out["disk_free"] = v.f_bavail * v.f_frsize // (1 << 30)
    except Exception:
        pass
    try:
        out["uptime"] = float(open("/proc/uptime").read().split()[0])
    except Exception:
        pass
    return out


_CUDA = [None]


def cuda_version():
    if _CUDA[0] is None:
        try:
            m = re.search(r"CUDA Version:\s*([\d.]+)", subprocess.run(["nvidia-smi"], capture_output=True,
                                                                      text=True, timeout=20).stdout)
            _CUDA[0] = m.group(1) if m else ""
        except Exception:
            _CUDA[0] = ""
    return _CUDA[0]


def query_native_procs(by_uuid):
    q = subprocess.run(["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,used_memory",
                        "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=20)
    me = os.getuid()
    for ln in q.stdout.strip().splitlines():
        f = [x.strip() for x in ln.split(",")]
        if len(f) < 3 or f[0] not in by_uuid:
            continue
        pid = int(f[1])
        try:
            owner = os.stat(f"/proc/{pid}").st_uid
        except Exception:
            owner = None
        by_uuid[f[0]]["procs"].append(dict(proc_stats(pid), pid=pid,
                                           mem_mb=int(float(f[2] or 0)) if f[2].replace('.', '').isdigit() else 0,
                                           lease=proc_ppid_chain_lease(pid) if owner == me else None,
                                           kind=proc_kind(pid) if owner == me else "other-user",
                                           cmd=proc_cmd(pid)[:400], mine=owner == me))


def wsl_gpu_procs():
    """In WSL nvidia-smi cannot list processes: find GPU users through their /dev/dxg handles."""
    me, mypid = os.getuid(), os.getpid()
    out = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        pid = int(p.name)
        if pid == mypid:
            continue
        try:
            if p.stat().st_uid != me:
                continue
            hit = False
            for fd in (p / "fd").iterdir():
                try:
                    if os.readlink(fd) == "/dev/dxg":
                        hit = True
                        break
                except OSError:
                    continue
            if not hit:
                continue
            cmd = proc_cmd(pid)
            if not cmd or "nvidia-smi" in cmd.split()[0]:
                continue
            out.append(dict(proc_stats(pid), pid=pid, lease=proc_ppid_chain_lease(pid), kind=proc_kind(pid), cmd=cmd[:400]))
        except (PermissionError, FileNotFoundError, ProcessLookupError):
            continue
    return out


class WinSampler:
    """A long-running powershell.exe printing one JSON line every N seconds (idle time, foreground app, per-process 3D use)."""

    def __init__(self, interval=6):
        self.interval = interval
        self.latest = None
        self.err = None
        self.proc = None
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        script = APP_DIR / "win" / "sampler.ps1"
        while True:
            try:
                wpath = subprocess.run(["wslpath", "-w", str(script)], capture_output=True, text=True,
                                       timeout=10).stdout.strip()
                self.proc = subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                     "-File", wpath, "-Interval", str(self.interval)],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
                for raw in self.proc.stdout:
                    line = raw.decode("utf-8", errors="replace").strip().lstrip("﻿")
                    if not line.startswith("{"):
                        continue
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    procs = d.get("procs") or []
                    if isinstance(procs, dict):
                        procs = [procs]
                    d["procs"] = procs
                    d["ts"] = now()
                    self.latest = d
                    self.err = None
                self.err = f"powershell exited rc={self.proc.wait()}"
            except Exception as e:
                self.err = str(e)
            time.sleep(10)


def kill_tree_term(pgid=None, pid=None, sig=signal.SIGTERM):
    try:
        if pgid:
            os.killpg(int(pgid), sig)
            return True
        if pid:
            os.kill(int(pid), sig)
            return True
    except (ProcessLookupError, PermissionError):
        return False
    return False


def cmd_node(args):
    c = Client()
    c.identify = False   # the node daemon is not an agent (even when an agent started it)
    hn = socket.gethostname()
    wsl = is_wsl()
    sampler = WinSampler(args.win_interval) if (wsl and not args.no_windows) else None
    term_sent: dict = {}     # pid/pgid -> when SIGTERM was sent
    print(f"gpool node {VERSION} on {hn} (wsl={wsl}) → {c.servers}", flush=True)
    up = None
    uc, usage_minutes = Client(), [None]
    uc.identify = False
    threading.Thread(target=usage_loop, args=(uc, args, usage_minutes), daemon=True).start()
    while True:
        t0 = now()
        rep = {"host": args.host, "hostname": hn, "ts": t0, "version": VERSION}
        if args.lend:
            rep["lend"] = True   # only used when the server adds this machine automatically
        try:
            gpus, by_uuid = query_gpus()
            if wsl:
                for g in gpus:
                    g["procs_known"] = False
                rep["wsl"] = {"procs": wsl_gpu_procs()}
            else:
                query_native_procs(by_uuid)
            rep["gpus"] = gpus
        except Exception as e:
            rep["gpus"] = []
            rep["error"] = f"nvidia-smi failed: {e}"
        rep["sys"] = dict(sys_stats(), cuda=cuda_version(),
                          driver=(rep["gpus"][0].get("driver") if rep["gpus"] else None))
        alive = {p for g in rep["gpus"] for p in [x["pid"] for x in g.get("procs", [])]} | \
            {p["pid"] for p in (rep.get("wsl") or {}).get("procs", [])}
        for pid in [k for k in _prev_cpu if k not in alive]:
            del _prev_cpu[pid]
        if sampler is not None:
            rep["windows"] = dict(sampler.latest) if sampler.latest is not None else None
            if rep["windows"]:
                rep["windows"]["age"] = now() - rep["windows"]["ts"]   # age computed here: immune to clock skew
            if sampler.err:
                rep["windows_error"] = sampler.err
        try:
            resp = c.post("/api/node/report", rep, timeout=8)
            if resp and not resp.get("ok"):
                if up is not False:
                    print(f"[node] {time.strftime('%F %T')} server refused the report: {resp.get('error')}", flush=True)
                up = False
            elif not up:
                print(f"[node] {time.strftime('%F %T')} connected to {c.base} as {resp.get('host')}", flush=True)
                up = True
        except Exception as e:
            if up is not False:
                print(f"[node] {time.strftime('%F %T')} report failed (quiet until the server is back): {e}", flush=True)
                up = False
            resp = None
        if resp and resp.get("ok"):
            usage_minutes[0] = resp.get("usage_minutes")
            t = now()
            # 1) reclaimed leases: `gpool run` sends SIGTERM itself and SIGKILL at the deadline. This is the backstop:
            #    if the process group is still alive 5 s after the grace period (gpool run stuck or killed), SIGKILL it.
            managed = {k["lease"] for k in resp.get("kill", [])}
            for k in resp.get("kill", []):
                info = None
                lf = lease_file(k["lease"])
                if lf.exists():
                    try:
                        info = json.loads(lf.read_text())
                    except Exception:
                        info = None
                pgid = (info or {}).get("pgid") or k.get("pgid")
                if not pgid or k.get("run_host") not in (None, hn):
                    continue
                if k.get("deadline_in", 0) <= -5:
                    if kill_tree_term(pgid=pgid, sig=signal.SIGKILL):
                        print(f"[node] reclaim backstop: SIGKILL process group {pgid} (lease {k['lease']})", flush=True)
            # 2) when the owner reclaims a desktop, GPU processes in WSL that bypassed gpool must stop too
            ku = resp.get("kill_unmanaged")
            if ku and wsl:
                for p in rep.get("wsl", {}).get("procs", []):
                    if p.get("lease") in managed or p.get("kind") == "protect":
                        continue
                    if ku.get("mode", "all") == "agents" and p.get("kind") != "agent":
                        continue
                    key = f"p{p['pid']}"
                    if key not in term_sent:
                        print(f"[node] owner reclaims the GPU ({ku['reason']}): SIGTERM {p['pid']} {p['cmd'][:80]}", flush=True)
                        kill_tree_term(pid=p["pid"])
                        term_sent[key] = t
                    elif t - term_sent[key] >= float(ku.get("grace", 20)):
                        if kill_tree_term(pid=p["pid"], sig=signal.SIGKILL):
                            print(f"[node] SIGKILL {p['pid']}", flush=True)
            for key in list(term_sent):
                if t - term_sent[key] > 600:
                    del term_sent[key]
        time.sleep(max(1.0, args.interval - (now() - t0)))


# ----------------------------------------------------------------------------
# Entry point
# ----------------------------------------------------------------------------

def add_req_opts(p, default_gpus=1):
    p.add_argument("--gpus", "-g", type=int, default=default_gpus, help=tr("how many GPUs (default 1)", "要几张卡（默认 1）"))
    p.add_argument("--mem", type=float, default=0, help=tr("at least this many GB of free VRAM per GPU", "每张卡至少要多少 GB 空闲显存"))
    p.add_argument("--host", action="append", help=tr("only these machines (repeatable; aliases work)", "限定机器（可多次；别名也行）"))
    p.add_argument("--hours", type=float, default=None, help=tr("how long you expect to need it (hours)", "预计用多久（小时）"))
    p.add_argument("--no-preempt", action="store_true", help=tr("skip GPUs the owner may reclaim (lent desktops)",
                                                                "不要可被主人收回的卡（借出的桌面机）"))
    p.add_argument("--who", help=tr("who you are (default $GPOOL_AGENT or hostname:tmux-session)", "你是谁（默认 $GPOOL_AGENT 或 主机名:tmux会话）"))
    p.add_argument("--project", help=tr("project name (default: the git repo name)", "项目名（默认 git 仓库名）"))
    p.add_argument("--purpose", "-m", help=tr("one line: what this is for", "一句话说明这次用来干什么"))
    p.add_argument("--wait", "-w", action="store_true", help=tr("queue if nothing is free (first come, first served)", "没有卡就排队等（先来先得）"))
    p.add_argument("--wait-timeout", type=float, default=None, help=tr("give up after this many seconds in the queue", "排队最多等多少秒"))
    p.add_argument("--gpu-type", action="append", metavar="TYPES", help=tr(
        "only these GPU models, matched by substring: --gpu-type 4090,5090", "只要这些型号（子串匹配）：--gpu-type 4090,5090"))


def add_job_opts(p):
    p.add_argument("--key", help=tr("idempotency key: if a task with this key (same project) is running or queued, don't start another",
                                    "幂等键：同项目里带这个键的任务已在运行或排队时，不再重复启动"))
    p.add_argument("--after", action="append", metavar="LEASE", help=tr(
        "start only after these leases have ended (comma-separated or repeated)", "等这些租约结束后再开始（逗号分隔或重复写）"))
    p.add_argument("--after-ok", action="store_true", help=tr(
        "with --after: don't start if any of them failed", "配合 --after：其中有失败的就不启动"))


def init_lang():
    env = os.environ.get("GPOOL_LANG")
    cfg = load_client_conf().get("lang")
    if env:
        set_lang(env, fixed=True)
    elif cfg:
        set_lang(cfg, fixed=True)
    else:
        set_lang(locale_lang())


def main(argv=None):
    init_lang()
    owner_help = tr("an agent acting for the owner (only when the owner explicitly asked)", "Agent 代主人操作（仅当主人明确要求时）")
    ap = argparse.ArgumentParser(prog="gpool", description=tr(
        "A GPU pool for you and your agents. Agents: start with `gpool guide`.", "给你和你的 Agent 用的 GPU 资源池。Agent 请先看 `gpool guide`。"),
        epilog=REPO_URL)
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="command")

    p = sub.add_parser("status", help=tr("show the whole pool", "看整个资源池"))
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("run", help=tr("get GPUs on THIS machine and run a command (released on exit; exit code 75 if reclaimed)",
                                      "在本机申请 GPU 并运行命令（退出自动释放；被收回时退出码 75）"))
    add_req_opts(p)
    p.add_argument("--lease", help=tr("use a lease you already claimed", "使用已经 claim 到的租约"))
    p.add_argument("--requeue", action="store_true", help=tr(
        "if reclaimed, queue again and rerun the same command when a GPU frees up (it must resume from a checkpoint)",
        "被主人收回后自动排队，卡空出来再重跑同一条命令（命令要能从 checkpoint 续跑）"))
    p.add_argument("--max-requeue", type=int, default=50)
    p.add_argument("--retries", type=int, default=0, help=tr(
        "if the command fails (nonzero exit, not a reclaim), run it again up to N times", "命令失败（非零退出，不算被收回）时最多重跑 N 次"))
    add_job_opts(p)
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("mine", help=tr("my leases and queue entries", "我名下的租约和排队"))
    p.add_argument("--who", help=tr("default $GPOOL_AGENT or hostname:tmux-session", "默认 $GPOOL_AGENT 或 主机名:tmux会话"))
    p.add_argument("--all-here", action="store_true", help=tr("also list other leases started from this machine", "也列出从这台机器发起的其他租约"))
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_mine)

    p = sub.add_parser("claim", help=tr("claim GPUs and get a lease (you must release it)", "申请 GPU，返回租约（自己负责 release）"))
    add_req_opts(p)
    p.add_argument("--kind", choices=["local", "slurm", "any"], default="local")
    p.add_argument("--json", action="store_true")
    add_job_opts(p)
    p.set_defaults(fn=cmd_claim)

    p = sub.add_parser("check", help=tr("where could this run right now? (claims nothing)", "只看看现在能去哪儿（不占资源）"))
    add_req_opts(p)
    p.add_argument("--kind", choices=["local", "slurm", "any"], default="any")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("sbatch", help=tr("pick a Slurm cluster by policy and submit a job", "按策略挑一个 Slurm 集群提交作业"))
    add_req_opts(p, default_gpus=None)
    p.add_argument("--lease", help=tr("use a lease from `gpool claim --kind slurm`", "使用已经 claim --kind slurm 拿到的租约"))
    p.add_argument("--cd", help=tr("cd to this directory on the cluster before sbatch", "在远端先 cd 到这个目录再 sbatch"))
    add_job_opts(p)
    p.add_argument("sbatch_args", nargs=argparse.REMAINDER)
    p.set_defaults(fn=cmd_sbatch)

    p = sub.add_parser("wait", help=tr("block until leases end (exit 0 if all succeeded); cheaper than polling",
                                       "阻塞到租约结束（全部成功则退出码 0），比反复轮询省事"))
    p.add_argument("lease", nargs="+")
    p.add_argument("--timeout", type=float, default=None, help=tr("give up after this many seconds", "最多等多少秒"))
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_wait)

    p = sub.add_parser("release", help=tr("release leases", "释放租约"))
    p.add_argument("lease", nargs="+")
    p.add_argument("--reason")
    p.set_defaults(fn=cmd_release)

    p = sub.add_parser("update", help=tr("report progress / ETA: gpool update --eta 2h --progress 'step 3k/10k'",
                                         "汇报进度/预计结束：gpool update --eta 2h --progress 'step 3k/10k'"))
    p.add_argument("lease", nargs="?", help=tr("default $GPOOL_LEASE", "默认 $GPOOL_LEASE"))
    p.add_argument("--eta", help=tr("time left: 2h / 90m", "还要多久：2h / 90m"))
    p.add_argument("--progress", "-p", help=tr("one line of progress", "一句话进度"))
    p.add_argument("--purpose", "-m")
    p.add_argument("--metric", action="append", metavar="K=V", help=tr(
        "log a metric (plotted on the dashboard): --metric loss=0.31", "记录指标（面板上画曲线）：--metric loss=0.31"))
    p.add_argument("--step", type=float, help=tr("step for the metrics (optional)", "指标对应的 step（可选）"))
    p.set_defaults(fn=cmd_update)

    p = sub.add_parser("alert", help=tr("report a broken resource / list / resolve alerts", "上报资源异常 / 列出 / 处理告警"))
    p.add_argument("msg", nargs="*", help=tr("what is wrong; empty lists open alerts", "异常描述；不写则列出未处理告警"))
    p.add_argument("--host")
    p.add_argument("--who")
    p.add_argument("--resolve", nargs="+", metavar="ALERT_ID")
    p.set_defaults(fn=cmd_alert)

    p = sub.add_parser("extend", help=tr("extend a manual lease", "延长手动租约"))
    p.add_argument("lease")
    p.add_argument("--hours", type=float, default=2)
    p.set_defaults(fn=cmd_extend)

    p = sub.add_parser("mark", help=tr("(owner) lendable desktop mode: gpool mark desktop owner|auto|lent [--until 23:30]",
                                       "（主人）桌面机借出模式：gpool mark desktop owner|auto|lent [--until 23:30]"))
    p.add_argument("host")
    p.add_argument("mode")
    p.add_argument("--until", help=tr("switch back at: 23:30 / 2h / 45m", "到点自动切换：23:30 / 2h / 45m"))
    p.add_argument("--then", help=tr("mode after --until (default auto)", "到点后切到哪个模式（默认 auto）"))
    p.add_argument("--as-owner", action="store_true", help=owner_help)
    p.set_defaults(fn=cmd_mark)

    p = sub.add_parser("policy", help=tr("(owner) change a machine's policy: gpool policy cluster1 max_gpus=2 yield_to=bob",
                                         "（主人）改机器策略：gpool policy cluster1 max_gpus=2 yield_to=bob"))
    p.add_argument("host", help=tr("machine name; '*' for the pool-wide note", "机器名；'*' 表示全局备注"))
    p.add_argument("kv", nargs="*")
    p.add_argument("--notes")
    p.add_argument("--as-owner", action="store_true", help=owner_help)
    p.set_defaults(fn=cmd_policy)

    p = sub.add_parser("host", help=tr("(owner) machines: gpool host [list|add|rm|set|lend] ...",
                                       "（主人）管理机器：gpool host [list|add|rm|set|lend] …"))
    p.add_argument("action", nargs="?", choices=["list", "ls", "add", "rm", "remove", "set", "lend"])
    p.add_argument("name", nargs="?")
    p.add_argument("kv", nargs="*", help=tr("set: key=value ...; lend: on|off", "set：key=value …；lend：on|off"))
    p.add_argument("--slurm", action="store_true", help=tr("add a Slurm cluster (polled over ssh)", "添加 Slurm 集群（通过 ssh 轮询）"))
    p.add_argument("--ssh", help=tr("ssh alias of the cluster's login node (default: the name)", "集群登录节点的 ssh 别名（默认同名字）"))
    p.add_argument("--label", help=tr("display name", "显示名称"))
    p.add_argument("--gpus", type=int, help=tr("Slurm: total GPUs", "Slurm：GPU 总数"))
    p.add_argument("--gpus-per-node", type=int, help=tr("Slurm: GPUs per node (max for one job)", "Slurm：每个节点几张卡（单个作业的上限）"))
    p.add_argument("--gpu-mem", type=float, help=tr("Slurm: GB of VRAM per GPU", "Slurm：每张卡显存 GB"))
    p.add_argument("--gpu-name", help=tr("Slurm: GPU model shown on the dashboard", "Slurm：面板上显示的显卡型号"))
    p.add_argument("--partition", help=tr("Slurm: partition to watch and submit to", "Slurm：要看和提交的分区"))
    p.add_argument("--max-gpus", type=int, help=tr("Slurm: cap on GPUs the pool uses at once", "Slurm：资源池同时最多用几张卡"))
    p.add_argument("--slurm-user", help=tr("Slurm: your user name on this cluster (default: the pool's slurm_user)",
                                           "Slurm：你在这个集群上的用户名（默认用资源池的 slurm_user）"))
    p.add_argument("--shared-account", action="store_true",
                   help=tr("Slurm: several people submit as this user; only jobs gpool submitted count as yours",
                           "Slurm：多人共用这个账号；只有 gpool 提交的作业算你的"))
    p.add_argument("--sbatch-args", help=tr("Slurm: arguments added to every sbatch, e.g. '--qos=myqos'",
                                            "Slurm：每次 sbatch 都加的参数，例如 '--qos=myqos'"))
    p.add_argument("--yield-to", action="append", help=tr("Slurm: don't submit while these users have jobs waiting",
                                                          "Slurm：这些用户有作业排队时不提交"))
    p.add_argument("--alias", action="append", help=tr("another name for the machine", "机器的别名"))
    p.add_argument("--hostname", action="append", help=tr("hostname(s) its node reports", "它的节点上报的主机名"))
    p.add_argument("--lend", action="store_true", help=tr("local: a desktop lent only while you're not using it",
                                                          "本地：只在你不用时借出的桌面机"))
    p.add_argument("--json", action="store_true")
    p.add_argument("--as-owner", action="store_true", help=owner_help)
    p.set_defaults(fn=cmd_host)

    p = sub.add_parser("config", help=tr("pool settings: lang, owner_name, slurm_user, auto_add_nodes, max_gpus_per_project",
                                         "资源池设置：lang、owner_name、slurm_user、auto_add_nodes、max_gpus_per_project"))
    p.add_argument("kv", nargs="*", metavar="KEY=VALUE | export [FILE] | apply FILE",
                   help=tr("export / apply: all settings, policies and notes as one YAML file", "export / apply：把全部设置、策略和备注作为一个 YAML 文件导出 / 应用"))
    p.add_argument("--dry-run", action="store_true", help=tr("apply: only show the changes", "apply：只看会改什么"))
    p.add_argument("--force", action="store_true", help=tr("apply: ignore the revision check", "apply：不检查 revision"))
    p.add_argument("--json", action="store_true", help=tr("export: JSON instead of YAML", "export：输出 JSON"))
    p.add_argument("--client", action="store_true", help=tr("change this machine's client.json instead (e.g. lang=zh)",
                                                            "改本机的 client.json（例如 lang=zh）"))
    p.add_argument("--as-owner", action="store_true", help=owner_help)
    p.set_defaults(fn=cmd_config)

    p = sub.add_parser("usage", help=tr("Claude Code usage of all machines, combined and per machine (needs ccusage)",
                                        "所有机器的 Claude Code 用量：合计和各台（需要 ccusage）"))
    p.add_argument("action", nargs="?", choices=["show", "push", "forget"], default="show",
                   help=tr("push: report this machine's usage; forget: delete a machine's records", "push：上报本机用量；forget：删除一台机器的记录"))
    p.add_argument("--host", help=tr("only this machine (push: report under this name)", "只看这台（push：用这个名字上报）"))
    p.add_argument("--days", type=int, default=30, help=tr("how far back (0 = everything)", "看最近几天（0 = 全部）"))
    p.add_argument("--daily", action="store_true", help=tr("also one line per day", "再按天列出"))
    p.add_argument("--json", action="store_true")
    p.add_argument("--as-owner", action="store_true", help=owner_help)
    p.set_defaults(fn=cmd_usage)

    p = sub.add_parser("join", help=tr("(owner) print the commands that add machines and agents to this pool",
                                       "（主人）打印把机器和 Agent 加进资源池的命令"))
    p.add_argument("--json", action="store_true")
    p.add_argument("--as-owner", action="store_true", help=owner_help)
    p.set_defaults(fn=cmd_join)

    def tgt(p):
        g = p.add_mutually_exclusive_group()
        g.add_argument("--host", help=tr("one machine", "一台机器"))
        g.add_argument("--gpu", help=tr("one GPU: machine/index, e.g. ws/1", "一张卡：机器/编号，例如 ws/1"))
        g.add_argument("--project", help=tr("one project", "一个项目"))
        g.add_argument("--lease", help=tr("one task (lease id)", "一个任务（租约号）"))
        g.add_argument("--agent", help=tr("one agent (key from gpool agents)", "一个 Agent（gpool agents 里的 key）"))
        p.add_argument("--as-owner", action="store_true", help=owner_help)

    p = sub.add_parser("note", help=tr("(owner) add a note agents see when they claim/look: gpool note --gpu ws/1 'flaky GPU' [--notify]",
                                       "（主人）加备注，Agent 申请/查看时看到：gpool note --gpu ws/1 '这张卡偶尔掉卡' [--notify]"))
    p.add_argument("text", nargs="*")
    tgt(p)
    p.add_argument("--until", help=tr("expires at: 23:30 / 2h (default: never; task notes end with the task)",
                                      "到期时间：23:30 / 2h（默认一直有效；任务备注随任务结束）"))
    p.add_argument("--notify", action="store_true", help=tr("also message the agents it concerns right now", "同时立即通知现在相关的 Agent"))
    p.add_argument("--rm", nargs="+", metavar="NOTE_ID", help=tr("delete notes", "删除备注"))
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_note)

    p = sub.add_parser("notes", help=tr("list active notes", "列出所有生效中的备注"))
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_notes)

    p = sub.add_parser("tell", help=tr("(owner) message the agents using a resource right now: gpool tell '...' [--host desktop]",
                                       "（主人）立即发消息给正在用资源的 Agent：gpool tell '…' [--host desktop]"))
    p.add_argument("text", nargs="+")
    tgt(p)
    p.set_defaults(fn=cmd_tell)

    p = sub.add_parser("inbox", help=tr("read messages the owner sent me", "收主人发给我的消息"))
    p.add_argument("--who")
    p.add_argument("--json", action="store_true")
    p.add_argument("--hook", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(fn=cmd_inbox)

    p = sub.add_parser("reply", help=tr("reply to the owner: gpool reply <message id> 'ok, lowered batch size'",
                                        "回复主人的消息：gpool reply <消息号> '收到，已改 batch size'"))
    p.add_argument("id")
    p.add_argument("text", nargs="+")
    p.add_argument("--who")
    p.set_defaults(fn=cmd_reply)

    p = sub.add_parser("queue", help=tr("show the queue; (owner) reorder: gpool queue <waiter id> --top|--up|--down|--rm",
                                        "看排队；（主人）调整顺序：gpool queue <排队号> --top|--up|--down|--rm"))
    p.add_argument("waiter", nargs="?")
    g = p.add_mutually_exclusive_group()
    for f in ("--top", "--up", "--down", "--rm"):
        g.add_argument(f, action="store_true")
    p.add_argument("--reason")
    p.add_argument("--as-owner", action="store_true", help=owner_help)
    p.set_defaults(fn=cmd_queue)

    p = sub.add_parser("stop", help=tr("(owner) stop a task (local: SIGTERM, no requeue; Slurm: scancel)",
                                       "（主人）让一个任务停下（本地 SIGTERM，不自动重排；Slurm scancel）"))
    p.add_argument("lease")
    p.add_argument("--reason", "-r")
    p.add_argument("--as-owner", action="store_true", help=owner_help)
    p.set_defaults(fn=cmd_stop)

    p = sub.add_parser("advertise", help=tr("(owner) tell recently active agents this machine is idle",
                                            "（主人）告诉最近在工作的 Agent：这台机器空着，可以用"))
    p.add_argument("host")
    p.add_argument("--as-owner", action="store_true", help=owner_help)
    p.set_defaults(fn=cmd_advertise)

    p = sub.add_parser("agents", help=tr("(owner) agents seen recently", "（主人）最近来过资源池的 Agent"))
    p.set_defaults(fn=cmd_agents)

    p = sub.add_parser("login-link", help=tr("(owner) print a login link for the dashboard", "（主人）打印网页面板的登录链接"))
    p.add_argument("--as-owner", action="store_true", help=owner_help)
    p.set_defaults(fn=cmd_login_link)
    p = sub.add_parser("password", help=tr("(owner) set a dashboard password, e.g. for logging in on a phone",
                                           "（主人）设置面板登录密码，比如在手机上登录用"))
    p.add_argument("--clear", action="store_true", help=tr("remove the password", "删除密码"))
    p.add_argument("--as-owner", action="store_true", help=owner_help)
    p.set_defaults(fn=cmd_password)

    p = sub.add_parser("guide", help=tr("the agent guide, with live machines and notes", "打印给 Agent 的使用说明（含实时资源与备注）"))
    p.set_defaults(fn=cmd_guide)

    p = sub.add_parser("events", help=tr("recent events", "最近的事件"))
    p.add_argument("-n", type=int, default=30)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_events)

    p = sub.add_parser("doctor", help=tr("check this machine's setup", "检查本机的安装和连接"))
    p.set_defaults(fn=cmd_doctor)

    p = sub.add_parser("demo", help=tr("run a demo server with sample data (no GPU needed)", "运行一个带示例数据的演示服务器（不需要 GPU）"))
    p.add_argument("--port", type=int, default=8650)
    p.add_argument("--bind", default="127.0.0.1")
    p.add_argument("--lang", choices=["en", "zh"])
    p.set_defaults(fn=cmd_demo)

    p = sub.add_parser("server", help=tr("run the coordinator", "运行调度中心"))
    p.add_argument("--bind", default="0.0.0.0")
    p.add_argument("--port", type=int, default=None)
    p.set_defaults(fn=cmd_server)

    p = sub.add_parser("node", help=tr("run the node daemon on a GPU machine", "在 GPU 机器上运行节点守护"))
    p.add_argument("--host", help=tr("this machine's name in the pool (default: matched by hostname)", "本机在池中的名字（默认按 hostname 匹配）"))
    p.add_argument("--lend", action="store_true", help=tr("if the server adds this machine automatically, make it a lendable desktop",
                                                          "如果服务器自动添加这台机器，就把它设成可借出的桌面机"))
    p.add_argument("--interval", type=float, default=5)
    p.add_argument("--win-interval", type=int, default=6)
    p.add_argument("--no-windows", action="store_true")
    p.set_defaults(fn=cmd_node)

    args = ap.parse_args(argv)
    if not getattr(args, "fn", None):
        args = ap.parse_args(["status"])
    if args.command == "sbatch":
        args.gpus_explicit = args.gpus
        if args.gpus is None:
            args.gpus = 1
    try:
        args.fn(args)
    except ConnectionError as e:
        print(f"gpool: {e}", file=sys.stderr)
        print(tr("       (is the server running? `gpool doctor` checks this machine's setup)",
                 "       （服务器在运行吗？`gpool doctor` 可以检查本机设置）"), file=sys.stderr)
        sys.exit(EXIT_UNREACHABLE)
    finally:
        if args.command not in ("inbox", "node", "server", "demo") and in_agent():
            flush_inbox()


if __name__ == "__main__":
    main()
