<#
.SYNOPSIS
  Joins this Windows laptop to the PYFAC fog in one command.

.DESCRIPTION
  Checks Docker, looks at the GPU, picks which workers to run, writes .env and config\ca.crt, starts the containers
  and waits until the orchestrator has accepted them. Ask an admin for one token per worker (admin app, Laptops page)
  and for the orchestrator's ca.crt.

    .\join.ps1 -Orchestrator extract.pyfac.com -Name hich -LlmToken <token> -EmbedToken <token> -Ca .\ca.crt

  Rerunning it on a laptop that already joined keeps its identity: tokens are then ignored.

.PARAMETER Workers
  auto (default): the LLM worker on an NVIDIA GPU with at least 4 GB, plus the embedding worker; without such a GPU,
  the embedding worker only. Or: llm, embed, both.

.PARAMETER CpuLlm
  Run the LLM worker on the CPU when there is no usable GPU (slow: minutes per CV).
#>
param(
  [Parameter(Mandatory = $true)] [string] $Orchestrator,
  [Parameter(Mandatory = $true)] [string] $Name,
  [string] $LlmToken = "",
  [string] $EmbedToken = "",
  [string] $Ca = "",
  [ValidateSet("auto", "llm", "embed", "both")] [string] $Workers = "auto",
  [switch] $CpuLlm,
  [int] $MaxConcurrency = 1
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }
function Fail($text) { Write-Host $text -ForegroundColor Red; exit 1 }

# ── Docker ──────────────────────────────────────────────────────────────────────────────────────────────
Step "Checking Docker"
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
  Fail "Docker isn't installed. Install Docker Desktop (https://www.docker.com/products/docker-desktop/), start it, and rerun."
}
$null = docker info --format "{{.ServerVersion}}" 2>$null
if ($LASTEXITCODE -ne 0) { Fail "Docker is installed but not running. Start Docker Desktop, wait until it says 'running', and rerun." }
$null = docker compose version 2>$null
if ($LASTEXITCODE -ne 0) { Fail "This Docker has no 'docker compose'. Update Docker Desktop and rerun." }

# ── Name ────────────────────────────────────────────────────────────────────────────────────────────────
if ($Name -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,40}$') { Fail "-Name: letters, digits and dashes only (e.g. hich-laptop)." }

# ── GPU and workers ─────────────────────────────────────────────────────────────────────────────────────
Step "Looking at the GPU"
$gpuName = ""; $gpuMb = 0
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
  $line = (nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
  if ($line) {
    $parts = $line.Split(",")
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
if ($runLlm -and -not $LlmToken -and -not (docker volume ls -q --filter name=pyfac-fog_identity-llm)) {
  if ($Workers -eq "auto") { Write-Host "    No -LlmToken: skipping the LLM worker"; $runLlm = $false }
  else { Fail "The LLM worker needs -LlmToken (admin app, Laptops page)." }
}
if ($runEmbed -and -not $EmbedToken -and -not (docker volume ls -q --filter name=pyfac-fog_identity-embed)) {
  if ($Workers -eq "auto") { Write-Host "    No -EmbedToken: skipping the embedding worker"; $runEmbed = $false }
  else { Fail "The embedding worker needs -EmbedToken (admin app, Laptops page)." }
}
if (-not $runLlm -and -not $runEmbed) { Fail "Nothing to run: give at least one token (-LlmToken and/or -EmbedToken)." }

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
  if (-not (Select-String -Quiet -Path config\ca.crt -Pattern "BEGIN CERTIFICATE")) { Fail "-Ca isn't a PEM certificate." }
} elseif (-not (Test-Path config\ca.crt)) {
  Fail "Give the orchestrator's certificate with -Ca (a file path or an https:// address); the admin has it."
}

# ── .env ────────────────────────────────────────────────────────────────────────────────────────────────
Step "Writing .env"
if (Test-Path .env) { Copy-Item -Force .env .env.bak; Write-Host "    The previous .env is in .env.bak" }
$envText = @"
# Written by join.ps1 on $(Get-Date -Format "yyyy-MM-dd HH:mm"). See .env.example for every setting.
ORCHESTRATOR_HOST=$Orchestrator
NODE_NAME=$Name
COMPOSE_PROFILES=$($profiles -join ",")
STATUS_PEERS=$($peers -join ",")
LLM_ENROLLMENT_TOKEN=$LlmToken
EMBED_ENROLLMENT_TOKEN=$EmbedToken
MODEL=qwen3:4b
EMBED_MODEL=qwen3-embedding:0.6b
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
"@
[System.IO.File]::WriteAllText((Join-Path $PSScriptRoot ".env"), $envText)

# ── Start ───────────────────────────────────────────────────────────────────────────────────────────────
Step "Downloading the images (first time: a few minutes)"
docker compose pull --quiet
if ($LASTEXITCODE -ne 0) {
  Write-Host "    Couldn't download them; building them here instead" -ForegroundColor Yellow
  docker compose build
  if ($LASTEXITCODE -ne 0) { Fail "Couldn't build the images either. See the errors above." }
}
Step "Starting"
docker compose up -d --remove-orphans
if ($LASTEXITCODE -ne 0) { Fail "docker compose up failed. See the errors above." }

# ── Wait until accepted ─────────────────────────────────────────────────────────────────────────────────
Step "Waiting for the orchestrator to accept this laptop (the first start also downloads the models)"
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
    Write-Host "Status page: http://127.0.0.1:$($peers[0])   Control it with: .\fog.ps1 status | pause | resume | stop | start"
    Start-Process "http://127.0.0.1:$($peers[0])"
    exit 0
  }
  if ($states -contains "refused") {
    Fail "The orchestrator refused a worker: its token was already used, expired or revoked. Ask for a new token and run .\fog.ps1 leave, then join again."
  }
  Start-Sleep -Seconds 5
}
Write-Host "Not connected after 20 minutes. Look at .\fog.ps1 status and .\fog.ps1 logs; the workers keep retrying." -ForegroundColor Yellow
exit 1
