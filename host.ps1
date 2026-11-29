<#
.SYNOPSIS
  Runs the fog's host on this laptop, all in Docker: one command.

.DESCRIPTION
  .\host.ps1                     start (or restart) everything, then open the dashboard. The first time: downloads
                                 the images (the stable build on GHCR), ClamAV downloads its signatures (5 to 10
                                 minutes), the skill index is built. Then the updater keeps the host on the stable
                                 build: every push to main reaches it within minutes, without cutting a CV short.
  .\host.ps1 -Build              the images built from this folder instead (development); updates are then off
  .\host.ps1 invite -Name ali    ali's invite, host\invites\ali.invite: hand it over yourself (USB, AirDrop, in
                                 person). Ali runs: .\join.ps1 -Invite .\ali.invite. Works once, within 14 days.
  .\host.ps1 account -Name ali   an account for the admin app and the recruiting site (username and password):
                                 its password is shown once. -Action reset | disable | enable | remove; -Action list.
                                 The first start makes the owner, "admin" (admin@fog.local), and shows its password.
  .\host.ps1 status              what runs, the laptops
  .\host.ps1 logs                the orchestrator's and dashboard's logs (Ctrl+C to stop following)
  .\host.ps1 stop                stops everything; the database and the laptops' identities are kept

  Joining is by invite only unless you start with -AllowCode: then the dashboard shows a 4-digit class code that
  anyone who sees the screen can use (-InvitesOnly turns it off again; -NewCode changes it).

  Only Docker Desktop is needed. The services and what each port is for: host\compose.yml.

  The host runs no model. The skill index is copied from the dev database when it's on this laptop (resume_extractor's
  dev Postgres: only the ontology tables, no CV). Without it: -IndexOllama http://<machine>:11434 builds the index
  through another machine's Ollama, or -LocalIndex through an Ollama container here (about 3.6 GB to download).

.PARAMETER HostIp
  The address laptops use. Default: the address of the network adapter with the default route.
#>
param(
  [ValidateSet("start", "invite", "account", "status", "logs", "stop")] [string] $Command = "start",
  [ValidateSet("add", "reset", "disable", "enable", "remove", "list")] [string] $Action = "add",
  [string] $Name = "",
  [string] $HostIp = "",
  [switch] $AllowCode,
  [switch] $InvitesOnly,
  [switch] $NewCode,
  [string] $IndexOllama = "",
  [switch] $LocalIndex,
  [switch] $Build
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$Compose = @("compose", "-f", "host\compose.yml")
$EnvFile = Join-Path $PSScriptRoot "host\.env"
$Dashboard = "http://127.0.0.1:$(if ($env:DASHBOARD_PORT) { $env:DASHBOARD_PORT } else { 7901 })"

function Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }
function Fail($text) { Write-Host $text -ForegroundColor Red; exit 1 }
# Native commands: errors come from their exit code (Windows PowerShell would stop on any stderr line otherwise).
function Native([scriptblock] $command) { $ErrorActionPreference = "Continue"; & $command 2>$null }
function Loud([scriptblock] $command) { $ErrorActionPreference = "Continue"; & $command 2>&1 | ForEach-Object { Write-Host "    $_" } }

function Ensure-Docker {
  if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Fail "Docker isn't installed. Install Docker Desktop (https://www.docker.com/products/docker-desktop/), then rerun."
  }
  $null = Native { docker info --format "{{.ServerVersion}}" }
  if ($LASTEXITCODE -eq 0) { return }
  $desktop = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
  if (Test-Path $desktop) {
    Step "Starting Docker Desktop (a minute or two)"
    Start-Process $desktop
    $deadline = (Get-Date).AddMinutes(4)
    do { Start-Sleep -Seconds 4; $null = Native { docker info --format "{{.ServerVersion}}" } } while ($LASTEXITCODE -ne 0 -and (Get-Date) -lt $deadline)
  }
  if ($LASTEXITCODE -ne 0) { Fail "Docker isn't running. Start Docker Desktop, wait for 'Engine running', and rerun." }
}

