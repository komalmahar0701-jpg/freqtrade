@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0"
title Saathi

if not exist "app.py" (
  echo The other files are missing next to start.bat.
  echo If you opened the ZIP directly: close it, right-click the ZIP, choose "Extract All",
  echo then run start.bat from the extracted folder.
  goto fail
)

call :find_python
if not defined PY (
  echo [1/3] Installing Python...
  call :winget Python.Python.3.13 --scope user
  call :find_python
)
if not defined PY (
  echo Python could not be installed. Get it from https://www.python.org/downloads/
  echo then run start.bat again.
  goto fail
)
echo [1/3] Python is ready: %PY%

call :find_ollama
if not defined OLLAMA (
  echo [2/3] Installing Ollama. This is a big download, please wait...
  call :winget Ollama.Ollama
  call :find_ollama
)
if not defined OLLAMA (
  echo Ollama could not be installed. Get it from https://ollama.com/download
  echo then run start.bat again.
  goto fail
)
echo [2/3] Ollama is ready: %OLLAMA%

if not exist ".venv\ready.txt" goto install
".venv\Scripts\python.exe" -c "import sys, tkinter; sys.exit(int(open('requirements.txt').read() != open('.venv/ready.txt').read()))" >nul 2>nul
if not errorlevel 1 goto run

rem Also runs after an update that needs new parts.
:install
echo [3/3] Installing the app parts...
".venv\Scripts\python.exe" -c "import tkinter" >nul 2>nul
if errorlevel 1 %PY% -m venv --clear .venv
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto fail
copy /y requirements.txt ".venv\ready.txt" >nul

:run
echo [3/3] Starting Saathi at the right edge of the screen...
del /q started.txt error.log >nul 2>nul
start "" ".venv\Scripts\pythonw.exe" app.py
for /l %%i in (1,1,20) do (
  if exist started.txt exit /b 0
  if exist error.log goto crashed
  ping -n 2 127.0.0.1 >nul
)
echo The window did not appear. Trying again with messages shown:
".venv\Scripts\python.exe" app.py
goto fail

:crashed
echo Saathi stopped with this error:
echo.
type error.log
start "" notepad error.log
goto fail

:fail
echo.
echo Saathi did not start. Take a screenshot of this window and send it.
pause
exit /b 1

rem New programs are not on PATH until Windows is restarted, so look in their folders too.
:find_python
set "PY="
for %%c in ("py -3" "python") do if not defined PY call :try_python %%~c
for %%v in (314 313 312 311) do (
  if not defined PY call :try_python "%LOCALAPPDATA%\Programs\Python\Python%%v\python.exe"
  if not defined PY call :try_python "%ProgramFiles%\Python%%v\python.exe"
)
exit /b 0

:try_python
%* -c "import sys, tkinter, venv; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if not errorlevel 1 set PY=%*
exit /b 0

:find_ollama
set "OLLAMA="
if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" set "OLLAMA=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
if not defined OLLAMA for /f "delims=" %%p in ('where ollama 2^>nul') do set "OLLAMA=%%p"
exit /b 0

:winget
where winget >nul 2>nul
if errorlevel 1 (
  echo winget is not available on this computer.
  exit /b 1
)
winget install -e --id %* --accept-package-agreements --accept-source-agreements
exit /b 0
