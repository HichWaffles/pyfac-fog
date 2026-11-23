#!/usr/bin/env bash
# Joins this macOS or Linux laptop to the PYFAC fog in one command (Windows: join.ps1).
#   With the invite the host handed you (nothing secret crosses the Wi-Fi):  ./join.sh --invite ./ali.invite
#   ... and when the invite's host address is wrong: ./join.sh --invite ./ali.invite --ip 192.168.1.20
#   In class (the host's screen shows its address and a code):  ./join.sh --class 192.168.1.20 --code 4821 --name ali
#   The night before, download everything (about 3 GB):        ./join.sh --prepare
#   Elsewhere: ./join.sh --orchestrator extract.pyfac.com --name ali --llm-token <t> --embed-token <t> --ca ./ca.crt
# Options: --workers auto|llm|embed|both (auto: the LLM worker on an NVIDIA GPU with 4 GB or more, or on the laptop's
# own Ollama on macOS; the embedding worker always), --cpu-llm (LLM on the CPU: slow), --max-concurrency N,
# --tls-name NAME (the orchestrator's certificate name, when reaching it by IP).
# Rerunning it on a laptop that already joined keeps its identity. Its tokens are then used only when a worker's
# certificate has expired (the laptop was offline more than a day): the worker enrolls again with them as it starts.
set -euo pipefail
cd "$(dirname "$0")"

# The exact builds: qwen3:4b alone is a tag Ollama moves (today it is the 2507 thinking build, which the pipeline was
# tuned on). The embedding model must be the orchestrator's, name and build.
MODEL=qwen3:4b-thinking-2507-q4_K_M
EMBED_MODEL=qwen3-embedding:0.6b

INVITE="" CLASS="" CODE="" PREPARE=false ORCH="" NAME="" LLM_TOKEN="" EMBED_TOKEN="" CA="" TLS_NAME="" WORKERS=auto CPU_LLM=false MAXC=1
while [ $# -gt 0 ]; do
  case "$1" in
    --invite) INVITE="$2"; shift 2 ;;
    --class) CLASS="$2"; shift 2 ;;
    --code) CODE="$2"; shift 2 ;;
    --prepare) PREPARE=true; shift ;;
    --orchestrator|--ip|--address) ORCH="$2"; shift 2 ;;
    --name) NAME="$2"; shift 2 ;;
    --llm-token) LLM_TOKEN="$2"; shift 2 ;;
    --embed-token) EMBED_TOKEN="$2"; shift 2 ;;
    --ca) CA="$2"; shift 2 ;;
    --tls-name) TLS_NAME="$2"; shift 2 ;;
    --workers) WORKERS="$2"; shift 2 ;;
    --cpu-llm) CPU_LLM=true; shift ;;
    --max-concurrency) MAXC="$2"; shift 2 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "Unknown option $1 (see --help)" >&2; exit 1 ;;
  esac
done
step() { printf '\033[36m==> %s\033[0m\n' "$1"; }
fail() { printf '\033[31m%s\033[0m\n' "$1" >&2; exit 1; }

# An invite (host script: invite <name>): KEY=value lines, then the host's CA certificate.
if [ -n "$INVITE" ]; then
  [ -f "$INVITE" ] || fail "--invite: $INVITE not found."
  inv() { sed -n "s/^$1=//p" "$INVITE" | head -1 | tr -d '\r'; }
  # An address given with --ip wins: the host may have written one this laptop can't reach (a VPN's, another network's).
  [ -n "$ORCH" ] || ORCH=$(inv ORCHESTRATOR)
  TLS_NAME=$(inv TLS_NAME)
  [ -n "$NAME" ] || NAME=$(inv NAME)
  [ -n "$LLM_TOKEN" ] || LLM_TOKEN=$(inv LLM_TOKEN)
  [ -n "$EMBED_TOKEN" ] || EMBED_TOKEN=$(inv EMBED_TOKEN)
  PORT_LINES=$(grep -E '^ORCHESTRATOR_(ENROLL_)?PORT=' "$INVITE" | tr -d '\r' || true)
  grep -q "BEGIN CERTIFICATE" "$INVITE" && [ -n "$ORCH" ] || fail "--invite: $INVITE isn't a PYFAC fog invite."
  mkdir -p config
  sed -n '/-----BEGIN CERTIFICATE-----/,/-----END CERTIFICATE-----/p' "$INVITE" | tr -d '\r' > config/ca.crt
  echo "    Invite for $NAME, host $ORCH"
