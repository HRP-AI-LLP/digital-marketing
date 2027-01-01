@echo off
rem Double-click to restart the studio (stop.ps1 then start.ps1).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop.ps1"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" -NoBrowser
