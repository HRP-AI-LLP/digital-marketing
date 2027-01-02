<#
  Deploy HRP Digital Marketing Studio from your computer (instead of GitHub Actions).
  Does what .github/workflows/deploy.yml does: builds the API image (in Google Cloud Build, no Docker needed here),
  runs the database migrations, puts the new version on Cloud Run (tested before it gets traffic), then builds and
  publishes the website to Cloudflare. The service's settings (env vars, secrets, CPU, schedule) stay as they are.

  Use:   .\deploy.ps1            (UAT: uat-dm.hrpai.in)
         .\deploy.ps1 -Target prod      (production: dm.hrpai.in, asks to confirm)
         .\deploy.ps1 -SkipFrontend / -SkipBackend
  Needs, once: Google Cloud CLI signed in (gcloud auth login) and Cloudflare signed in (npx wrangler login).
#>
param(
  [ValidateSet("uat", "prod")] [string]$Target = "uat",
  [switch]$SkipBackend,
  [switch]$SkipFrontend
)
$ErrorActionPreference = "Stop"
$Project = "hrp-digital-marketing"
$Region = "asia-southeast1"
$EnvName = $Target
$WranglerEnv = if ($Target -eq "prod") { "production" } else { "uat" }
$SiteHost = if ($Target -eq "prod") { "dm.hrpai.in" } else { "uat-dm.hrpai.in" }
$Svc = "dm-api-$EnvName"
$S = "dm-$EnvName"
$Root = $PSScriptRoot
Set-Location $Root

function Step($t) { Write-Host ""; Write-Host "==> $t" -ForegroundColor Cyan }
function Fail($t) { Write-Host $t -ForegroundColor Red; exit 1 }
function Run { param([string]$Exe, [string[]]$ArgList) & $Exe @ArgList; if ($LASTEXITCODE -ne 0) { Fail "$Exe failed (exit $LASTEXITCODE)." } }

if ($Target -eq "prod") {
  $ok = Read-Host "Deploy to PRODUCTION (dm.hrpai.in)? Type yes"
  if ($ok -ne "yes") { Fail "Stopped." }
}

Step "Checking the tools"
if (-not (Get-Command gcloud -ErrorAction SilentlyContinue)) { Fail "Google Cloud CLI not found: https://cloud.google.com/sdk/docs/install , then run: gcloud auth login" }
$acct = (gcloud auth list --filter=status:ACTIVE --format="value(account)") -join ""
if (-not $acct) { Fail "Sign in first: gcloud auth login" }
Write-Host "Google Cloud account: $acct"
gcloud config set project $Project --quiet | Out-Null

$sha = (git rev-parse --short=12 HEAD).Trim()
$dirty = (git status --porcelain) -ne $null
$tag = if ($dirty) { "$sha-local-" + (Get-Date -Format "MMddHHmm") } else { $sha }
if ($dirty) { Write-Host "Note: you have changes that aren't committed; they are deployed too (tag $tag)." -ForegroundColor Yellow }

