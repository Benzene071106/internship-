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
KUBECTL = ["kubectl", "--context", f"kind-{CLUSTER}", "--namespace", "ops-preflight"]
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


def forward(service, ports):
    # A forward dies with its pod, so callers start a new one after replacing the pod.
    return subprocess.Popen([*KUBECTL, "port-forward", f"service/{service}", ports], stdout=subprocess.DEVNULL)


def connects(workload, host, port, namespace="ops-preflight"):
    return subprocess.run([*KUBECTL, "--namespace", namespace, "exec", workload, "--", "python", "-c", CONNECT, host, str(port)],
                          capture_output=True).returncode == 0


def log_rows():
    out = kubectl("exec", "deployment/gateway", "--", "cat", "/var/lib/gateway/requests.jsonl", capture_output=True, text=True)
    return [json.loads(line) for line in out.stdout.splitlines()]


def deploy(keys):
    run("docker", "build", "-q", "-t", "ops-base", "monitoring/demo")
    run("docker", "build", "-q", "-t", "ops-preflight:dev", "-f", "deploy/k8s/Dockerfile", ".")
    run("kind", "create", "cluster", "--name", CLUSTER, "--wait", "120s")
    run("kind", "load", "docker-image", "ops-preflight:dev", "--name", CLUSTER)
    run("kubectl", "--context", f"kind-{CLUSTER}", "apply", "-f", "deploy/k8s/base/namespace.yaml")
    digests = {name: sha256(key.encode()).hexdigest() for name, key in keys.items()}
    with tempfile.TemporaryDirectory() as folder:
        tenants, console = Path(folder) / "tenants.yaml", Path(folder) / "keys"
        tenants.write_text(json.dumps({"tenants": [{"name": "smoke", "keys": [{"id": "k", "sha256": digests["tenant"]}]}]}))
        console.write_text(f"viewer - {digests['console']}\n")
        kubectl("create", "secret", "generic", "gateway-keys", f"--from-file={tenants}")
        kubectl("create", "secret", "generic", "console-keys", f"--from-file={console}")
    kubectl("apply", "-k", "deploy/k8s/kind")
    for workload in ("statefulset/vllm", "deployment/gateway", "deployment/console"):
        kubectl("rollout", "status", workload, "--timeout=180s")


def test(keys, forwards):
    key = keys["tenant"]
    forwards += [forward("gateway", "28001:8001"), forward("console", "23001:13001")]
    check("gateway is ready", wait_for(lambda: call(GATEWAY + "/health")[0] == 200))
    check("request without a key returns 401", complete() == 401)
    check("20 requests with a key return 200", Counter(complete(key) for _ in range(20)) == {200: 20})
    served = replica_metric("gateway_replica_requests_total", outcome="accepted")
    print("accepted per replica:", served, flush=True)
    check("both replicas served requests", served == {"vllm-0": 10, "vllm-1": 10})

    check("gateway pod can reach vLLM", connects("deployment/gateway", "vllm-0.vllm", 8000))
    for workload, host, port in (("deployment/console", "vllm-0.vllm", 8000), ("deployment/console", "gateway", 8001),
                                 ("deployment/gateway", "kubernetes.default", 443), ("statefulset/vllm", "gateway", 8001)):
        check(f"network policy blocks {workload} from {host}:{port}", wait_for(lambda: not connects(workload, host, port), 30))
    outside = dict(namespace="default")
    gateway_name, vllm_name = "gateway.ops-preflight", "vllm-0.vllm.ops-preflight"
    kubectl("--namespace", "default", "run", "outsider", "--image=ops-preflight:dev", "--command", "--", "sleep", "3600")
    kubectl("--namespace", "default", "wait", "--for=condition=Ready", "pod/outsider", "--timeout=60s")
    check("a pod in an unlabelled namespace cannot reach the gateway",
          wait_for(lambda: not connects("outsider", gateway_name, 8001, **outside), 30))
    kubectl("label", "namespace", "default", "ops-preflight/clients=true")
    check("a pod in a labelled namespace reaches the gateway", wait_for(lambda: connects("outsider", gateway_name, 8001, **outside), 30))
    check("a pod in a labelled namespace cannot reach vLLM", not connects("outsider", vllm_name, 8000, **outside))
    for name in ("gateway", "console"):
        failed = subprocess.run([*KUBECTL, "exec", f"deployment/{name}", "--", "touch", "/x"], capture_output=True, text=True)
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
    kubectl("delete", "pod", "-l", "app=gateway")
    kubectl("rollout", "status", "deployment/gateway", "--timeout=120s")
    forwards.append(forward("gateway", "28001:8001"))
    check("gateway serves requests after its pod is replaced", wait_for(lambda: complete(key) == 200))
    check("the request log survived the pod", log_rows()[:len(rows)] == rows and len(rows) >= 40)


def main():
    keys = {"tenant": token_urlsafe(32), "console": token_urlsafe(32)}
    forwards = []
    try:
        deploy(keys)
        test(keys, forwards)
    except (subprocess.CalledProcessError, SystemExit):
        for command in (("get", "pods,events", "-o", "wide"), ("describe", "pods"), ("logs", "deployment/gateway", "--tail=50"),
                        ("logs", "deployment/console", "--tail=50")):
            subprocess.run([*KUBECTL, *command], check=False)
        raise
    finally:
        for process in forwards:
            process.terminate()
        if "--keep" not in sys.argv[1:]:
            subprocess.run(["kind", "delete", "cluster", "--name", CLUSTER], check=False)


if __name__ == "__main__":
    main()
