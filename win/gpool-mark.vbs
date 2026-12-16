' gpool: run gpool-mark.ps1 without flashing a console window. Usage: wscript gpool-mark.vbs owner|auto|lent [hours]
Dim a, d, cmd
Set a = WScript.Arguments
d = Left(WScript.ScriptFullName, Len(WScript.ScriptFullName) - Len(WScript.ScriptName))
cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & d & "gpool-mark.ps1"" -Mode " & a(0)
If a.Count > 1 Then cmd = cmd & " -Hours " & a(1)
CreateObject("WScript.Shell").Run cmd, 0, False
