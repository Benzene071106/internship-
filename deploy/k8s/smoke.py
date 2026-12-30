"""Create a kind cluster, deploy the kind overlay and test it. Needs docker, kind and kubectl.

Usage: python deploy/k8s/smoke.py [--keep]
"""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
from secrets import token_urlsafe
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
CLUSTER = "ops-smoke"
CONTEXT = ["--context", f"kind-{CLUSTER}"]
KUBECTL = ["kubectl", *CONTEXT, "--namespace", "ops-preflight"]
INSIDE = "http://gateway.ops-preflight:8001"  # The Service, which spreads connections over the ready Gateways.
GATEWAY, CONSOLE = "http://127.0.0.1:28001", "http://127.0.0.1:23001"
CONNECT = "import socket,sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 4).close()"


def run(*command, **options):
    return subprocess.run(command, cwd=ROOT, check=True, **options)


def kubectl(*command, **options):
    return run(*KUBECTL, *command, **options)


def check(label, passed):
    print(("PASS " if passed else "FAIL ") + label, flush=True)
    if not passed:
        raise SystemExit(1)


def call(url, key=None, body=None, headers=None):
    headers = {"Content-Type": "application/json", **(headers or {})}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        with urlopen(Request(url, None if body is None else json.dumps(body).encode(), headers), timeout=30) as reply:
            return reply.status, reply.read().decode()
    except HTTPError as error:
        return error.code, ""


def complete(key=None):
    return call(GATEWAY + "/v1/completions", key, {"prompt": "x", "max_tokens": 4})[0]


def replica_metric(name, **labels):
    found = {}
    for line in call(GATEWAY + "/metrics")[1].splitlines():
        match = re.fullmatch(name + r"\{(.*)\} (\S+)", line)
        if match:
            values = dict(re.findall(r'(\w+)="([^"]*)"', match[1]))
            if all(values.get(label) == value for label, value in labels.items()):
                found[values["replica"].split(".")[0]] = float(match[2])
    return found


def wait_for(condition, seconds=90):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if condition():
                return True
        except (URLError, OSError, subprocess.CalledProcessError):
            pass
        time.sleep(1)
    return False


