#!/usr/bin/env bash
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
data="$HOME/monitoring-data"
bin="$HOME/opt/bin"
python="$HOME/venvs/ops/bin/python"
# PIDs belong to this container only. TSDB, state and logs survive restarts.
run="/tmp/ops-monitoring-$(id -u)"
mkdir -p "$run" "$data"
exec 9>"$run/lock"
flock -n 9 || { echo "Monitoring control already running" >&2; exit 1; }

alive() {
  local pid born
  [[ -f "$run/$1.pid" ]] || return 1
  read -r pid born < "$run/$1.pid"
  [[ "$pid" =~ ^[0-9]+$ && -r /proc/$pid/stat ]] &&
    [[ "$(awk '{print $22}' "/proc/$pid/stat")" == "$born" ]]
}

stop_one() {
  if alive "$1"; then
    read -r pid _ < "$run/$1.pid"
    kill -TERM "$pid"
    for ((i=0; i<300; i++)); do
      alive "$1" || break
      sleep 0.1
    done
    if alive "$1"; then echo "$1 still stopping" >&2; return 1; fi
  fi
  rm -f "$run/$1.pid"
}

launch() {
  local label=$1 pid
  shift
  nohup nice -n 10 "$@" 9>&- </dev/null >>"$data/$label.log" 2>&1 &
  pid=$!
  echo "$pid $(awk '{print $22}' "/proc/$pid/stat")" > "$run/$label.pid"
  started+=("$label")
}

case "${1:-}" in
  stop)
    for service in prometheus alertmanager nvml; do stop_one "$service"; done
    ;;
  start)
    for service in prometheus alertmanager nvml; do
      if alive "$service"; then echo "$service already running; stop before starting" >&2; exit 1; fi
    done
    watchdog_url=$(
      cd "$here/.."
      "$python" -c 'from audit.secrets import read_secret
try:
    print(read_secret("OPS_HC_URL") or "")
except ValueError as exc:
    raise SystemExit(str(exc)) from None'
    )
    unset OPS_HC_URL OPS_HC_URL_FILE
    cp "$here/prometheus.yml" "$run/prometheus.yml"
    cp "$here/rules/predictive.yml" "$run/predictive.yml"
    cp "$here/rules/availability.yml" "$run/availability.yml"
    "$python" "$here/render_rules.py" --compression "${2:-1}" > "$run/slo_burn.yml"
    "$bin/promtool" check config "$run/prometheus.yml"
    cp "$here/alertmanager.yml" "$run/alertmanager.yml"
    if [[ -n "$watchdog_url" ]]; then
      printf '%s' "$watchdog_url" > "$run/watchdog-url"
      printf '    webhook_configs:\n      - url_file: %s/watchdog-url\n        send_resolved: false\n' "$run" >> "$run/alertmanager.yml"
    else
      rm -f "$run/watchdog-url"
    fi
    unset watchdog_url
    "$bin/amtool" check-config "$run/alertmanager.yml"
    started=()
    trap 'code=$?; if ((code)); then for service in "${started[@]}"; do stop_one "$service"; done; fi' EXIT
    launch nvml "$python" "$here/../exporter/nvml_exporter.py"
    launch alertmanager "$bin/alertmanager" --config.file="$run/alertmanager.yml" --storage.path="$data/alertmanager" --web.listen-address=127.0.0.1:9093 --cluster.listen-address=
    launch prometheus "$bin/prometheus" --config.file="$run/prometheus.yml" --storage.tsdb.path="$data/prometheus" --storage.tsdb.retention.time="${OPS_METRICS_KEEP:-7d}" --web.listen-address=127.0.0.1:9090
    for endpoint in 'nvml 9400/metrics' 'alertmanager 9093/-/ready' 'prometheus 9090/-/ready'; do
      read -r service url <<< "$endpoint"
      for ((i=0; i<60; i++)); do
        alive "$service" || { echo "$service exited; see $data/$service.log" >&2; exit 1; }
        if curl -fs --max-time 2 "http://127.0.0.1:$url" >/dev/null; then break; fi
        sleep 1
      done
      ((i < 60)) || { echo "$service readiness timed out" >&2; exit 1; }
    done
    echo "Monitoring ready on localhost (9400, 9093, 9090)"
    ;;
  *) echo "Usage: bash monitoring/stack.sh start [compression] | stop" >&2; exit 2 ;;
esac
