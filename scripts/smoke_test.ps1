# Windows wrapper for the cross-platform smoke test.
# Usage:  .\scripts\smoke_test.ps1            (all checks)
#         .\scripts\smoke_test.ps1 --skip-ai  (core banking only)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
python (Join-Path $root "scripts\smoke_test.py") @args
exit $LASTEXITCODE
