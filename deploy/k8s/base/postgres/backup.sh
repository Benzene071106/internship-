#!/bin/sh
# Copy the database all the time. Runs for ever, away from the server that holds the database.
# Each run is a folder of its own in $BACKUP_DIR: a full copy, and every change since, streamed as it happens. A new run
# starts after $RUN_SECONDS, and whenever the stream breaks. The old one ends only when the new one is complete.
# Connection settings come from PGHOST, PGUSER and PGPASSWORD. The user needs the REPLICATION right.
set -eu
folder="${BACKUP_DIR:-/backup}"
old=""
stop() { [ -z "$1" ] || { kill "$1" 2>/dev/null || true; wait "$1" 2>/dev/null || true; }; }
trap 'stop "$old"; stop "${stream:-}"; exit 0' TERM INT

while true; do
  run="$folder/run-$(date -u +%Y%m%dT%H%M%SZ)"
  mkdir -p "$run/wal"
  pg_receivewal --directory "$run/wal" --no-loop --synchronous --no-password &
  stream=$!
  until [ -n "$(ls "$run/wal")" ] || ! kill -0 "$stream" 2>/dev/null; do sleep 0.1; done
  if kill -0 "$stream" 2>/dev/null \
      && pg_basebackup --pgdata "$run/base" --wal-method=none --checkpoint=fast --no-password 2>"$run/log" \
      && pg_verifybackup --no-parse-wal --quiet "$run/base" && sync && kill -0 "$stream" 2>/dev/null; then
    touch "$run/complete"
    sync "$run"
    echo "backup: $run"
    stop "$old"
    old="$stream"
    stream=""
    # Folders that never became complete, then old runs. The newest complete run always stays.
    for past in "$folder"/run-*Z; do
      [ "$past" = "$run" ] || [ -e "$past/complete" ] || rm -rf "$past"
    done
    find "$folder" -mindepth 1 -maxdepth 1 -name 'run-*Z' ! -path "$run" -mmin "+$((${KEEP_DAYS:-7} * 1440))" -exec rm -rf {} +
    end=$(($(date +%s) + ${RUN_SECONDS:-86400}))
    while [ "$(date +%s)" -lt "$end" ] && kill -0 "$old" 2>/dev/null; do sleep 1; done
    kill -0 "$old" 2>/dev/null || old=""
  else
    echo "backup: no copy, the database did not answer" >&2
    [ ! -s "$run/log" ] || cat "$run/log" >&2
    stop "$stream"
    stream=""
    rm -rf "$run"
    sleep 5
  fi
done
