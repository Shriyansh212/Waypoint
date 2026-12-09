# Usage: scripts\dev.ps1 [db|api|web|all]   (default: all)
param([ValidateSet("db", "api", "web", "all")][string]$Target = "all")

$root = Split-Path -Parent $PSScriptRoot

function Start-Db  { docker compose -f "$root\docker-compose.yml" up -d mongo }
function Start-Api { Set-Location "$root\backend"; uv run uvicorn app.main:app --reload --port 8000 }
function Start-Web {
    Set-Location "$root\frontend"
    if (-not (Test-Path node_modules)) { npm install }
    npm run dev
}

switch ($Target) {
    "db"  { Start-Db }
    "api" { Start-Api }
    "web" { Start-Web }
    "all" {
        Start-Db
        Start-Process powershell -ArgumentList "-NoExit", "-File", "$PSCommandPath", "api"
        Start-Process powershell -ArgumentList "-NoExit", "-File", "$PSCommandPath", "web"
    }
}
