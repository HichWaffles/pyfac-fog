<#
.SYNOPSIS
  Joins this Windows laptop to the PYFAC fog in one command.

.DESCRIPTION
  Checks Docker, looks at the GPU, picks which workers to run, writes .env and config\ca.crt, starts the containers
  and waits until the orchestrator has accepted them.

  With an invite the host handed you (a file, <name>.invite): nothing secret crosses the Wi-Fi.
    .\join.ps1 -Invite .\ali.invite
    .\join.ps1 -Invite .\ali.invite -Ip 192.168.1.20     (the host's address, when the invite's is wrong)

  In class, the host's screen shows its address and a code; nothing else is needed:
    .\join.ps1 -Class 192.168.1.20 -Code 4821 -Name ali

  The night before, download everything (images, about 3 GB of models) so the class Wi-Fi isn't needed:
    .\join.ps1 -Prepare

  Elsewhere, with tokens from the admin app (Laptops page) and the orchestrator's ca.crt:
    .\join.ps1 -Orchestrator extract.pyfac.com -Name ali -LlmToken <token> -EmbedToken <token> -Ca .\ca.crt

  Rerunning it on a laptop that already joined keeps its identity. Its tokens are then used only when a worker's
  certificate has expired (the laptop was offline more than a day): the worker enrolls again with them as it starts.

.PARAMETER Workers
  auto (default): the LLM worker on an NVIDIA GPU with at least 4 GB, plus the embedding worker; without such a GPU,
  the embedding worker only. Or: llm, embed, both.

.PARAMETER CpuLlm
  Run the LLM worker on the CPU when there is no usable GPU (slow: minutes per CV).
#>
param(
  [string] $Invite = "",
  [string] $Class = "",
  [string] $Code = "",
  [switch] $Prepare,
  [Alias("Ip", "Address")] [string] $Orchestrator = "",
  [string] $Name = "",
  [string] $LlmToken = "",
  [string] $EmbedToken = "",
  [string] $Ca = "",
  [string] $TlsName = "",
  [ValidateSet("auto", "llm", "embed", "both")] [string] $Workers = "auto",
  [switch] $CpuLlm,
  [int] $MaxConcurrency = 1
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# The exact builds: qwen3:4b alone is a tag Ollama moves (today it is the 2507 thinking build, which the pipeline was
# tuned on). The embedding model must be the orchestrator's, name and build.
$Model = "qwen3:4b-thinking-2507-q4_K_M"
$EmbedModel = "qwen3-embedding:0.6b"

function Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }
function Fail($text) { Write-Host $text -ForegroundColor Red; exit 1 }
# A native command whose errors we only read from its exit code (Windows PowerShell stops on any stderr line
# otherwise). Returns its output; $LASTEXITCODE is set as usual.
function Native([scriptblock] $command) { $ErrorActionPreference = "Continue"; & $command 2>$null }

# ── Docker ──────────────────────────────────────────────────────────────────────────────────────────────
Step "Checking Docker"
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
  Fail "Docker isn't installed. Install Docker Desktop (https://www.docker.com/products/docker-desktop/), start it, and rerun."
}
$null = Native { docker info --format "{{.ServerVersion}}" }
if ($LASTEXITCODE -ne 0) {
  $desktop = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
  if (Test-Path $desktop) {
    Write-Host "    Starting Docker Desktop (a minute or two)"
    Start-Process $desktop
    $deadline = (Get-Date).AddMinutes(4)
    do { Start-Sleep -Seconds 4; $null = Native { docker info --format "{{.ServerVersion}}" } } while ($LASTEXITCODE -ne 0 -and (Get-Date) -lt $deadline)
  }
  if ($LASTEXITCODE -ne 0) { Fail "Docker is installed but not running. Start Docker Desktop, wait until it says 'running', and rerun." }
}
$null = Native { docker compose version }
if ($LASTEXITCODE -ne 0) { Fail "This Docker has no 'docker compose'. Update Docker Desktop and rerun." }

