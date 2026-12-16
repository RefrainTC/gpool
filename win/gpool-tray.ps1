# gpool tray: a taskbar icon showing whether this PC's GPU is lent (green = lent/lendable, gray = you're using it,
# yellow = not lending right now, orange = reclaiming, red = server unreachable). Right-click to switch modes;
# a balloon when the GPU is reclaimed; restarts the WSL node if it dies. Started at logon by gpool-tray.vbs; single instance.
# Strings are English or Chinese depending on "lang" in config.json.
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$created = $false
$mutex = New-Object System.Threading.Mutex($true, 'Local\gpool-tray', [ref]$created)
if (-not $created) { exit 0 }

$dir = $PSScriptRoot
$cfg = Get-Content -Raw -Encoding UTF8 (Join-Path $dir 'config.json') | ConvertFrom-Json
$setPath = Join-Path $dir 'tray-settings.json'
$set = @{ notify_new = $false }
if (Test-Path $setPath) { try { $j = Get-Content -Raw $setPath | ConvertFrom-Json; $set.notify_new = [bool]$j.notify_new } catch {} }
$servers = @($cfg.servers)
$script:good = $null
$zh = ($cfg.lang -eq 'zh')
function T([string]$en, [string]$cn) { if ($zh) { return $cn } return $en }
$G = if ($cfg.label) { $cfg.label } else { $cfg.host }   # what the GPU is called in menus, e.g. "RTX 5090"
$P = T 'GPU pool' 'GPU 资源池'
$names = @{ owner = (T 'in use by me' '我在用'); auto = (T 'auto' '自动'); lent = (T 'lent out' '借出') }

function Api($method, $path, $body) {
  $order = @()
  if ($script:good) { $order += $script:good }
  $order += ($servers | Where-Object { $_ -ne $script:good })
  foreach ($u in $order) {
    try {
      $p = @{ Uri = "$u$path"; Method = $method; Headers = @{ 'X-Gpool-Token' = $cfg.token }; TimeoutSec = 4 }
      if ($body) { $p.ContentType = 'application/json; charset=utf-8'; $p.Body = [Text.Encoding]::UTF8.GetBytes(($body | ConvertTo-Json -Compress)) }
      $r = Invoke-RestMethod @p
      $script:good = $u
      return $r
    } catch {}
  }
  return $null
}

function New-StateIcon([string]$hex) {
  $bmp = New-Object System.Drawing.Bitmap 32, 32
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
  $path = New-Object System.Drawing.Drawing2D.GraphicsPath
  $r = 7; $x = 1; $y = 5; $w = 30; $h = 22
  $path.AddArc($x, $y, $r * 2, $r * 2, 180, 90); $path.AddArc($x + $w - $r * 2, $y, $r * 2, $r * 2, 270, 90)
  $path.AddArc($x + $w - $r * 2, $y + $h - $r * 2, $r * 2, $r * 2, 0, 90); $path.AddArc($x, $y + $h - $r * 2, $r * 2, $r * 2, 90, 90)
  $path.CloseFigure()
  $g.FillPath((New-Object System.Drawing.SolidBrush ([System.Drawing.ColorTranslator]::FromHtml($hex))), $path)
  $wb = [System.Drawing.Brushes]::White
  $g.FillRectangle($wb, 7, 11, 7, 10); $g.FillRectangle($wb, 18, 11, 7, 10)
  $g.Dispose()
  return [System.Drawing.Icon]::FromHandle($bmp.GetHicon())
}
$icons = @{ good = New-StateIcon '#0aac23'; neutral = New-StateIcon '#7a7a7a'; warn = New-StateIcon '#e0a000';
            serious = New-StateIcon '#f18a59'; crit = New-StateIcon '#dc3c3d' }

$ni = New-Object System.Windows.Forms.NotifyIcon
$ni.Icon = $icons.neutral
$ni.Text = "$P" + (T ': connecting...' '：连接中…')
$ni.Visible = $true
$menu = New-Object System.Windows.Forms.ContextMenuStrip
$ni.ContextMenuStrip = $menu

function Open-Panel { Start-Process "$($servers[0])/" }
$ni.add_DoubleClick({ Open-Panel })

