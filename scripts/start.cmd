@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
if "%~1"=="" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" -Open
) else (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
)
set "TRIBODY_EXIT=%ERRORLEVEL%"
if not "%TRIBODY_NO_PAUSE%"=="1" pause
exit /b %TRIBODY_EXIT%
