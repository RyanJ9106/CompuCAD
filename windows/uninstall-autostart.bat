@echo off
rem Remove the CompuCAD Startup shortcut and stop the background server (undoes windows\install-autostart.bat).
setlocal
set "ROOT=%~dp0.."
for %%i in ("%ROOT%") do set "ROOT=%%~fi"
powershell -NoProfile -Command "foreach ($n in 'CompuCAD','VibeCAD','ForgeCAD') { Remove-Item ([Environment]::GetFolderPath('Startup') + ('' + $n + '.lnk')) -ErrorAction SilentlyContinue }; Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*run.py --no-browser*' -and $_.CommandLine -notlike '*--port*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
echo CompuCAD no longer starts at logon (and the background server is stopped).
pause
