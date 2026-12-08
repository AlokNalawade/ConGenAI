# ConGen AI Content Factory Windows Startup Script
param(
    [int]$Port = 8000
)
$ErrorActionPreference = "Continue"

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RootDir

$VenvPython = Join-Path $RootDir "apps\api\.venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    throw "Virtual environment not found at $VenvPython. Run python -m venv apps/api/.venv first."
}

# Load .env into current process environment so os.getenv()-based config modules see all settings
$EnvFile = Join-Path $RootDir ".env"
if (Test-Path $EnvFile) {
    Get-Content $EnvFile | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith("#")) { return }
        $idx = $line.IndexOf("=")
        if ($idx -lt 1) { return }
        $key = $line.Substring(0, $idx).Trim()
        $val = $line.Substring($idx + 1).Trim()
        if (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'"))) {
            $val = $val.Substring(1, $val.Length - 2)
        }
        [Environment]::SetEnvironmentVariable($key, $val, "Process")
    }
}

$env:PYTHONPATH = Join-Path $RootDir "apps\api"

Write-Host "=================================================="
Write-Host "Starting ConGen AI Content Factory (Windows)..."
Write-Host "=================================================="

# 1. Start Docker services (PostgreSQL & Redis) if Docker is available
$DockerExe = Get-Command docker -ErrorAction SilentlyContinue
if (-not $DockerExe -and (Test-Path "C:\Program Files\Docker\Docker\resources\bin\docker.exe")) {
    $env:PATH = "C:\Program Files\Docker\Docker\resources\bin;$env:PATH"
    $DockerExe = Get-Command docker -ErrorAction SilentlyContinue
}

if ($DockerExe) {
    & docker info >$null 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Starting Docker Desktop..."
        & docker desktop start
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Seconds 2
            & docker info >$null 2>&1
            if ($LASTEXITCODE -eq 0) { break }
        }
    }
    Write-Host "Checking infrastructure services (Postgres & Redis)..."
    & docker compose up -d
    if ($LASTEXITCODE -ne 0) {
        throw "docker compose up -d failed with exit code $LASTEXITCODE. Ensure Docker Desktop is running."
    }
    for ($i = 0; $i -lt 20; $i++) {
        & docker exec congen_db pg_isready -U postgres -d congen >$null 2>&1
        $pgReady = $LASTEXITCODE
        & docker exec congen_redis redis-cli ping >$null 2>&1
        $rdReady = $LASTEXITCODE
        if ($pgReady -eq 0 -and $rdReady -eq 0) { break }
        Start-Sleep -Seconds 1
    }
} else {
    Write-Host "WARNING: Docker not found. Ensure PostgreSQL (5432) and Redis (6379) are running locally."
}

# Check Ollama local LLM daemon
$OllamaExe = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $OllamaExe -and (Test-Path "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe")) {
    $OllamaExe = Get-Item "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe"
}
if ($OllamaExe) {
    try {
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2
    } catch {
        Write-Host "Starting Ollama daemon..."
        Start-Process -FilePath $OllamaExe.FullName -ArgumentList "serve" -WindowStyle Hidden
        Start-Sleep -Seconds 2
    }
}

# Check optional NVIDIA GPU power cap (helpful on RTX 5090 desktops to avoid PSU OCP trips)
if ($env:WAN_GPU_POWER_LIMIT_W -and ($env:WAN_GPU_POWER_LIMIT_W -match '^\d+$')) {
    $NvidiaSmi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
    if ($NvidiaSmi) {
        $IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
        if ($IsAdmin) {
            Write-Host "Applying NVIDIA GPU power limit: $($env:WAN_GPU_POWER_LIMIT_W)W..."
            & $NvidiaSmi.Source -pl $env:WAN_GPU_POWER_LIMIT_W | Out-Null
        } else {
            Write-Host "Note: Power limit WAN_GPU_POWER_LIMIT_W=$($env:WAN_GPU_POWER_LIMIT_W)W requires Administrator PowerShell ('nvidia-smi -pl $($env:WAN_GPU_POWER_LIMIT_W)')."
        }
    }
}

# 2. Verify / Initialize DB schema via Alembic
Write-Host "Verifying database schema..."
& $VenvPython (Join-Path $RootDir "apps\api\app\db\init_db.py")
if ($LASTEXITCODE -ne 0) {
    throw "Database initialization failed with exit code $LASTEXITCODE."
}

# 3. Start ARQ Pipeline Worker in background
Write-Host "Starting ARQ Pipeline Background Worker..."
$WorkerProc = Start-Process -FilePath $VenvPython -ArgumentList "-m", "app.workflows.task_queue" -WorkingDirectory $RootDir -NoNewWindow -PassThru

Write-Host "=================================================="
Write-Host "All services online!"
Write-Host "Web Dashboard:   http://127.0.0.1:$Port"
Write-Host "API Docs:        http://127.0.0.1:$Port/docs"
Write-Host "Worker PID:      $($WorkerProc.Id)"
Write-Host "Press Ctrl+C to stop all services."
Write-Host "=================================================="

try {
    & $VenvPython -m uvicorn app.main:app --host 127.0.0.1 --port $Port
} finally {
    Write-Host "Shutting down ConGen AI Content Factory..."
    if ($WorkerProc -and -not $WorkerProc.HasExited) {
        Stop-Process -Id $WorkerProc.Id -Force -ErrorAction SilentlyContinue
    }
    Write-Host "Shutdown complete."
}