# ── Invite: everything joining needs, handed over by the host (host script: invite <name>) ─────────────────
if ($Invite) {
  if (-not (Test-Path $Invite)) { Fail "-Invite: $Invite not found." }
  $lines = Get-Content $Invite
  $kv = @{}
  foreach ($line in $lines) { if ($line -match '^([A-Z_]+)=(.*)$') { $kv[$Matches[1]] = $Matches[2].Trim() } }
  $pem = ($lines | Out-String)
  $begin = $pem.IndexOf("-----BEGIN CERTIFICATE-----")
  if (-not ($kv.ORCHESTRATOR -or $Orchestrator) -or $begin -lt 0) { Fail "-Invite: $Invite isn't a PYFAC fog invite." }
  # An address given with -Ip wins: the host may have written one this laptop can't reach (a VPN's, another network's).
  if (-not $Orchestrator) { $Orchestrator = $kv.ORCHESTRATOR }
  $TlsName = $kv.TLS_NAME
  if (-not $Name) { $Name = $kv.NAME }
  if (-not $LlmToken) { $LlmToken = $kv.LLM_TOKEN }
  if (-not $EmbedToken) { $EmbedToken = $kv.EMBED_TOKEN }
  $ports = @(); foreach ($k in "ORCHESTRATOR_PORT", "ORCHESTRATOR_ENROLL_PORT") { if ($kv[$k]) { $ports += "$k=$($kv[$k])" } }
  $script:portLines = $ports -join "`n"
  New-Item -ItemType Directory -Force config | Out-Null
  [System.IO.File]::WriteAllText((Join-Path $PSScriptRoot "config\ca.crt"), $pem.Substring($begin).Trim() + "`n")
  Write-Host "    Invite for $Name, host $Orchestrator"
}

# ── Name ────────────────────────────────────────────────────────────────────────────────────────────────
if (-not $Prepare) {
  if (-not $Name) { Fail "-Name is required (letters, digits and dashes, e.g. ali-laptop)." }
  if ($Name -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,40}$') { Fail "-Name: letters, digits and dashes only (e.g. ali-laptop)." }
  if (-not $Class -and -not $Orchestrator) { Fail "Give -Class <host> -Code <code> (in class), or -Orchestrator <host> with tokens." }
}

# ── GPU, machine and workers ────────────────────────────────────────────────────────────────────────────
Step "Looking at the GPU"
$gpuName = ""; $gpuMb = 0
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
  $line = Native { nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits } | Select-Object -First 1
  if ($line) {
    $parts = "$line".Split(",")
    $gpuName = $parts[0].Trim(); $gpuMb = [int]$parts[1].Trim()
  }
}
if ($gpuName) { Write-Host "    NVIDIA $gpuName, $([math]::Round($gpuMb / 1024, 1)) GB" } else { Write-Host "    No NVIDIA GPU found" }
$goodGpu = $gpuMb -ge 3800

# The machine as the orchestrator should picture it (Docker's VM shows fewer cores and less memory). It only sets the
# starting speed estimate; measured tasks replace it.
$cores = (Get-CimInstance Win32_Processor | Measure-Object -Property NumberOfLogicalProcessors -Sum).Sum
$ramMb = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1MB)
$osName = (Get-CimInstance Win32_OperatingSystem).Caption

$runLlm = $false; $runEmbed = $false
switch ($Workers) {
  "llm"   { $runLlm = $true }
  "embed" { $runEmbed = $true }
  "both"  { $runLlm = $true; $runEmbed = $true }
  default { $runLlm = $goodGpu -or $CpuLlm; $runEmbed = $true }
}
if ($runLlm -and -not $goodGpu -and -not $CpuLlm) {
  Fail "The LLM worker needs an NVIDIA GPU with 4 GB or more. Use -CpuLlm to run it on the CPU anyway (slow), or -Workers embed."
}
function Enrolled($role) { [bool](Native { docker volume ls -q --filter "name=pyfac-fog_identity-$role" }) }

# ── In class: tokens, address and certificate from the host ─────────────────────────────────────────────
if ($Class -and -not $Prepare) {
  Step "Asking the class host for this laptop's tokens"
  $hostPart = if ($Class -match ':') { $Class } else { "${Class}:7900" }
  $body = @{ code = $Code; name = $Name; llm = ($runLlm -and -not (Enrolled "llm"));
             embed = ($runEmbed -and -not (Enrolled "embed")) } | ConvertTo-Json
  try {
    $j = Invoke-RestMethod -TimeoutSec 15 -Method Post -ContentType "application/json" -Body $body -Uri "http://$hostPart/api/join"
  } catch {
    $msg = $_.ErrorDetails.Message
    if ($msg) { try { $msg = ($msg | ConvertFrom-Json).error } catch {} }
    if (-not $msg) { $msg = "no answer from http://$hostPart (on the same Wi-Fi as the host? Its firewall open?)" }
    Fail "The class host said: $msg"
  }
  # The orchestrator runs beside the join desk this laptop just reached: that address works, whatever the host
  # advertises (it may see itself on a VPN or another network). -Ip still wins.
  if (-not $Orchestrator) { $Orchestrator = ($hostPart -split ':')[0] }
  $TlsName = $j.tls_name
  if ($j.llm_token) { $LlmToken = $j.llm_token }
  if ($j.embed_token) { $EmbedToken = $j.embed_token }
  New-Item -ItemType Directory -Force config | Out-Null
  [System.IO.File]::WriteAllText((Join-Path $PSScriptRoot "config\ca.crt"), $j.ca_pem)
  Write-Host "    Orchestrator $Orchestrator ($TlsName)"
}