fi
if ! $PREPARE; then
  [ -n "$NAME" ] || fail "--name is required (letters, digits and dashes, e.g. ali-laptop)."
  [[ "$NAME" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,40}$ ]] || fail "--name: letters, digits and dashes only (e.g. ali-laptop)."
  [ -n "$CLASS" ] || [ -n "$ORCH" ] || fail "Give --class <host> --code <code> (in class), or --orchestrator <host> with tokens."
fi

step "Checking Docker"
command -v docker >/dev/null || fail "Docker isn't installed. Install Docker Desktop (macOS) or Docker Engine (Linux) and rerun."
if ! docker info >/dev/null 2>&1 && [ "$(uname)" = "Darwin" ] && [ -d /Applications/Docker.app ]; then
  echo "    Starting Docker Desktop (a minute or two)"; open -a Docker
  for _ in $(seq 60); do sleep 4; docker info >/dev/null 2>&1 && break; done
fi
docker info >/dev/null 2>&1 || fail "Docker is installed but not running. Start it and rerun."
docker compose version >/dev/null 2>&1 || fail "This Docker has no 'docker compose'. Update Docker and rerun."

step "Looking at the GPU"
GPU_MB=0 HOST_OLLAMA=false line=""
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

# In class: tokens, address and certificate from the host.
if [ -n "$CLASS" ] && ! $PREPARE; then
  step "Asking the class host for this laptop's tokens"
  case "$CLASS" in *:*) HOSTPART=$CLASS ;; *) HOSTPART="$CLASS:7900" ;; esac
  want_llm=false want_embed=false
  $RUN_LLM && ! enrolled llm && want_llm=true
  $RUN_EMBED && ! enrolled embed && want_embed=true
  answer=$(mktemp)
  code=$(curl -sS -m 15 -o "$answer" -w '%{http_code}' -H 'Content-Type: application/json' \
    -d "{\"code\":\"$CODE\",\"name\":\"$NAME\",\"llm\":$want_llm,\"embed\":$want_embed}" \
    "http://$HOSTPART/api/join?format=sh" || echo 000)
  [ "$code" = 200 ] || { msg=$(cat "$answer" 2>/dev/null); rm -f "$answer"
    fail "The class host said: ${msg:-no answer from http://$HOSTPART (on the same Wi-Fi as the host? Its firewall open?)}"; }
  val() { sed -n "s/^$1=//p" "$answer" | head -1; }
  # The orchestrator runs beside the join desk this laptop just reached: that address works, whatever the host
  # advertises. --ip still wins.
  [ -n "$ORCH" ] || ORCH=${HOSTPART%%:*}
  TLS_NAME=$(val TLS_NAME)
  [ -n "$(val LLM_TOKEN)" ] && LLM_TOKEN=$(val LLM_TOKEN)
  [ -n "$(val EMBED_TOKEN)" ] && EMBED_TOKEN=$(val EMBED_TOKEN)
  mkdir -p config && sed -n '/-----BEGIN CERTIFICATE-----/,$p' "$answer" > config/ca.crt
  rm -f "$answer"
  echo "    Orchestrator $ORCH ($TLS_NAME)"
fi

