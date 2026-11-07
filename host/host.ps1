<#
.SYNOPSIS
  Runs the class fog on this laptop: the orchestrator (fog mode) with Postgres and ClamAV, and the dashboard.

.DESCRIPTION
  .\host\host.ps1 setup      once: this repo's venv (.venv) with the extractor and pyfac_fog (needs Python 3.12)
  .\host\host.ps1 prepare    the night before: Docker services, ClamAV's signatures, the ESCO index check, secrets,
                             the sample CVs and the classmates' kit (host\run\kit\pyfac-fog-class.zip)
  .\host\host.ps1 firewall   once, as administrator (it asks): lets laptops on the network reach ports 8443, 8444, 7900
  .\host\host.ps1 start      in class: everything up, then the dashboard opens (code and join command on it)
  .\host\host.ps1 status     what runs, how many laptops
  .\host\host.ps1 logs       the orchestrator's log (Ctrl+C to stop following)
  .\host\host.ps1 stop       stops the orchestrator and the dashboard (-All: Postgres and ClamAV too)
  .\host\host.ps1 pack       rebuilds only the classmates' kit
  .\host\host.ps1 invite -Name ali   one friend's invite (hostun\invitesli): their one-time tokens (the host keeps
                             only their hashes; valid 24 h) and the host's certificate, to hand over yourself (USB,
                             AirDrop, in person). Nothing secret crosses the Wi-Fi: joining then runs over TLS checked
                             against that certificate.
  .\host\host.ps1 start -InvitesOnly   turns joining by class code off (kept until start -AllowCode)

  The orchestrator runs from this repo: extractor\ (a snapshot of pyfac-12's resume_extractor, or PYFAC_EXTRACTOR)
  in .venv (made by `setup`), with the extractor's dev Postgres and ClamAV (ports 15432 and 13310: see host\compose.host.yml), in a database of its own: pyfac_class. Never the dev database, which
  holds real CVs: its background jobs would send their text to classmates' laptops. pyfac_class gets only the ESCO
  ontology, copied from the dev database (it holds no CV data). This laptop runs no model:
  LOCAL_ALLOWED_IN_FOG=false, every task goes to a classmate's laptop. Laptops reach it by this laptop's address, with the certificate name
  pyfac-class (TLS_SERVER_NAME on their side; join -Class sets it).

.PARAMETER HostIp
  The address laptops use. Default: the address of the network adapter with the default route.

.PARAMETER NewCode
  A new class code (the old one stops working for joining; laptops already in stay in).
#>
param(
  [ValidateSet("setup", "prepare", "firewall", "start", "status", "logs", "stop", "pack", "invite")] [string] $Command = "status",
  [string] $HostIp = "",
  [switch] $NewCode,
  [string] $Name = "",
  [switch] $InvitesOnly,
  [switch] $AllowCode,
  [switch] $All,
  [string] $OllamaUrl = ""
)
$ErrorActionPreference = "Stop"

$Here = $PSScriptRoot
$Fog = Split-Path $Here
$Extractor = if ($env:PYFAC_EXTRACTOR) { $env:PYFAC_EXTRACTOR } else { Join-Path $Fog "extractor" }
$Py = Join-Path $Fog ".venv\Scripts\python.exe"
$Run = Join-Path $Here "run"
$DevCompose = Join-Path $Extractor "docker-compose.dev.yml"
# Postgres and ClamAV on ports Windows never reserves (compose.host.yml says why), published on 127.0.0.1 only.
$PgPort = if ($env:PYFAC_PG_PORT) { $env:PYFAC_PG_PORT } else { "15432" }
$ClamPort = if ($env:PYFAC_CLAM_PORT) { $env:PYFAC_CLAM_PORT } else { "13310" }
$env:PYFAC_PG_PORT = $PgPort; $env:PYFAC_CLAM_PORT = $ClamPort
$Compose = @("-f", $DevCompose, "-f", (Join-Path $Here "compose.host.yml"))
$TlsName = "pyfac-class"
$ApiPort = 8080
$DashPort = 7900
# The embedding build every laptop must hold (Ollama's qwen3-embedding:0.6b = 0.6b-q8_0 today): the ESCO index in the
# database was made with it, and this laptop has no Ollama to ask.
$EmbedDigest = "ac6da0dfba84"
$DevDb = "postgresql://resume:resume@127.0.0.1:${PgPort}/resume_extractor"
$ClassDb = "postgresql://resume:resume@127.0.0.1:${PgPort}/pyfac_class"
# The ontology and what was learnt about it (skill links, groups, certificates): no CV, no person.
$OntologyTables = "ontology_sources", "ontology_revisions", "concepts", "concept_labels", "alias_bindings",
  "concept_relations", "concept_embeddings", "skill_groups", "group_members", "broader_proposals",
  "implies_proposals", "tool_proposals", "certificates", "certificate_skills"

function Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }
function Fail($text) { Write-Host $text -ForegroundColor Red; exit 1 }
function Native([scriptblock] $command) { $ErrorActionPreference = "Continue"; & $command 2>$null }
# A native command whose output we show, stderr included (docker compose writes its progress there, which Windows
# PowerShell would otherwise turn into a stopping error). $LASTEXITCODE is set as usual.
function Loud([scriptblock] $command) { $ErrorActionPreference = "Continue"; & $command 2>&1 | ForEach-Object { Write-Host "    $_" } }

