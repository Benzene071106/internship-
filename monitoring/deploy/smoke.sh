#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
project="ops-smoke-$$"
demo=(docker compose -p "$project-demo" -f monitoring/demo/compose.yml --profile traffic)
deploy=(docker compose -p "$project-deploy" -f monitoring/deploy/compose.yml)
mock="$project-upstream"
port=${OPS_SMOKE_UPSTREAM_PORT:-8000}
if [[ ! "$port" =~ ^[1-9][0-9]{0,4}$ ]] || (( port > 65535 )); then
  echo "FAIL invalid OPS_SMOKE_UPSTREAM_PORT" >&2
  exit 1
fi
# On Linux a container cannot reach a port that the host publishes on 127.0.0.1 only.
bind=${OPS_SMOKE_UPSTREAM_BIND:-127.0.0.1}
work=$(mktemp -d)
demo_started=0
deploy_started=0
mock_started=0

cleanup() {
  local result=$?
  trap - EXIT
  if (( deploy_started )); then "${deploy[@]}" down -v || result=1; fi
  if (( demo_started )); then "${demo[@]}" down -v || result=1; fi
  if (( mock_started )); then docker rm -f "$mock" || result=1; fi
  rm -rf -- "$work"
  exit "$result"
}
trap cleanup EXIT

check() {
  local label=$1
  shift
  if "$@"; then printf 'PASS %s\n' "$label"; else printf 'FAIL %s\n' "$label" >&2; return 1; fi
}

wait_for() {
  for _ in {1..60}; do
    if "$@" >/dev/null 2>&1; then return; fi
    sleep 1
  done
  return 1
}

uid_is() {
  local service=$1 uid
  shift
  uid=$("$@" exec -T "$service" id -u)
  printf '%s UID %s\n' "$service" "$uid"
  [[ "$uid" == 10001 ]]
}

healthy_demo() {
  "${demo[@]}" exec -T demo python -c \
    'from urllib.request import urlopen; urlopen("http://127.0.0.1:8001/health", timeout=2).close()'
}

no_crashes() {
  local ids
  ids=$("$@" ps -aq)
  test -n "$ids" || return 1
  # shellcheck disable=SC2086
  docker inspect --format '{{.Name}} {{.State.Status}} restarts={{.RestartCount}}' $ids |
    awk '{print; if ($2 != "running" || $3 != "restarts=0") bad=1} END {exit bad}'
}

below_memory_limits() {
  local ids
  ids=$("$@" ps -q)
  test -n "$ids" || return 1
  # shellcheck disable=SC2086
  docker stats --no-stream --format '{{.Name}} {{.MemPerc}} {{.MemUsage}}' $ids |
    awk '{print; if ($2 + 0 <= 0 || $2 + 0 > 80) bad=1} END {exit bad}'
}

demo_started=1
check "build and start demo" "${demo[@]}" up --build -d
check "demo gateway health" wait_for healthy_demo
"${demo[@]}" ps -a
for service in demo demo-traffic console notifier; do
  check "demo $service fixed UID" uid_is "$service" "${demo[@]}"
done
check "demo services running without restarts" no_crashes "${demo[@]}"
# The key stays in a variable of a subshell and is not printed.
check "demo console accepts the key from its log" bash -c '
  set -eo pipefail
  key=$("$@" logs --no-color console | sed -n "s/.*Console key (shown once): //p" | tail -n 1)
  test -n "$key"
  printf "header = \"Authorization: Bearer %s\"\n" "$key" |
    curl --fail --silent --output /dev/null --config - http://127.0.0.1:13001/
' -- "${demo[@]}"
check "inject synthetic demonstration alert" "${demo[@]}" exec -T demo python -c '
import json
from urllib.request import Request, urlopen
alert = {"status": "firing", "fingerprint": "smoke-demo",
         "labels": {"alertname": "SmokeOnly", "severity": "ticket"}}
request = Request("http://notifier:8010/alerts", json.dumps({"alerts": [alert]}).encode(),
                  {"Content-Type": "application/json"})
