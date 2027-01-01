<#
  Put the cloud copy into read-only standby (laptop = the main copy, backend/app/cloud_sync.py), or take it back out.

  Standby (default):
    - Cloud Run dm-api-<env>: READ_ONLY=true (only signing in works), AUTOMATION_ENABLED=false (no jobs, no posting,
      no videos), CPU only while a request runs, 1 vCPU / 1 GiB, no instance kept warm, at most 2.
    - Cloud Scheduler jobs of the environment: paused (kept, with their schedule).
    - Cloud Tasks queue dm-tick-<env>: paused (kept).
  Nothing is deleted: the service, its secrets, the jobs and the queue all stay, ready for -Undo.

  Use:   .\infra\gcp\cloud-standby.ps1              (UAT)
         .\infra\gcp\cloud-standby.ps1 -Undo        (the cloud runs everything again; stop the laptop's automation first)
         .\infra\gcp\cloud-standby.ps1 -Target prod
  Needs: Google Cloud CLI signed in (gcloud auth login).
#>
param(
  [ValidateSet("uat", "prod")] [string]$Target = "uat",
  [switch]$Undo
)
$ErrorActionPreference = "Stop"
$Project = "hrp-digital-marketing"
$Region = "asia-southeast1"
$Svc = "dm-api-$Target"
$Queue = "dm-tick-$Target"

function Step($t) { Write-Host ""; Write-Host "==> $t" -ForegroundColor Cyan }
function Run { param([string[]]$ArgList) & gcloud @ArgList; if ($LASTEXITCODE -ne 0) { Write-Host "gcloud $($ArgList[0..2] -join ' ') failed" -ForegroundColor Yellow } }

gcloud config set project $Project --quiet | Out-Null

if (-not $Undo) {
  Step "Cloud Run $Svc -> read-only copy, no jobs, scales to zero"
  Run @("run", "services", "update", $Svc, "--region", $Region, "--quiet",
        "--update-env-vars", "READ_ONLY=true,AUTOMATION_ENABLED=false",
        "--cpu-throttling", "--cpu", "1", "--memory", "1Gi", "--min-instances", "0", "--max-instances", "2")
} else {
  Step "Cloud Run $Svc -> full service again"
  Run @("run", "services", "update", $Svc, "--region", $Region, "--quiet",
        "--update-env-vars", "READ_ONLY=false,AUTOMATION_ENABLED=true",
        "--cpu", "2", "--memory", "4Gi", "--max-instances", "3")
}

Step "Cloud Scheduler jobs ($Target)"
$jobs = @(gcloud scheduler jobs list --location $Region --format "value(name)" 2>$null | Where-Object { $_ -match "-$Target$" })
if (-not $jobs) { Write-Host "    none found in $Region" }
foreach ($j in $jobs) {
  $name = ($j -split "/")[-1]
  if ($Undo) { Run @("scheduler", "jobs", "resume", $name, "--location", $Region, "--quiet") }
  else { Run @("scheduler", "jobs", "pause", $name, "--location", $Region, "--quiet") }
  Write-Host "    $name $(if ($Undo) { 'resumed' } else { 'paused' })"
}

Step "Cloud Tasks queue $Queue"
$q = gcloud tasks queues describe $Queue --location $Region --format "value(name)" 2>$null
if ($q) {
  if ($Undo) { Run @("tasks", "queues", "resume", $Queue, "--location", $Region, "--quiet") }
  else { Run @("tasks", "queues", "pause", $Queue, "--location", $Region, "--quiet") }
  Write-Host "    $(if ($Undo) { 'resumed' } else { 'paused' })"
} else { Write-Host "    not found (nothing to do)" }

Write-Host ""
if ($Undo) {
  Write-Host "The cloud runs everything again. Set AUTOMATION_ENABLED=false in the laptop's .env so jobs don't run twice." -ForegroundColor Green
} else {
  Write-Host "Standby: the cloud is a read-only copy and runs nothing on its own." -ForegroundColor Green
  Write-Host "Neon: in the Neon console -> dm-uat -> Branches -> main -> compute -> Edit, set 'Scale to zero' after 5 minutes"
  Write-Host "(it then sleeps except during the daily copy and while someone looks at the cloud copy)."
}