if (-not $Prepare) {
  if ($runLlm -and -not $LlmToken -and -not (Enrolled "llm")) {
    if ($Workers -eq "auto") { Write-Host "    No LLM token: skipping the LLM worker"; $runLlm = $false }
    else { Fail "The LLM worker needs -LlmToken (admin app, Laptops page)." }
  }
  if ($runEmbed -and -not $EmbedToken -and -not (Enrolled "embed")) {
    if ($Workers -eq "auto") { Write-Host "    No embedding token: skipping the embedding worker"; $runEmbed = $false }
    else { Fail "The embedding worker needs -EmbedToken (admin app, Laptops page)." }
  }
  foreach ($w in @(@("llm", $runLlm, $LlmToken, "LLM"), @("embed", $runEmbed, $EmbedToken, "embedding"))) {
    if ($w[1] -and $w[2] -and (Enrolled $w[0])) {
      Write-Host "    The $($w[3]) worker keeps its identity from an earlier join; if its certificate expired (offline more than a day), it enrolls again with this token when it starts."
    }
  }
  if (-not $runLlm -and -not $runEmbed) { Fail "Nothing to run: give at least one token (-LlmToken and/or -EmbedToken)." }
}

$profiles = @()
if ($runLlm) { $profiles += "llm"; if ($goodGpu) { $profiles += "nvidia" } else { $profiles += "cpu" } }
if ($runEmbed) { $profiles += "embed" }
$peers = @(); if ($runLlm) { $peers += "7801" }; if ($runEmbed) { $peers += "7802" }
Write-Host "    Workers: $(if ($runLlm) { 'LLM (' + $(if ($goodGpu) { 'GPU' } else { 'CPU' }) + ')' }) $(if ($runEmbed) { 'embeddings (CPU)' })"

# ── ca.crt ──────────────────────────────────────────────────────────────────────────────────────────────
New-Item -ItemType Directory -Force config | Out-Null
if ($Ca) {
  Step "Copying the orchestrator's certificate"
  if ($Ca -match '^https://') { Invoke-WebRequest -UseBasicParsing -Uri $Ca -OutFile config\ca.crt }
  elseif (Test-Path $Ca) { Copy-Item -Force $Ca config\ca.crt }
  else { Fail "-Ca: $Ca not found." }
}
if (-not $Prepare) {
  if (-not (Test-Path config\ca.crt)) { Fail "Give the orchestrator's certificate with -Ca (a file path or an https:// address); the admin has it." }
  if (-not (Select-String -Quiet -Path config\ca.crt -Pattern "BEGIN CERTIFICATE")) { Fail "config\ca.crt isn't a PEM certificate." }
}

# ── .env ────────────────────────────────────────────────────────────────────────────────────────────────
# Base images built here from the bundled source (Get-Images) are kept across reruns.
$nodeImages = ""
if (Test-Path .env) { $nodeImages = (Get-Content .env | Where-Object { $_ -match '^NODE_IMAGE_(LLM|EMBED)=' }) -join "`n" }
# Non-default orchestrator ports (from an invite) are kept across reruns too.
if (-not $script:portLines -and (Test-Path .env)) { $script:portLines = (Get-Content .env | Where-Object { $_ -match '^ORCHESTRATOR_(ENROLL_)?PORT=' }) -join "`n" }
function Write-Env {
  if (Test-Path .env) { Copy-Item -Force .env .env.bak }
  $envText = @"
# Written by join.ps1 on $(Get-Date -Format "yyyy-MM-dd HH:mm"). See .env.example for every setting.
ORCHESTRATOR_HOST=$(if ($Orchestrator) { $Orchestrator } else { "not-joined-yet" })
TLS_SERVER_NAME=$TlsName
NODE_NAME=$(if ($Name) { $Name } else { $env:COMPUTERNAME.ToLower() })
COMPOSE_PROFILES=$($profiles -join ",")
STATUS_PEERS=$($peers -join ",")
LLM_ENROLLMENT_TOKEN=$LlmToken
EMBED_ENROLLMENT_TOKEN=$EmbedToken
MODEL=$Model
EMBED_MODEL=$EmbedModel
MAX_CONCURRENCY=$MaxConcurrency
PULL_MODELS=true
NODE_MIN_BATTERY=30
# This laptop, as join.ps1 saw it (the orchestrator's starting estimate of its speed).
FOG_GPU_VENDOR=$(if ($gpuName) { "nvidia" })
FOG_GPU_NAME=$gpuName
FOG_GPU_MB=$(if ($gpuMb) { $gpuMb })
FOG_CPU_CORES=$cores
FOG_RAM_MB=$ramMb
FOG_OS=$osName
$nodeImages
$script:portLines
"@
  [System.IO.File]::WriteAllText((Join-Path $PSScriptRoot ".env"), $envText)
}

