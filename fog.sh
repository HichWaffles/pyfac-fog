#!/usr/bin/env bash
# Controls this laptop's PYFAC fog workers (Windows: fog.ps1).
#   ./fog.sh status     what each worker is doing
#   ./fog.sh pause      no new work; running tasks finish (kept across restarts)
#   ./fog.sh resume     take work again
#   ./fog.sh open       the status page in the browser
#   ./fog.sh logs       follow the workers' logs
#   ./fog.sh stop       stop the containers (running tasks go back to the fleet)
#   ./fog.sh start      start them again
#   ./fog.sh update     download the latest images and restart
#   ./fog.sh leave      stop and forget this laptop's identity (to join again, you need new tokens)
set -euo pipefail
cd "$(dirname "$0")"

ports() {
  local line; line=$(grep -m1 '^STATUS_PEERS=' .env 2>/dev/null | cut -d= -f2 || true)
  echo "${line:-7801,7802}" | tr ',' ' '
}
field() { sed -n "s/.*\"$1\": *\"\{0,1\}\([^\",}]*\).*/\1/p" | head -1; }

each() {  # each status|pause|resume
  local any=false
  for port in $(ports); do
    if [ "$1" = status ]; then s=$(curl -fsS -m 3 "http://127.0.0.1:$port/status" 2>/dev/null || true)
    else s=$(curl -fsS -m 3 -X POST -H "X-Fog: 1" "http://127.0.0.1:$port/$1" 2>/dev/null || true); fi
    if [ -z "$s" ]; then printf '%-22s not running\n' "port $port"; continue; fi
    any=true
    name=$(echo "$s" | field name); state=$(echo "$s" | field state); paused=$(echo "$s" | field paused)
    working=$(echo "$s" | grep -o '"running": *\[[^]]*\]' | grep -o '"type": *"[^"]*"' | cut -d'"' -f4 | paste -sd, - || true)
    case "$state" in
      connected) what="connected, waiting for work"
                 [ -n "$working" ] && what="working: $working"
                 [ "$paused" = true ] && what="paused" ;;
      reconnecting) what="can't reach the orchestrator, retrying ($(echo "$s" | field last_error))" ;;
      pulling_models) what="downloading the model (first start)" ;;
      refused) what="REFUSED by the orchestrator: $(echo "$s" | field last_error)" ;;
      expired) what="EXPIRED: this laptop's certificate expired (offline more than a day): ask the host for a new invite, then run ./fog.sh leave and join again" ;;
      *) what="$state" ;;
    esac
    printf '%-22s %s\n%-22s done %s, failed %s\n' "$name" "$what" "" "$(echo "$s" | field done)" "$(echo "$s" | field failed)"
  done
  $any || echo "No worker is running. Start them with: ./fog.sh start"
}

case "${1:-status}" in
  status|pause|resume) each "${1:-status}" ;;
  open) url="http://127.0.0.1:7800"; (command -v open >/dev/null && open "$url") || xdg-open "$url" ;;
  logs) docker compose logs -f --tail 100 worker-llm worker-embed ;;
  stop) docker compose stop ;;
  start) docker compose up -d; sleep 3; each status ;;
  update) docker compose pull; docker compose up -d; sleep 3; each status ;;
  leave)
    read -r -p "This stops the workers and deletes this laptop's identity (keys and certificates). Type leave to confirm: " answer
    [ "$answer" = leave ] || { echo "Nothing changed."; exit 0; }
    docker compose down
    docker volume rm pyfac-fog_identity-llm pyfac-fog_identity-embed >/dev/null 2>&1 || true
    echo "Done. Ask an admin to revoke this laptop on the Laptops page. The downloaded models are kept;"
    echo "'docker volume rm pyfac-fog_models pyfac-fog_models-embed' frees their space (about 3 GB)." ;;
  *) sed -n '2,11p' "$0"; exit 1 ;;
esac
