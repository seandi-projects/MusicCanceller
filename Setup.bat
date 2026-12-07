@echo off
setlocal
rem One-time setup: finds Python (installs it with winget if it's missing), creates .venv
rem and installs the packages. Safe to run again.
cd /d "%~dp0"

call :find_python
if defined PY goto have_python

echo Python 3.10 or newer was not found. Installing Python 3.12 (this can take a few minutes)...
echo.
winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
call :find_python
if defined PY goto have_python

echo.
echo ============================================================================
echo  Python could not be installed automatically.
echo  Please install Python 3.12 from the page that opens now
echo  (on the first installer screen tick "Add python.exe to PATH"),
echo  then run Setup.bat again.
echo ============================================================================
start "" "https://www.python.org/downloads/"
goto end_fail

:have_python
echo Using Python: %PY%
echo.
if exist ".venv\Scripts\python.exe" goto have_venv
echo Creating .venv ...
"%PY%" -m venv .venv
if errorlevel 1 goto fail
:have_venv
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -c "import numpy, scipy, sounddevice, soundfile, soxr, PIL, tkinter, imageio_ffmpeg; imageio_ffmpeg.get_ffmpeg_exe()"
if errorlevel 1 goto fail
echo.
echo ============================================================================
echo  Done. Start the app with "Start Music Canceller.bat".
echo ============================================================================
pause
exit /b 0

:fail
echo.
echo ============================================================================
echo  Setup FAILED - see the messages above. If .venv is broken, delete the
echo  .venv folder and run Setup.bat again.
echo ============================================================================
:end_fail
pause
exit /b 1

rem --- sets PY to the full path of a working Python 3.10+, or leaves it empty ---------------
:find_python
set "PY="
for /f "delims=" %%i in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do call :try "%%i"
if defined PY exit /b 0
for /f "delims=" %%i in ('python -c "import sys;print(sys.executable)" 2^>nul') do call :try "%%i"
if defined PY exit /b 0
rem fresh installs aren't on this window's PATH yet: look in the usual folders
for /d %%d in ("%LOCALAPPDATA%\Programs\Python\Python3*" "%ProgramFiles%\Python3*" "C:\Python3*") do call :try "%%~d\python.exe"
exit /b 0

:try
if defined PY exit /b 0
if not exist "%~1" exit /b 0
rem (the Microsoft Store "python" stub only prints a message: it never passes this check)
"%~1" -c "import sys;sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 exit /b 0
set "PY=%~1"
exit /b 0