urlopen(request, timeout=5).close()'
check "gateway log volume receives records" wait_for "${demo[@]}" exec -T demo test -s /var/log/fleet/gateway/gateway.log
check "mock backend log volume receives records" wait_for "${demo[@]}" exec -T demo test -s /var/log/fleet/mock-backend/mock-backend.log
check "notifier log volume receives records" wait_for "${demo[@]}" exec -T notifier test -s /var/log/fleet/notifier/notifier.log
# Passed as an argument, not on stdin, so that every retry runs the whole script.
follow_links=$(cat <<'PY'
import json
import time
from urllib.parse import urlencode
from urllib.request import urlopen

def get(url, **query):
    with urlopen(url + ("?" + urlencode(query) if query else ""), timeout=5) as reply:
        return json.load(reply)

now = time.time()
series = get("http://127.0.0.1:19090/api/v1/query_exemplars", query="gateway_ttft_seconds_bucket", start=now - 600, end=now)["data"]
slowest = max((exemplar for one in series for exemplar in one["exemplars"]), key=lambda exemplar: float(exemplar["value"]))
trace = slowest["labels"]["trace_id"]
spans = get(f"http://127.0.0.1:16686/api/traces/{trace}")["data"][0]["spans"]
assert {"gateway.proxy", "gateway.upstream"} <= {span["operationName"] for span in spans}
logs = get("http://127.0.0.1:13100/loki/api/v1/query_range", query='{service="gateway"} |= "%s"' % trace,
           start=int((now - 600) * 1e9))
assert json.loads(logs["data"]["result"][0]["values"][0][1])["otel_trace_id"] == trace
get("http://127.0.0.1:13000/api/health")
print("trace", trace, "ttft_s", slowest["value"])
PY
)
check "demo links a slow metric to its trace and its log line" wait_for python3 -c "$follow_links"
check "demo has no permission or startup errors" bash -c '
  set -eo pipefail
  found=$("$@" logs --no-color | grep -Ei "permission denied|read-only file system|traceback|operation not permitted|panic:" || true)
  count=$(grep -c . <<<"$found" || true)
  printf "Matching diagnostics: %s\n%s\n" "$count" "$found"
  [[ "$count" == 0 ]]
' -- "${demo[@]}"
check "synthetic probe gets a token through the gateway" wait_for "${demo[@]}" exec -T probe python -c '
from urllib.request import urlopen
assert b"synthetic_probe_success 1.0" in urlopen("http://127.0.0.1:9410/metrics", timeout=2).read()'
check "demo services stay below their memory limits" below_memory_limits "${demo[@]}"
check "remove demo containers and their volumes" "${demo[@]}" down -v
demo_started=0

export OPS_DEPLOY_TLS_DIR="$work/tls" OPS_DEPLOY_TENANTS_DIR="$work/tenants" OPS_DEPLOY_CONSOLE_KEYS_DIR="$work/console"
mkdir "$OPS_DEPLOY_TLS_DIR" "$OPS_DEPLOY_TENANTS_DIR" "$OPS_DEPLOY_CONSOLE_KEYS_DIR"
check "generate private development certificate" bash monitoring/deploy/dev-cert.sh "$OPS_DEPLOY_TLS_DIR"
# The host parent stays private. The bind mounts must be readable by the container UIDs.
chmod 755 "$OPS_DEPLOY_TLS_DIR" "$OPS_DEPLOY_TENANTS_DIR" "$OPS_DEPLOY_CONSOLE_KEYS_DIR"
chmod 644 "$OPS_DEPLOY_TLS_DIR"/dev.{crt,key}
mock_code=$(cat <<'PY'
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(
            b'data: {"id":"smoke","choices":[{"index":0,"text":"ok","finish_reason":"stop"}]}\n\n'
            b'data: {"choices":[],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}\n\n'
            b'data: [DONE]\n\n'
        )

ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
PY
)
check "start stdlib mock upstream on host port $port" docker run --rm -d --name "$mock" \
  --read-only --cap-drop ALL --user 10001:10001 -p "$bind:$port:8000" "$project-demo-demo" \
  python -uc "$mock_code"
mock_started=1
check "mock upstream health" wait_for curl --fail --silent "http://127.0.0.1:$port/health"

# One Python process keeps the synthetic client credential in memory.
deploy_started=1
if (( port != 8000 )); then
  sed "s|http://host.docker.internal:8000|http://host.docker.internal:$port|" \
    monitoring/deploy/gateway.yaml > "$work/gateway.yaml"
  chmod 644 "$work/gateway.yaml"
  printf 'services:\n  gateway:\n    volumes:\n      - "%s:/repo/monitoring/deploy/gateway.yaml:ro"\n' \
    "$work/gateway.yaml" > "$work/override.yml"
  deploy+=(-f "$work/override.yml")
fi
python3 - "${deploy[@]}" <<'PY'
from hashlib import sha256
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import ssl
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

compose = sys.argv[1:]
key = token_urlsafe()
key_path = Path(os.environ["OPS_DEPLOY_TENANTS_DIR"]) / "tenants.yaml"
key_path.write_text(json.dumps({"tenants": [{"name": "smoke", "keys": [
    {"id": "smoke", "sha256": sha256(key.encode()).hexdigest()}
]}]}), encoding="utf-8")
key_path.chmod(0o644)
console_key = token_urlsafe()
console_path = Path(os.environ["OPS_DEPLOY_CONSOLE_KEYS_DIR"]) / "keys"
console_path.write_text(f"viewer - {sha256(console_key.encode()).hexdigest()}\n", encoding="utf-8")
console_path.chmod(0o644)

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

