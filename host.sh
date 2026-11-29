#!/usr/bin/env bash
# Runs the class fog on this macOS or Linux laptop, all in Docker: one command (Windows: host.ps1).
#   ./host.sh                   start (or restart) everything, then open the dashboard. The images are the stable
#                               build on GHCR, and the updater keeps the host on it (every push to main)
#   ./host.sh invite ali        ali's invite, host/invites/ali.invite: hand it over yourself; works once, within 14 days
#   ./host.sh account add ali   an account for the admin app and the recruiting site; its password is shown once
#                               (also: account reset|disable|enable|remove <name>, account list). The first start
#                               makes the owner, "admin" (admin@fog.local), and shows its password.
#   ./host.sh status | logs | stop
# Options for start: --allow-code (a class code anyone who sees the screen can use; default: invites only),
# --build (the images built from this folder; updates off), --invites-only, --new-code, --host-ip ADDRESS, --index-ollama URL (build the skill index through another machine's
# Ollama), --local-index (through an Ollama container here). By default the index is copied from the dev database
# when it's on this machine (resume_extractor's dev Postgres: only the ontology tables, no CV): the host runs no model.
set -euo pipefail
cd "$(dirname "$0")"
COMPOSE=(docker compose -f host/compose.yml)
ENV_FILE=host/.env
DASHBOARD="http://127.0.0.1:${DASHBOARD_PORT:-7901}"
step() { printf '\033[36m==> %s\033[0m\n' "$1"; }
fail() { printf '\033[31m%s\033[0m\n' "$1" >&2; exit 1; }

CMD=${1:-start}; [ $# -gt 0 ] && shift
ACTION=""
BUILD=false ALLOW=false ONLY=false NEW=false HOST_IP_ARG="" NAME="" INDEX_OLLAMA="" LOCAL_INDEX=false
while [ $# -gt 0 ]; do
  case "$1" in
    --allow-code) ALLOW=true; shift ;;
    --invites-only) ONLY=true; shift ;;
    --new-code) NEW=true; shift ;;
    --host-ip) HOST_IP_ARG="$2"; shift 2 ;;
    --index-ollama) INDEX_OLLAMA="$2"; shift 2 ;;
    --local-index) LOCAL_INDEX=true; shift ;;
    --build) BUILD=true; shift ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
    *) if [ "$CMD" = account ] && [ -z "$ACTION" ]; then ACTION="$1"; else NAME="$1"; fi; shift ;;
  esac
done

ensure_docker() {
  command -v docker >/dev/null || fail "Docker isn't installed. Install Docker Desktop (macOS) or Docker Engine (Linux), then rerun."
  if ! docker info >/dev/null 2>&1 && [ "$(uname)" = Darwin ] && [ -d /Applications/Docker.app ]; then
    step "Starting Docker Desktop (a minute or two)"; open -a Docker
    for _ in $(seq 60); do sleep 4; docker info >/dev/null 2>&1 && break; done
  fi
  docker info >/dev/null 2>&1 || fail "Docker isn't running. Start it and rerun."
}
get() { [ -f "$ENV_FILE" ] && sed -n "s/^$1=//p" "$ENV_FILE" | head -1 || true; }
has() { [ -f "$ENV_FILE" ] && grep -q "^$1=" "$ENV_FILE"; }
key() { head -c "$1" /dev/urandom | base64 | tr '+/' '-_' | tr -d '\n'; }
lan_ip() {
  [ -n "$HOST_IP_ARG" ] && { echo "$HOST_IP_ARG"; return; }
  if [ "$(uname)" = Darwin ]; then
    ipconfig getifaddr "$(route -n get default 2>/dev/null | awk '/interface:/{print $2}')" 2>/dev/null || echo 127.0.0.1
  else
    ip route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<NF;i++) if ($i=="src") {print $(i+1); exit}}' || echo 127.0.0.1
  fi
}
state() { curl -fsS -m 4 "$DASHBOARD/api/state" 2>/dev/null || true; }

