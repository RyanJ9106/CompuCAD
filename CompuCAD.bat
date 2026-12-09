@echo off
rem CompuCAD launcher for Windows: double-click. The first run creates .venv and installs CadQuery (a few minutes).
rem If CompuCAD is already running (e.g. started at logon by windows\install-autostart.bat) it just opens the browser.
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto run

echo Setting up CompuCAD (first run only, this takes a few minutes)...
set "PY="
rem CadQuery has wheels for Python 3.10 to 3.13: prefer the py launcher, newest first
for %%v in (3.12 3.11 3.13 3.10) do (
  if not defined PY (
    py -%%v -c "import sys" >nul 2>&1 && set "PY=py -%%v"
  )
)
if not defined PY (
  python -c "import sys; sys.exit(0 if (3,10) <= sys.version_info[:2] <= (3,13) else 1)" >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo.
  echo CompuCAD needs Python 3.10 to 3.13 ^(CadQuery has no packages for other versions^).
  echo Install Python 3.12 from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^),
  echo or run:  winget install Python.Python.3.12
  echo then double-click CompuCAD.bat again.
  echo.
  pause
  exit /b 1
)
echo Using %PY%
%PY% -m venv .venv || goto fail
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto fail
echo.
echo Setup finished.

:run
".venv\Scripts\python.exe" run.py %*
exit /b %errorlevel%

:fail
echo.
echo Setup failed (see the messages above). Delete the .venv folder and try again.
if exist ".venv" rmdir /s /q ".venv"
pause
exit /b 1