context = ssl.create_default_context(cafile=Path(os.environ["OPS_DEPLOY_TLS_DIR"]) / "dev.crt")
opener = build_opener(NoRedirect(), HTTPSHandler(context=context))

def check(label, passed):
    print(("PASS " if passed else "FAIL ") + label, flush=True)
    if not passed:
        raise SystemExit(1)

def query(url, *, authenticated=False, post=False):
    headers = {"Authorization": "Bearer " + key} if authenticated else {}
    body = b'{"prompt":"smoke","max_tokens":1}' if post else None
    if post:
        headers["Content-Type"] = "application/json"
    request = Request(url, body, headers)
    try:
        return opener.open(request, timeout=3)
    except HTTPError as error:
        return error

check("build and start TLS deployment", subprocess.call([*compose, "up", "--build", "-d"]) == 0)
https = "https://localhost:18443/v1/completions"
for _ in range(60):
    try:
        with query(https, post=True) as response:
            if response.code == 401:
                break
    except (URLError, OSError):
        pass
    time.sleep(1)
else:
    check("HTTPS without key returns 401", False)

with query("http://localhost:18080/v1/completions") as response:
    print(f"HTTP status {response.code}, Location {response.headers.get('Location')}", flush=True)
    check("HTTP 308 to HTTPS", response.code == 308 and response.headers["Location"] == https)
with query(https, post=True) as response:
    print(f"Unauthenticated HTTPS status {response.code}", flush=True)
    print(f"Strict-Transport-Security: {response.headers.get('Strict-Transport-Security')}", flush=True)
    check("HTTPS without key returns 401", response.code == 401)
    check("HSTS max-age=300", response.headers.get("Strict-Transport-Security") == "max-age=300")
with query(https, authenticated=True, post=True) as response:
    print(f"Authenticated HTTPS status {response.code}", flush=True)
    check("HTTPS with valid key returns 200 and mock output",
          response.code == 200 and json.load(response)["choices"][0]["text"] == "ok")

site = "https://localhost:18443"
with query(site + "/") as response:
    check("Console without a session returns 401", response.code == 401)
with query(site + "/login") as response:
    check("Console sign-in page returns 200", response.code == 200)
request = Request(site + "/login", json.dumps({"key": console_key}).encode(), {"Content-Type": "application/json"})
with opener.open(request, timeout=3) as response:
    cookie = {"Cookie": response.headers["Set-Cookie"].split(";")[0]}
with opener.open(Request(site + "/", headers=cookie), timeout=3) as response:
    check("Console opens after sign-in", response.status == 200)
with opener.open(Request(site + "/logout", b"", cookie), timeout=3) as response:
    check("Console sign-out returns 204", response.status == 204)
try:
    status = opener.open(Request(site + "/", headers=cookie), timeout=3).status
except HTTPError as error:
    status = error.code
check("Console rejects the old session after sign-out", status == 401)

for service in ("gateway", "console"):
    uid = subprocess.check_output([*compose, "exec", "-T", service, "id", "-u"], text=True).strip()
    print(f"{service} UID {uid}", flush=True)
    check(f"{service} fixed UID", uid == "10001")
    failure = subprocess.run([*compose, "exec", "-T", service, "touch", "/must-stay-read-only"],
                             capture_output=True, text=True)
    if "Read-only file system" in failure.stderr:
        print(failure.stderr.strip(), flush=True)
    check(f"{service} rejects root filesystem write",
          failure.returncode != 0 and "Read-only file system" in failure.stderr)

subprocess.run([*compose, "ps", "-a"], check=True)
subprocess.run([*compose, "stop", "gateway"], check=True)
key_path.unlink()
for label, expected in (
    ("missing key file", "Gateway tenant key file is missing or unreadable"),
    ("empty key file", "Gateway tenant key file must contain at least one key"),
):
    if label.startswith("empty"):
        key_path.write_text('{"tenants":[]}', encoding="utf-8")
        key_path.chmod(0o644)
    refusal = subprocess.run([*compose, "run", "--rm", "--no-deps", "gateway"],
                             capture_output=True, text=True, timeout=20)
    if expected in refusal.stderr:
        print(f"Startup exit {refusal.returncode}: {expected}", flush=True)
    check(f"gateway refuses startup with {label}", refusal.returncode != 0 and expected in refusal.stderr)
PY
