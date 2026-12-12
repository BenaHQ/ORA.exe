# Avvia Lumen Studio dal repo (sviluppo): prepara l'ambiente, compila interfaccia e shell se serve, apre l'app.
# L'app installata non ha bisogno di questo script: si avvia dal menu Start.
#  -Rebuild    ricompila interfaccia e shell desktop
#  -NoBrowser  solo il server su http://127.0.0.1:8890, senza finestra (debug)
param([switch]$NoBrowser, [switch]$Rebuild)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
# L'ambiente Python sta in un percorso corto: Windows non carica DLL da percorsi oltre 260 caratteri.
$env:UV_PROJECT_ENVIRONMENT = Join-Path $env:LOCALAPPDATA 'LumenStudio\venv'

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  Write-Host "Serve 'uv' (https://docs.astral.sh/uv/). Installalo con: irm https://astral.sh/uv/install.ps1 | iex" -ForegroundColor Yellow
  exit 1
}

# Allinea il venv a uv.lock (veloce se è già a posto).
Push-Location (Join-Path $root 'backend')
uv sync --quiet
Pop-Location

$dist = Join-Path $root 'frontend\dist\index.html'
if ($Rebuild -or -not (Test-Path $dist)) {
  Write-Host 'Compilo l''interfaccia…' -ForegroundColor Cyan
  Push-Location (Join-Path $root 'frontend')
  # npm.cmd e non npm: npm.ps1 è bloccato se l'esecuzione di script è disabilitata
  if (-not (Test-Path 'node_modules')) { npm.cmd install }
  npm.cmd run build
  Pop-Location
}

if ($NoBrowser) {
  Write-Host 'Lumen Studio (solo server) su http://127.0.0.1:8890 — Ctrl+C per fermarlo' -ForegroundColor Green
  Push-Location (Join-Path $root 'backend')
  try { uv run python -m lumen.main } finally { Pop-Location }
  exit 0
}

$exe = Join-Path $root 'desktop\src-tauri\target\release\lumen-desktop.exe'
if ($Rebuild -or -not (Test-Path $exe)) {
  $cargo = Get-Command cargo -ErrorAction SilentlyContinue
  if (-not $cargo -and (Test-Path "$env:USERPROFILE\.cargo\bin\cargo.exe")) { $cargo = Get-Item "$env:USERPROFILE\.cargo\bin\cargo.exe" }
  if (-not $cargo) {
    Write-Host 'Per compilare l''app serve Rust: winget install Rustlang.Rustup (e i Visual Studio Build Tools con "Sviluppo desktop C++").' -ForegroundColor Yellow
    exit 1
  }
  Write-Host 'Compilo l''app desktop…' -ForegroundColor Cyan
  Push-Location (Join-Path $root 'desktop\src-tauri')
  & $cargo.Source build --release
  $failed = $LASTEXITCODE
  Pop-Location
  if ($failed) { exit $failed }
}

# La shell riconosce un backend già attivo (e lo lascia attivo all'uscita) oppure ne avvia uno suo.
Start-Process -FilePath $exe -WorkingDirectory $root
