# Ferma Lumen Studio e l'eventuale engine in esecuzione.
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
# Shell nativa: stessa uscita del menu della tray (scarica il modello e chiude il backend che ha avviato).
# Vale sia per l'exe compilato nel repo sia per l'app installata: si usa quello in esecuzione.
$running = Get-Process lumen-desktop -ErrorAction SilentlyContinue | Select-Object -First 1
if ($running -and $running.Path) {
  & $running.Path --quit
  for ($i = 0; $i -lt 30 -and (Get-Process lumen-desktop -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Milliseconds 500 }
}
# Porta del backend: quella scritta dal backend stesso, se diversa da 8890 (porta occupata all'avvio).
$ports = @(8890, 8091, 8093)
foreach ($run in (Join-Path $root 'data\run\backend.json'), (Join-Path $env:LOCALAPPDATA 'studio.lumen.desktop\data\run\backend.json')) {
  if (Test-Path $run) {
    try { $ports += (Get-Content $run -Raw | ConvertFrom-Json).port } catch {}
  }
}
foreach ($port in ($ports | Select-Object -Unique)) {
  Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
}
$strata = Get-Command strata -ErrorAction SilentlyContinue
if ($strata) { & $strata.Source launch --stop 2>$null | Out-Null }
Write-Host 'Lumen Studio fermato.'
