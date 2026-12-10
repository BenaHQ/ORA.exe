# Avvia Lumen Studio: prepara l'ambiente (solo la prima volta), avvia il server e apre l'app.
# -Desktop: shell nativa (Tauri + WebView2, browser integrato nativo), in prova; senza, l'avvio di sempre.
param([switch]$NoBrowser, [switch]$Rebuild, [switch]$Desktop)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
# L'ambiente Python sta in un percorso corto: Windows non carica DLL da percorsi oltre 260 caratteri.
$env:UV_PROJECT_ENVIRONMENT = Join-Path $env:LOCALAPPDATA 'LumenStudio\venv'
$port = 8890

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  Write-Host "Serve 'uv' (https://docs.astral.sh/uv/). Installalo con: irm https://astral.sh/uv/install.ps1 | iex" -ForegroundColor Yellow
  exit 1
}

Push-Location (Join-Path $root 'backend')
if (-not (Test-Path (Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts\python.exe'))) {
  Write-Host 'Preparo l''ambiente Python…' -ForegroundColor Cyan
  uv sync
}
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

if ($Desktop) {
  $exe = Join-Path $root 'desktop\src-tauri\target\release\lumen-desktop.exe'
  if ($Rebuild -or -not (Test-Path $exe)) {
    $cargo = Get-Command cargo -ErrorAction SilentlyContinue
    if (-not $cargo -and (Test-Path "$env:USERPROFILE\.cargo\bin\cargo.exe")) { $cargo = Get-Item "$env:USERPROFILE\.cargo\bin\cargo.exe" }
    if (-not $cargo) {
      Write-Host 'Per la shell nativa serve Rust (rustup). Avvio come di consueto.' -ForegroundColor Yellow
      $Desktop = $false
    } else {
      Write-Host 'Compilo la shell nativa…' -ForegroundColor Cyan
      Push-Location (Join-Path $root 'desktop\src-tauri')
      & $cargo.Source build --release
      Pop-Location
    }
  }
  if ($Desktop) {
    # La shell riconosce un backend già attivo (e lo lascia attivo all'uscita) oppure ne avvia uno suo.
    Start-Process -FilePath $exe -WorkingDirectory $root
    exit 0
  }
}

$busy = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if (-not $busy) {
  Write-Host "Avvio Lumen Studio su http://127.0.0.1:$port" -ForegroundColor Green
  $log = Join-Path $env:LOCALAPPDATA 'LumenStudio\server.log'
  Start-Process -WindowStyle Hidden -FilePath 'uv' -ArgumentList @('run', '--project', (Join-Path $root 'backend'), 'python', '-m', 'lumen.main') `
    -WorkingDirectory (Join-Path $root 'backend') -RedirectStandardError $log
  for ($i = 0; $i -lt 60; $i++) {
    try { Invoke-RestMethod "http://127.0.0.1:$port/api/settings" -TimeoutSec 1 | Out-Null; break } catch { Start-Sleep -Milliseconds 500 }
  }
}

if (-not $NoBrowser) {
  $url = "http://127.0.0.1:$port"
  $chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
  # Finestra "app" senza barre del browser, come un'applicazione desktop.
  if ($chrome) { Start-Process $chrome "--app=$url --window-size=1440,920" } else { Start-Process $url }
}
