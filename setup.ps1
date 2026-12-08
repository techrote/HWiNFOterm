[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$VersionCheck = "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 2)"

# The launcher also runs directly from source without pip or internet access.
# This optional setup installs the `hwinfo-term` console command into .venv.
Push-Location -LiteralPath $ProjectRoot
try {
    if (Test-Path -LiteralPath $VenvPython) {
        & $VenvPython -c $VersionCheck
        if ($LASTEXITCODE -ne 0) {
            throw "The existing .venv does not provide Python 3.11 or newer. Rename it and run setup again."
        }
    }
    else {
        $PythonCommand = $null
        $PythonArguments = @()
        foreach ($Candidate in @("py", "python", "python3")) {
            $Command = Get-Command $Candidate -CommandType Application -ErrorAction SilentlyContinue
            if (-not $Command) { continue }
            $Arguments = if ($Candidate -eq "py") { @("-3") } else { @() }
            & $Command.Source @Arguments -c $VersionCheck 2>$null
            if ($LASTEXITCODE -eq 0) {
                $PythonCommand = $Command.Source
                $PythonArguments = $Arguments
                break
            }
        }
        if (-not $PythonCommand) {
            throw "Python 3.11 or newer is required. Install Python with its launcher, then run setup again."
        }
        & $PythonCommand @PythonArguments -m venv (Join-Path $ProjectRoot ".venv")
        if ($LASTEXITCODE -ne 0) { throw "Python could not create the virtual environment." }
    }

    & $VenvPython -m pip install --disable-pip-version-check -e $ProjectRoot
    if ($LASTEXITCODE -ne 0) {
        throw "Package installation failed. You can still run .\Start-HWiNFOterm.cmd directly without pip."
    }
    Write-Host "HWiNFOterm is ready. Run .\Start-HWiNFOterm.cmd (or add --demo for synthetic data)."
}
finally {
    Pop-Location
}
