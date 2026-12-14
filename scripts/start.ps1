param(
    [switch]$Demo,
    [switch]$Open,
    [ValidateSet("cockpit", "orbit", "widget")]
    [string]$Target = "cockpit",
    [switch]$Lan,
    [switch]$ReadOnlyLan,
    [string]$HostAddr = "",
    [int]$Port = 0
)
$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
$Root = Split-Path -Parent $PSScriptRoot

function Resolve-Python {
    $Candidates = @()
    if ($env:TRIBODY_PYTHON) { $Candidates += ,@($env:TRIBODY_PYTHON) }
    $Candidates += ,@("py", "-3")
    $Candidates += ,@("python")
    $Candidates += ,@("python3")
    foreach ($Candidate in $Candidates) {
        $Command = Get-Command $Candidate[0] -ErrorAction SilentlyContinue
        if (-not $Command) { continue }
        $Exe = $Command.Source
        if ($Exe -match '(?i)[\\/]WindowsApps[\\/]') { continue }
        $Prefix = if ($Candidate.Count -gt 1) { @($Candidate[1..($Candidate.Count - 1)]) } else { @() }
        try {
            $Probe = & $Exe @Prefix -c "import sys; print('tribody-python-ok' if sys.version_info >= (3, 10) else 'too-old')" 2>$null
            if ($LASTEXITCODE -eq 0 -and @($Probe).Count -eq 1 -and $Probe -ceq "tribody-python-ok") {
                return @($Exe) + $Prefix
            }
        } catch { continue }
    }
    throw "Python 3.10+ is required. Install Python or set TRIBODY_PYTHON."
}

$PyCmd = @(Resolve-Python)
$PyExe = [string]$PyCmd[0]
$PyPrefix = if ($PyCmd.Count -gt 1) { @($PyCmd[1..($PyCmd.Count - 1)]) } else { @() }

$ArgsList = @() + $PyPrefix + @("-m", "tribody", "serve")
if ($Demo) { $ArgsList += "--demo" }
if ($Lan) { $ArgsList += "--lan" }
if ($ReadOnlyLan) { $ArgsList += "--read-only-lan" }
if ($HostAddr) { $ArgsList += @("--host", $HostAddr) }
if ($Port -gt 0) { $ArgsList += @("--port", "$Port") }

if ($Lan) {
    Write-Host "Windows Firewall: allow Python on trusted Private networks only. Do not disable the firewall."
}
$BrowserJob = $null
Push-Location $Root
try {
    if ($Open) {
        $ConfigJson = & $PyExe @PyPrefix -c "import json; from tribody.config import load_config, resolve_data_dir; print(json.dumps(load_config(resolve_data_dir())['server']))"
        if ($LASTEXITCODE -ne 0) { throw "Unable to read server configuration." }
        $ServerConfig = $ConfigJson | ConvertFrom-Json
        $BrowserPort = if ($Port -gt 0) { $Port } else { [int]$ServerConfig.port }
        $BrowserHost = if ($Lan) { "127.0.0.1" } elseif ($HostAddr) { $HostAddr } else { $ServerConfig.host }
        if ($BrowserHost -in @("0.0.0.0", "::")) { $BrowserHost = "127.0.0.1" }
        if ($BrowserHost.Contains(":")) { $BrowserHost = "[$BrowserHost]" }
        $BaseUrl = "http://{0}:{1}" -f $BrowserHost, $BrowserPort
        $PagePath = if ($Target -eq "cockpit") { "/" } else { "/$Target" }
        $BrowserJob = Start-Job -ArgumentList $BaseUrl, $PagePath -ScriptBlock {
            param($BaseUrl, $PagePath)
            for ($Attempt = 0; $Attempt -lt 60; $Attempt++) {
                try {
                    $Health = Invoke-RestMethod "$BaseUrl/api/health" -TimeoutSec 1
                    if ($Health.ok) {
                        Start-Process "$BaseUrl$PagePath"
                        return
                    }
                } catch {}
                Start-Sleep -Milliseconds 500
            }
            Write-Warning "Server was not ready. Open $BaseUrl$PagePath manually."
        }
    }
    & $PyExe @ArgsList
    exit $LASTEXITCODE
} finally {
    if ($BrowserJob) {
        Stop-Job $BrowserJob
        Receive-Job $BrowserJob
        Remove-Job $BrowserJob
    }
    Pop-Location
}
