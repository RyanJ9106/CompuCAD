' Starts the CompuCAD server hidden (no console window, no browser).
' Used by the Windows Startup shortcut; open http://127.0.0.1:8765 or run CompuCAD.bat to use it.
' Server output goes to logs\server.log.
Set fso = CreateObject("Scripting.FileSystemObject")
root = fso.GetParentFolderName(WScript.ScriptFullName)
If Not fso.FolderExists(root & "\logs") Then fso.CreateFolder(root & "\logs")
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = root
sh.Run "cmd /c "".venv\Scripts\python.exe run.py --no-browser > logs\server.log 2>&1""", 0, False
