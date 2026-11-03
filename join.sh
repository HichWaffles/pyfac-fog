#!/usr/bin/env bash
# Joins this macOS or Linux laptop to the PYFAC fog in one command (Windows: join.ps1).
#   ./join.sh --orchestrator extract.pyfac.com --name hich --llm-token <token> --embed-token <token> --ca ./ca.crt
# Options: --workers auto|llm|embed|both (auto: the LLM worker on an NVIDIA GPU with 4 GB or more, or on the laptop's
# own Ollama on macOS; the embedding worker always), --cpu-llm (LLM on the CPU: slow), --max-concurrency N.
# Rerunning it on a laptop that already joined keeps its identity: tokens are then ignored.
set -euo pipefail
cd "$(dirname "$0")"

ORCH="" NAME="" LLM_TOKEN="" EMBED_TOKEN="" CA="" WORKERS=auto CPU_LLM=false MAXC=1
while [ $# -gt 0 ]; do
  case "$1" in
    --orchestrator) ORCH="$2"; shift 2 ;;
    --name) NAME="$2"; shift 2 ;;
    --llm-token) LLM_TOKEN="$2"; shift 2 ;;
    --embed-token) EMBED_TOKEN="$2"; shift 2 ;;
    --ca) CA="$2"; shift 2 ;;
    --workers) WORKERS="$2"; shift 2 ;;
    --cpu-llm) CPU_LLM=true; shift ;;
    --max-concurrency) MAXC="$2"; shift 2 ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *) echo "Unknown option $1 (see --help)" >&2; exit 1 ;;
  esac
done
step() { printf '\033[36m==> %s\033[0m\n' "$1"; }
fail() { printf '\033[31m%s\033[0m\n' "$1" >&2; exit 1; }
[ -n "$ORCH" ] && [ -n "$NAME" ] || fail "--orchestrator and --name are required (see --help)."
[[ "$NAME" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,40}$ ]] || fail "--name: letters, digits and dashes only (e.g. hich-laptop)."

step "Checking Docker"
command -v docker >/dev/null || fail "Docker isn't installed. Install Docker Desktop (macOS) or Docker Engine (Linux) and rerun."
docker info >/dev/null 2>&1 || fail "Docker is installed but not running. Start it and rerun."
docker compose version >/dev/null 2>&1 || fail "This Docker has no 'docker compose'. Update Docker and rerun."

step "Looking at the GPU"
GPU_MB=0 HOST_OLLAMA=false
if command -v nvidia-smi >/dev/null; then
  line=$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 || true)
  if [ -n "$line" ]; then GPU_MB=$(echo "$line" | cut -d, -f2 | tr -d ' '); echo "    NVIDIA $(echo "$line" | cut -d, -f1), ${GPU_MB} MB"; fi
fi
[ "$GPU_MB" -gt 0 ] || echo "    No NVIDIA GPU found"
if [ "$(uname)" = "Darwin" ] && curl -fsS -m 2 http://127.0.0.1:11434/api/version >/dev/null 2>&1; then
  HOST_OLLAMA=true; echo "    Ollama is running on this Mac: the LLM worker will use it (and the Apple GPU)"
fi
GOOD_GPU=false; [ "$GPU_MB" -ge 3800 ] && GOOD_GPU=true

# The machine as the orchestrator should picture it (Docker's VM on a Mac shows fewer cores and less memory). It only
# sets the starting speed estimate; measured tasks replace it.
GPU_VENDOR="" GPU_NAME=""
if [ "$GPU_MB" -gt 0 ]; then GPU_VENDOR=nvidia GPU_NAME=$(echo "$line" | cut -d, -f1 | sed 's/^ *//; s/ *$//')
elif $HOST_OLLAMA; then GPU_VENDOR=apple GPU_NAME="Apple $(uname -m)"; fi
if [ "$(uname)" = "Darwin" ]; then
  CORES=$(sysctl -n hw.ncpu); RAM_MB=$(( $(sysctl -n hw.memsize) / 1048576 )); OS="macOS $(sw_vers -productVersion)"
else
  CORES=$(nproc); RAM_MB=$(( $(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1024 )); OS="Linux $(uname -r)"
fi

RUN_LLM=false RUN_EMBED=false
case "$WORKERS" in
  llm) RUN_LLM=true ;;
  embed) RUN_EMBED=true ;;
  both) RUN_LLM=true; RUN_EMBED=true ;;
  auto) RUN_EMBED=true; { $GOOD_GPU || $HOST_OLLAMA || $CPU_LLM; } && RUN_LLM=true ;;
  *) fail "--workers: auto, llm, embed or both." ;;
esac
if $RUN_LLM && ! $GOOD_GPU && ! $HOST_OLLAMA && ! $CPU_LLM; then
  fail "The LLM worker needs an NVIDIA GPU with 4 GB or more (or Ollama on a Mac). --cpu-llm runs it on the CPU anyway (slow)."
fi
enrolled() { [ -n "$(docker volume ls -q --filter "name=pyfac-fog_identity-$1")" ]; }
if $RUN_LLM && [ -z "$LLM_TOKEN" ] && ! enrolled llm; then
  [ "$WORKERS" = auto ] && { echo "    No --llm-token: skipping the LLM worker"; RUN_LLM=false; } || fail "The LLM worker needs --llm-token."
