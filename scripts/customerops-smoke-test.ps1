[CmdletBinding()]
param(
    [int]$Port = 0
)

$ErrorActionPreference = "Stop"

$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$workspaceRoot = Split-Path -Parent $projectRoot
$pythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"
$runtimeBase = Join-Path $workspaceRoot "private-gpt-runtime"
if ($env:PGPT_RUNTIME_ROOT) {
    $runtimeBase = $env:PGPT_RUNTIME_ROOT
}
$runtimeRoot = Join-Path $runtimeBase "customerops-smoke"
$integrationCheck = Join-Path $projectRoot "scripts\customerops_integration_check.py"

function Get-FreeTcpPort {
    $listener = [System.Net.Sockets.TcpListener]::new(
        [System.Net.IPAddress]::Loopback,
        0
    )
    try {
        $listener.Start()
        return ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port
    }
    finally {
        $listener.Stop()
    }
}

function Stop-ChildProcess {
    param([System.Diagnostics.Process]$ChildProcess)

    try {
        if (-not $ChildProcess.HasExited) {
            $ChildProcess.Kill()
        }
    }
    catch [System.InvalidOperationException] {
    }
    try {
        $ChildProcess.WaitForExit()
    }
    catch [System.InvalidOperationException] {
    }
}

if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "Project Python was not found: $pythonPath"
}

New-Item -ItemType Directory -Force -Path $runtimeRoot | Out-Null

if ($Port -eq 0) {
    $Port = Get-FreeTcpPort
}

$env:CUSTOMEROPS_DB_PATH = ":memory:"
$env:CUSTOMEROPS_MCP_URL = "http://127.0.0.1:$Port/mcp"
$env:CUSTOMEROPS_AGENT_TOKEN = "smoke-agent-token-000000000000000000000001"
$env:CUSTOMEROPS_ADMIN_TOKEN = "smoke-admin-token-000000000000000000000001"
$env:CUSTOMEROPS_ADMIN_SUBJECT = "integration-supervisor"
$env:PYTHONSAFEPATH = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"

$serverArguments = @(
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
    "/mcp",
    "--seed-demo"
)

$startInfo = New-Object System.Diagnostics.ProcessStartInfo
$startInfo.FileName = $pythonPath
$startInfo.Arguments = $serverArguments -join " "
$startInfo.WorkingDirectory = $runtimeRoot
$startInfo.UseShellExecute = $false
$startInfo.CreateNoWindow = $true
$startInfo.RedirectStandardOutput = $true
$startInfo.RedirectStandardError = $true

$serverProcess = New-Object System.Diagnostics.Process
$serverProcess.StartInfo = $startInfo
if (-not $serverProcess.Start()) {
    throw "CustomerOps MCP process failed to start."
}
$stdoutTask = $serverProcess.StandardOutput.ReadToEndAsync()
$stderrTask = $serverProcess.StandardError.ReadToEndAsync()

try {
    $healthy = $false
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        if ($serverProcess.HasExited) {
            break
        }
        try {
            $response = Invoke-RestMethod `
                -Uri "http://127.0.0.1:$Port/health" `
                -Method Get `
                -TimeoutSec 1
            if ($response.status -eq "ok" -and -not $serverProcess.HasExited) {
                $healthy = $true
                break
            }
        }
        catch {
            Start-Sleep -Milliseconds 250
        }
    }

    if (-not $healthy) {
        Stop-ChildProcess $serverProcess
        $serverError = $stderrTask.Result
        throw "CustomerOps MCP failed to become healthy.`n$serverError"
    }

    Push-Location $runtimeRoot
    try {
        & $pythonPath -P $integrationCheck
        if ($LASTEXITCODE -ne 0) {
            throw "CustomerOps MCP integration check failed: $LASTEXITCODE"
        }
    }
    finally {
        Pop-Location
    }
}
finally {
    Stop-ChildProcess $serverProcess
    $null = $stdoutTask.Result
    $null = $stderrTask.Result
    $serverProcess.Dispose()
}
