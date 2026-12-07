@echo off
cd /d "%~dp0"
python overlay.py %*
if errorlevel 1 pause
