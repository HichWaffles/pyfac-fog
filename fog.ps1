<#
.SYNOPSIS
  Controls this laptop's PYFAC fog workers.

.DESCRIPTION
  .\fog.ps1 status     what each worker is doing
  .\fog.ps1 pause      no new work; running tasks finish (kept across restarts)
  .\fog.ps1 resume     take work again
  .\fog.ps1 open       the status page in the browser
  .\fog.ps1 logs       follow the workers' logs (Ctrl+C to stop following)
  .\fog.ps1 stop       stop the containers (running tasks go back to the fleet)
  .\fog.ps1 start      start them again
  .\fog.ps1 update     download the latest images and restart
  .\fog.ps1 leave      stop and forget this laptop's identity (to join again, you need new tokens)
#>
param([ValidateSet("status", "pause", "resume", "open", "logs", "stop", "start", "update", "leave")] [string] $Command = "status")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Ports {
  $line = (Get-Content .env -ErrorAction SilentlyContinue | Where-Object { $_ -match '^STATUS_PEERS=' } | Select-Object -First 1)
  if ($line) { return $line.Split("=", 2)[1].Split(",") | Where-Object { $_ } }
  return @("7801", "7802")
}

function Show($s) {
  $what = switch ($s.state) {
    "connected" {
      if ($s.paused) { if ($s.paused_by -eq "orchestrator") { "paused by an admin" } else { "paused" } }
      elseif ($s.running.Count) { "working: " + (($s.running | ForEach-Object { "$($_.type) ($($_.seconds) s)" }) -join ", ") }
      else { "connected, waiting for work" }
    }
    "reconnecting" { "can't reach the orchestrator, retrying ($($s.last_error))" }
    "connecting" { "connecting to $($s.orchestrator)" }
    "pulling_models" { "downloading the model (first start)" }
    "refused" { "REFUSED by the orchestrator: $($s.last_error)" }
    "expired" { "EXPIRED: $($s.last_error)" }
    default { $s.state }
  }
  $battery = ""; if ($s.battery) { $battery = "  battery $($s.battery.level) %$(if ($s.battery.charging) { ' charging' })" }
  Write-Host ("{0,-22} {1}" -f $s.name, $what)
  Write-Host ("{0,-22} done {1}, failed {2}{3}" -f "", $s.done, $s.failed, $battery) -ForegroundColor DarkGray
}

function Each($action) {
  $any = $false
  foreach ($port in Ports) {
    try {
      if ($action -eq "status") { $s = Invoke-RestMethod -TimeoutSec 3 -Uri "http://127.0.0.1:$port/status" }
      else { $s = Invoke-RestMethod -TimeoutSec 3 -Method Post -Headers @{ "X-Fog" = "1" } -Uri "http://127.0.0.1:$port/$action" }
      Show $s; $any = $true
    } catch { Write-Host ("{0,-22} not running" -f "port $port") -ForegroundColor DarkGray }
  }
  if (-not $any) { Write-Host "No worker is running. Start them with: .\fog.ps1 start" -ForegroundColor Yellow }
}

switch ($Command) {
  "status" { Each "status" }
  "pause"  { Each "pause" }
  "resume" { Each "resume" }
  "open"   { Start-Process "http://127.0.0.1:7800" }
  "logs"   { docker compose logs -f --tail 100 worker-llm worker-embed }
  "stop"   { docker compose stop }
  "start"  { docker compose up -d; Start-Sleep -Seconds 3; Each "status" }
  "update" { docker compose pull; docker compose up -d; Start-Sleep -Seconds 3; Each "status" }
  "leave"  {
    $answer = Read-Host "This stops the workers and deletes this laptop's identity (keys and certificates). Type leave to confirm"
    if ($answer -ne "leave") { Write-Host "Nothing changed."; exit 0 }
    docker compose down
    docker volume rm pyfac-fog_identity-llm pyfac-fog_identity-embed 2>$null | Out-Null
    Write-Host "Done. Ask an admin to revoke this laptop on the Laptops page. The downloaded models are kept;"
    Write-Host "'docker volume rm pyfac-fog_models pyfac-fog_models-embed' frees their space (about 3 GB)."
  }
}