# ── Images ──────────────────────────────────────────────────────────────────────────────────────────────
function Get-Images {
  Step "Getting the images (first time: a few minutes)"
  docker compose pull --ignore-buildable --quiet
  if ($LASTEXITCODE -ne 0) { Fail "Couldn't download the model server image. Check the internet connection and rerun." }
  $workers = @(); if ($runLlm) { $workers += "worker-llm" }; if ($runEmbed) { $workers += "worker-embed" }
  $workers += "status-ui", "updater"
  $null = Native { docker compose pull --quiet @workers }
  if ($LASTEXITCODE -eq 0) { return }
  # The worker images aren't public: build them here, from extractor\ (this repo's copy of the extractor).
  if (-not (Test-Path extractor\node\Dockerfile)) {
    Fail "Couldn't download the worker images, and this folder has no extractor\ to build them from. Use the class kit."
  }
  Write-Host "    Building them here from extractor\ (once; about 5 minutes)"
  $lines = @()
  if ($runLlm) {
    docker build -t resume-node-llm:local -f extractor\node\Dockerfile extractor
    if ($LASTEXITCODE -ne 0) { Fail "Building the LLM worker's base image failed. See the errors above." }
    $lines += "NODE_IMAGE_LLM=resume-node-llm:local"
  }
  if ($runEmbed) {
    docker build -t resume-node-embed:local -f extractor\node\Dockerfile.embed extractor
    if ($LASTEXITCODE -ne 0) { Fail "Building the embedding worker's base image failed. See the errors above." }
    $lines += "NODE_IMAGE_EMBED=resume-node-embed:local"
  }
  $script:nodeImages = $lines -join "`n"
  Write-Env
  docker compose build @workers
  if ($LASTEXITCODE -ne 0) { Fail "Building the worker images failed. See the errors above." }
}

Step "Writing .env"
Write-Env
Get-Images

# ── Prepare: the models too, then stop ──────────────────────────────────────────────────────────────────
if ($Prepare) {
  $servers = @()
  if ($runLlm) { $servers += , @($(if ($goodGpu) { "ollama" } else { "ollama-cpu" }), $Model) }
  if ($runEmbed) { $servers += , @("ollama-embed", $EmbedModel) }
  foreach ($s in $servers) {
    Step "Downloading $($s[1])"
    docker compose up -d $s[0]
    Start-Sleep -Seconds 3
    docker compose exec -T $s[0] ollama pull $s[1]
    if ($LASTEXITCODE -ne 0) { Fail "Downloading $($s[1]) failed. Check the internet connection and rerun." }
  }
  $null = Native { docker compose stop }
  Write-Host "`nReady. In class, join with the command on the host's screen:" -ForegroundColor Green
  Write-Host "  .\join.ps1 -Class <host address> -Code <code> -Name <your name>"
  exit 0
}

# ── Start ───────────────────────────────────────────────────────────────────────────────────────────────
Step "Starting"
docker compose up -d --remove-orphans
if ($LASTEXITCODE -ne 0) { Fail "docker compose up failed. See the errors above." }

# ── Wait until accepted ─────────────────────────────────────────────────────────────────────────────────
Step "Waiting for the orchestrator to accept this laptop (a first start also downloads the models)"
$deadline = (Get-Date).AddMinutes(20); $last = @{}
while ((Get-Date) -lt $deadline) {
  $states = @()
  foreach ($port in $peers) {
    try { $s = Invoke-RestMethod -TimeoutSec 3 -Uri "http://127.0.0.1:$port/status"; $states += $s.state
      if ($last[$port] -ne $s.state) { Write-Host "    $($s.name): $($s.state) $($s.last_error)"; $last[$port] = $s.state }
    } catch { $states += "down" }
  }
  if (($states | Where-Object { $_ -eq "connected" }).Count -eq $peers.Count) {
    Write-Host "`nThis laptop is in the fleet." -ForegroundColor Green
    Write-Host "Status page: http://127.0.0.1:7800   Control it with: .\fog.ps1 status | pause | resume | stop | start"
    Start-Process "http://127.0.0.1:7800"
    exit 0
  }
  if ($states -contains "expired") {
    Fail "This laptop's certificate expired (offline more than a day): ask the host for a new invite, then run .\fog.ps1 leave and join again."
  }
  if ($states -contains "refused") {
    Fail "The orchestrator refused a worker: its token was already used, expired or revoked. Run .\fog.ps1 leave, then join again."
  }
  Start-Sleep -Seconds 5
}
Write-Host "Not connected after 20 minutes. Look at .\fog.ps1 status and .\fog.ps1 logs; the workers keep retrying." -ForegroundColor Yellow
exit 1
