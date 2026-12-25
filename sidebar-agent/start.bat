@echo off
setlocal
cd /d "%~dp0"
title Saathi setup

if exist ".venv\ready.txt" goto run

echo First start: installing what is needed. This happens only once.
where winget >nul 2>nul
if errorlevel 1 (
  echo winget was not found. Install "App Installer" from the Microsoft Store, then run this again.
  goto fail
)

py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if errorlevel 1 (
  echo Installing Python...
  winget install -e --id Python.Python.3.13 --scope user --accept-package-agreements --accept-source-agreements
  echo.
  echo Python setup finished. Close this window and run start.bat again.
  pause
  exit /b 0
)

where ollama >nul 2>nul
if errorlevel 1 (
  echo Installing Ollama, a big download...
  winget install -e --id Ollama.Ollama --accept-package-agreements --accept-source-agreements
  echo.
  echo Ollama setup finished. Close this window and run start.bat again.
  pause
  exit /b 0
)

py -3 -m venv .venv
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto fail
echo ok> ".venv\ready.txt"

:run
start "" ".venv\Scripts\pythonw.exe" app.py
exit /b 0

:fail
echo.
echo Setup did not finish. Take a photo of this window and ask for help.
pause
exit /b 1
