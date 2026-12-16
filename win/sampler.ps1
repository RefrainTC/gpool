# gpool Windows sampler: started by `gpool node` inside WSL; prints one JSON line every N seconds:
#   idle_s = seconds since the last keyboard/mouse input; fg = foreground app; fs = foreground window is fullscreen;
#   steam_app = id of the running Steam game (0 = none); procs = per-process 3D engine use (%) and dedicated VRAM (MB).
#   CUDA work from WSL shows up as the vmwp process; gpool ignores it.
param([int]$Interval = 6)
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class GpoolWin {
  [StructLayout(LayoutKind.Sequential)] struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
  [StructLayout(LayoutKind.Sequential)] struct MONITORINFO { public int cbSize; public RECT rcMonitor; public RECT rcWork; public uint dwFlags; }
  [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LASTINPUTINFO p);
  [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] static extern IntPtr GetShellWindow();
  [DllImport("user32.dll")] static extern IntPtr GetDesktopWindow();
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] static extern IntPtr MonitorFromWindow(IntPtr h, uint flags);
  [DllImport("user32.dll")] static extern bool GetMonitorInfo(IntPtr m, ref MONITORINFO mi);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  public static uint IdleSeconds() {
    LASTINPUTINFO l = new LASTINPUTINFO(); l.cbSize = (uint)Marshal.SizeOf(l);
    if (!GetLastInputInfo(ref l)) return 0;
    return ((uint)Environment.TickCount - l.dwTime) / 1000;
  }
  public static uint ForegroundPid() { uint pid; GetWindowThreadProcessId(GetForegroundWindow(), out pid); return pid; }
  public static bool ForegroundFullscreen() {
    IntPtr h = GetForegroundWindow();
    if (h == IntPtr.Zero || h == GetShellWindow() || h == GetDesktopWindow()) return false;
    RECT r; if (!GetWindowRect(h, out r)) return false;
    MONITORINFO mi = new MONITORINFO(); mi.cbSize = Marshal.SizeOf(mi);
    if (!GetMonitorInfo(MonitorFromWindow(h, 2), ref mi)) return false;
    return r.L <= mi.rcMonitor.L && r.T <= mi.rcMonitor.T && r.R >= mi.rcMonitor.R && r.B >= mi.rcMonitor.B;
  }
}
"@
$null = [GpoolWin]::SetProcessDPIAware()
while ($true) {
  $t0 = Get-Date
  $util = @{}; $vram = @{}
  $c = Get-Counter -Counter '\GPU Engine(*engtype_3D)\Utilization Percentage', '\GPU Process Memory(*)\Dedicated Usage'
  foreach ($s in $c.CounterSamples) {
    if ($s.InstanceName -match 'pid_(\d+)') {
      $p = [int]$matches[1]
      if ($s.Path -match 'engine') { $util[$p] = [double]$util[$p] + $s.CookedValue }
      else { $vram[$p] = [double]$vram[$p] + $s.CookedValue }
    }
  }
  $procs = @()
  $pids = @(@($util.Keys) + @($vram.Keys) | Sort-Object -Unique)
  foreach ($p in $pids) {
    $u = [double]$util[$p]; $m = [double]$vram[$p] / 1MB
    if ($u -ge 1 -or $m -ge 300) {
      $n = (Get-Process -Id $p).ProcessName
      $procs += [pscustomobject]@{ pid = $p; name = "$n"; util = [math]::Round($u, 1); vram_mb = [math]::Round($m) }
    }
  }
  $fg = [GpoolWin]::ForegroundPid()
  $fgn = (Get-Process -Id $fg).ProcessName
  $steam = 0
  try { $steam = [int](Get-ItemProperty 'HKCU:\Software\Valve\Steam' -Name RunningAppID -ErrorAction Stop).RunningAppID } catch {}
  $o = [pscustomobject]@{ idle_s = [GpoolWin]::IdleSeconds(); fg = "$fgn"; fs = [GpoolWin]::ForegroundFullscreen();
                          steam_app = $steam; procs = @($procs) }
  try {
    [Console]::Out.WriteLine(($o | ConvertTo-Json -Compress -Depth 4))
    [Console]::Out.Flush()
  } catch { exit 0 }   # the reader (gpool node) is gone: exit, leave no orphan
  $el = ((Get-Date) - $t0).TotalSeconds
  Start-Sleep -Milliseconds ([math]::Max(500, ($Interval - $el) * 1000))
}
