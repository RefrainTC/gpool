# gpool: desktop shortcuts and logon items on Windows. Called by install.sh (desktop role); safe to rerun.
# Reads config.json next to it: servers, token (owner), host, label, lang. gpool-node.vbs is written by install.sh.
param([switch]$Uninstall)
$ErrorActionPreference = "Stop"
$dir = $PSScriptRoot
$cfg = Get-Content -Raw -Encoding UTF8 (Join-Path $dir "config.json") | ConvertFrom-Json
$zh = ($cfg.lang -eq 'zh')
function T([string]$en, [string]$cn) { if ($zh) { return $cn } return $en }
$G = if ($cfg.label) { $cfg.label } else { $cfg.host }
$desk = [Environment]::GetFolderPath("Desktop")
$startup = [Environment]::GetFolderPath("Startup")
$sh = New-Object -ComObject WScript.Shell
$links = @(
  @{ name = (T "$G - I need it" "$G 我要用"); mode = "owner"; icon = "owner" },
  @{ name = (T "$G - Lend it" "$G 借出"); mode = "lent"; icon = "lent" },
  @{ name = (T "$G - Auto" "$G 自动"); mode = "auto"; icon = "auto" }
)
$panel = Join-Path $desk ((T "GPU pool" "GPU 资源池") + ".url")
$nodeLnk = Join-Path $startup "gpool-node (WSL).lnk"
$trayLnk = Join-Path $startup "gpool tray.lnk"
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object { $_.CommandLine -like '*gpool-tray.ps1*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
if ($Uninstall) {
  foreach ($k in $links) { Remove-Item -ErrorAction SilentlyContinue (Join-Path $desk "$($k.name).lnk") }
  Remove-Item -ErrorAction SilentlyContinue $panel, $nodeLnk, $trayLnk
  "removed shortcuts and logon items"
  exit 0
}
foreach ($k in $links) {
  $l = $sh.CreateShortcut((Join-Path $desk "$($k.name).lnk"))
  $l.TargetPath = "$env:WINDIR\System32\wscript.exe"
  $l.Arguments = "`"$dir\gpool-mark.vbs`" $($k.mode)"
  $l.WorkingDirectory = $dir
  $l.IconLocation = "$dir\icons\$($k.icon).ico,0"
  $l.Description = (T "GPU pool: switch $G to $($k.mode)" "GPU 资源池：$G 切换为 $($k.mode)")
  $l.Save()
}
# The dashboard link holds the owner token: the page swaps it for a cookie and drops it from the address bar.
$url = "$($cfg.servers[0])/?token=$($cfg.token)"
Set-Content -Encoding ASCII -Path $panel -Value @("[InternetShortcut]", "URL=$url", "IconFile=$dir\icons\pool.ico", "IconIndex=0")
$l = $sh.CreateShortcut($nodeLnk)
$l.TargetPath = "$env:WINDIR\System32\wscript.exe"
$l.Arguments = "`"$dir\gpool-node.vbs`""
$l.WorkingDirectory = $dir
$l.Description = (T "GPU pool: start gpool node in WSL at logon" "GPU 资源池：开机启动 WSL 里的 gpool node")
$l.Save()
$l = $sh.CreateShortcut($trayLnk)
$l.TargetPath = "$env:WINDIR\System32\wscript.exe"
$l.Arguments = "`"$dir\gpool-tray.vbs`""
$l.WorkingDirectory = $dir
$l.IconLocation = "$dir\icons\pool.ico,0"
$l.Description = (T "GPU pool: tray icon" "GPU 资源池：任务栏托盘")
$l.Save()
Start-Sleep -Milliseconds 500
Start-Process "$env:WINDIR\System32\wscript.exe" -ArgumentList "`"$dir\gpool-tray.vbs`""
"desktop=$desk"
"startup=$startup"