if ! $PREPARE; then
  if $RUN_LLM && [ -z "$LLM_TOKEN" ] && ! enrolled llm; then
    [ "$WORKERS" = auto ] && { echo "    No LLM token: skipping the LLM worker"; RUN_LLM=false; } || fail "The LLM worker needs --llm-token."
  fi
  if $RUN_EMBED && [ -z "$EMBED_TOKEN" ] && ! enrolled embed; then
    [ "$WORKERS" = auto ] && { echo "    No embedding token: skipping the embedding worker"; RUN_EMBED=false; } || fail "The embedding worker needs --embed-token."
  fi
  kept="keeps its identity from an earlier join; if its certificate expired (offline more than a day), it enrolls again with this token when it starts."
  if $RUN_LLM && [ -n "$LLM_TOKEN" ] && enrolled llm; then echo "    The LLM worker $kept"; fi
  if $RUN_EMBED && [ -n "$EMBED_TOKEN" ] && enrolled embed; then echo "    The embedding worker $kept"; fi
  $RUN_LLM || $RUN_EMBED || fail "Nothing to run: give at least one token (--llm-token and/or --embed-token)."
fi

PROFILES=() PEERS=() WORKER_SERVICES=() OLLAMA_LINE=""
if $RUN_LLM; then
  PROFILES+=(llm); PEERS+=(7801); WORKER_SERVICES+=(worker-llm)
  if $GOOD_GPU; then PROFILES+=(nvidia)
  elif $HOST_OLLAMA; then OLLAMA_LINE="OLLAMA_URL=http://host.docker.internal:11434"
  else PROFILES+=(cpu); fi
fi
if $RUN_EMBED; then PROFILES+=(embed); PEERS+=(7802); WORKER_SERVICES+=(worker-embed); fi
join_by() { local IFS=,; echo "$*"; }

mkdir -p config
if [ -n "$CA" ]; then
  step "Copying the orchestrator's certificate"
  case "$CA" in
    https://*) curl -fsSL "$CA" -o config/ca.crt ;;
    *) [ -f "$CA" ] || fail "--ca: $CA not found."; cp "$CA" config/ca.crt ;;
  esac
fi
if ! $PREPARE; then
  [ -f config/ca.crt ] || fail "Give the orchestrator's certificate with --ca (a file path or an https:// address); the admin has it."
  grep -q "BEGIN CERTIFICATE" config/ca.crt || fail "config/ca.crt isn't a PEM certificate."
fi

# Base images built here from the bundled source (get_images) are kept across reruns.
NODE_IMAGES=""
[ -f .env ] && NODE_IMAGES=$(grep -E '^NODE_IMAGE_(LLM|EMBED)=' .env || true)
PORT_LINES=${PORT_LINES:-}
[ -z "$PORT_LINES" ] && [ -f .env ] && PORT_LINES=$(grep -E '^ORCHESTRATOR_(ENROLL_)?PORT=' .env || true)
write_env() {
  [ -f .env ] && cp .env .env.bak
  cat > .env <<EOF
# Written by join.sh on $(date '+%Y-%m-%d %H:%M'). See .env.example for every setting.
ORCHESTRATOR_HOST=${ORCH:-not-joined-yet}
TLS_SERVER_NAME=$TLS_NAME
NODE_NAME=${NAME:-$(hostname -s | tr '[:upper:]' '[:lower:]')}
COMPOSE_PROFILES=$(join_by "${PROFILES[@]}")
STATUS_PEERS=$(join_by "${PEERS[@]}")
LLM_ENROLLMENT_TOKEN=$LLM_TOKEN
EMBED_ENROLLMENT_TOKEN=$EMBED_TOKEN
MODEL=$MODEL
EMBED_MODEL=$EMBED_MODEL
MAX_CONCURRENCY=$MAXC
PULL_MODELS=true
NODE_MIN_BATTERY=30
$OLLAMA_LINE
# This laptop, as join.sh saw it (the orchestrator's starting estimate of its speed).
FOG_GPU_VENDOR=$GPU_VENDOR
FOG_GPU_NAME=$GPU_NAME
FOG_GPU_MB=$( [ "$GPU_MB" -gt 0 ] && echo "$GPU_MB" || true )
FOG_CPU_CORES=$CORES
FOG_RAM_MB=$RAM_MB
FOG_OS=$OS
$NODE_IMAGES
$PORT_LINES
EOF
  chmod 600 .env
}

