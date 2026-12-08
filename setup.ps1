[CmdletBinding()]
param(
    [string]$Python
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvRoot = Join-Path $ProjectRoot ".venv"
$VenvPython = Join-Path $VenvRoot "Scripts\python.exe"
$VersionCheck = "import os, sys; raise SystemExit(0 if os.name == 'nt' and sys.version_info >= (3, 11) else 2)"
$RuntimeProbe = "import json, os, sys; print(json.dumps({'executable': sys.executable, 'version': list(sys.version_info[:3]), 'os_name': os.name}))"

# The launcher also runs directly from source without pip or internet access.
# This optional setup installs the `hwinfo-term` console command into .venv.
Push-Location -LiteralPath $ProjectRoot
try {
    if (Test-Path -LiteralPath $VenvPython -PathType Leaf) {
        & $VenvPython -c $VersionCheck
        if ($LASTEXITCODE -ne 0) {
            throw "The existing .venv does not provide Python 3.11 or newer. Rename it and run setup again."
        }
    }
    else {
        $PythonExecutable = $null
        # Respect an explicitly selected PATH interpreter (including CI's
        # setup-python version). Resolve launchers to their actual executable
        # before invoking venv; an exit code alone is not a sufficient probe.
        $Candidates = if ($Python) { @($Python) } else { @("python", "py", "python3") }
        foreach ($Candidate in $Candidates) {
            $Command = Get-Command $Candidate -CommandType Application -ErrorAction SilentlyContinue
            if (-not $Command) { continue }
            try {
                if ($Candidate -eq "py") {
                    $ProbeOutput = & $Command.Source -3 -c $RuntimeProbe 2>$null
                }
                else {
                    $ProbeOutput = & $Command.Source -c $RuntimeProbe 2>$null
                }
                if ($LASTEXITCODE -ne 0) { continue }
                $Runtime = ($ProbeOutput -join [Environment]::NewLine) | ConvertFrom-Json -ErrorAction Stop
                if ($Runtime.os_name -ne "nt" -or $Runtime.version.Count -ne 3) { continue }
                if ($Runtime.version[0] -lt 3 -or ($Runtime.version[0] -eq 3 -and $Runtime.version[1] -lt 11)) { continue }
                if ($Runtime.executable -isnot [string] -or -not (Test-Path -LiteralPath $Runtime.executable -PathType Leaf)) { continue }
                $PythonExecutable = $Runtime.executable
                break
            }
            catch { continue }
        }
        if (-not $PythonExecutable) {
            if ($Python) {
                throw "The selected interpreter '$Python' is not a working native Windows Python 3.11 or newer."
            }
            throw "A native Windows Python 3.11 or newer is required. Install Python with its launcher, then run setup again."
        }
        Write-Host "Creating .venv with $PythonExecutable"
        & $PythonExecutable -m venv $VenvRoot
        if ($LASTEXITCODE -ne 0) { throw "Python could not create the virtual environment." }
        if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
            throw "Python reported success but did not create $VenvPython. Interpreter: $PythonExecutable"
        }
    }

    Write-Host "Installing the console command with $VenvPython"
    & $VenvPython -m pip install --disable-pip-version-check -e $ProjectRoot
    if ($LASTEXITCODE -ne 0) {
        throw "Package installation failed. You can still run .\Start-HWiNFOterm.cmd directly without pip."
    }
    Write-Host "HWiNFOterm is ready. Run .\Start-HWiNFOterm.cmd (or add --demo for synthetic data)."
}
finally {
    Pop-Location
}