function Read-Env {
  $v = [ordered]@{}
  if (Test-Path $EnvFile) { foreach ($l in Get-Content $EnvFile) { if ($l -match '^([A-Z_]+)=(.*)$') { $v[$Matches[1]] = $Matches[2] } } }
  return $v
}
function Save-Env($v) {
  $text = "# Made by host.ps1: this host's secrets and address. Never share or commit.`n" +
          (($v.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" }) -join "`n") + "`n"
  [System.IO.File]::WriteAllText($EnvFile, $text)
}
function Random-Key([int] $bytes) {
  $b = New-Object byte[] $bytes
  [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
  return [Convert]::ToBase64String($b).Replace("+", "-").Replace("/", "_")     # url-safe: a Fernet key with 32 bytes
}
function Lan-Ip {
  if ($HostIp) { return $HostIp }
  $cfg = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq "Up" } | Select-Object -First 1
  if ($cfg) { return @($cfg.IPv4Address)[0].IPAddress }
  return "127.0.0.1"
}

# Laptops reach 8443, 8444 (the orchestrator) and 7900 (the join desk, the kit). Docker Desktop forwards them; Windows'
# firewall must let them in. One rule, by port, added once (Windows asks for administrator rights).
function Ensure-Firewall {
  if ($env:PYFAC_NO_FIREWALL) { return }
  if (Get-NetFirewallRule -DisplayName "PYFAC class fog (Docker)" -ErrorAction SilentlyContinue) { return }
  Step "Opening ports 7900, 8443 and 8444 to the network (Windows asks for administrator rights, once)"
  $cmd = "New-NetFirewallRule -DisplayName 'PYFAC class fog (Docker)' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 7900,8443,8444 -Profile Any"
  try { Start-Process powershell -Verb RunAs -Wait -ArgumentList "-NoProfile", "-Command", $cmd } catch {}
  if (-not (Get-NetFirewallRule -DisplayName "PYFAC class fog (Docker)" -ErrorAction SilentlyContinue)) {
    Write-Host "    Not opened: laptops won't reach this one. In an administrator PowerShell:`n    $cmd" -ForegroundColor Yellow
  }
}

function State { try { return Invoke-RestMethod -TimeoutSec 4 "$Dashboard/api/state" } catch { return $null } }

switch ($Command) {
  "start" {
    Ensure-Docker
    $v = Read-Env
    if (-not $v.POSTGRES_PASSWORD) { $v.POSTGRES_PASSWORD = Random-Key 18 }
    if (-not $v.API_KEY) { $v.API_KEY = Random-Key 32 }
    if (-not $v.FOG_AUTH_SECRET) { $v.FOG_AUTH_SECRET = Random-Key 32 }   # the apps' sign-in check (accounts)
    if (-not $v.DATA_ENCRYPTION_KEY) { $v.DATA_ENCRYPTION_KEY = Random-Key 32 }
    if (-not $v.CLASS_CODE -or $NewCode) { $v.CLASS_CODE = "{0:D4}" -f (Get-Random -Minimum 0 -Maximum 10000) }
    if (-not $v.Contains("INVITES_ONLY")) { $v.INVITES_ONLY = "1" }
    if ($AllowCode) { $v.INVITES_ONLY = "" }
    if ($InvitesOnly) { $v.INVITES_ONLY = "1" }
    $v.HOST_IP = Lan-Ip
    if ($IndexOllama) { $v.INDEX_OLLAMA_URL = $IndexOllama }
    $v.COMPOSE_PROFILES = $(if ($LocalIndex) { "local-index" } else { "" })
    $v.UPDATES = $(if ($Build) { "off" } else { "on" })     # a local build would be swapped for the stable one otherwise
    Save-Env $v
    Ensure-Firewall

    # The dev database holds the skill index init copies (the ontology tables only): started when it's on this laptop.
    if (Native { docker ps -a -q --filter "name=^resume_extractor-postgres-1$" }) {
      $null = Native { docker start resume_extractor-postgres-1 }
    }
    Step "Getting the images and starting (the first time: images, ClamAV's signatures and the skill index, 10 to 15 minutes)"
    if ($Build) {
      Loud { docker @Compose up -d --build --remove-orphans }
    } else {
      # The stable build from GHCR; what can't be downloaded (no internet, packages still private) is built here.
      Loud { docker @Compose pull --ignore-pull-failures --quiet }
      Loud { docker @Compose up -d --remove-orphans }
    }
    if ($LASTEXITCODE -ne 0) {
      Loud { docker @Compose logs --tail 30 init orchestrator }
      Fail "Starting failed. The errors are above; everything: .\host.ps1 logs"
    }
    $deadline = (Get-Date).AddMinutes(25); $shown = ""
    while ((Get-Date) -lt $deadline) {
      $s = State
      if ($s -and $s.orchestrator) { break }
      $ps = (Native { docker @Compose ps -a --format "{{.Service}} {{.State}} {{.Health}}" }) -join ", "
      if ($ps -ne $shown) { Write-Host "    $ps"; $shown = $ps }
      if ($ps -match "init exited" -and (Native { docker @Compose ps -a --format "{{.Service}} {{.ExitCode}}" }) -match "init [1-9]") {
        Loud { docker @Compose logs --tail 30 init }
        Fail "The setup (init) failed. Its log is above."
      }
      Start-Sleep -Seconds 5
    }
    if (-not $s) { Fail "Not ready after 25 minutes. .\host.ps1 status and .\host.ps1 logs say why." }

    Write-Host "`nThe fog is up." -ForegroundColor Green
    # The owner's account, made once (the admin app lets admin@fog.local in from the start: ADMIN_BOOTSTRAP_EMAILS).
    $owner = Native { docker @Compose exec -T dashboard python -m pyfac_fog.accounts ensure-owner admin }
    if ($owner) { Write-Host "  $owner" -ForegroundColor Yellow; Write-Host "  Note it now: it isn't shown again (.\host.ps1 account -Action reset -Name admin for a new one)." }
    if ($v.INVITES_ONLY) {
      Write-Host "  Joining by invite: .\host.ps1 invite -Name <name> for each friend, then hand them the file."
    } else {
      Write-Host "  Join code $($v.CLASS_CODE): .\join.ps1 -Class $($v.HOST_IP) -Code $($v.CLASS_CODE) -Name <name>"
    }
    Write-Host "  The kit for friends' laptops: http://$($v.HOST_IP):$(if ($env:DESK_PORT) { $env:DESK_PORT } else { 7900 })/kit.zip (no secrets in it)"
    Write-Host "  Dashboard $Dashboard (the projector) · orchestrator view $Dashboard/admin"
    if (-not $env:PYFAC_NO_OPEN) { Start-Process $Dashboard }
  }

  "invite" {
    if ($Name -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,40}$') { Fail "-Name: letters, digits and dashes only (e.g. ali)." }
    if (-not (State)) { Fail "The host isn't running: .\host.ps1 first." }
    $dir = Join-Path $PSScriptRoot "host\invites"
    New-Item -ItemType Directory -Force $dir | Out-Null
    $file = Join-Path $dir "$Name.invite"
    try {
      $text = Invoke-RestMethod -TimeoutSec 15 -Method Post -ContentType "application/json" -Body (@{ name = $Name } | ConvertTo-Json) "$Dashboard/api/invite"
    } catch { Fail "No invite: $($_.ErrorDetails.Message)" }
    [System.IO.File]::WriteAllText($file, $text)
    Write-Host "Invite for $Name in $file" -ForegroundColor Green
    Write-Host "  Hand it over yourself; it works once, within 14 days. $Name runs, in the kit's folder:"
    Write-Host "    powershell -ExecutionPolicy Bypass -File .\join.ps1 -Invite .\$Name.invite"
    Write-Host "    ./join.sh --invite ./$Name.invite          (macOS, Linux)"
  }

  "account" {
    if ($Action -ne "list" -and $Name -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{1,39}$') {
      Fail "-Name: 2 to 40 letters, digits, '.', '_' or '-' (e.g. ali)."
    }
    if (-not (State)) { Fail "The host isn't running: .\host.ps1 first." }
    $argv = @("-m", "pyfac_fog.accounts", $Action); if ($Action -ne "list") { $argv += $Name.ToLower() }
    Loud { docker @Compose exec -T dashboard python @argv }
    if ($Action -eq "add" -and $LASTEXITCODE -eq 0) {
      Write-Host "  Give it to them yourself. It opens nothing on its own: make $($Name.ToLower())@fog.local an admin (admin app,"
      Write-Host "  Admins) or a sponsor's recruiter (admin app, Recruiting)."
    }
  }

  "status" {
    Loud { docker @Compose ps -a --format "table {{.Service}}`t{{.State}}`t{{.Health}}`t{{.Ports}}" }
    $s = State
    if (-not $s) { Write-Host "dashboard     not answering"; exit 0 }
    $live = @($s.nodes | Where-Object { $_.status -eq "active" })
    Write-Host "laptops       $($live.Count) connected"
    foreach ($n in $s.nodes) { Write-Host ("  {0,-24} {1,-9} reliability {2}" -f $n.name, $n.status, $n.scores.reliability) }
    Write-Host ("joining       {0}" -f $(if ($s.invites_only) { "by invite only" } else { "class code $($s.code)" }))
    Write-Host "address       $($s.host_ip)"
  }

  "logs" { docker @Compose logs -f --tail 80 init orchestrator dashboard }

  "stop" {
    Loud { docker @Compose stop }
    Write-Host "Stopped. The class database is kept; laptops reconnect by themselves at the next start."
  }
}
