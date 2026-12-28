#!/bin/sh
# Operator-only commissioning and fenced promotion for the PostgreSQL pair.
set -eu
action=${1:-}
[ "$#" -gt 0 ] && shift
fenced=0
if [ "${1:-}" = --primary-fenced ]; then
  fenced=1
  shift
fi

k() { kubectl --namespace ops-preflight "$@"; }
# Pass context options explicitly at each call to preserve argument boundaries.
psql_in() {
  pod=$1
  query=$2
  shift 2
  k "$@" exec "$pod" -- psql -U postgres -d postgres -XAt -v ON_ERROR_STOP=1 -c "$query"
}
fail() { echo "$*" >&2; exit 1; }
route() { k "$@" get service postgres -o 'jsonpath={.spec.selector.app}'; }

case "$action" in
  enable)
    [ "$fenced" = 0 ] || fail '--primary-fenced is only for promotion'
    [ "$(route "$@")" = postgres ] || fail 'The Service must target the original primary'
    [ "$(psql_in postgres-0 'SELECT pg_is_in_recovery()' "$@")" = f ] || fail 'Original primary is not writable'
    k "$@" scale statefulset/postgres-standby --replicas=1
    k "$@" rollout status statefulset/postgres-standby --timeout=180s
    [ "$(psql_in postgres-standby-0 'SELECT pg_is_in_recovery()' "$@")" = t ] || fail 'Standby is already writable'
    streaming="SELECT count(*) FROM pg_stat_replication WHERE application_name='ops_standby' AND state='streaming'"
    for i in $(seq 1 30); do
      [ "$(psql_in postgres-0 "$streaming" "$@")" != 1 ] || break
      sleep 1
    done
    [ "$(psql_in postgres-0 "$streaming" "$@")" = 1 ] ||
      fail 'Expected one streaming standby before enabling synchronous commits'
    psql_in postgres-0 "ALTER SYSTEM SET synchronous_standby_names = 'FIRST 1 (ops_standby)'" "$@"
    psql_in postgres-0 'SELECT pg_reload_conf()' "$@" >/dev/null
    for i in $(seq 1 30); do
      if [ "$(psql_in postgres-0 "SELECT count(*) FROM pg_stat_replication WHERE application_name='ops_standby' AND state='streaming' AND sync_state='sync'" "$@")" = 1 ]; then
        echo 'One synchronous standby is streaming'
        exit 0
      fi
      sleep 1
    done
    fail 'Synchronous standby did not become active'
    ;;
  promote)
    current=$(route "$@")
    [ "$current" = postgres ] || [ "$current" = postgres-standby ] || [ "$current" = postgres-fenced ] ||
      fail 'Unexpected postgres Service selector'
    recovery=$(psql_in postgres-standby-0 'SELECT pg_is_in_recovery()' "$@")
    case "$recovery" in t|f) ;; *) fail 'Could not establish standby role' ;; esac
    if [ "$current" = postgres ]; then
      k "$@" patch service postgres --type=json -p '[{"op":"replace","path":"/spec/selector","value":{"app":"postgres-fenced"}}]'
    fi
    k "$@" scale statefulset/postgres --replicas=0
    if [ "$fenced" = 1 ]; then
      # Only after human verification that the old host cannot execute or access storage.
      k "$@" delete pod postgres-0 --ignore-not-found --grace-period=0 --force
    fi
    old_pod=$(k "$@" get pod postgres-0 --ignore-not-found -o name)
    if [ -n "$old_pod" ]; then
      k "$@" wait --for=delete "$old_pod" --timeout=120s
    fi
    [ -z "$(k "$@" get pod postgres-0 --ignore-not-found -o name)" ] || fail 'Old primary pod still exists'
    if [ "$recovery" = t ]; then
      [ "$(psql_in postgres-standby-0 'SELECT pg_promote(true, 60)' "$@")" = t ] || fail 'Promotion did not finish'
    fi
    [ "$(psql_in postgres-standby-0 'SELECT NOT pg_is_in_recovery()' "$@")" = t ] || fail 'Target is not writable'
    k "$@" patch service postgres --type=json -p '[{"op":"replace","path":"/spec/selector","value":{"app":"postgres-standby"}}]'
    ;;
  *) fail 'Usage: pg-standby.sh enable|promote [--primary-fenced] [kubectl options]' ;;
esac
