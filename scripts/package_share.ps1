param(
    [string]$OutputDir = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $OutputDir) { $OutputDir = Join-Path $root "dist" }
$manifest = Get-Content (Join-Path $root "package.json") -Raw | ConvertFrom-Json
$version = [string]$manifest.version
$stage = Join-Path $OutputDir "aram-mayhem-assistant"

if (-not (Test-Path $OutputDir)) { New-Item -ItemType Directory -Path $OutputDir | Out-Null }
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Path $stage | Out-Null

$files = @(
    "package.json",
    "cordis.patch.yml",
    "index.js",
    "client.js",
    "icon.svg",
    "README.md",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "requirements-dsh.txt",
    "requirements-core.txt",
    "install.ps1",
    "install.bat",
    "INSTALL.zh-CN.txt"
)
foreach ($file in $files) {
    $source = Join-Path $root $file
    if (-not (Test-Path $source)) { throw "Missing required file: $file" }
    Copy-Item $source (Join-Path $stage $file) -Force
}

foreach ($dir in @("locale", "docs")) {
    $source = Join-Path $root $dir
    if (Test-Path $source) {
        Copy-Item $source (Join-Path $stage $dir) -Recurse -Force
    }
}

New-Item -ItemType Directory -Path (Join-Path $stage "scripts") | Out-Null
foreach ($script in @("dsh_service.py", "desktop_overlay.py")) {
    Copy-Item (Join-Path $root "scripts\$script") (Join-Path $stage "scripts\$script") -Force
}

Copy-Item (Join-Path $root "src") (Join-Path $stage "src") -Recurse -Force
Get-ChildItem (Join-Path $stage "src") -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force
Get-ChildItem (Join-Path $stage "src") -Recurse -File -Include "*.pyc", "*.pyo" -ErrorAction SilentlyContinue |
    Remove-Item -Force

New-Item -ItemType Directory -Path (Join-Path $stage "data") | Out-Null
Copy-Item (Join-Path $root "data\seed_16.23.json") (Join-Path $stage "data\seed_16.23.json") -Force
if (Test-Path (Join-Path $root "data\README.md")) {
    Copy-Item (Join-Path $root "data\README.md") (Join-Path $stage "data\README.md") -Force
}
New-Item -ItemType Directory -Path (Join-Path $stage "config") | Out-Null
Copy-Item (Join-Path $root "config\settings.json") (Join-Path $stage "config\settings.json") -Force

$required = @(
    "package.json",
    "cordis.patch.yml",
    "index.js",
    "client.js",
    "scripts\dsh_service.py",
    "scripts\desktop_overlay.py",
    "src\core\settings.py",
    "src\data\store.py",
    "src\lcu\connector.py",
    "data\seed_16.23.json",
    "config\settings.json",
    "install.ps1",
    "INSTALL.zh-CN.txt"
)
foreach ($relative in $required) {
    if (-not (Test-Path (Join-Path $stage $relative))) { throw "Package validation failed: $relative" }
}

$leaks = Get-ChildItem $stage -Recurse -Force | Where-Object {
    $_.Name -in @("__pycache__", ".pytest_cache", ".ruff_cache", "overlay.pid", "overlay.lock", "overlay_pref.json", "overlay_state.json") -or
    $_.Name -like "*.sqlite3*" -or $_.Name -like "*.log"
}
if ($leaks) {
    throw ("Runtime files leaked into package: " + (($leaks | ForEach-Object { $_.FullName }) -join ", "))
}

$zip = Join-Path $OutputDir "aram-mayhem-assistant-$version.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path $stage -DestinationPath $zip -CompressionLevel Optimal
$hash = Get-FileHash $zip -Algorithm SHA256

Write-Host "Package: $zip" -ForegroundColor Green
Write-Host "Size:    $([math]::Round((Get-Item $zip).Length / 1MB, 2)) MB"
Write-Host "SHA256:  $($hash.Hash)"
Write-Host "Stage:   $stage"