function Until-Ts([string]$s) {
  $n = [DateTimeOffset]::Now
  if ($s -match '^(\d+(\.\d+)?)h$') { return $n.ToUnixTimeSeconds() + [double]$matches[1] * 3600 }
  if ($s -match '^(\d{1,2}):(\d{2})$') {
    $d = [DateTime]::Today.AddHours([int]$matches[1]).AddMinutes([int]$matches[2])
    if ($d -le [DateTime]::Now) { $d = $d.AddDays(1) }
    return ([DateTimeOffset]$d).ToUnixTimeSeconds()
  }
  return $null
}
function Set-Mode([string]$mode, [string]$until) {
  $b = @{ mode = $mode; by = (T 'Windows tray' 'Windows 托盘') }
  if ($until) { $b.until = Until-Ts $until; $b.then = 'auto' }
  $r = Api 'POST' "/api/hosts/$($cfg.host)/mode" $b
  if ($r -and $r.ok) {
    $msg = T "Switched to `"$($names[$mode])`"" "已切换为「$($names[$mode])」"
    if ($until) { $hm = [DateTimeOffset]::FromUnixTimeSeconds($b.until).LocalDateTime.ToString('HH:mm')
                  $msg += T ", back to `"auto`" at $hm" "，$hm 后回到「自动」" }
    $ni.ShowBalloonTip(3000, $P, "$msg`n$($r.state.reason)", 'Info')
  } else {
    $err = if ($r) { $r.error } else { T 'cannot reach the gpool server' '连不上 gpool server' }
    $ni.ShowBalloonTip(6000, $P, (T 'Switch failed: ' '切换失败：') + $err, 'Warning')
  }
  Soon
}
function Soon { $timer.Stop(); $timer.Interval = 300; $timer.Start() }   # refresh once the menu has closed

$script:last = $null; $script:prevLeases = @{}; $script:prevPre = $false; $script:failSince = $null
$script:offSince = $null; $script:lastRelaunch = [DateTime]::MinValue; $script:failNotified = $false