get_images() {
  step "Getting the images (first time: a few minutes)"
  docker compose pull --ignore-buildable --quiet || fail "Couldn't download the model server image. Check the internet connection and rerun."
  WORKER_SERVICES+=(status-ui updater)
  docker compose pull --quiet "${WORKER_SERVICES[@]}" 2>/dev/null && return 0
  # The worker images aren't public: build them here, from extractor/ (this repo's copy of the extractor).
  [ -f extractor/node/Dockerfile ] || \
    fail "Couldn't download the worker images, and this folder has no extractor/ to build them from. Use the class kit."
  echo "    Building them here from extractor/ (once; about 5 minutes)"
  NODE_IMAGES=""
  if $RUN_LLM; then
    docker build -t resume-node-llm:local -f extractor/node/Dockerfile extractor \
      || fail "Building the LLM worker's base image failed. See the errors above."
    NODE_IMAGES="NODE_IMAGE_LLM=resume-node-llm:local"
  fi
  if $RUN_EMBED; then
    docker build -t resume-node-embed:local -f extractor/node/Dockerfile.embed extractor \
      || fail "Building the embedding worker's base image failed. See the errors above."
    NODE_IMAGES="$NODE_IMAGES
NODE_IMAGE_EMBED=resume-node-embed:local"
  fi
  write_env
  docker compose build "${WORKER_SERVICES[@]}" || fail "Building the worker images failed. See the errors above."
}

step "Writing .env"
write_env
get_images

if $PREPARE; then
  pull_model() {
    step "Downloading $2"
    docker compose up -d "$1"
    sleep 3
    docker compose exec -T "$1" ollama pull "$2" || fail "Downloading $2 failed. Check the internet connection and rerun."
  }
  if $RUN_LLM; then
    if $GOOD_GPU; then pull_model ollama "$MODEL"
    elif $HOST_OLLAMA; then step "Downloading $MODEL"; ollama pull "$MODEL" || fail "Downloading $MODEL failed."
    else pull_model ollama-cpu "$MODEL"; fi
  fi
  $RUN_EMBED && pull_model ollama-embed "$EMBED_MODEL"
  docker compose stop >/dev/null 2>&1 || true
  printf '\n\033[32mReady.\033[0m In class, join with the command on the host'"'"'s screen:\n'
  echo "  ./join.sh --class <host address> --code <code> --name <your name>"
  exit 0
fi

step "Starting"
docker compose up -d --remove-orphans

step "Waiting for the orchestrator to accept this laptop (a first start also downloads the models)"
deadline=$(( $(date +%s) + 1200 ))
last=""                                   # port=state pairs already shown (bash 3 on macOS: no associative arrays)
while [ "$(date +%s)" -lt "$deadline" ]; do
  connected=0 refused=false expired=false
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
    [ "$state" = expired ] && expired=true
  done
  if [ "$connected" -eq "${#PEERS[@]}" ]; then
    printf '\n\033[32mThis laptop is in the fleet.\033[0m\n'
    echo "Status page: http://127.0.0.1:7800   Control it with: ./fog.sh status | pause | resume | stop | start"
    (command -v open >/dev/null && open "http://127.0.0.1:7800") || (command -v xdg-open >/dev/null && xdg-open "http://127.0.0.1:7800") || true
    exit 0
  fi
  $expired && fail "This laptop's certificate expired (offline more than a day): ask the host for a new invite, then run ./fog.sh leave and join again."
  $refused && fail "The orchestrator refused a worker: its token was already used, expired or revoked. Run ./fog.sh leave, then join again."
  sleep 5
done
echo "Not connected after 20 minutes. Look at ./fog.sh status and ./fog.sh logs; the workers keep retrying." >&2
exit 1
