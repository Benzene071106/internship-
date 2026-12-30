"""Create two kind clusters that share team limits through one PostgreSQL outside both, and switch one off under load.

Usage: python -m deploy.k8s.clusters. Needs docker, kind and kubectl. Pass marks: docs/evidence/phase3_cluster_prereg.md.
"""
from hashlib import sha256
import json
from pathlib import Path
from secrets import token_urlsafe
import subprocess
import tempfile
import time

from deploy.k8s.smoke import ROOT, check, results, run, wait_for

CLUSTERS = ("ops-one", "ops-two")
NODES = [f"{name}-control-plane" for name in CLUSTERS]  # Each cluster has a single node.
URLS = [f"http://{node}:30001" for node in NODES]
DATABASE = "ops-shared-database"


def kubectl(cluster, *command, **options):
    return run("kubectl", "--context", f"kind-{cluster}", "--namespace", "ops-preflight", *command, **options)


def load(urls, key, workers, seconds, tokens=4):
    """Clients outside both clusters. They do what a load balancer in front of the clusters does: no connection, next address."""
    process = subprocess.Popen(["docker", "run", "--rm", "-i", "--network", "kind", "--entrypoint", "python", "ops-preflight:dev", "-",
                                ",".join(urls), key, str(workers), str(seconds), str(tokens)],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    process.stdin.write((ROOT / "deploy/k8s/load.py").read_text(encoding="utf-8"))
    process.stdin.close()
    return process


def admitted(urls, key, label):
    """12 requests at once for the team with a limit of 4. They run 3 s, longer than their arrival takes."""
    return results(load(urls, key, 12, 0, 300), label)


def shared(cluster):
    code = "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8001/metrics', timeout=5).read().decode())"
    return "gateway_shared_limits_up 1.0" in kubectl(cluster, "exec", "gateway-0", "--", "python", "-c", code, capture_output=True, text=True).stdout


def deploy(keys):
    run("docker", "build", "-q", "-t", "ops-base", "monitoring/demo")
    run("docker", "build", "-q", "-t", "ops-preflight:dev", "-f", "deploy/k8s/Dockerfile", ".")
    run("docker", "build", "-q", "-t", "ops-postgres:dev", "-f", "deploy/k8s/Dockerfile.postgres", "deploy/k8s/base")
    for name in CLUSTERS:
        run("kind", "create", "cluster", "--name", name, "--wait", "120s")
        run("kind", "load", "docker-image", "ops-preflight:dev", "--name", name)
    password = token_urlsafe(24)
    run("docker", "run", "-d", "--name", DATABASE, "--network", "kind", "-e", "POSTGRES_USER=gateway", "-e", f"POSTGRES_PASSWORD={password}",
        "ops-postgres:dev", stdout=subprocess.DEVNULL)
    check("the shared database starts", wait_for(lambda: subprocess.run(
        ["docker", "exec", DATABASE, "psql", "-h", "127.0.0.1", "-U", "gateway", "-c", "SELECT 1"], capture_output=True).returncode == 0))
    address = run("docker", "inspect", "-f", "{{.NetworkSettings.Networks.kind.IPAddress}}", DATABASE, capture_output=True, text=True).stdout.strip()
    with tempfile.TemporaryDirectory() as folder:
        tenants, url = Path(folder) / "tenants.yaml", Path(folder) / "gateway-url"
        tenants.write_text(json.dumps({"tenants": [{"name": name, "keys": [{"id": "k", "sha256": sha256(key.encode()).hexdigest()}]}
                                                   for name, key in keys.items()]}))
        url.write_text(f"postgresql://gateway:{password}@{address}/gateway")
        for name in CLUSTERS:
            run("kubectl", "--context", f"kind-{name}", "apply", "-f", "deploy/k8s/base/namespace.yaml")
            kubectl(name, "create", "secret", "generic", "gateway-keys", f"--from-file={tenants}")
            kubectl(name, "create", "secret", "generic", "database", f"--from-file={url}")
            files = run("kubectl", "kustomize", "--load-restrictor", "LoadRestrictionsNone", "deploy/k8s/cluster", capture_output=True, text=True).stdout
            kubectl(name, "apply", "-f", "-", input=files, text=True)
    for name in CLUSTERS:
        for workload in ("statefulset/vllm", "statefulset/gateway"):
            kubectl(name, "rollout", "status", workload, "--timeout=180s")
    check("both clusters count limits together", wait_for(lambda: all(map(shared, CLUSTERS))))


def test(keys):
    found = admitted(URLS, keys["capped"], "12 requests come at once to two clusters, for a limit of 4")
    check("two clusters admit one limit together", found.get("ok") == 4 and found.get("429") == 8)

    clients = load(URLS, keys["tenant"], 20, 60)
    # The mock answers at most 256 tokens, 2.6 s. Four clients that ask again at once keep the cluster that dies at the limit.
    held = load(URLS[:1], keys["capped"], 4, 40, 256)
    time.sleep(10)
    check("the other cluster knows that the limit is full", admitted(URLS[1:], keys["capped"], "the first cluster holds all 4 places").get("429") == 12)
    run("docker", "stop", "--time", "0", NODES[0], stdout=subprocess.DEVNULL)
    died = time.monotonic()
    check("the places of the dead cluster are free again", wait_for(
        lambda: admitted(URLS[1:], keys["capped"], f"{time.monotonic() - died:.0f} s after the first cluster died").get("ok") == 4, 60))
    found = results(clients, "one cluster is switched off")
    # 10 of the 20 clients were at that cluster, each with one request at a time.
    check("a dead cluster loses only what ran in it", found["ok"] > 1000 and found.get("cut_off", 0) + found.get("502", 0) <= 10
          and set(found) <= {"ok", "cut_off", "502", "longest_s", "no_connection_then_retried"})
    held.kill()
    found = results(load(URLS, keys["tenant"], 20, 10), "the cluster stays off")
    check("nothing fails while it stays off", found["ok"] > 100 and set(found) <= {"ok", "longest_s", "no_connection_then_retried"})

    run("docker", "start", NODES[0], stdout=subprocess.DEVNULL)
    began = time.monotonic()
    check("the cluster comes back and shares limits again", wait_for(lambda: shared(CLUSTERS[0]), 300))
    print(f"back after {time.monotonic() - began:.0f} s", flush=True)
    check("it serves requests again", wait_for(lambda: results(load(URLS[:1], keys["tenant"], 1, 0), "the cluster is back").get("ok") == 1))
    found = admitted(URLS, keys["capped"], "12 requests come at once to both clusters again")
    check("the two clusters admit one limit together again", found.get("ok") == 4 and found.get("429") == 8)


def main():
    keys = {name: token_urlsafe(32) for name in ("tenant", "capped")}
    try:
        deploy(keys)
        test(keys)
    except (subprocess.CalledProcessError, SystemExit):
        for name in CLUSTERS:
            for command in (("get", "pods,events", "-o", "wide"), ("logs", "gateway-0", "--tail=40")):
                subprocess.run(["kubectl", "--context", f"kind-{name}", "--namespace", "ops-preflight", "--request-timeout=10s", *command], check=False)
        subprocess.run(["docker", "logs", "--tail", "30", DATABASE], check=False)
        raise
    finally:
        for name in CLUSTERS:
            subprocess.run(["kind", "delete", "cluster", "--name", name], check=False)
        subprocess.run(["docker", "rm", "-f", DATABASE], check=False)


if __name__ == "__main__":
    main()