function Add-Item($parent, [string]$text, [scriptblock]$act, [bool]$checked = $false, [bool]$enabled = $true) {
  $it = New-Object System.Windows.Forms.ToolStripMenuItem $text
  $it.Checked = $checked; $it.Enabled = $enabled
  if ($act) { $it.add_Click($act) }
  [void]$parent.Items.Add($it)
  return $it
}
function Build-Menu($b, [string]$label) {
  if ($menu.Visible) { return }   # don't rebuild while the menu is open
  $menu.Items.Clear()
  $h = Add-Item $menu $label $null $false $false
  $h.Font = New-Object System.Drawing.Font($h.Font, [System.Drawing.FontStyle]::Bold)
  [void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
  $mode = if ($b) { $b.owner.mode } else { '' }
  $autoTxt = if ($b -and $b.owner.lend_when -eq 'idle') { T "Auto (lend after $($b.owner.idle_minutes) min away)" "自动（离开 $($b.owner.idle_minutes) 分钟后借出）" }
             else { T 'Auto (lend unless I am gaming)' '自动（不打游戏就借出）' }
  [void](Add-Item $menu (T 'I need it (reclaim now)' '我要用（立刻收回）') { Set-Mode 'owner' $null } ($mode -eq 'owner'))
  $sub = Add-Item $menu (T 'I need it for...' '我要用一段时间') $null
  [void](Add-Item $sub (T '1 hour' '1 小时') { Set-Mode 'owner' '1h' }); [void](Add-Item $sub (T '3 hours' '3 小时') { Set-Mode 'owner' '3h' })
  [void](Add-Item $sub (T 'until 8:00 tomorrow' '到明早 8 点') { Set-Mode 'owner' '08:00' })
  [void](Add-Item $menu $autoTxt { Set-Mode 'auto' $null } ($mode -eq 'auto'))
  [void](Add-Item $menu (T 'Lend it' '借出') { Set-Mode 'lent' $null } ($mode -eq 'lent'))
  $sub2 = Add-Item $menu (T 'Lend it for...' '借出一段时间') $null
  [void](Add-Item $sub2 (T '2 hours' '2 小时') { Set-Mode 'lent' '2h' }); [void](Add-Item $sub2 (T 'until 8:00 tomorrow' '到明早 8 点') { Set-Mode 'lent' '08:00' })
  if ($b -and $b.owner.until) {
    $t = [DateTimeOffset]::FromUnixTimeSeconds([long]$b.owner.until).LocalDateTime.ToString('HH:mm')
    $nx = $names[$b.owner.then]
    [void](Add-Item $menu (T "Cancel timer (switches to `"$nx`" at $t)" "取消定时（$t 后会切到「$nx」）") { Set-Mode $script:last.owner.mode $null })
  }
  [void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
  if ($b -and $b.leases.Count) {
    $ts = Add-Item $menu (T "Tasks on $G ($($b.leases.Count))" "$G 上的任务（$($b.leases.Count)）") $null
    foreach ($l in $b.leases) { [void](Add-Item $ts "$($l.project) · $($l.holder): $($l.purpose)" $null $false $false) }
  }
  [void](Add-Item $menu (T 'Open the dashboard' '打开资源池面板') { Open-Panel })
  [void](Add-Item $menu (T 'Notify me when a task starts' '新任务开始时通知我') {
      $set.notify_new = -not $set.notify_new
      ($set | ConvertTo-Json) | Set-Content -Encoding UTF8 $setPath
      Soon } $set.notify_new)
  [void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
  [void](Add-Item $menu (T 'Quit tray' '退出托盘') { $ni.Visible = $false; [System.Windows.Forms.Application]::Exit() })
}

function Short([string]$s, [int]$n) { if ($s.Length -gt $n) { return $s.Substring(0, $n - 1) + '…' } return $s }

function Refresh {
  $b = Api 'GET' "/api/hosts/$($cfg.host)/brief" $null
  $now = Get-Date
  if (-not $b -or -not $b.ok) {
    if (-not $script:failSince) { $script:failSince = $now }
    $ni.Icon = $icons.crit
    $ni.Text = Short ($P + (T ": server unreachable ($G won't be assigned)" "：连不上服务器（$G 不会被分配）")) 63
    if (-not $script:failNotified -and ($now - $script:failSince).TotalMinutes -ge 3) {
      $script:failNotified = $true
      $ni.ShowBalloonTip(5000, $P, (T 'The gpool server has been unreachable for 3 minutes.' '已经 3 分钟连不上 gpool server。'), 'Warning')
    }
    Build-Menu $null (T 'Cannot reach the gpool server' '连不上资源池服务器')
    return $false
  }
  $script:failSince = $null; $script:failNotified = $false
  $script:last = $b
  $s = $b.state; $n = @($b.leases).Count
  $pre = @($b.leases | Where-Object { $_.status -eq 'preempting' }).Count -gt 0
  if (-not $b.online) { $k = 'warn'; $label = T "${G}: WSL node is not running" "${G}：WSL 节点没在运行" }
  elseif ($pre) { $k = 'serious'; $label = T "${G}: reclaiming" "${G}：正在收回" }
  elseif ($s.accept) { $k = 'good'; $label = if ($n) { T "${G}: lent · $n task(s)" "${G}：借出中 · $n 个任务" } else { T "${G}: idle, lendable to agents" "${G}：空闲，可借给 Agent" } }
  elseif ($s.preempt) { $k = 'neutral'; $label = T "${G}: in use by you" "${G}：你在用" }
  else { $k = 'warn'; $label = T "${G}: not lending right now" "${G}：暂不借出" }
  $ni.Icon = $icons[$k]
  $ni.Text = Short "$label ($($names[$b.owner.mode]))" 63
  Build-Menu $b "$label — $(Short $s.reason 40)"
  # balloons: reclaim started / new task
  if ($pre -and -not $script:prevPre) {
    $ni.ShowBalloonTip(5000, (T "Reclaiming $G" "正在收回 $G"), "$($s.reason)`n" + (T "$n agent task(s) are saving and exiting." "$n 个 Agent 任务正在保存并退出。"), 'Info')
  }
  $script:prevPre = $pre
  $cur = @{}
  foreach ($l in $b.leases) { $key = "$($l.holder)|$($l.since)"; $cur[$key] = $true
    if ($set.notify_new -and $script:prevLeases.ContainsKey('_init') -and -not $script:prevLeases.ContainsKey($key)) {
      $ni.ShowBalloonTip(4000, (T "An agent started using $G" "Agent 开始用 $G"), "$($l.project) · $($l.holder)`n$($l.purpose)", 'Info') } }
  $cur['_init'] = $true
  $script:prevLeases = $cur
  # watchdog: if the server says this node has been offline for 90 s, relaunch the WSL node (run-node.sh holds a lock, so extra launches are harmless)
  if (-not $b.online) {
    if (-not $script:offSince) { $script:offSince = $now }
    if (($now - $script:offSince).TotalSeconds -ge 90 -and ($now - $script:lastRelaunch).TotalMinutes -ge 5) {
      $script:lastRelaunch = $now
      Start-Process "$env:WINDIR\System32\wscript.exe" -ArgumentList "`"$dir\gpool-node.vbs`"" -WindowStyle Hidden
    }
  } else { $script:offSince = $null }
  return $true
}

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 10000
$timer.add_Tick({
  $ok = Refresh
  $timer.Interval = if ($ok) { 10000 } else { 45000 }   # slower while unreachable so the menu stays responsive
})
Build-Menu $null (T 'Connecting...' '连接中…')
[void](Refresh)
$timer.Start()
$ctx = New-Object System.Windows.Forms.ApplicationContext
[System.Windows.Forms.Application]::Run($ctx)
$ni.Dispose()
$mutex.ReleaseMutex()
