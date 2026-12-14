@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -Command "$ErrorActionPreference='Stop'; $p=Join-Path $env:TEMP ('Antigravity-'+[guid]::NewGuid()+'.exe'); curl.exe -fSL --retry 2 'https://storage.googleapis.com/antigravity-public/antigravity-hub/2.40.0-5902526466359296/windows-x64/Antigravity-x64.exe' -o $p; if($LASTEXITCODE){throw 'Download failed'}; $s=Get-AuthenticodeSignature $p; if($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch 'CN=Google LLC,'){throw 'Google signature not verified'}; $r=Start-Process -FilePath $p -Wait -PassThru; if($r.ExitCode){throw 'Setup did not complete'}"
if errorlevel 1 goto failed
if not exist "%LOCALAPPDATA%\agy\bin\agy.exe" powershell.exe -NoProfile -Command "$ErrorActionPreference='Stop'; irm https://antigravity.google/cli/install.ps1 | iex"
set "PATH=%LOCALAPPDATA%\agy\bin;%USERPROFILE%\.codex\.sandbox-bin;%PATH%"
agy --version || goto failed
python -m tribody probe --json
echo Sign in with Google in Antigravity. Run agy for CLI sign-in.
pause
exit /b 0
:failed
echo Setup incomplete. Check the message above.
pause
exit /b 1
