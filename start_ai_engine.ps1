# Verified launcher for MEDORA AI Engine FastAPI server
# Pins C:\Users\merwi\anaconda3\python.exe (Python 3.13.9 with OR-Tools 9.15.6755,
# LangGraph 1.3.6, XGBoost 3.5.0, scikit-learn 1.7.2, FastAPI 0.141.1, Uvicorn 0.52.1).

param(
    [string]$HostAddr = "127.0.0.1",
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
$PythonExe = "C:\Users\merwi\anaconda3\python.exe"

if (-not (Test-Path $PythonExe)) {
    Write-Error "Verified Python 3.13.9 interpreter not found at: $PythonExe"
    exit 1
}

$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RepoRoot

Write-Host "Starting MEDORA AI Engine using: $PythonExe"
# Live Supabase PostgreSQL LangGraph checkpointing (pure-Python pg8000 + SSL CA).
# Set to "false" only if intentionally falling back to local PersistentSQLiteSaver for recovery.
if (-not $env:MEDORA_USE_PG_CHECKPOINTER) {
    $env:MEDORA_USE_PG_CHECKPOINTER = "true"
}
& $PythonExe --version
& $PythonExe -m uvicorn ai_engine_api.main:app --host $HostAddr --port $Port