New-Item -ItemType Directory -Force $Run, (Join-Path $Run "logs") | Out-Null

# ── secrets and settings ────────────────────────────────────────────────────────────────────────────────
$HostEnv = Join-Path $Run "host.env"
function Read-HostEnv {
  $values = @{}
  if (Test-Path $HostEnv) {
    foreach ($line in Get-Content $HostEnv) { if ($line -match '^([A-Z_]+)=(.*)$') { $values[$Matches[1]] = $Matches[2] } }
  }
  return $values
}
function Save-HostEnv($values) {
  $text = "# Made by host.ps1: this laptop's class secrets. Never share or commit.`n" +
          (($values.GetEnumerator() | Sort-Object Name | ForEach-Object { "$($_.Name)=$($_.Value)" }) -join "`n") + "`n"
  [System.IO.File]::WriteAllText($HostEnv, $text)
}
function Ensure-Secrets {
  $s = Read-HostEnv
  if (-not $s.API_KEY) { $s.API_KEY = & $Py -c "import secrets; print(secrets.token_urlsafe(32))" }
  if (-not $s.DATA_ENCRYPTION_KEY) { $s.DATA_ENCRYPTION_KEY = & $Py -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" }
  if (-not $s.CLASS_CODE -or $NewCode) { $s.CLASS_CODE = "{0:D4}" -f (Get-Random -Minimum 0 -Maximum 10000) }
  Save-HostEnv $s
  return $s
}

function Write-OrchestratorEnv($s) {
  # The orchestrator reads .env from its working directory (host\run): nothing from extractor\.env.
  $text = @"
# Written by host.ps1 on $(Get-Date -Format "yyyy-MM-dd HH:mm"): the class run's orchestrator.
MODE=fog
PUBLIC_HOST=$TlsName
DATABASE_URL=$ClassDb
API_HOST=127.0.0.1
API_PORT=$ApiPort
API_KEY=$($s.API_KEY)
DATA_ENCRYPTION_KEY=$($s.DATA_ENCRYPTION_KEY)
GRPC_HOST=0.0.0.0
SCAN_MODE=clamd
CLAMD_HOST=127.0.0.1
CLAMD_PORT=$ClamPort
BLOB_BACKEND=local
BLOB_DIR=data/blobs
PKI_DIR=data/pki
INBOX_BACKEND=none
LOCAL_ALLOWED_IN_FOG=false
SKILL_LINKS_AUTO_RUN=false
EMBED_MODEL=qwen3-embedding:0.6b
EMBED_DIGEST=$EmbedDigest
LLM_QUANTIZATIONS=Q4_K_M,Q8_0
"@
  [System.IO.File]::WriteAllText((Join-Path $Run ".env"), $text)
}

# ── checks ──────────────────────────────────────────────────────────────────────────────────────────────
function Check-Basics {
  if (-not (Test-Path $Py)) { Fail "No venv at $Py yet: run .\host\host.ps1 setup first." }
  if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { Fail "Docker isn't installed." }
  $null = Native { docker info --format "{{.ServerVersion}}" }
  if ($LASTEXITCODE -ne 0) { Fail "Docker isn't running. Start Docker Desktop, wait for 'Engine running', and rerun." }
  $free = [math]::Round((Get-PSDrive C).Free / 1GB, 1)
  if ($free -lt 3) { Write-Host "    Only $free GB free on C: (Postgres and ClamAV want about 2 GB)" -ForegroundColor Yellow }
}

function Health($service) {
  $id = Native { docker compose @Compose ps -q $service } | Select-Object -First 1
  if (-not $id) { return "missing" }
  return (Native { docker inspect -f "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}" $id }) | Select-Object -First 1
}

function Start-Services {
  Step "Starting Postgres and ClamAV"
  Loud { docker compose @Compose up -d postgres clamav }
  if ($LASTEXITCODE -ne 0) { Fail "Couldn't start them. See the errors above." }
  $deadline = (Get-Date).AddMinutes(12); $shown = ""
  while ((Get-Date) -lt $deadline) {
    $pg = Health "postgres"; $av = Health "clamav"
    $now = "postgres $pg, clamav $av"
    if ($now -ne $shown) { Write-Host "    $now"; $shown = $now }
    if ($pg -eq "healthy" -and $av -eq "healthy") { return }
    Start-Sleep -Seconds 5
  }
  Fail "Not healthy after 12 minutes ($shown). ClamAV downloads its signatures on a first start: check the internet connection."
}

# The status of a database's ESCO index (the CLI applies the migrations first, so it also creates the schema).
function Ontology-Status($db) {
  Push-Location $Run
  try {
    $env:PYTHONPATH = $Extractor; $env:DATABASE_URL = $db
    $out = Native { & $Py -m orchestrator.cli ontology status }
    return ($out | Where-Object { $_ -match '^\{' } | Select-Object -Last 1 | ConvertFrom-Json)
  } finally { Pop-Location; Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue }
}

function Psql($db, $sql) {
  return Native { docker compose @Compose exec -T postgres psql -U resume -d $db -tAc $sql }
}

function Ensure-ClassDb {
  if (-not (Psql "postgres" "SELECT 1 FROM pg_database WHERE datname = 'pyfac_class'")) {
    Step "Creating the class database (pyfac_class)"
    $null = Psql "postgres" "CREATE DATABASE pyfac_class"
  }
  $o = Ontology-Status $ClassDb
  if ($o -and $o.ready) { return $o }
  $dev = Ontology-Status $DevDb
  if ($dev -and $dev.ready) {
    Step "Copying the ESCO ontology from the dev database ($($dev.indexed) skills indexed; no CV data)"
    $tables = ($OntologyTables | ForEach-Object { "-t resume_extractor.$_" }) -join " "
    $truncate = "TRUNCATE " + (($OntologyTables | ForEach-Object { "resume_extractor.$_" }) -join ", ") + " CASCADE"
    $null = Psql "pyfac_class" $truncate
    Loud { docker compose @Compose exec -T postgres sh -c "pg_dump -U resume -d resume_extractor --data-only --disable-triggers $tables | psql -q -U resume -d pyfac_class -v ON_ERROR_STOP=1" }
    if ($LASTEXITCODE -ne 0) { Fail "Copying the ontology failed. See above." }
    return (Ontology-Status $ClassDb)
  }
  return $o
}

function Lan-Ip {
  if ($HostIp) { return $HostIp }
  $cfg = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq "Up" } | Select-Object -First 1
  if ($cfg) { return @($cfg.IPv4Address)[0].IPAddress }
  return "127.0.0.1"
}

