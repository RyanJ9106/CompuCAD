@echo off
rem Start the CompuCAD server hidden at every Windows logon (Startup-folder shortcut). Run CompuCAD.bat once first.
rem Undo with windows\uninstall-autostart.bat. Server output goes to logs\server.log; open http://127.0.0.1:8765.
setlocal
set "ROOT=%~dp0.."
for %%i in ("%ROOT%") do set "ROOT=%%~fi"
if not exist "%ROOT%\.venv\Scripts\python.exe" (
  echo Run CompuCAD.bat once first ^(it creates .venv and installs CadQuery^).
  pause
  exit /b 1
)
powershell -NoProfile -Command "foreach ($n in 'VibeCAD','ForgeCAD') { Remove-Item ([Environment]::GetFolderPath('Startup') + ('' + $n + '.lnk')) -ErrorAction SilentlyContinue }; $s = New-Object -ComObject WScript.Shell; $l = $s.CreateShortcut([Environment]::GetFolderPath('Startup') + '\CompuCAD.lnk'); $l.TargetPath = 'wscript.exe'; $l.Arguments = '\"%ROOT%\CompuCAD-background.vbs\"'; $l.WorkingDirectory = '%ROOT%'; $l.Description = 'Start the CompuCAD server in the background'; $l.Save()"
wscript "%ROOT%\CompuCAD-background.vbs"
echo CompuCAD will now start at logon, and is starting now: http://127.0.0.1:8765
pause
