# gpool: switch this PC's lending mode (called by the desktop shortcuts). Needs only Windows PowerShell, works without WSL.
param([string]$Mode = "owner", [double]$Hours = 0)
$cfg = Get-Content -Raw -Encoding UTF8 (Join-Path $PSScriptRoot "config.json") | ConvertFrom-Json
$zh = ($cfg.lang -eq 'zh')
function T([string]$en, [string]$cn) { if ($zh) { return $cn } return $en }
$G = if ($cfg.label) { $cfg.label } else { $cfg.host }
$body = @{ mode = $Mode; by = (T "Windows desktop" "Windows 桌面") }
if ($Hours -gt 0) { $body.until = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() + $Hours * 3600; $body.then = "auto" }
$json = [Text.Encoding]::UTF8.GetBytes(($body | ConvertTo-Json -Compress))
$ok = $false; $msg = ""
foreach ($u in $cfg.servers) {
  try {
    $r = Invoke-RestMethod -Uri "$u/api/hosts/$($cfg.host)/mode" -Method Post -Headers @{ "X-Gpool-Token" = $cfg.token } `
         -ContentType "application/json; charset=utf-8" -Body $json -TimeoutSec 6
    if ($r.ok) { $ok = $true; $msg = $r.state.reason; break } else { $msg = $r.error }
  } catch { $msg = $_.Exception.Message }
}
$names = @{ owner = (T "in use by me" "我在用"); auto = (T "auto" "自动"); lent = (T "lent out" "借出") }
$sh = New-Object -ComObject WScript.Shell
$P = T "GPU pool" "GPU 资源池"
if ($ok) { $null = $sh.Popup((T "$G switched to `"$($names[$Mode])`"" "$G 已切换为「$($names[$Mode])」") + "`n$msg", 3, $P, 64) }
else { $null = $sh.Popup((T "Switch failed (is the gpool server reachable?)" "切换失败（连不上 gpool server？）") + "`n$msg", 10, $P, 48) }
