# Ferma Lumen Studio e l'eventuale engine in esecuzione.
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
# Shell nativa: stessa uscita del menu della tray (scarica il modello e chiude il backend che ha avviato).
$exe = Join-Path $root 'desktop\src-tauri\target\release\lumen-desktop.exe'
if ((Get-Process lumen-desktop -ErrorAction SilentlyContinue) -and (Test-Path $exe)) {
  & $exe --quit
  for ($i = 0; $i -lt 30 -and (Get-Process lumen-desktop -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Milliseconds 500 }
}
# Porta del backend: quella scritta dal backend stesso, se diversa da 8890 (porta occupata all'avvio).
$ports = @(8890, 8091, 8093)
$run = Join-Path $root 'data\run\backend.json'
if (Test-Path $run) {
  try { $ports += (Get-Content $run -Raw | ConvertFrom-Json).port } catch {}
}
foreach ($port in ($ports | Select-Object -Unique)) {
  Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
}
$strata = Get-Command strata -ErrorAction SilentlyContinue
if ($strata) { & $strata.Source launch --stop 2>$null | Out-Null }
Write-Host 'Lumen Studio fermato.'
