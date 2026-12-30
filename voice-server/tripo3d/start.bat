@echo off
REM Started by ..\start.bat when TripoSR is set up.
cd /d "%~dp0"
call .venv\Scripts\activate.bat
python worker.py