fi
if $RUN_EMBED && [ -z "$EMBED_TOKEN" ] && ! enrolled embed; then
  [ "$WORKERS" = auto ] && { echo "    No --embed-token: skipping the embedding worker"; RUN_EMBED=false; } || fail "The embedding worker needs --embed-token."
fi
$RUN_LLM || $RUN_EMBED || fail "Nothing to run: give at least one token (--llm-token and/or --embed-token)."

PROFILES=() PEERS=() OLLAMA_LINE=""
if $RUN_LLM; then
  PROFILES+=(llm); PEERS+=(7801)
  if $GOOD_GPU; then PROFILES+=(nvidia)
  elif $HOST_OLLAMA; then OLLAMA_LINE="OLLAMA_URL=http://host.docker.internal:11434"
  else PROFILES+=(cpu); fi
fi
if $RUN_EMBED; then PROFILES+=(embed); PEERS+=(7802); fi
join_by() { local IFS=,; echo "$*"; }

mkdir -p config
if [ -n "$CA" ]; then
  step "Copying the orchestrator's certificate"
  case "$CA" in
    https://*) curl -fsSL "$CA" -o config/ca.crt ;;
    *) [ -f "$CA" ] || fail "--ca: $CA not found."; cp "$CA" config/ca.crt ;;
  esac
  grep -q "BEGIN CERTIFICATE" config/ca.crt || fail "--ca isn't a PEM certificate."
elif [ ! -f config/ca.crt ]; then
  fail "Give the orchestrator's certificate with --ca (a file path or an https:// address); the admin has it."
fi

step "Writing .env"
[ -f .env ] && cp .env .env.bak && echo "    The previous .env is in .env.bak"
cat > .env <<EOF
# Written by join.sh on $(date '+%Y-%m-%d %H:%M'). See .env.example for every setting.
ORCHESTRATOR_HOST=$ORCH
NODE_NAME=$NAME
COMPOSE_PROFILES=$(join_by "${PROFILES[@]}")
STATUS_PEERS=$(join_by "${PEERS[@]}")
LLM_ENROLLMENT_TOKEN=$LLM_TOKEN
EMBED_ENROLLMENT_TOKEN=$EMBED_TOKEN
MODEL=qwen3:4b
EMBED_MODEL=qwen3-embedding:0.6b
MAX_CONCURRENCY=$MAXC
PULL_MODELS=true
NODE_MIN_BATTERY=30
$OLLAMA_LINE
# This laptop, as join.sh saw it (the orchestrator's starting estimate of its speed).
FOG_GPU_VENDOR=$GPU_VENDOR
FOG_GPU_NAME=$GPU_NAME
FOG_GPU_MB=$( [ "$GPU_MB" -gt 0 ] && echo "$GPU_MB" )
FOG_CPU_CORES=$CORES
FOG_RAM_MB=$RAM_MB
FOG_OS=$OS
EOF
chmod 600 .env

step "Downloading the images (first time: a few minutes)"
if ! docker compose pull --quiet; then
  echo "    Couldn't download them; building them here instead"
  docker compose build || fail "Couldn't build the images either. See the errors above."
fi
step "Starting"
docker compose up -d --remove-orphans

step "Waiting for the orchestrator to accept this laptop (the first start also downloads the models)"
deadline=$(( $(date +%s) + 1200 ))
last=""                                   # port=state pairs already shown (bash 3 on macOS: no associative arrays)
while [ "$(date +%s)" -lt "$deadline" ]; do
  connected=0 refused=false
  for port in "${PEERS[@]}"; do
    s=$(curl -fsS -m 3 "http://127.0.0.1:$port/status" 2>/dev/null || true)
    state=$(echo "$s" | sed -n 's/.*"state": *"\([a-z_]*\)".*/\1/p')
    if [ -n "$state" ]; then
      case " $last " in
        *" $port=$state "*) ;;
        *) echo "    port $port: $state"; last="$(echo "$last" | tr ' ' '
' | grep -v "^$port=" | tr '
' ' ') $port=$state" ;;
      esac
    fi
    [ "$state" = connected ] && connected=$((connected + 1))
    [ "$state" = refused ] && refused=true
  done
  if [ "$connected" -eq "${#PEERS[@]}" ]; then
    printf '\n\033[32mThis laptop is in the fleet.\033[0m\n'
    echo "Status page: http://127.0.0.1:${PEERS[0]}   Control it with: ./fog.sh status | pause | resume | stop | start"
    (command -v open >/dev/null && open "http://127.0.0.1:${PEERS[0]}") || (command -v xdg-open >/dev/null && xdg-open "http://127.0.0.1:${PEERS[0]}") || true
    exit 0
  fi
  $refused && fail "The orchestrator refused a worker: its token was already used, expired or revoked. Ask for a new token, run ./fog.sh leave, then join again."
  sleep 5
done
echo "Not connected after 20 minutes. Look at ./fog.sh status and ./fog.sh logs; the workers keep retrying." >&2
exit 1
