param(
    [switch]$SkipDeploy
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

Write-Host "=== Tournament Draft Bot -> Railway ===" -ForegroundColor Cyan

if (-not (Get-Command railway -ErrorAction SilentlyContinue)) {
    Write-Host "Railway CLI ne ustanovlen. Sm. DEPLOY.md" -ForegroundColor Red
    exit 1
}

$envFile = Join-Path $ProjectRoot ".env"
if (-not (Test-Path $envFile)) {
    Write-Host ".env ne nayden" -ForegroundColor Red
    exit 1
}

$tokenLine = Get-Content $envFile | Where-Object { $_ -match '^DISCORD_TOKEN=' } | Select-Object -First 1
$token = $tokenLine -replace '^DISCORD_TOKEN=', ''
if (-not $token -or $token -eq 'your_bot_token_here') {
    Write-Host "Ukazhite DISCORD_TOKEN v .env" -ForegroundColor Red
    exit 1
}

$gitAvailable = [bool](Get-Command git -ErrorAction SilentlyContinue)
try {
    $dirty = $null
    if ($gitAvailable) {
        $dirty = git status --porcelain -- . ':(exclude)deploy.sha' 2>$null
    }
    if ($dirty) {
        Write-Host "Rabochee derevogryaznoe - kommit ili uberite izmeneniya pered deploy:" -ForegroundColor Red
        $dirty | ForEach-Object { Write-Host "  $_" }
        exit 1
    }
} catch {
    Write-Host "Ne udalos proverit sostoyanie git - deploy.sha = unknown" -ForegroundColor Yellow
}

railway whoami 2>$null
if ($LASTEXITCODE -ne 0) {
    railway login
}

if (-not (Test-Path (Join-Path $ProjectRoot ".railway"))) {
    railway init --name tournament-draft-bot
}

Write-Host "Ustanovka peremennykh..." -ForegroundColor Yellow
railway variables --set "DISCORD_TOKEN=$token" --set "DATA_DIR=/app/data"

Write-Host ""
Write-Host "V Railway dobavte Volume: Mount Path = /app/data" -ForegroundColor Magenta
Write-Host ""

if ($SkipDeploy) { exit 0 }

Write-Host "Deploy..." -ForegroundColor Green
$sha = $null
try {
    if ($gitAvailable) {
        $candidate = git rev-parse HEAD 2>$null
        if ("$candidate" -match '^[0-9a-fA-F]{40}$') {
            $sha = "$candidate".Trim()
        }
    }
} catch {
    $sha = $null
}

if ($sha) {
    [System.IO.File]::WriteAllText(
        "deploy.sha",
        $sha.Trim(),
        [System.Text.Encoding]::ASCII
    )
} else {
    [System.IO.File]::WriteAllText(
        "deploy.sha",
        "unknown",
        [System.Text.Encoding]::ASCII
    )
}

railway up --detach

Write-Host "Gotovo. Logi: railway logs" -ForegroundColor Green