def load(key, workers, seconds, tokens=4):
    """Start clients inside the cluster. Read their report with results()."""
    process = subprocess.Popen(["kubectl", *CONTEXT, "--namespace", "default", "exec", "-i", "outsider", "--", "python", "-", INSIDE, key,
                                str(workers), str(seconds), str(tokens)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    process.stdin.write((ROOT / "deploy/k8s/load.py").read_text(encoding="utf-8"))
    process.stdin.close()
    return process


def results(process, label):
    found = json.loads(process.stdout.read())
    process.wait()
    print(f"clients while {label}:", json.dumps(found), flush=True)
    return found


def lossless(found):
    return found["ok"] > 100 and set(found) <= {"ok", "longest_s", "no_connection_then_retried"}


def node_of(pod):
    return kubectl("get", "pod", pod, "-o", "jsonpath={.spec.nodeName}", capture_output=True, text=True).stdout


def database_query(sql, pod="postgres-0", timeout=15):
    return kubectl("exec", pod, "--", "psql", "-U", "postgres", "-d", "gateway", "-XAt", "-v",
                   "ON_ERROR_STOP=1", "-c", sql, capture_output=True, text=True, timeout=timeout).stdout.strip()


def count(sql, pod="postgres-0"):
    return int(database_query(sql, pod))


def shared_limits(status):
    metrics = ("import urllib.request as u; "
               "print(u.urlopen('http://127.0.0.1:8001/metrics', timeout=5).read().decode())")
    return all(f"gateway_shared_limits_up {status:.1f}" in kubectl(
        "exec", pod, "--", "python", "-c", metrics, capture_output=True, text=True, timeout=15).stdout
        for pod in ("gateway-0", "gateway-1"))


def gateway_pod_uids():
    return kubectl("get", "pod", "gateway-0", "gateway-1", "-o",
                   "jsonpath={.items[*].metadata.uid}", capture_output=True, text=True).stdout


def forward(service, ports):
    # A forward dies with its pod, so callers start a new one after replacing the pod.
    return subprocess.Popen([*KUBECTL, "port-forward", service, ports], stdout=subprocess.DEVNULL)


def connects(workload, host, port, namespace="ops-preflight"):
    return subprocess.run([*KUBECTL, "--namespace", namespace, "exec", workload, "--", "python", "-c", CONNECT, host, str(port)],
                          capture_output=True).returncode == 0


def log_rows():
    out = kubectl("exec", "gateway-0", "--", "cat", "/var/lib/gateway/requests.jsonl", capture_output=True, text=True)
    return [json.loads(line) for line in out.stdout.splitlines()]


def deploy(keys):
    run("docker", "build", "-q", "-t", "ops-base", "monitoring/demo")
    run("docker", "build", "-q", "-t", "ops-preflight:dev", "-f", "deploy/k8s/Dockerfile", ".")
    run("docker", "build", "-q", "-t", "ops-postgres:dev", "-f", "deploy/k8s/Dockerfile.postgres", "deploy/k8s/base")
    run("kind", "create", "cluster", "--name", CLUSTER, "--config", "deploy/k8s/kind/cluster.yaml", "--wait", "120s")
    run("kind", "load", "docker-image", "ops-preflight:dev", "ops-postgres:dev", "--name", CLUSTER)
    run("kubectl", "--context", f"kind-{CLUSTER}", "apply", "-f", "deploy/k8s/base/namespace.yaml")
    digests = {name: sha256(key.encode()).hexdigest() for name, key in keys.items()}
    with tempfile.TemporaryDirectory() as folder:
        tenants, console, notifier = (Path(folder) / name for name in ("tenants.yaml", "keys", "notifier-keys"))
        tenants.write_text(json.dumps({"tenants": [{"name": "smoke", "keys": [{"id": "k", "sha256": digests["tenant"]}]},
                                                   *({"name": name, "keys": [{"id": "k", "sha256": digests[name]}]}
                                                     for name in ("capped", "failover-probe", "alarm", "alarm-again"))]}))
        console.write_text(f"viewer - {digests['console']}\n")
        notifier.write_text(f"alertmanager alerts {digests['alerts']}\nsmoke operator {digests['operator']}\n")
        passwords = {name: token_urlsafe(24) for name in ("postgres", "gateway", "notifier", "console", "backup")}
        for name in ("gateway", "notifier", "console"):
            passwords[f"{name}-url"] = f"postgresql://{name}:{passwords[name]}@postgres/{name}"
        for name, value in passwords.items():
            (Path(folder) / name).write_text(value)
        kubectl("create", "secret", "generic", "database", *(f"--from-file={Path(folder) / name}" for name in passwords))
        kubectl("create", "secret", "generic", "gateway-keys", f"--from-file={tenants}")
        kubectl("create", "secret", "generic", "console-keys", f"--from-file={console}")
        kubectl("create", "secret", "generic", "notifier-keys", f"--from-file=keys={notifier}")
        kubectl("create", "secret", "generic", "alertmanager-key", f"--from-literal=alertmanager={keys['alerts']}")
    kubectl("apply", "-k", "deploy/k8s/kind")
    for workload in ("statefulset/vllm", "statefulset/postgres", "statefulset/gateway", "statefulset/notifier", "statefulset/console",
                     "statefulset/prometheus", "statefulset/alertmanager", "deployment/backup"):
        kubectl("rollout", "status", workload, "--timeout=180s")


def test(keys, forwards):
    key = keys["tenant"]
    forwards += [forward("pod/gateway-0", "28001:8001"), forward("service/console", "23001:13001")]
    check("gateway is ready", wait_for(lambda: call(GATEWAY + "/health")[0] == 200))
    check("request without a key returns 401", complete() == 401)
    check("20 requests with a key return 200", Counter(complete(key) for _ in range(20)) == {200: 20})
    served = replica_metric("gateway_replica_requests_total", outcome="accepted")
    print("accepted per replica:", served, flush=True)
    check("both replicas served requests", served == {"vllm-0": 10, "vllm-1": 10})

    check("gateway pod can reach vLLM", connects("gateway-0", "vllm-0.vllm", 8000))
    for workload, host, port in (("console-0", "vllm-0.vllm", 8000), ("console-0", "gateway", 8001),
                                 ("gateway-0", "kubernetes.default", 443), ("statefulset/vllm", "gateway", 8001),
                                 ("console-0", "notifier", 8010), ("console-0", "alertmanager", 9093),
                                 ("gateway-0", "notifier", 8010), ("statefulset/vllm", "postgres", 5432)):
        check(f"network policy blocks {workload} from {host}:{port}", wait_for(lambda: not connects(workload, host, port), 30))
    outside = dict(namespace="default")
    gateway_name, vllm_name = "gateway.ops-preflight", "vllm-0.vllm.ops-preflight"
    kubectl("--namespace", "default", "run", "outsider", "--image=ops-preflight:dev",
            "--overrides", json.dumps({"spec": {"nodeName": node_of("gateway-0")}}), "--command", "--", "sleep", "3600")
    kubectl("--namespace", "default", "wait", "--for=condition=Ready", "pod/outsider", "--timeout=60s")
    check("a pod in an unlabelled namespace cannot reach the gateway",
          wait_for(lambda: not connects("outsider", gateway_name, 8001, **outside), 30))
    kubectl("label", "namespace", "default", "ops-preflight/clients=true")
    check("a pod in a labelled namespace reaches the gateway", wait_for(lambda: connects("outsider", gateway_name, 8001, **outside), 30))
    check("a pod in a labelled namespace cannot reach vLLM", not connects("outsider", vllm_name, 8000, **outside))
    for name in ("gateway-0", "console-0", "notifier-0", "postgres-0", "deployment/backup"):
        failed = subprocess.run([*KUBECTL, "exec", name, "--", "touch", "/x"], capture_output=True, text=True)
        check(f"{name} root filesystem is read-only", "Read-only file system" in failed.stderr)

    check("console without a key returns 401", wait_for(lambda: call(CONSOLE + "/")[0] == 401))
    check("console with a key returns 200", call(CONSOLE + "/", keys["console"])[0] == 200)

    kubectl("scale", "statefulset/vllm", "--replicas=1")
    kubectl("wait", "--for=delete", "pod/vllm-1", "--timeout=60s")
    check("20 requests return 200 after losing a replica", Counter(complete(key) for _ in range(20)) == {200: 20})
    refused, up = replica_metric("gateway_replica_requests_total", outcome="refused"), replica_metric("gateway_replica_up")
    print("refused per replica:", refused, "up:", up, flush=True)
    # A request or the readiness probe notices the loss first. If it is the probe, no request is refused.
    check("the lost replica is skipped", up == {"vllm-0": 1, "vllm-1": 0} and refused["vllm-1"] < 20 and refused["vllm-0"] == 0)
    kubectl("scale", "statefulset/vllm", "--replicas=2")
    kubectl("rollout", "status", "statefulset/vllm", "--timeout=60s")
    before = replica_metric("gateway_replica_requests_total", outcome="accepted")["vllm-1"]
    check("the returned replica serves requests again", wait_for(
        lambda: complete(key) == 200 and replica_metric("gateway_replica_requests_total", outcome="accepted")["vllm-1"] > before))

    rows = log_rows()
    kubectl("delete", "pod", "gateway-0")
    kubectl("rollout", "status", "statefulset/gateway", "--timeout=120s")
    check("the request log survived the pod", log_rows()[:len(rows)] == rows and len(rows) >= 40)


def from_pod(pod, url, method="GET", headers=None, body=None):
    """Send a request from inside a pod. Return (status, headers, answer), with status 0 when there is none."""
    code = ("import json, sys, urllib.request as u\nfrom urllib.error import HTTPError\nurl, method, headers, body = json.loads(sys.argv[1])\n"
            "try: r = u.urlopen(u.Request(url, body and body.encode(), headers, method=method), timeout=10)\nexcept HTTPError as e: r = e\n"
            "print(json.dumps([r.status, dict(r.headers), r.read().decode()]))")
    reply = subprocess.run([*KUBECTL, "exec", pod, "--", "python", "-c", code, json.dumps([url, method, headers or {}, body])],
                           capture_output=True, text=True)
    return json.loads(reply.stdout) if reply.returncode == 0 else (0, {}, "")


def notifier(number, key, path="/incidents", body=None):
    status, _, text = from_pod(f"notifier-{number}", "http://127.0.0.1:8010" + path, "POST" if body else "GET",
                               {"Authorization": f"Bearer {key}"}, json.dumps(body) if body else None)
    return status, text


def test_consoles(keys):
    check("the two Consoles run on two nodes", node_of("console-0") != node_of("console-1"))
    page = "http://127.0.0.1:13001"
    status, headers, _ = from_pod("console-0", page + "/login", "POST", {"Content-Type": "application/json"}, json.dumps({"key": keys["console"]}))
    cookie = {"Cookie": headers.get("Set-Cookie", "").partition(";")[0]}
    check("a browser signs in on one Console", status == 200)
    check("the other Console knows it", from_pod("console-1", page + "/", headers=cookie)[0] == 200)
    kubectl("delete", "pod", "console-0", "--grace-period=0", "--force")
    check("it stays signed in when that Console dies", from_pod("console-1", page + "/", headers=cookie)[0] == 200)
    check("the Console reads Prometheus", wait_for(lambda: json.loads(
        from_pod("console-1", page + "/api/state", headers=cookie)[2])["reachable"], 60))
    kubectl("rollout", "status", "statefulset/console", "--timeout=120s")
    check("a sign-out counts on both", from_pod("console-0", page + "/logout", "POST", cookie)[0] == 204
          and from_pod("console-1", page + "/", headers=cookie)[0] == 401)


def smoke_alarm(keys):
    """The open incident of the kind overlay's own alert, and how many messages were sent about it."""
    opened = [incident for number in (0, 1) if (reply := notifier(number, keys["operator"]))[0] == 200
              for incident in json.loads(reply[1])["open"] if incident["alertname"] == "SmokeAlarm"]
    sent = sum(kubectl("exec", f"notifier-{number}", "--", "sh", "-c", "cat /var/lib/notifier/notifications.jsonl || true",
                       capture_output=True, text=True).stdout.count("[INCIDENT OPEN] SmokeAlarm -") for number in (0, 1))
    return opened, sent


def test_monitoring(keys):
    """From a request to a message, through both pairs and then through what is left of them."""
    for name in ("prometheus", "alertmanager"):
        check(f"the two {name} pods run on two nodes", node_of(f"{name}-0") != node_of(f"{name}-1"))
    query = "http://prometheus:9090/api/v1/query?query=up"

    def down():
        rows = json.loads(from_pod("console-0", query)[2])["data"]["result"]
        return sorted(row["metric"]["instance"] for row in rows if row["value"][1] != "1"), len(rows)
    check("Prometheus reads all ten pods", wait_for(lambda: down() == ([], 10)))
    ask = ("http://gateway.ops-preflight:8001/v1/completions", "POST")

    def raise_alarm(name):
        headers = {"Authorization": f"Bearer {keys[name]}", "Content-Type": "application/json"}
        return subprocess.run(["kubectl", *CONTEXT, "--namespace", "default", "exec", "outsider", "--", "python", "-c",
                               "import json, sys, urllib.request as u; a = json.loads(sys.argv[1]);"
                               "u.urlopen(u.Request(a[0], a[3].encode(), a[2], method=a[1])).read()",
                               json.dumps([*ask, headers, json.dumps({"prompt": "x", "max_tokens": 4})])]).returncode == 0
    check("a request that raises an alarm is served", raise_alarm("alarm"))
    began = time.monotonic()
    check("the alert becomes an incident", wait_for(lambda: smoke_alarm(keys)[0]))
    print(f"incident after {time.monotonic() - began:.0f} s", flush=True)
    time.sleep(40)  # The second Alertmanager waits 15 s before it would send the same alert.
    opened, sent = smoke_alarm(keys)
    check("two of each send one message", len(opened) == 1 and sent == 1)

    kubectl("scale", "statefulset/prometheus", "statefulset/alertmanager", "--replicas=1")
    kubectl("wait", "--for=delete", "pod/prometheus-1", "pod/alertmanager-1", "--timeout=60s")
    check("a second request that raises an alarm is served", raise_alarm("alarm-again"))
    check("one of each still reports", wait_for(lambda: "alarm-again" in smoke_alarm(keys)[0][0]["groups"], 120))
    check("Prometheus sees what is missing", down()[0] == ["alertmanager-1.alertmanager-pods:9093", "prometheus-1.prometheus-pods:9090"])
    kubectl("scale", "statefulset/prometheus", "statefulset/alertmanager", "--replicas=2")
    for name in ("prometheus", "alertmanager"):
        kubectl("rollout", "status", f"statefulset/{name}", "--timeout=120s")


def test_failed_update(keys):
    """A Gateway configuration that cannot start. The update must undo itself while clients go on."""
    def running():
        return kubectl("get", "statefulset", "gateway", "-o", "jsonpath={.spec.template.spec.volumes[0].configMap.name}",
                       capture_output=True, text=True).stdout
    before, clients = running(), load(keys["tenant"], 10, 75)
    with tempfile.TemporaryDirectory(dir=ROOT / "deploy/k8s") as folder:
        broken = (ROOT / "deploy/k8s/kind/gateway.yaml").read_text(encoding="utf-8").replace("timeout_s: 600", "timeout: 600")
        (Path(folder) / "gateway.yaml").write_text(broken, encoding="utf-8")
        (Path(folder) / "kustomization.yaml").write_text(json.dumps({
            "apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization", "namespace": "ops-preflight", "resources": ["../kind"],
            "configMapGenerator": [{"name": "gateway-config", "behavior": "merge", "files": ["gateway.yaml"]}]}), encoding="utf-8")
        done = subprocess.run([sys.executable, ROOT / "deploy/k8s/update.py", folder, "--timeout", "45", *CONTEXT], cwd=ROOT)
    check("an update that cannot start is undone", done.returncode == 1 and running() == before)
    check("a failed update loses no request", lossless(results(clients, "an update fails and is undone")))


def test_notifiers(keys):
    def active():
        return [number for number in (0, 1) if notifier(number, keys["operator"])[0] == 200]
    check("one of the two notifiers is active", wait_for(lambda: len(active()) == 1))
    check("the two notifiers run on two nodes", node_of("notifier-0") != node_of("notifier-1"))
    first, = active()
    alert = {"alerts": [{"status": "firing", "fingerprint": "smoke", "labels": {"alertname": "Smoke", "severity": "page"}}]}
    check("the active notifier takes an alert", notifier(first, keys["alerts"], "/alerts", alert)[0] == 200)
    check("the other one refuses it", notifier(1 - first, keys["alerts"], "/alerts", alert)[0] == 503)
    time.sleep(3)
    kubectl("delete", "pod", f"notifier-{first}", "--grace-period=0", "--force")
    began = time.monotonic()
    check("the other notifier takes over", wait_for(lambda: active() == [1 - first], 60))
    print(f"took over in {time.monotonic() - began:.0f} s", flush=True)
    incidents = json.loads(notifier(1 - first, keys["operator"])[1])["open"]
    check("it knows the open incident", [incident["alertname"] for incident in incidents if incident["alertname"] == "Smoke"] == ["Smoke"])
    kubectl("rollout", "status", "statefulset/notifier", "--timeout=120s")


def kill_container(node, name):
    """kill -9 from the node, as when a process crashes: the pod stays, and Kubernetes gets no warning."""
    number = subprocess.run(["docker", "exec", node, "sh", "-c", f"crictl inspect -o go-template --template '{{{{.info.pid}}}}' "
                             f"$(crictl ps -q --name '^{name}$')"], check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
    run("docker", "exec", node, "kill", "-9", number)


def restarts(pod):
    return int(kubectl("get", "pod", pod, "-o", "jsonpath={.status.containerStatuses[0].restartCount}", capture_output=True, text=True).stdout)


def test_failures(keys):
    """What clients inside the cluster notice while parts of it are replaced or die."""
    nodes = [node_of("gateway-0"), node_of("gateway-1")]
    print("gateways:", nodes, "database:", node_of("postgres-0"), flush=True)
    check("the two Gateways run on two nodes", len(set(nodes)) == 2)
    found = results(load(keys["capped"], 12, 0, 300), "12 requests come at once for a limit of 4")
    check("two Gateways admit one limit together", found.get("ok") == 4 and found.get("429") == 8)

    clients = load(keys["tenant"], 20, 60)
    kubectl("rollout", "restart", "statefulset/gateway")
    kubectl("rollout", "status", "statefulset/gateway", "--timeout=120s")
    check("an update of both Gateways loses no request", lossless(results(clients, "both Gateways are replaced")))

    node, clients = node_of("gateway-1"), load(keys["tenant"], 20, 45)
    time.sleep(5)
    kill_container(node, "gateway")
    began = time.monotonic()
    check("a killed Gateway starts again", wait_for(lambda: restarts("gateway-1") == 1, 60))
    kubectl("wait", "--for=condition=Ready", "pod/gateway-1", "--timeout=60s")
    print(f"ready again after {time.monotonic() - began:.0f} s", flush=True)
    found = results(clients, "one Gateway is killed")
    # Each of the 20 clients has one request at a time, so at most 20 can run in the Gateway that dies.
    check("a killed Gateway loses only what ran in it", found["ok"] > 1000 and found.get("cut_off", 0) + found.get("502", 0) <= 20
          and set(found) <= {"ok", "cut_off", "502", "longest_s", "no_connection_then_retried"})

    clients = load(keys["capped"], 4, 40, 50)
    kubectl("delete", "pod", "postgres-0", "--grace-period=0", "--force")
    found = results(clients, "the database is replaced")
    check("the loss of the database fails no request", set(found) <= {"ok", "429", "longest_s"} and found["ok"] > 50)
    kubectl("rollout", "status", "statefulset/postgres", "--timeout=120s")

    kubectl("wait", "--for=condition=Ready", "pod", "-l", "app=backup", "--timeout=120s")
    time.sleep(10)  # The backup starts again after the loss of the database.
    kubectl("exec", "postgres-0", "--", "psql", "-U", "postgres", "-d", "gateway", "-c",
            "CREATE TABLE proof AS SELECT generate_series(1, 1000) AS n", stdout=subprocess.DEVNULL)
    time.sleep(3)
    clients = load(keys["capped"], 4, 60, 50)
    began = time.monotonic()
    run("deploy/k8s/restore.sh", *CONTEXT)
    print(f"restored in {time.monotonic() - began:.0f} s", flush=True)
    found = results(clients, "the database is restored")
    check("a restore of the database fails no request", set(found) <= {"ok", "429", "longest_s"} and found["ok"] > 50)
    check("the restored database has the last changes", count("SELECT count(*) FROM proof") == 1000)
    check("both Gateways share limits again", wait_for(lambda: shared_limits(1)))
    test_postgres_standby(keys)

    dead = node_of("gateway-1")
    clients = load(keys["tenant"], 20, 90)
    time.sleep(5)
    run("docker", "stop", "--time", "0", dead, stdout=subprocess.DEVNULL)
    found = results(clients, f"{dead} is switched off")
    # Only what ran on that node, or was sent to it before Kubernetes noticed, may fail.
    # Until then a new connection still goes there half of the time, so a client can use up its 10 tries.
    broken = found.get("cut_off", 0) + found.get("502", 0) + found.get("gave_up", 0)
    check("clients are served while a node is dead", found["ok"] > 1000 and broken <= 60
          and set(found) <= {"ok", "cut_off", "502", "gave_up", "longest_s", "no_connection_then_retried"})
    check("nothing fails once Kubernetes knows", lossless(results(load(keys["tenant"], 10, 10), "the node stays off")))


STANDBY = "postgres-standby-0"
STANDBY_SENDERS = "SELECT count(*) FROM pg_stat_replication WHERE application_name='ops_standby'"


def start_postgres_standby():
    run("sh", "deploy/k8s/pg-standby.sh", "enable", *CONTEXT)
    streaming = STANDBY_SENDERS + " AND state='streaming' AND sync_state='async'"
    check("standby is asynchronous and on a separate node",
          node_of(STANDBY) != node_of("postgres-0") and count(streaming) == 1
          and not database_query("SHOW synchronous_standby_names")
          and database_query("SELECT pg_is_in_recovery()", STANDBY) == "t")


def used_by(tenant):
    # Only fixed, local drill tenant names reach this helper.
    return f"SELECT coalesce((SELECT used FROM gateway_tenants WHERE tenant='{tenant}'), 0)"


def write_quota_marker(tenant):
    database_query("BEGIN; SET LOCAL statement_timeout='30s'; SET LOCAL synchronous_commit=on; "
                   "INSERT INTO gateway_tenants (tenant, day, used) VALUES "
                   f"('{tenant}', floor(extract(epoch FROM now()) / 86400), 123456); COMMIT", timeout=35)


def stop_load(process):
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=10)


def assert_capped_traffic(found):
    check("traffic completes with only expected quota refusals",
          found.get("ok", 0) >= 50 and set(found) <= {"ok", "429", "longest_s"})


def test_postgres_standby_loss(keys):
    """Writes and admission continue with no streaming standby."""
    start_postgres_standby()
    check("both Gateways share limits before standby loss", wait_for(lambda: shared_limits(1), 60))
    uids = gateway_pod_uids()
    capped = used_by("capped")
    probe = used_by("failover-probe")
    initial = count(capped)
    clients = load(keys["capped"], 4, 100, 50)
    try:
        check("Gateway traffic commits before standby loss", wait_for(lambda: count(capped) > initial, 25))
        kill_container(node_of(STANDBY), "postgres-standby")
        kubectl("scale", "statefulset/postgres-standby", "--replicas=0")
        check("the standby is gone and no standby sender remains", wait_for(lambda: not kubectl(
            "get", "pod", STANDBY, "--ignore-not-found", "-o", "name", capture_output=True, text=True,
            timeout=10).stdout.strip() and count(STANDBY_SENDERS) == 0, 45))
        write_quota_marker("standby-down-proof")
        check("locally durable writes continue without a standby", count(used_by("standby-down-proof")) == 123456)
        prior = count(probe)
        found = results(load(keys["failover-probe"], 1, 0), "the standby is absent")
        check("Gateway admissions and shared quota writes continue without a standby",
              found.get("ok") == 1 and wait_for(lambda: count(probe) > prior, 30)
              and shared_limits(1) and gateway_pod_uids() == uids)
        check("continuous client load spans the standby outage", clients.poll() is None)
        assert_capped_traffic(results(clients, "the standby is killed"))
    finally:
        stop_load(clients)
    start_postgres_standby()


def test_postgres_standby(keys):
    """Fence the old primary and preserve the replayed WAL prefix."""
    test_postgres_standby_loss(keys)
    standby = STANDBY
    check("both Gateways share limits before primary failover", wait_for(lambda: shared_limits(1), 60))
    gateway_uids = gateway_pod_uids()
    capped = used_by("capped")
    marker = used_by("standby-proof")
    initial = count(capped)
    clients = load(keys["capped"], 4, 150, 50)
    try:
        check("active Gateway traffic commits fresh quota usage", wait_for(lambda: count(capped) > initial, 25))
        prior_used = count(capped)
        # The marker's local flush covers the prefix containing the observed counter.
        write_quota_marker("standby-proof")
        watermark = database_query("SELECT pg_current_wal_flush_lsn()")
        check("the standby replayed the committed quota prefix before the crash",
              re.fullmatch(r"[0-9A-F]+/[0-9A-F]+", watermark) and wait_for(
                  lambda: database_query(
                      f"SELECT pg_last_wal_replay_lsn() >= '{watermark}'::pg_lsn", standby) == "t", 30))
        kill_container(node_of("postgres-0"), "postgres")
        # Keep the outage open long enough to exercise the existing local-share fallback.
        kubectl("scale", "statefulset/postgres", "--replicas=0")
        check("the old primary pod is gone", wait_for(lambda: not kubectl(
            "get", "pod", "postgres-0", "--ignore-not-found", "-o", "name",
            capture_output=True, text=True, timeout=10).stdout.strip(), 45))
        check("both Gateways enter local-share mode", wait_for(lambda: shared_limits(0), 30))
        check("a capped request can complete during the database outage",
              results(load(keys["failover-probe"], 1, 5), "no database primary").get("ok", 0) > 0)

        run("sh", "deploy/k8s/pg-standby.sh", "promote", *CONTEXT)
        began = time.monotonic()
        check("the postgres Service targets the writable standby",
              kubectl("get", "service", "postgres", "-o", "jsonpath={.spec.selector.app}",
                      capture_output=True, text=True).stdout == "postgres-standby"
              and database_query("SELECT pg_is_in_recovery()", standby) == "f")
        check("promotion preserves the replayed quota prefix",
              count(marker, standby) == 123456 and count(capped, standby) >= prior_used)
        check("both original Gateways reconnect within 60 seconds",
              wait_for(lambda: shared_limits(1), max(0, 60 - (time.monotonic() - began)))
              and gateway_pod_uids() == gateway_uids)
        check("continuous traffic spans the promotion", clients.poll() is None)
        assert_capped_traffic(results(clients, "the standby takes over"))
        last = count(capped, standby)
        check("the promoted database records new quota use",
              results(load(keys["capped"], 1, 0), "the promoted primary serves new traffic").get("ok") == 1
              and wait_for(lambda: count(capped, standby) > last, 30))
        found = results(load(keys["capped"], 12, 0, 300), "limits after promotion")
        check("the shared cap still applies across the Gateways", found.get("ok") == 4 and found.get("429") == 8)
    finally:
        stop_load(clients)


def main():
    keys = {name: token_urlsafe(32) for name in ("tenant", "capped", "failover-probe", "alarm", "alarm-again", "console", "alerts", "operator")}
    forwards = []
    try:
        deploy(keys)
        test(keys, forwards)
        test_consoles(keys)
        test_monitoring(keys)
        test_notifiers(keys)
        test_failed_update(keys)
        test_failures(keys)
    except (subprocess.CalledProcessError, SystemExit):
        for command in (("get", "pods,events", "-o", "wide"), ("describe", "pods"), ("logs", "-l", "app=gateway", "--tail=50"),
                        ("logs", "postgres-0", "--tail=50"), ("logs", "postgres-standby-0", "--tail=50"), ("logs", "deployment/backup", "--tail=50"), ("logs", "-l", "app=notifier", "--tail=50"),
                        ("logs", "-l", "app=prometheus", "--tail=30"), ("logs", "-l", "app=alertmanager", "--tail=30"),
                        ("logs", "console-0", "--tail=50")):
            subprocess.run([*KUBECTL, *command], check=False)
        raise
    finally:
        for process in forwards:
            process.terminate()
        if "--keep" not in sys.argv[1:]:
            subprocess.run(["kind", "delete", "cluster", "--name", CLUSTER], check=False)


if __name__ == "__main__":
    main()
