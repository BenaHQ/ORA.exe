# Ferma Lumen Studio e l'eventuale engine in esecuzione.
foreach ($port in 8890, 8091) {
  Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
}
$strata = Get-Command strata -ErrorAction SilentlyContinue
if ($strata) { & $strata.Source launch --stop 2>$null | Out-Null }
Write-Host 'Lumen Studio fermato.'