# ── processes ───────────────────────────────────────────────────────────────────────────────────────────
function Pid-Of($name) {
  $file = Join-Path $Run "$name.pid"
  if (-not (Test-Path $file)) { return $null }
  $id = [int](Get-Content $file)
  $p = Get-Process -Id $id -ErrorAction SilentlyContinue
  if ($p -and $p.ProcessName -like "python*") { return $id }
  Remove-Item $file -ErrorAction SilentlyContinue
  return $null
}
function Stop-Named($name) {
  $id = Pid-Of $name
  if ($id) { Stop-Process -Id $id -Force -Confirm:$false; Write-Host "    stopped $name" }
  Remove-Item (Join-Path $Run "$name.pid") -ErrorAction SilentlyContinue
}
function Start-Named($name, $arguments) {
  $p = Start-Process -FilePath $Py -ArgumentList $arguments -WorkingDirectory $Run -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $Run "logs\$name.out.log") -RedirectStandardError (Join-Path $Run "logs\$name.log")
  Set-Content -Path (Join-Path $Run "$name.pid") -Value $p.Id
  return $p
}
function Api($path) {
  $s = Read-HostEnv
  return Invoke-RestMethod -TimeoutSec 5 -Headers @{ Authorization = "Bearer $($s.API_KEY)" } -Uri "http://127.0.0.1:$ApiPort$path"
}

