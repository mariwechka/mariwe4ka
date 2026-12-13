#!/usr/bin/env bash
# Stage 44 infrastructure fix: the research collectors' live SQLite files leave the Windows bind mount (9p file sharing,
# whose lock calls hang on the D: hard disk) for the Docker volume ats-research-data (ext4 inside the Docker disk, also
# on D:). Only the five research containers stop (about 1-2 minutes); trading services are not touched. The old
# containers are kept as <name>-oldD and the Windows files stay in place, so the change can be rolled back.
# Run from Git Bash:  bash deployment/move-research-data-to-volume.sh
set -u
export MSYS_NO_PATHCONV=1
R="D:/ChatGPT/мариша/mariwe4ka/trading-system"
VOL=ats-research-data
NAMES="ats-diag42 ats-research-ec43agent ats-research-ec42agent ats-research-ec42ws ats-research-ec41"
log() { echo "$(date -u +%T) $*"; }

rollback() {
  log "ROLLBACK: $1"
  for c in $NAMES; do
    docker rm -f "$c" >/dev/null 2>&1
    if docker inspect "$c-oldD" >/dev/null 2>&1; then
      docker rename "$c-oldD" "$c" && docker update --restart unless-stopped "$c" >/dev/null && docker start "$c" >/dev/null
    fi
  done
  docker ps --format '{{.Names}} {{.Status}}' | grep -E "research|diag42"
  exit 1
}

docker volume create "$VOL" >/dev/null || exit 1
for c in $NAMES; do docker inspect "$c" >/dev/null || { log "missing $c"; exit 1; }; done
log "stopping research containers"
for c in $NAMES; do
  docker update --restart no "$c" >/dev/null
  timeout 120 docker stop -t 30 "$c" >/dev/null || timeout 60 docker kill "$c" >/dev/null
  [ "$(docker inspect -f '{{.State.Running}}' "$c")" = false ] || rollback "$c could not be stopped"
  docker rename "$c" "$c-oldD"
done
log "copying live files (writers are stopped)"
docker run --rm --network none -v "$R/data:/from:ro" -v "$VOL:/to" alpine:3 sh -c \
  'cd /from && cp -p stage41-events.sqlite3* stage42-ws.sqlite3* stage42-index.sqlite3* stage42-shadow.sqlite3* \
   stage43-shadow.sqlite3* *.json /to/ && mkdir -p /to/diagnostics && cp -rp diagnostics/. /to/diagnostics/ && chown -R 10001:10001 /to && ls /to | wc -l' \
  || rollback "copy failed"
log "integrity check inside the volume (hot journals roll back here)"
docker run --rm --network none -v "$VOL:/data" ats-stage41-research python -c "
import sqlite3
for f in ('stage41-events', 'stage42-ws', 'stage42-index', 'stage42-shadow', 'stage43-shadow'):
    db = sqlite3.connect(f'/data/{f}.sqlite3', timeout=30)
    r = db.execute('PRAGMA quick_check').fetchone()[0]
    print(f, r)
    assert r == 'ok', f
" || rollback "integrity check failed"
log "recreating containers on the volume"
SRC=(-v "$R:/src:ro" -w /src --entrypoint python)
docker run -d --name ats-research-ec41 --restart unless-stopped --cpus 0.25 --memory 256m "${SRC[@]}" -v "$VOL:/data" \
  ats-stage40-prod -m research.predictive.ec41 collect /data/stage41-events.sqlite3 >/dev/null || rollback ec41
docker run -d --name ats-research-ec42ws --restart unless-stopped --cpus 0.25 --memory 256m "${SRC[@]}" -v "$VOL:/data" \
  ats-stage41-prod -m research.predictive.ec42ws /data/stage42-ws.sqlite3 >/dev/null || rollback ec42ws
docker run -d --name ats-research-ec42agent --restart unless-stopped --cpus 0.5 --memory 768m "${SRC[@]}" -v "$VOL:/data" \
  -v ats-stage20_ats_data:/app/data ats-stage41-research -m research.predictive.ec42agent /data/stage42-ws.sqlite3 \
  /data/stage41-events.sqlite3 /data/stage42-index.sqlite3 /data/stage42-shadow.sqlite3 /app/data/stage42_ec_status.json \
  /data >/dev/null || rollback ec42agent
docker run -d --name ats-research-ec43agent --restart unless-stopped --cpus 0.5 --memory 768m --label ats.persistent=ec43 \
  -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONUNBUFFERED=1 "${SRC[@]}" -v "$VOL:/data" -v ats-stage20_ats_data:/app/data \
  ats-stage41-research -m research.predictive.ec43agent /data/stage42-ws.sqlite3 /data/stage41-events.sqlite3 \
  /data/stage42-index.sqlite3 /data/stage43-shadow.sqlite3 /app/data /data >/dev/null || rollback ec43agent
docker run -d --name ats-diag42 --restart unless-stopped --cpus 0.1 --memory 128m --group-add 0 \
  -v /var/run/docker.sock:/var/run/docker.sock:ro "${SRC[@]}" -v "$VOL:/data:ro" \
  --mount "type=volume,src=$VOL,dst=/out,volume-subpath=diagnostics" \
  ats-stage41-prod -m research.predictive.diag42 /out /data/stage42-ws.sqlite3 >/dev/null || rollback diag42
sleep 45
for c in $NAMES; do
  [ "$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' "$c")" = "true 0" ] || rollback "$c is not running steadily"
done
echo "Live research databases moved to Docker volume $VOL on $(date -u +%FT%TZ). The *.sqlite3 files of stage41-events,
stage42-ws, stage42-index, stage42-shadow, stage43-shadow here are frozen copies; see docs/OPERATIONS_RUNBOOK.md." \
  > "$R/data/LIVE_DATA_IN_VOLUME.txt"
log "done"; docker ps --format '{{.Names}} {{.Status}}' | grep -E "research|diag42"
