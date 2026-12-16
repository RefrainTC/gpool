' gpool: start the tray icon at logon without a console window (single instance inside the script).
Dim d
d = Left(WScript.ScriptFullName, Len(WScript.ScriptFullName) - Len(WScript.ScriptName))
CreateObject("WScript.Shell").Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -STA -WindowStyle Hidden -File """ & d & "gpool-tray.ps1""", 0, False
