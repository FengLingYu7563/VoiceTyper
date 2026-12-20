Dim shell, fso, scriptDir, pyw
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = Left(WScript.ScriptFullName, InStrRev(WScript.ScriptFullName, "\"))
shell.CurrentDirectory = scriptDir

' Prefer the project's .venv; fall back to pythonw on PATH (VBS comments kept ASCII for wscript)
pyw = scriptDir & ".venv\Scripts\pythonw.exe"
If Not fso.FileExists(pyw) Then pyw = "pythonw"

shell.Run """" & pyw & """ voice_typer_tray.py", 0, False