function Firewall-Open {
  return [bool](Get-NetFirewallRule -DisplayName "PYFAC class fog" -ErrorAction SilentlyContinue)
}

# ── commands ────────────────────────────────────────────────────────────────────────────────────────────
switch ($Command) {
  "setup" {
    if (Test-Path $Py) { Write-Host "    .venv exists; updating it" }
    else {
      Step "Creating .venv (Python 3.12)"
      $launcher = Get-Command py -ErrorAction SilentlyContinue
      if ($launcher) { & py -3.12 -m venv (Join-Path $Fog ".venv") } else { & python -m venv (Join-Path $Fog ".venv") }
      if (-not (Test-Path $Py)) { Fail "Couldn't create the venv. Install Python 3.12 (https://www.python.org/downloads/) and rerun." }
    }
    Step "Installing the extractor and pyfac_fog"
    & $Py -m pip install --quiet --upgrade pip
    & $Py -m pip install --quiet -e "$Extractor[orchestrator,dev]" -e "$Fog[dev]"
    if ($LASTEXITCODE -ne 0) { Fail "pip failed. See above." }
    Write-Host "Ready: $Py" -ForegroundColor Green
  }

  "prepare" {
    Check-Basics
    $s = Ensure-Secrets
    Write-OrchestratorEnv $s
    Start-Services
    Step "Checking the ESCO index (skill linking needs it)"
    $o = Ensure-ClassDb
    if (-not $o) { Fail "Couldn't read the ontology status. See: $Py -m orchestrator.cli ontology status" }
    if (-not $o.ready) {
      Write-Host "    Not ready: $($o | ConvertTo-Json -Compress)" -ForegroundColor Yellow
      if (-not $OllamaUrl) {
        # This laptop's own Ollama, if it runs one.
        try { $null = Invoke-RestMethod -TimeoutSec 3 "http://127.0.0.1:11434/api/version"; $OllamaUrl = "http://127.0.0.1:11434" } catch {}
        if ($OllamaUrl) { Write-Host "    Using this laptop's Ollama ($OllamaUrl) to build the index" }
      }
      if (-not $OllamaUrl) {
        Fail ("The ESCO index must be built once, with qwen3-embedding:0.6b served by an Ollama somewhere (this laptop has none).`n" +
              "Rerun with -OllamaUrl http://<a laptop running Ollama>:11434 (that laptop: OLLAMA_HOST=0.0.0.0 ollama serve).")
      }
      Push-Location $Run
      try {
        $env:PYTHONPATH = $Extractor; $env:OLLAMA_URL = $OllamaUrl; $env:EMBED_BACKEND = "ollama"; $env:DATABASE_URL = $ClassDb
        # The ESCO zips (19 MB) aren't in the snapshot: here, or still in pyfac-12 beside this repo.
        $esco = @("data\ontology\esco", "..\pyfac-12\resume_extractor\data\ontology\esco") |
          ForEach-Object { Get-ChildItem (Join-Path $(if ($_ -like "..*") { $Fog } else { $Extractor }) "$_\*.zip") -ErrorAction SilentlyContinue } |
          Select-Object -First 2 | ForEach-Object { $_.FullName }
        $custom = Join-Path $Extractor "data\ontology\it_skills.json"
        if (-not $o.revision) {
          if ($esco) {
            Step "Importing ESCO"
            & $Py -m orchestrator.cli ontology import --esco @esco --custom $custom
          } else {
            # Enough for a rehearsal: CVs go through every step, but only tech skills (Python, React, Docker...) are
            # linked; the rest stay as written. Rerun prepare with the zips in place for the full ontology.
            Write-Host ("    No ESCO zips (extractor\data\ontology\esco, from https://esco.ec.europa.eu/en/use-esco/download, " +
                        "v1.2.1 classification CSV, en and fr).`n    Importing only the IT vocabulary (it_skills.json): " +
                        "tech skills get linked, other skills stay as written.") -ForegroundColor Yellow
            Step "Importing the IT vocabulary"
            & $Py -m orchestrator.cli ontology import --custom $custom
          }
          if ($LASTEXITCODE -ne 0) { Fail "The import failed. See above." }
        }
        Step "Building the index through $OllamaUrl (several minutes)"
        & $Py -m orchestrator.cli ontology index
        if ($LASTEXITCODE -ne 0) { Fail "Indexing failed. See above." }
      } finally { Pop-Location; Remove-Item Env:OLLAMA_URL, Env:EMBED_BACKEND, Env:DATABASE_URL -ErrorAction SilentlyContinue }
    } else {
      Write-Host "    Ready: revision $($o.revision), $($o.indexed) skills indexed"
    }
    Step "Sample CVs and the classmates' kit"
    & $Py (Join-Path $Here "make_samples.py") $Extractor | Out-Null
    & $Py (Join-Path $Here "pack.py")
    if (-not (Firewall-Open)) { Write-Host "`nNot done yet: .\host\host.ps1 firewall (once; it asks for administrator rights)." -ForegroundColor Yellow }
    Write-Host "`nPrepared. Send classmates host\run\kit\pyfac-fog-class.zip tonight (it holds no secrets);" -ForegroundColor Green
    Write-Host "they run join -Prepare at home. In class: .\host\host.ps1 start"
  }

  "firewall" {
    if (Firewall-Open) { Write-Host "Already open (rule 'PYFAC class fog')."; exit 0 }
    $cmd = "New-NetFirewallRule -DisplayName 'PYFAC class fog' -Direction Inbound -Action Allow -Protocol TCP " +
           "-LocalPort 8443,8444,$DashPort -Program '$Py' -Profile Any"
    Write-Host "Asking for administrator rights to run:`n  $cmd"
    Start-Process powershell -Verb RunAs -Wait -ArgumentList "-NoProfile", "-Command", $cmd
    if (Firewall-Open) { Write-Host "Open." -ForegroundColor Green } else { Fail "The rule isn't there. Run the command above in an administrator PowerShell." }
  }

  "start" {
    Check-Basics
    $s = Ensure-Secrets
    Write-OrchestratorEnv $s
    Start-Services
    $o = Ontology-Status $ClassDb
    if (-not $o -or -not $o.ready) { Fail "The class database's ESCO index isn't ready: run .\host\host.ps1 prepare first." }
    $ip = Lan-Ip
    if (-not (Firewall-Open)) { Write-Host "    The firewall rule is missing: laptops can't reach this one. Run .\host\host.ps1 firewall" -ForegroundColor Yellow }

    Stop-Named "orchestrator"; Stop-Named "dashboard"
    Step "Starting the orchestrator (fog mode, no local model)"
    # Environment variables beat host\run\.env: the ones that keep real CVs and local models out are set here too.
    $env:PYTHONPATH = $Extractor; $env:DATABASE_URL = $ClassDb; $env:MODE = "fog"; $env:LOCAL_ALLOWED_IN_FOG = "false"
    $null = Start-Named "orchestrator" @("-m", "orchestrator")
    Remove-Item Env:DATABASE_URL, Env:MODE, Env:LOCAL_ALLOWED_IN_FOG -ErrorAction SilentlyContinue
    $deadline = (Get-Date).AddMinutes(2); $ready = $false
    while ((Get-Date) -lt $deadline) {
      try { if ((Api "/readyz").ready) { $ready = $true; break } } catch {}
      if (-not (Pid-Of "orchestrator")) { break }
      Start-Sleep -Seconds 2
    }
    if (-not $ready) {
      Get-Content (Join-Path $Run "logs\orchestrator.log") -Tail 25 -ErrorAction SilentlyContinue
      Fail "The orchestrator didn't start (its log is above, all of it in host\run\logs\orchestrator.log)."
    }

    Step "Starting the dashboard"
    if ($InvitesOnly -or $AllowCode) { $s.INVITES_ONLY = $(if ($InvitesOnly) { "1" } else { "" }); Save-HostEnv $s }
    $env:API_URL = "http://127.0.0.1:$ApiPort"; $env:API_KEY = $s.API_KEY; $env:CLASS_CODE = $s.CLASS_CODE
    $env:INVITES_ONLY = $s.INVITES_ONLY
    $env:HOST_IP = $ip; $env:TLS_NAME = $TlsName; $env:CA_PATH = Join-Path $Run "data\pki\ca.crt"
    $env:JOBS_FILE = Join-Path $Run "jobs.json"; $env:SAMPLES_DIR = Join-Path $Here "samples"; $env:DASHBOARD_PORT = "$DashPort"; $env:CLASS_DB = $ClassDb
    $null = Start-Named "dashboard" @((Join-Path $Here "server.py"))
    Remove-Item Env:API_KEY, Env:DATA_ENCRYPTION_KEY -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    if (-not (Pid-Of "dashboard")) { Get-Content (Join-Path $Run "logs\dashboard.log") -Tail 20; Fail "The dashboard didn't start." }

    Write-Host "`nThe class fog is up." -ForegroundColor Green
    if ($s.INVITES_ONLY) {
      Write-Host "  Joining by invite only (the class code is off). For each friend: .\host\host.ps1 invite -Name <name>"
    } else {
    Write-Host "  Code $($s.CLASS_CODE)   laptops join with:"
    Write-Host "    .\join.ps1 -Class $ip -Code $($s.CLASS_CODE) -Name <name>"
    Write-Host "    ./join.sh --class $ip --code $($s.CLASS_CODE) --name <name>"
    Write-Host "  (Or invites only, nothing secret over the Wi-Fi: start -InvitesOnly, then invite -Name <name>)"
    }
    Write-Host "  Dashboard http://127.0.0.1:$DashPort (put it on the projector)"
    Write-Host "  Orchestrator view http://127.0.0.1:$DashPort/admin (jobs as graphs, laptops, queue, decisions)"
    Start-Process "http://127.0.0.1:$DashPort"
  }

  "status" {
    $orch = Pid-Of "orchestrator"; $dash = Pid-Of "dashboard"
    Write-Host ("orchestrator  {0}" -f $(if ($orch) { "running (pid $orch)" } else { "stopped" }))
    Write-Host ("dashboard     {0}" -f $(if ($dash) { "running (pid $dash), http://127.0.0.1:$DashPort" } else { "stopped" }))
    if ($orch) {
      try {
        $nodes = @(Api "/admin/nodes")
        $live = @($nodes | Where-Object { $_.status -eq "active" })
        Write-Host "laptops       $($live.Count) connected of $($nodes.Count) seen"
        foreach ($n in $nodes) {
          $sc = $n.scores
          Write-Host ("  {0,-24} {1,-9} reliability {2,-4} speed {3}" -f $n.name, $n.status, $sc.reliability, $(if ($null -ne $sc.performance) { $sc.performance } else { "-" }))
        }
      } catch { Write-Host "laptops       (the API doesn't answer: $($_.Exception.Message))" }
    }
    $s = Read-HostEnv
    if ($s.CLASS_CODE) { Write-Host "class code    $($s.CLASS_CODE)   address $(Lan-Ip)" }
    Write-Host ("firewall      {0}" -f $(if (Firewall-Open) { "open" } else { "closed: .\host\host.ps1 firewall" }))
  }

  "logs" { Get-Content (Join-Path $Run "logs\orchestrator.log") -Tail 60 -Wait }

  "stop" {
    Stop-Named "dashboard"; Stop-Named "orchestrator"
    if ($All) { Loud { docker compose @Compose stop postgres clamav } }
    Write-Host "Stopped. Laptops keep retrying; they reconnect by themselves at the next start."
  }

  "invite" {
    if ($Name -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,40}$') { Fail "-Name: letters, digits and dashes only (e.g. ali)." }
    if (-not (Pid-Of "orchestrator")) { Fail "The orchestrator isn't running: .\host\host.ps1 start first." }
    $ca = Join-Path $Run "data\pki\ca.crt"
    if (-not (Test-Path $ca)) { Fail "No certificate yet at $ca (start the host once)." }
    $s = Read-HostEnv
    $ip = Lan-Ip
    # One token per worker: the friend's join runs the ones their laptop can (an unused one just expires).
    $tokens = @{}
    foreach ($role in "llm", "embed") {
      $r = Invoke-RestMethod -TimeoutSec 10 -Method Post -Headers @{ Authorization = "Bearer $($s.API_KEY)" } `
        -Uri "http://127.0.0.1:$ApiPort/admin/enrollment-tokens" `
        -Body @{ display_name = "$Name-$role"; trust_tier = "trusted"; region = "class"; ttl_s = "86400" }
      $tokens[$role] = $r.token
    }
    $dir = Join-Path $Run "invites\$Name"
    New-Item -ItemType Directory -Force $dir | Out-Null
    Copy-Item -Force $ca (Join-Path $dir "ca.crt")
    $text = @"
PYFAC fog: $Name's invite (made $(Get-Date -Format "yyyy-MM-dd HH:mm"), valid 24 hours, works once).
Keep it to yourself: whoever has it can join as you. Delete it after joining.

1. Copy ca.crt from this folder into your pyfac-fog folder (the kit).
2. Docker Desktop running, same Wi-Fi as the host. From the pyfac-fog folder:

Windows (PowerShell):
  powershell -ExecutionPolicy Bypass -File .\join.ps1 -Orchestrator $ip -TlsName $TlsName -Name $Name -Ca .\ca.crt -LlmToken $($tokens.llm) -EmbedToken $($tokens.embed)

macOS, Linux:
  ./join.sh --orchestrator $ip --tls-name $TlsName --name $Name --ca ./ca.crt --llm-token $($tokens.llm) --embed-token $($tokens.embed)

If the host's address changes (another Wi-Fi), rerun the same command with the new address after -Orchestrator:
your laptop keeps its identity, the tokens are then ignored.
"@
    [System.IO.File]::WriteAllText((Join-Path $dir "JOIN.txt"), $text)
    Write-Host "Invite for $Name in $dir (JOIN.txt and ca.crt). Hand it over yourself; it works once, for 24 hours." -ForegroundColor Green
    Write-Host "    It names this laptop's address, $ip. If that changes, $Name reruns the command with the new one."
  }

  "pack" {
    & $Py (Join-Path $Here "make_samples.py") $Extractor | Out-Null
    & $Py (Join-Path $Here "pack.py")
  }
}
