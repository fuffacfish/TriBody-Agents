@echo off
setlocal
cd /d "%~dp0"
set "PATH=%LOCALAPPDATA%\agy\bin;%USERPROFILE%\.codex\.sandbox-bin;%PATH%"
set "PYTHONUTF8=1"
python -m tribody probe --json > data\connection-check.json.tmp
if not errorlevel 1 move /Y data\connection-check.json.tmp data\connection-check.json >nul
if exist data\connection-check.json type data\connection-check.json
python scripts\verify_setup.py
if errorlevel 1 echo Local check failed. Trying live mode...
call scripts\start.cmd