if (-not $SkipBackend) {
  $Image = "$Region-docker.pkg.dev/$Project/dm/api:$tag"

  Step "Building the API image in Google Cloud Build (5-10 minutes)"
  Run gcloud @("builds", "submit", "--config", "infra/cloudbuild.yaml", "--substitutions", "_IMAGE=$Image", "--region", $Region, ".")

  Step "Database migrations ($S)"
  $py = Join-Path $Root "backend\.venv\Scripts\python.exe"
  if (-not (Test-Path $py)) { Fail "backend\.venv not found: create it first (python -m venv backend\.venv; backend\.venv\Scripts\pip install -r backend\requirements.txt)" }
  $mig = (gcloud secrets versions access latest --secret "$S-migrator-url") -join ""
  $appdb = (gcloud secrets versions access latest --secret "$S-database-url") -join ""
  if (-not $mig -or -not $appdb) { Fail "Couldn't read the database secrets from Secret Manager." }
  $svcJson = gcloud run services describe $Svc --region $Region --format json | ConvertFrom-Json
  $envs = @{}; foreach ($e in $svcJson.spec.template.spec.containers[0].env) { if ($e.value) { $envs[$e.name] = $e.value } }
  $wake = if ($envs["WAKE_MODE"]) { $envs["WAKE_MODE"] } else { "daily" }
  $drt = if ($envs["DAILY_RUN_TIME"]) { $envs["DAILY_RUN_TIME"] } else { "10:07" }
  Push-Location (Join-Path $Root "backend")
  try {
    $env:MIGRATION_DATABASE_URL = $mig; $env:DATABASE_URL = $mig; $env:DB_NULL_POOL = "true"
    Run $py @("-m", "alembic", "upgrade", "head")
    $env:DATABASE_URL = $appdb
    Run $py @("-m", "app.cli", "ensure-app-role")
    if ($wake -ne "exact") {
      $env:WAKE_MODE = $wake; $env:DAILY_RUN_TIME = $drt
      & $py -m app.cli align-daily; if ($LASTEXITCODE -ne 0) { Write-Host "align-daily skipped" -ForegroundColor Yellow }
    }
  } finally {
    Remove-Item Env:MIGRATION_DATABASE_URL, Env:DATABASE_URL, Env:DB_NULL_POOL, Env:WAKE_MODE, Env:DAILY_RUN_TIME -ErrorAction SilentlyContinue
    $mig = $null; $appdb = $null
    Pop-Location
  }

  Step "Deploying the API to Cloud Run (no traffic yet)"
  $rc = "rc-" + ($tag.Substring(0, 7)) + ($(if ($dirty) { "-" + (Get-Date -Format "HHmm") } else { "" }))
  Run gcloud @("run", "deploy", $Svc, "--image", $Image, "--region", $Region, "--no-traffic", "--tag", $rc, "--quiet")
  $svcJson = gcloud run services describe $Svc --region $Region --format json | ConvertFrom-Json
  $rcUrl = ($svcJson.status.traffic | Where-Object { $_.tag -eq $rc }).url

  Step "Testing the new version ($rcUrl)"
  $healthy = $false
  for ($i = 0; $i -lt 6; $i++) {
    try { $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 60 "$rcUrl/api/v1/health?deep=1"; if ($r.StatusCode -eq 200) { $healthy = $true; break } } catch { }
    Start-Sleep -Seconds 10
  }
  if (-not $healthy) { Fail "The new version didn't pass its health check, so it gets no traffic. The old version keeps running." }

  Step "Switching traffic to the new version"
  Run gcloud @("run", "services", "update-traffic", $Svc, "--region", $Region, "--to-latest", "--quiet")
}

if (-not $SkipFrontend) {
  Step "Building and publishing the website (Cloudflare)"
  $apiUrl = (gcloud run services describe $Svc --region $Region --format "value(status.url)") -join ""
  Push-Location (Join-Path $Root "frontend")
  try {
    if (-not (Test-Path "node_modules")) { Run npm @("ci") }
    Run npm @("run", "build")
    # Laptop = the main copy (backend/app/cloud_sync.py): the Worker sends requests to the laptop's tunnel first.
    $laptopOrigin = ""
    $lj = Join-Path $Root "storage\_cloud\laptop.json"
    if ($Target -eq "uat" -and (Test-Path $lj)) { $laptopOrigin = "$((Get-Content $lj -Raw -Encoding UTF8 | ConvertFrom-Json).laptop_origin)".Trim() }
    if ($Target -eq "uat" -and -not $laptopOrigin) { $laptopOrigin = "https://studio.hrpai.in" }
    if ($laptopOrigin) { Write-Host "Requests go to the laptop first ($laptopOrigin); the cloud copy is the read-only fallback." }
    $wargs = @("--yes", "wrangler@4", "deploy", "--env", $WranglerEnv, "--var", "API_ORIGIN:$apiUrl")
    if ($laptopOrigin) { $wargs += @("--var", "LAPTOP_ORIGIN:$laptopOrigin") }
    Run npx $wargs
  } finally { Pop-Location }
}

Step "Checking https://$SiteHost"
for ($i = 0; $i -lt 10; $i++) {
  try { $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 30 "https://$SiteHost/api/v1/health?deep=1"; if ($r.StatusCode -eq 200) {
    Write-Host "Deployed and healthy: https://$SiteHost" -ForegroundColor Green
    $copy = $r.Headers["X-Studio-Copy"]; $why = $r.Headers["X-Studio-Laptop-Why"]
    if ($copy) { Write-Host "Answered by: $copy$(if ($why) { " ($why)" })" }
    exit 0 } } catch { }
  Start-Sleep -Seconds 15
}
Write-Host "Deployed, but https://$SiteHost didn't answer the health check yet. Open it in the browser in a minute." -ForegroundColor Yellow
