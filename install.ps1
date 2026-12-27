param(
    [switch]$Minimal,
    [switch]$NoPause
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

Write-Host ""
Write-Host "ARAM: Mayhem DSH plugin - Python setup" -ForegroundColor Cyan
Write-Host "Plugin folder: $root"
Write-Host ""

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    Write-Host "Python was not found. Install Python 3.11+ and enable 'Add python.exe to PATH'." -ForegroundColor Red
    if (-not $NoPause) { Read-Host "Press Enter to close" }
    exit 1
}

& $python.Source -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
if ($LASTEXITCODE -ne 0) {
    Write-Host "Python 3.11 or newer is required." -ForegroundColor Red
    if (-not $NoPause) { Read-Host "Press Enter to close" }
    exit 1
}

$requirements = if ($Minimal) { "requirements-core.txt" } else { "requirements-dsh.txt" }
Write-Host "Installing $requirements (network required, first install can take several minutes)..." -ForegroundColor Yellow
& $python.Source -m pip install -r (Join-Path $root $requirements)
if ($LASTEXITCODE -ne 0) {
    Write-Host "pip install failed. Check the network and the Python installation." -ForegroundColor Red
    if (-not $NoPause) { Read-Host "Press Enter to close" }
    exit 1
}

& $python.Source -c "import requests, psutil, websockets, PySide6; print('Core Python dependencies: OK')"
if ($LASTEXITCODE -ne 0) {
    Write-Host "A core dependency is missing. Re-run the installer without -Minimal." -ForegroundColor Red
    if (-not $NoPause) { Read-Host "Press Enter to close" }
    exit 1
}

Write-Host ""
Write-Host "Dependencies installed." -ForegroundColor Green
Write-Host "Next steps:" -ForegroundColor Cyan
Write-Host "  1. Open DeepSeek Harness."
Write-Host "  2. Open Plugins -> Add plugin."
Write-Host "  3. Select this folder: $root"
Write-Host "  4. Enable the bundle, then open a new session or refresh the page."
Write-Host ""
Write-Host "If Python is not on the DSH PATH, edit cordis.patch.yml and set pythonPath to:"
Write-Host "  $($python.Source)"
Write-Host ""
if (-not $Minimal) {
    Write-Host "Full profile includes screen OCR. The first OCR scan loads a local model and may take a few seconds."
} else {
    Write-Host "Minimal profile: icon, page, data and LCU state work; screen OCR is disabled."
}
Write-Host "Game display: use Borderless or Windowed, not exclusive Fullscreen."
Write-Host "Data licence: CC BY-NC 4.0, non-commercial use only."
if (-not $NoPause) { Read-Host "Press Enter to close" }
