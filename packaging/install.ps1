$ErrorActionPreference = "Stop"

# One-click Windows installer for Dionix (CLI + Beginner GUI + Start Menu shortcut).
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Target = "dionix"
foreach ($cand in @($ScriptDir, (Split-Path -Parent $ScriptDir), (Split-Path -Parent (Split-Path -Parent $ScriptDir)))) {
    if ($cand -and (Test-Path (Join-Path $cand "pyproject.toml"))) {
        $Target = $cand
        break
    }
}

Write-Host "=== Dionix Windows Installer ===" -ForegroundColor Cyan

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv package manager..."
    irm https://astral.sh/uv/install.ps1 | iex
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "Installing dionix and dionix-gui from $Target..."
uv tool install --force $Target

if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        $ans = Read-Host "ffmpeg not found (needed for MP3/MP4 conversion). Install via winget? [Y/n]"
        if ($ans -eq "" -or $ans -match "^[Yy]") {
            winget install --id Gyan.FFmpeg -e --accept-package-agreements --accept-source-agreements
        }
    } else {
        Write-Host "Tip: Install ffmpeg later via: winget install Gyan.FFmpeg" -ForegroundColor Yellow
    }
}

Write-Host "Adding Start Menu shortcut..."
dionix install-desktop

Write-Host ""
Write-Host "Installed! Launch 'dionix-gui' from Start Menu or run 'dionix --help' in Terminal/CMD." -ForegroundColor Green
