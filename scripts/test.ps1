# Runs the backend test suite. Extra args go to pytest.
$root = Split-Path -Parent $PSScriptRoot
Set-Location "$root\backend"
uv run pytest @args
exit $LASTEXITCODE
