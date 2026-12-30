#!/bin/sh
# Start the standby from a physical base backup, or reuse its own persistent data.
set -eu
umask 077
export PGPASSFILE=/tmp/standby.pgpass
password=$(sed 's/[\\:]/\\&/g' /run/database/backup)
printf 'postgres:5432:replication:backup:%s\n' "$password" > "$PGPASSFILE"
unset password

if [ ! -s "$PGDATA/PG_VERSION" ]; then
  # Stage on the same volume so a restart cannot pick up a partial backup.
  stage=$(mktemp -d "$(dirname "$PGDATA")/.basebackup.XXXXXX")
  trap 'rm -rf -- "$stage"' EXIT
  pg_basebackup --host=postgres --username=backup --pgdata="$stage" \
    --wal-method=stream --checkpoint=fast --no-password
  cat >> "$stage/postgresql.auto.conf" <<'CONF'

primary_conninfo = 'host=postgres port=5432 user=backup passfile=/tmp/standby.pgpass application_name=ops_standby'
CONF
  touch "$stage/standby.signal"
  mv -T "$stage" "$PGDATA"
  trap - EXIT
fi

# This instance must accept local commits after promotion until a replacement
# standby is provisioned. A setting copied in the base backup must not block it.
exec postgres -c wal_keep_size=256MB -c synchronous_standby_names=
