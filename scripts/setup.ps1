# One-time setup: virtualenv, hash-locked dependencies, verified Italian Vosk model, .env
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# SHA-256 of the official https://alphacephei.com/vosk/models/vosk-model-small-it-0.22.zip
$ModelZipSha256 = "9ec65e75861d1c6c2e457cccd932705340dcdf233f5b239f00733b4de0bf3267"
$ModelName = "vosk-model-small-it-0.22"

if (-not (Test-Path .venv)) { python -m venv .venv }
# --require-hashes: pip refuses any package whose hash is not in the lock file.
.\.venv\Scripts\python.exe -m pip install -q --require-hashes -r requirements.txt
if ($args -contains "-Dev") { .\.venv\Scripts\python.exe -m pip install -q --require-hashes -r requirements-dev.txt }

$model = "models\$ModelName"
if (-not (Test-Path $model)) {
    New-Item -ItemType Directory -Force models | Out-Null
    $zip = "models\$ModelName.zip"
    Write-Host "Downloading Vosk Italian model (~48 MB)..."
    Invoke-WebRequest "https://alphacephei.com/vosk/models/$ModelName.zip" -OutFile $zip
    $actual = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
    if ($actual -ne $ModelZipSha256) {
        Remove-Item $zip
        throw "Model download failed integrity check: expected $ModelZipSha256, got $actual"
    }
    Expand-Archive $zip -DestinationPath models
    Remove-Item $zip
}
# Per-file check against src/model_manifest.json (the app repeats it at every start).
.\.venv\Scripts\python.exe -I -c "import sys; sys.path.insert(0, r'$root'); from pathlib import Path; from src.integrity import verify_model; verify_model(Path(r'$root\$model')); print('Model integrity OK')"

if (-not (Test-Path .env)) { Copy-Item .env.example .env }
Write-Host "Done. Run: .\.venv\Scripts\python.exe main.py  (set the OpenRouter key from Settings)"