case "$CMD" in
  start)
    ensure_docker
    PG=$(get POSTGRES_PASSWORD); [ -n "$PG" ] || PG=$(key 18)
    API=$(get API_KEY); [ -n "$API" ] || API=$(key 32)
    FERNET=$(get DATA_ENCRYPTION_KEY); [ -n "$FERNET" ] || FERNET=$(key 32)
    AUTH=$(get FOG_AUTH_SECRET); [ -n "$AUTH" ] || AUTH=$(key 32)       # the apps' sign-in check (accounts)
    CODE=$(get CLASS_CODE); { [ -z "$CODE" ] || $NEW; } && CODE=$(printf '%04d' $((RANDOM % 10000)))
    if has INVITES_ONLY; then ONLY_VAL=$(get INVITES_ONLY); else ONLY_VAL=1; fi
    $ALLOW && ONLY_VAL=""; $ONLY && ONLY_VAL=1
    IP=$(lan_ip)
    [ -n "$INDEX_OLLAMA" ] || INDEX_OLLAMA=$(get INDEX_OLLAMA_URL)
    PROFILES=""; $LOCAL_INDEX && PROFILES=local-index
    umask 077
    printf '# Made by host.sh: this laptop'"'"'s class secrets and address. Never share or commit.\nPOSTGRES_PASSWORD=%s\nAPI_KEY=%s\nDATA_ENCRYPTION_KEY=%s\nCLASS_CODE=%s\nINVITES_ONLY=%s\nHOST_IP=%s\n' \
      "$PG" "$API" "$FERNET" "$CODE" "$ONLY_VAL" "$IP" > "$ENV_FILE"
    printf 'INDEX_OLLAMA_URL=%s\nCOMPOSE_PROFILES=%s\nFOG_AUTH_SECRET=%s\n' "$INDEX_OLLAMA" "$PROFILES" "$AUTH" >> "$ENV_FILE"
    if $BUILD; then echo "UPDATES=off" >> "$ENV_FILE"; else echo "UPDATES=on" >> "$ENV_FILE"; fi
    # The dev database holds the skill index init copies (the ontology tables only): started when it's on this machine.
    [ -n "$(docker ps -a -q --filter 'name=^resume_extractor-postgres-1$')" ] && docker start resume_extractor-postgres-1 >/dev/null 2>&1 || true
    step "Getting the images and starting (the first time: images, ClamAV's signatures and the skill index, 10 to 15 minutes)"
    if $BUILD; then UP=(up -d --build --remove-orphans); else
      # The stable build from GHCR; what can't be downloaded (no internet, packages still private) is built here.
      "${COMPOSE[@]}" pull --ignore-pull-failures --quiet || true
      UP=(up -d --remove-orphans)
    fi
    "${COMPOSE[@]}" "${UP[@]}" || { "${COMPOSE[@]}" logs --tail 30 init orchestrator; fail "Starting failed (errors above)."; }
    shown=""
    for _ in $(seq 300); do
      s=$(state); [ -n "$s" ] && echo "$s" | grep -q '"orchestrator": {' && break
      ps=$("${COMPOSE[@]}" ps -a --format '{{.Service}} {{.State}} {{.Health}}' | tr '\n' ',')
      [ "$ps" != "$shown" ] && { echo "    $ps"; shown=$ps; }
      if "${COMPOSE[@]}" ps -a --format '{{.Service}} {{.ExitCode}}' | grep -Eq '^init [1-9]'; then
        "${COMPOSE[@]}" logs --tail 30 init; fail "The setup (init) failed. Its log is above."
      fi
      sleep 5
    done
    [ -n "$(state)" ] || fail "Not ready after 25 minutes: ./host.sh status, ./host.sh logs."
    printf '\n\033[32mThe fog is up.\033[0m\n'
    # The owner's account, made once (the admin app lets admin@fog.local in from the start: ADMIN_BOOTSTRAP_EMAILS).
    owner=$("${COMPOSE[@]}" exec -T dashboard python -m pyfac_fog.accounts ensure-owner admin 2>/dev/null || true)
    [ -n "$owner" ] && printf '\033[33m  %s\n  Note it now: it isn'"'"'t shown again (./host.sh account reset admin for a new one).\033[0m\n' "$owner"
    if [ -n "$ONLY_VAL" ]; then echo "  Joining by invite: ./host.sh invite <name> for each friend, then hand them the file."
    else echo "  Class code $CODE: ./join.sh --class $IP --code $CODE --name <name>"; fi
    echo "  The kit for friends' laptops: http://$IP:${DESK_PORT:-7900}/kit.zip (no secrets in it)"
    echo "  Dashboard $DASHBOARD (the projector) · orchestrator view $DASHBOARD/admin"
    [ -n "${PYFAC_NO_OPEN:-}" ] || { (command -v open >/dev/null && open "$DASHBOARD") || (command -v xdg-open >/dev/null && xdg-open "$DASHBOARD") || true; }
    ;;
  invite)
    [[ "$NAME" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,40}$ ]] || fail "Usage: ./host.sh invite <name> (letters, digits and dashes)."
    [ -n "$(state)" ] || fail "The host isn't running: ./host.sh first."
    mkdir -p host/invites; umask 077
    curl -fsS -m 15 -X POST -H "Content-Type: application/json" -d "{\"name\":\"$NAME\"}" "$DASHBOARD/api/invite" -o "host/invites/$NAME.invite" \
      || fail "No invite (is the host running? ./host.sh status)."
    printf '\033[32mInvite for %s in host/invites/%s.invite\033[0m\n' "$NAME" "$NAME"
    echo "  Hand it over yourself; it works once, within 14 days. $NAME runs, in the kit's folder:"
    echo "    ./join.sh --invite ./$NAME.invite     (Windows: .\\join.ps1 -Invite .\\$NAME.invite)"
    ;;
  account)
    case "$ACTION" in add|reset|disable|enable|remove) [[ "$NAME" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{1,39}$ ]] \
      || fail "Usage: ./host.sh account $ACTION <name> (2 to 40 letters, digits, '.', '_' or '-')." ;;
      list) NAME="" ;;
      *) fail "Usage: ./host.sh account add|reset|disable|enable|remove <name>, or ./host.sh account list." ;;
    esac
    [ -n "$(state)" ] || fail "The host isn't running: ./host.sh first."
    NAME=$(printf '%s' "$NAME" | tr '[:upper:]' '[:lower:]')
    "${COMPOSE[@]}" exec -T dashboard python -m pyfac_fog.accounts "$ACTION" ${NAME:+"$NAME"} || exit 1
    if [ "$ACTION" = add ]; then
      echo "  Give it to them yourself. It opens nothing on its own: make $NAME@fog.local an admin (admin app,"
      echo "  Admins) or a sponsor's recruiter (admin app, Recruiting)."
    fi
    ;;
  status) "${COMPOSE[@]}" ps -a; s=$(state); [ -n "$s" ] && echo "$s" | head -c 400 && echo || echo "dashboard not answering" ;;
  logs) "${COMPOSE[@]}" logs -f --tail 80 init orchestrator dashboard ;;
  stop) "${COMPOSE[@]}" stop; echo "Stopped. The class database is kept; laptops reconnect by themselves at the next start." ;;
  *) fail "Unknown command $CMD (start, invite, account, status, logs, stop)." ;;
esac
