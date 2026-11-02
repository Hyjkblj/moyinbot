[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('moyin', 'astrbot')]
    [string]$Project,
    [string]$EnvironmentsRoot = 'D:\conda\envs',
    [Parameter(Mandatory = $true)]
    [string[]]$PythonArguments
)

$ErrorActionPreference = 'Stop'
$environmentName = if ($Project -eq 'moyin') { 'moyin-astrbot-prd' } else { 'moyin-astrbot-poc' }
$environmentPath = [IO.Path]::GetFullPath((Join-Path $EnvironmentsRoot $environmentName))
if ([IO.Path]::GetPathRoot($environmentPath) -ine 'D:\') {
    throw 'This task keeps all environments, downloads and temporary files on D:.'
}
$pythonPath = Join-Path $environmentPath 'python.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
    throw "Create the isolated Miniconda environment first: $environmentPath"
}

$cachePath = Join-Path $environmentPath '.cache'
$variables = @{
    PYTHONNOUSERSITE = '1'
    TEMP = (Join-Path $cachePath 'tmp')
    TMP = (Join-Path $cachePath 'tmp')
    UV_CACHE_DIR = (Join-Path $cachePath 'uv')
    PIP_CACHE_DIR = (Join-Path $cachePath 'pip')
    XDG_CACHE_HOME = (Join-Path $cachePath 'xdg')
    XDG_DATA_HOME = (Join-Path $cachePath 'xdg-data')
    XDG_CONFIG_HOME = (Join-Path $cachePath 'xdg-config')
    HF_HOME = (Join-Path $cachePath 'huggingface')
    TORCH_HOME = (Join-Path $cachePath 'torch')
    PLAYWRIGHT_BROWSERS_PATH = (Join-Path $cachePath 'playwright')
    npm_config_cache = (Join-Path $cachePath 'npm')
}
$previousValues = @{}
foreach ($variable in $variables.GetEnumerator()) {
    if ($variable.Key -ne 'PYTHONNOUSERSITE') {
        [IO.Directory]::CreateDirectory($variable.Value) | Out-Null
    }
    $previousValues[$variable.Key] = [Environment]::GetEnvironmentVariable($variable.Key, 'Process')
}

try {
    foreach ($variable in $variables.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($variable.Key, $variable.Value, 'Process')
    }
    & $pythonPath @PythonArguments
    $pythonExitCode = $LASTEXITCODE
}
finally {
    foreach ($variable in $previousValues.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($variable.Key, $variable.Value, 'Process')
    }
}
exit $pythonExitCode
