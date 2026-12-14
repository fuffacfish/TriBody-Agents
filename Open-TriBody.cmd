@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PATH=%LOCALAPPDATA%\agy\bin;%USERPROFILE%\.codex\.sandbox-bin;%PATH%"
if not exist "tribody\__main__.py" (
 echo Run this file inside the TriBody-Agents project.
 pause
 exit /b 1
)
start "TriBody Cockpit" "%ComSpec%" /d /c Start-TriBody.cmd
agy
if errorlevel 1 pause
