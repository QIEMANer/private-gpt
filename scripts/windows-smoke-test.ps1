[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$workspaceRoot = Split-Path -Parent $projectRoot
$pythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"
$runtimeBase = Join-Path $workspaceRoot "private-gpt-runtime"
if ($env:PGPT_RUNTIME_ROOT) {
    $runtimeBase = $env:PGPT_RUNTIME_ROOT
}
$runtimeRoot = Join-Path $runtimeBase "mock"
$smokeTest = Join-Path $projectRoot "scripts\smoke_test.py"

if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "Project Python was not found: $pythonPath"
}

New-Item -ItemType Directory -Force -Path $runtimeRoot | Out-Null

$env:PGPT_PROFILES = "test"
$env:PGPT_HOME = $runtimeRoot
$env:PGPT_LOG_LEVEL = "WARNING"
$env:PYTHONSAFEPATH = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"

Push-Location $runtimeRoot
try {
    & $pythonPath -P -W ignore $smokeTest
    if ($LASTEXITCODE -ne 0) {
        throw "PrivateGPT startup check failed: $LASTEXITCODE"
    }
}
finally {
    Pop-Location
}
