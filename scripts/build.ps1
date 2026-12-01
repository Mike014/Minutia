# Build a signed Windows release of Minutia.
#
#   .\scripts\build.ps1                       # self-signed certificate (portfolio / testing)
#   .\scripts\build.ps1 -PfxPath cert.pfx     # real code-signing certificate
#
# Output: dist\Minutia\ (signed Minutia.exe + verified model) and dist\SHA256SUMS.txt
param(
    [string]$PfxPath = "",
    [string]$TimestampServer = "http://timestamp.digicert.com"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = ".\.venv\Scripts\python.exe"

# Native tools write warnings to stderr; with ErrorActionPreference=Stop, PowerShell 5
# would treat them as fatal. Judge native commands by exit code only.
function Invoke-Py {
    $ErrorActionPreference = "Continue"
    & $py @args 2>&1 | ForEach-Object { "$_" }
    if ($LASTEXITCODE -ne 0) { throw "python $($args -join ' ') failed ($LASTEXITCODE)" }
}

# 1. Tests must pass before anything is built.
Invoke-Py -I -m pytest -q -p no:warnings

# 2. Model integrity before it is shipped.
Invoke-Py -I -c "import sys; sys.path.insert(0, r'$root'); from pathlib import Path; from src.integrity import verify_model; verify_model(Path(r'$root\models\vosk-model-small-it-0.22')); print('Model integrity OK')"

# 3. Freeze. onedir (not onefile): onefile unpacks to a user-writable temp folder at every start.
Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue
Invoke-Py -I -m PyInstaller --noconfirm --clean --windowed --name Minutia `
    --add-data "src\model_manifest.json;src" `
    --collect-binaries vosk --collect-binaries sqlcipher3 `
    --hidden-import keyring.backends.Windows `
    main.py | Select-Object -Last 3
Copy-Item -Recurse models\vosk-model-small-it-0.22 dist\Minutia\models\vosk-model-small-it-0.22
Copy-Item .env.example dist\Minutia\.env.example

# 4. Sign (Authenticode, SHA-256, timestamped so the signature outlives the certificate).
if ($PfxPath) {
    $cert = Get-PfxCertificate -FilePath $PfxPath
} else {
    $cert = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert | Where-Object Subject -eq "CN=Minutia Dev Signing" | Select-Object -First 1
    if (-not $cert) {
        $cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject "CN=Minutia Dev Signing" `
            -KeyAlgorithm RSA -KeyLength 3072 -HashAlgorithm SHA256 -CertStoreLocation Cert:\CurrentUser\My `
            -KeyExportPolicy NonExportable -NotAfter (Get-Date).AddYears(2)
    }
    Write-Warning "Self-signed certificate: Windows will show 'Unknown publisher'. Use -PfxPath for a trusted one."
}
# Sign the executable and every bundled PE file (DLL/PYD) that has no signature of
# its own. Files already signed by their vendor (Qt, Microsoft runtime...) keep it.
$pe = Get-ChildItem dist\Minutia -Recurse -File -Include *.exe, *.dll, *.pyd
$toSign = $pe | Where-Object { (Get-AuthenticodeSignature $_.FullName).Status -eq "NotSigned" }
foreach ($t in $toSign) {
    $sig = Set-AuthenticodeSignature -FilePath $t.FullName -Certificate $cert -HashAlgorithm SHA256 -TimestampServer $TimestampServer
    if ($sig.Status -notin @("Valid", "UnknownError")) { throw "Signing failed for $($t.Name): $($sig.StatusMessage)" }
}
Write-Host "Signed $($toSign.Count) PE files with $($cert.Subject)"
$unsigned = $pe | Where-Object { (Get-AuthenticodeSignature $_.FullName).Status -in @("NotSigned", "HashMismatch") }
if ($unsigned) { throw "Unsigned or broken PE files left: $($unsigned.Name -join ', ')" }

# 5. Release checksums.
Push-Location dist
Get-ChildItem -Recurse -File Minutia | Sort-Object FullName | ForEach-Object {
    $rel = $_.FullName.Substring((Get-Location).Path.Length + 1).Replace('\', '/')
    "{0}  {1}" -f (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower(), $rel
} | Set-Content -Encoding ascii SHA256SUMS.txt
Pop-Location
Write-Host "Done: dist\Minutia\Minutia.exe  +  dist\SHA256SUMS.txt"
