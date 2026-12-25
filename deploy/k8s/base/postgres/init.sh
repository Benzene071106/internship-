# Runs once, when the data folder is empty. One user for each program, with no more rights than it needs.
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -v gateway="$(cat /run/database/gateway)" -v backup="$(cat /run/database/backup)" <<'SQL'
CREATE ROLE gateway LOGIN PASSWORD :'gateway';
CREATE DATABASE gateway OWNER gateway;
REVOKE ALL ON DATABASE gateway FROM PUBLIC;
CREATE ROLE backup LOGIN REPLICATION PASSWORD :'backup';
SQL
echo "host replication backup all scram-sha-256" >> "$PGDATA/pg_hba.conf"
