[CmdletBinding()]
param(
    [int]$Port = 8091,
    [switch]$WithoutDemoData
)

$ErrorActionPreference = "Stop"

$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$workspaceRoot = Split-Path -Parent $projectRoot
$pythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"
$runtimeBase = Join-Path $workspaceRoot "private-gpt-runtime"
if ($env:PGPT_RUNTIME_ROOT) {
    $runtimeBase = $env:PGPT_RUNTIME_ROOT
}
$runtimeRoot = Join-Path $runtimeBase "customerops"
$databasePath = Join-Path $runtimeRoot "customerops.db"

function New-CustomerOpsToken {
    $bytes = New-Object byte[] 32
    $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $generator.GetBytes($bytes)
    }
    finally {
        $generator.Dispose()
    }
    return [Convert]::ToBase64String($bytes).Replace("+", "-").Replace("/", "_").TrimEnd("=")
}

if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "Project Python was not found: $pythonPath"
}

New-Item -ItemType Directory -Force -Path $runtimeRoot | Out-Null

$env:CUSTOMEROPS_DB_PATH = $databasePath
$generatedAgentToken = $false
$generatedAdminToken = $false
if (-not $env:CUSTOMEROPS_AGENT_TOKEN) {
    $env:CUSTOMEROPS_AGENT_TOKEN = New-CustomerOpsToken
    $generatedAgentToken = $true
}
if (-not $env:CUSTOMEROPS_ADMIN_TOKEN) {
    $env:CUSTOMEROPS_ADMIN_TOKEN = New-CustomerOpsToken
    $generatedAdminToken = $true
}
if (-not $env:CUSTOMEROPS_ADMIN_SUBJECT) {
    $env:CUSTOMEROPS_ADMIN_SUBJECT = "local-admin"
}
$env:PYTHONSAFEPATH = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"

$arguments = @(
    "-P",
    "-m",
    "private_gpt.customerops.mcp_server",
    "--transport",
    "streamable-http",
    "--host",
    "127.0.0.1",
    "--port",
    "$Port",
    "--path",
    "/mcp"
)
if (-not $WithoutDemoData) {
    $arguments += "--seed-demo"
}

Write-Host "CustomerOps MCP: http://127.0.0.1:$Port/mcp"
Write-Host "Health check:    http://127.0.0.1:$Port/health"
if ($generatedAgentToken) {
    Write-Host "Generated agent token: $env:CUSTOMEROPS_AGENT_TOKEN"
}
if ($generatedAdminToken) {
    Write-Host "Generated admin token (keep private): $env:CUSTOMEROPS_ADMIN_TOKEN"
}
Write-Host "Press Ctrl+C to stop the service."

Push-Location $runtimeRoot
try {
    & $pythonPath @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "CustomerOps MCP failed: $LASTEXITCODE"
    }
}
finally {
    Pop-Location
}
