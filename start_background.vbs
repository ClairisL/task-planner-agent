Set WshShell = CreateObject("WScript.Shell")
CurrentDir = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
WshShell.CurrentDirectory = CurrentDir
WshShell.Run "python -m uvicorn app:app --host 0.0.0.0 --port 8000", 0, False
WScript.Sleep 1500
WshShell.Run "http://127.0.0.1:8000"

