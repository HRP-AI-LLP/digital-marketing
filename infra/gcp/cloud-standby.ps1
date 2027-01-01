<#
  Put the cloud into standby: the laptop does the work, the cloud takes over only while the laptop is off
  (laptop and cloud share one database and one media bucket: python -m app.cli use-cloud-data on the laptop).

  Standby (default):
    - Cloud Run dm-api-<env>: fully usable (READ_ONLY=false) while the laptop is off, but videos wait for the laptop
      (VIDEOS_ON_LAPTOP=true); CPU only while a request runs, 1 vCPU / 2 GiB, no instance kept warm, at most 2.
    - Cloud Scheduler jobs of the environment: paused (kept, with their schedule): the laptop runs the routine work.
    - Cloud Tasks queue dm-tick-<env>: running, so work someone starts in the cloud still runs there.
  -ReadOnly: the cloud only shows the data (nothing can be changed there) and runs no jobs.
  Nothing is deleted: the service, its secrets, the jobs and the queue all stay, ready for -Undo.

  Use:   .\infra\gcp\cloud-standby.ps1              (UAT)
         .\infra\gcp\cloud-standby.ps1 -Undo        (the cloud runs everything again; stop the laptop's automation first)
         .\infra\gcp\cloud-standby.ps1 -Target prod
  Needs: Google Cloud CLI signed in (gcloud auth login).
#>
param(
  [ValidateSet("uat", "prod")] [string]$Target = "uat",
  [switch]$Undo,
  [switch]$ReadOnly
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
  $vars = if ($ReadOnly) { "READ_ONLY=true,AUTOMATION_ENABLED=false,VIDEOS_ON_LAPTOP=true" } else { "READ_ONLY=false,AUTOMATION_ENABLED=true,VIDEOS_ON_LAPTOP=true" }
  Step "Cloud Run $Svc -> standby ($(if ($ReadOnly) { 'read-only' } else { 'usable, videos wait for the laptop' })), scales to zero"
  Run @("run", "services", "update", $Svc, "--region", $Region, "--quiet", "--update-env-vars", $vars,
        "--cpu-throttling", "--cpu", "1", "--memory", "2Gi", "--min-instances", "0", "--max-instances", "2")
} else {
  Step "Cloud Run $Svc -> full service again"
  Run @("run", "services", "update", $Svc, "--region", $Region, "--quiet",
        "--update-env-vars", "READ_ONLY=false,AUTOMATION_ENABLED=true,VIDEOS_ON_LAPTOP=false",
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
  if ($Undo -or -not $ReadOnly) { Run @("tasks", "queues", "resume", $Queue, "--location", $Region, "--quiet") }
  else { Run @("tasks", "queues", "pause", $Queue, "--location", $Region, "--quiet") }
  Write-Host "    $(if ($Undo -or -not $ReadOnly) { 'running' } else { 'paused' })"
} else { Write-Host "    not found (nothing to do)" }

Write-Host ""
if ($Undo) {
  Write-Host "The cloud runs everything again, videos included (the laptop can keep running: jobs never run twice)." -ForegroundColor Green
} else {
  Write-Host "Standby: the laptop does the work; the cloud answers only while it's off$(if ($ReadOnly) { ' (read-only)' })." -ForegroundColor Green
  Write-Host "Neon: in the Neon console -> dm-uat -> Branches -> main -> compute -> Edit, set 'Scale to zero' after 5 minutes"
  Write-Host "(it sleeps whenever neither the laptop nor anyone in the cloud is using it)."
}
