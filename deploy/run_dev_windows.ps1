$ErrorActionPreference = 'Stop'
$moyinRoot = Split-Path -Parent $PSScriptRoot
Push-Location $moyinRoot
try {
    & (Join-Path $PSScriptRoot 'run_isolated.ps1') -Project moyin -PythonArguments @(
        '-B', (Join-Path $PSScriptRoot 'run_dev_windows.py')
    )
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
