# Prepara i file che finiscono nell'installer: interfaccia compilata, runtime Python completo (interprete
# autonomo + librerie del backend, versioni da backend/uv.lock), sorgenti del backend senza cache.
# Lo esegue `npm run build` in desktop/ (beforeBuildCommand di tauri.bundle.conf.json); si puo' lanciare a mano.
# Serve uv solo qui, sul PC che crea l'installer: l'app installata non scarica niente all'avvio.
$ErrorActionPreference = 'Stop'
$desktop = Split-Path -Parent $PSScriptRoot
$root = Split-Path -Parent $desktop
$build = Join-Path $desktop 'build'
$PythonVersion = '3.12'

function Invoke-Checked([string]$what, [scriptblock]$cmd) {
  & $cmd
  if ($LASTEXITCODE) { throw "$what non riuscito (codice $LASTEXITCODE)" }
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { throw "Serve uv per creare l'installer: https://docs.astral.sh/uv/" }
# Certificati di Windows anche per uv (antivirus e proxy che ispezionano HTTPS); niente configurazioni utente.
$env:UV_SYSTEM_CERTS = '1'
$env:UV_NO_CONFIG = '1'

# 1. Interfaccia
Push-Location (Join-Path $root 'frontend')
try {
  if (-not (Test-Path 'node_modules')) { Invoke-Checked 'npm ci' { npm.cmd ci --no-audit --no-fund } }
  Invoke-Checked "Compilazione dell'interfaccia" { npm.cmd run build }
} finally { Pop-Location }

# 2. Runtime Python, ricostruito solo se cambiano dipendenze o versione
$runtime = Join-Path $build 'runtime'
$python = Join-Path $runtime 'python\python.exe'
$stampFile = Join-Path $runtime 'lumen-runtime.txt'
$lock = Join-Path $root 'backend\uv.lock'
$stamp = "python $PythonVersion; lock $((Get-FileHash $lock -Algorithm SHA256).Hash)"
$current = if (Test-Path $stampFile) { (Get-Content $stampFile -Raw).Trim() } else { '' }
if (-not (Test-Path $python) -or $current -ne $stamp) {
  Write-Host "Preparo il runtime Python $PythonVersion..."
  New-Item -ItemType Directory -Force $build | Out-Null
  if (Test-Path $runtime) { Remove-Item $runtime -Recurse -Force }
  $downloads = Join-Path $build 'python-download'
  Invoke-Checked 'Download di Python' { uv python install $PythonVersion --install-dir $downloads --no-bin --no-registry }
  # La cartella con la versione completa (cpython-3.12.N-...), non il collegamento cpython-3.12-...
  $source = Get-ChildItem $downloads -Directory | Where-Object { $_.Name -match "^cpython-$([regex]::Escape($PythonVersion))\.\d+-windows-x86_64" -and -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) } |
    Sort-Object Name -Descending | Select-Object -First 1
  if (-not $source) { throw "Python $PythonVersion non trovato in $downloads" }
  New-Item -ItemType Directory -Force $runtime | Out-Null
  Copy-Item $source.FullName (Join-Path $runtime 'python') -Recurse
  # Interprete privato dell'app: le librerie si installano direttamente al suo interno.
  Remove-Item (Join-Path $runtime 'python\Lib\EXTERNALLY-MANAGED') -ErrorAction SilentlyContinue
  $requirements = Join-Path $build 'requirements.txt'
  Push-Location (Join-Path $root 'backend')
  try {
    Invoke-Checked 'Esportazione delle dipendenze' { uv export --frozen --no-hashes --no-emit-project --no-dev --format requirements.txt -o $requirements --quiet }
  } finally { Pop-Location }
  Invoke-Checked 'Installazione delle librerie' { uv pip install --python $python --link-mode copy --compile-bytecode -r $requirements --quiet }
  Invoke-Checked 'Verifica del runtime' { & $python -c "import fastapi, uvicorn, httpx, truststore, pydantic, PIL; print('runtime ok')" }
  Set-Content $stampFile $stamp
}

# 3. Niente cache Python dei sorgenti nell'installer
Get-ChildItem (Join-Path $root 'backend\lumen') -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
