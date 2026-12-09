# Lints the backend: ruff check + ruff format --check. Pass -Fix to autofix and format.
param([switch]$Fix)
$root = Split-Path -Parent $PSScriptRoot
Set-Location "$root\backend"

if ($Fix) {
    uv run ruff check --fix .
    uv run ruff format .
    exit $LASTEXITCODE
}

uv run ruff check .
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv run ruff format --check .
exit $LASTEXITCODE
