@echo off
cd /d "%~dp0"
python live_subs.py --app %*
if errorlevel 1 pause
