#!/bin/sh
# Rebuild a database: restore.sh DATA_FOLDER [RUN]. Takes the newest complete run in $BACKUP_DIR unless one is named. At the
# next start PostgreSQL replays every change that was streamed, up to the moment the database was lost.
set -eu
folder="${BACKUP_DIR:-/backup}"
run="${2:-$(ls -d "$folder"/run-*Z/complete 2>/dev/null | sort | tail -n 1 | sed 's,/complete$,,')}"
if [ -e "$1/PG_VERSION" ]; then
  echo "restore: $1 already holds a database. Move it away first." >&2
  exit 1
fi
if [ -z "$run" ] || [ ! -e "$run/complete" ]; then
  echo "restore: no complete copy in ${run:-$folder}" >&2
  exit 1
fi
mkdir -p "$1"
cp -R "$run/base/." "$1/"
chmod 0700 "$1"
# The last segment was still being written, so its name ends in .partial.
printf "restore_command = 'cp \"%s/wal/%%f\" \"%%p\" 2>/dev/null || cp \"%s/wal/%%f.partial\" \"%%p\" 2>/dev/null'\n" "$run" "$run" \
  >> "$1/postgresql.auto.conf"
# The restored instance starts alone. A new standby needs a fresh base backup.
printf "\nsynchronous_standby_names = ''\n" >> "$1/postgresql.auto.conf"
touch "$1/recovery.signal"
echo "restore: $run"
