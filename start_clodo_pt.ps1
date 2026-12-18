# Clodo PT — Lanceur Windows (local + accès mobile HTTPS via Tailscale Serve)
$ErrorActionPreference = "Continue"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RootDir

$Port = 8765
$PythonExe = Join-Path $RootDir ".venv\Scripts\python.exe"

if (-not (Test-Path $PythonExe)) {
    Write-Host "[Clodo PT] Environnement .venv introuvable. Création en cours..." -ForegroundColor Yellow
    python -m venv .venv
    & $PythonExe -m pip install -r requirements.txt
}

# Rafraîchir le PATH utilisateur pour détecter agy, claude et tailscale
$env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
$ExtraBins = @(
    "$env:LOCALAPPDATA\agy\bin",
    "$env:USERPROFILE\.local\bin",
    "$env:APPDATA\npm",
    "C:\Program Files\Tailscale"
)
foreach ($b in $ExtraBins) {
    if ((Test-Path $b) -and ($env:Path -notlike "*$b*")) {
        $env:Path = "$b;$env:Path"
    }
}

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Clodo PT — http://127.0.0.1:$Port" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green

$TailscaleExe = Get-Command tailscale -ErrorAction SilentlyContinue
if ($TailscaleExe) {
    Write-Host "[Tailscale] Activation de l'accès HTTPS privé (port $Port)..." -ForegroundColor Cyan
    & tailscale serve --bg $Port 2>&1 | Out-Null
    $StatusOut = & tailscale serve status 2>&1
    if ($StatusOut) {
        Write-Host $StatusOut -ForegroundColor Gray
    }
} else {
    Write-Host "[Tailscale] Non installé — accès local uniquement (http://127.0.0.1:$Port)." -ForegroundColor DarkYellow
}

Write-Host ""
Write-Host "Appuie sur Ctrl+C pour arrêter Clodo PT." -ForegroundColor DarkGray
& $PythonExe -m uvicorn app:app --host 127.0.0.1 --port $Port --workers 1
