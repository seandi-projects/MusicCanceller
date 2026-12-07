@echo off
rem Starts the Music Canceller window (no console window).
cd /d "%~dp0"
start "" ".venv\Scripts\pythonw.exe" "scripts\ui.py"
