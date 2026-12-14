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

Push-Location $Root
try {
    & $PyExe @PyPrefix -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Python 3.10+ is required."
        exit 1
    }
    & $PyExe @PyPrefix -m tribody init
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Write-Host "TriBody Agents workspace initialized."
    Write-Host "Run scripts\start-demo.cmd to preview or scripts\start.cmd to start."
} finally {
    Pop-Location
}
