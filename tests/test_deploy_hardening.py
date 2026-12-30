import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import re
from secrets import token_urlsafe
import shutil
import socket
import ssl
import subprocess

import aiohttp
from aiohttp import web
import pytest
import yaml

import console.server
from gateway.app import create_app, load_config
from incidents.notify import load_config as load_notifier_config, make_notifier
from test_gateway import mock_app, serve
from test_gateway_auth import entry, post

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "monitoring" / "deploy"


def test_owned_images_and_services_drop_root_and_capabilities():
    dockerfile = (ROOT / "monitoring/demo/Dockerfile").read_text(encoding="utf-8")
    assert dockerfile.splitlines()[-1] == "USER 10001:10001"
    for manifest in (ROOT / "monitoring/demo/compose.yml", DEPLOY / "compose.yml"):
        for service in yaml.safe_load(manifest.read_text(encoding="utf-8"))["services"].values():
            if "build" not in service and "nginx" not in service.get("image", ""):
                continue
            uid, gid = service["user"].split(":")
            assert int(uid) > 0 and int(gid) > 0
            assert service["read_only"] is True and service["cap_drop"] == ["ALL"]
            assert not service.get("privileged") and not service.get("cap_add")


def test_every_container_has_memory_and_cpu_limits():
    for manifest in (ROOT / "monitoring/demo/compose.yml", DEPLOY / "compose.yml"):
        for name, service in yaml.safe_load(manifest.read_text(encoding="utf-8"))["services"].items():
            assert service["mem_limit"] and 0 < service["cpus"] <= 2, name


def test_tls_only_publishes_proxy_and_drops_forwarded_client_claims():
    compose = yaml.safe_load((DEPLOY / "compose.yml").read_text(encoding="utf-8"))["services"]
    assert {name for name, service in compose.items() if service.get("ports")} == {"proxy"}
    proxy = compose["proxy"]
    assert proxy["ports"] == ["127.0.0.1:18080:8080", "127.0.0.1:18443:8443"]
    assert any(mount["target"] == "/tls" and mount["read_only"]
               for mount in proxy["volumes"] if isinstance(mount, dict))
    config = (DEPLOY / "nginx.conf").read_text(encoding="utf-8")
    for directive in (
        "listen 8443 ssl;", "return 308 https://localhost:18443$request_uri;",
        'add_header Strict-Transport-Security "max-age=300" always;', "proxy_set_header X-Forwarded-For $remote_addr;",
        'proxy_set_header Forwarded "";', "proxy_buffering off;", "access_log off;",
        "location / { return 404; }",
    ):
        assert directive in config


def test_both_stacks_give_the_console_a_key_file_and_the_proxy_passes_its_routes(monkeypatch):
    for manifest in (ROOT / "monitoring/demo/compose.yml", DEPLOY / "compose.yml"):
        service = yaml.safe_load(manifest.read_text(encoding="utf-8"))["services"]["console"]
        path = service["environment"]["OPS_CONSOLE_KEYS_FILE"]
        mounted = any(isinstance(mount, dict) and path.startswith(mount["target"] + "/") for mount in service["volumes"])
        assert mounted or any("console.keys new" in part for part in service["command"])
    monkeypatch.delenv("OPS_CONSOLE_KEYS_FILE", raising=False)
    allowed = [re.compile(pattern) for pattern in
               re.findall(r"location ~ (\S+) \{\s+proxy_pass http://console", (DEPLOY / "nginx.conf").read_text(encoding="utf-8"))]
    routes = {route.resource.canonical + ("/index.html" if route.resource.canonical == "/static" else "")
              for route in console.server.create_app().router.routes()}
    assert {path for path in routes if not any(pattern.search(path) for pattern in allowed)} == {"/healthz"}


needs_nginx = pytest.mark.skipif(not shutil.which("nginx") or not shutil.which("openssl"), reason="nginx and openssl required")


@asynccontextmanager
async def real_proxy(folder, console="http://127.0.0.1:9", gateway="http://127.0.0.1:9"):
    """The deployment's nginx.conf in a real nginx. Yields its HTTPS address and a client that trusts it."""
    subprocess.run(["bash", str(DEPLOY / "dev-cert.sh"), str(folder)], check=True, capture_output=True)
    with socket.socket() as plain, socket.socket() as tls:
        plain.bind(("127.0.0.1", 0))
        tls.bind(("127.0.0.1", 0))
        ports = plain.getsockname()[1], tls.getsockname()[1]
    config = (DEPLOY / "nginx.conf").read_text(encoding="utf-8")
    # /tmp/ goes first, because the folder itself usually contains it.
    for old, new in {"/tmp/": f"{folder}/", "listen 8080;": f"listen 127.0.0.1:{ports[0]};", "listen 8443 ssl;": f"listen 127.0.0.1:{ports[1]} ssl;",
                     "/tls/": f"{folder}/", "http://console:13001": console, "http://gateway:8001": gateway}.items():
        assert old in config
        config = config.replace(old, new)
    (folder / "nginx.conf").write_text(config, encoding="utf-8")
    proxy = await asyncio.create_subprocess_exec("nginx", "-c", str(folder / "nginx.conf"), "-g", "daemon off;")
    context = ssl.create_default_context(cafile=str(folder / "dev.crt"))
    base = f"https://localhost:{ports[1]}"
    try:
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=context, limit=0)) as client:
            async with asyncio.timeout(10):
                while True:
                    try:
                        async with client.get(base + "/nowhere"):
                            break
                    except aiohttp.ClientConnectorError:
                        await asyncio.sleep(0.05)
            yield base, client
    finally:
        if proxy.returncode is None:
            proxy.terminate()
            await proxy.wait()


@needs_nginx
def test_console_sign_in_and_out_through_the_real_proxy(tmp_path, monkeypatch):
    key = token_urlsafe(32)
    (tmp_path / "keys").write_text(f"viewer - {sha256(key.encode()).hexdigest()}\n", encoding="utf-8")
    monkeypatch.setenv("OPS_CONSOLE_KEYS_FILE", str(tmp_path / "keys"))

    async def run():
        async with serve(console.server.create_app()) as upstream, real_proxy(tmp_path, console=upstream) as (base, client):
            async def call(method, path, **options):
                async with client.request(method, base + path, **options) as reply:
                    return reply.status, await reply.text()
            assert (await call("GET", "/"))[0] == 401
            assert (await call("GET", "/login"))[0] == 200
            assert (await call("POST", "/login", json={"key": "wrong"}))[0] == 401
            assert (await call("POST", "/login", json={"key": key}))[0] == 200
            status, page = await call("GET", "/")
            assert status == 200 and "console-sign-out" in page
            assert (await call("POST", "/logout"))[0] == 204
            assert (await call("GET", "/"))[0] == 401
            for path in ("/healthz", "/metrics", "/health", "/login/x"):
                assert (await call("GET", path))[0] == 404
    asyncio.run(run())


@needs_nginx
def test_proxy_drops_client_claims_and_limits_connections(tmp_path):
    seen, waiting = [], asyncio.Event()

    async def upstream(request):
        seen.append(request.headers)
        if len(seen) > 1:
            await waiting.wait()
        return web.json_response({})

    async def run():
        app = web.Application()
        app.router.add_post("/v1/completions", upstream)
        async with serve(app) as gateway, real_proxy(tmp_path, gateway=gateway) as (base, client):
            async def post_one():
                async with client.post(base + "/v1/completions", json={}, headers={
                        "X-Probe": "1", "X-Forwarded-For": "10.9.9.9", "X-Real-IP": "10.9.9.9", "Forwarded": "for=10.9.9.9"}) as reply:
                    return reply.status, reply.headers
            status, headers = await post_one()
            assert status == 200 and headers["Server"] == "nginx"
            # X-Probe hides a request from the SLO figures, so only the internal probe may send it.
            assert "X-Probe" not in seen[0] and "Forwarded" not in seen[0]
            assert seen[0]["X-Forwarded-For"] == seen[0]["X-Real-IP"] == "127.0.0.1"
            calls = [asyncio.create_task(post_one()) for _ in range(110)]
            async with asyncio.timeout(10):
                while sum(call.done() for call in calls) < 10:
                    await asyncio.sleep(0.02)
            waiting.set()
            statuses = [status for status, _ in await asyncio.gather(*calls)]
            assert statuses.count(429) == 10 and statuses.count(200) == 100
            async with client.post(base + "/v1/completions", data=b"x" * (1024 * 1024 + 1)) as reply:
                assert reply.status == 413
        assert len(seen) == 101
    asyncio.run(run())


@needs_nginx
def test_proxy_offers_only_forward_secret_authenticated_ciphers(tmp_path):
    async def run():
        async with real_proxy(tmp_path) as (base, _):
            port = int(base.rsplit(":", 1)[1])
            def connect(ciphers):
                context = ssl.create_default_context(cafile=str(tmp_path / "dev.crt"))
                context.maximum_version = ssl.TLSVersion.TLSv1_2
                context.set_ciphers(ciphers)
                with socket.create_connection(("localhost", port), 5) as raw, context.wrap_socket(raw, server_hostname="localhost") as tls:
                    return tls.cipher()[0]
            assert await asyncio.to_thread(connect, "ECDHE-RSA-AES128-GCM-SHA256") == "ECDHE-RSA-AES128-GCM-SHA256"
            for weak in ("AES128-GCM-SHA256", "ECDHE-RSA-AES128-SHA"):
                with pytest.raises(ssl.SSLError):
                    await asyncio.to_thread(connect, weak)
    asyncio.run(run())


def test_deployment_keeps_quotas_and_audit_across_restarts():
    compose = yaml.safe_load((DEPLOY / "compose.yml").read_text(encoding="utf-8"))
    config = yaml.safe_load((DEPLOY / "gateway.yaml").read_text(encoding="utf-8"))
    dockerfile = (ROOT / "monitoring/demo/Dockerfile").read_text(encoding="utf-8")
    for name in ("gateway", "console"):
        service, state = compose["services"][name], f"/var/lib/{name}"
        assert f"{name}-state:{state}" in service["volumes"] and f"{name}-state" in compose["volumes"]
        assert service["environment"]["OPS_AUDIT_LOG"] == f"{state}/audit.jsonl"
        assert state in dockerfile  # A new volume takes its owner from the image.
    assert config["log_path"].startswith("/var/lib/gateway/")
    # Without it, a chat that sets no cap reserves one token of its tenant's budget.
    assert config["default_max_tokens"] == 2048
    assert compose["services"]["console"]["environment"]["CONSOLE_AUDIT"].startswith("/var/lib/console/")
    # vLLM's own key: passed on only when the operator sets it.
    assert compose["services"]["gateway"]["environment"]["OPS_API_KEY_FILE"] is None


def test_gateway_reload_alert_matches_counter():
    rules = yaml.safe_load((ROOT / "monitoring/rules/availability.yml").read_text(encoding="utf-8"))
    rule, = [r for group in rules["groups"] for r in group["rules"]
             if r["alert"] == "GatewayAuthReloadFailed"]
    assert rule["expr"] == "increase(gateway_auth_reload_failures_total[5m]) > 0"
    assert (ROOT / "docs/runbooks/GatewayAuthReloadFailed.md").is_file()


def test_gateway_needs_external_credentials_in_deploy_only(tmp_path, monkeypatch):
    import gateway.app

    deployment = yaml.safe_load((DEPLOY / "gateway.yaml").read_text(encoding="utf-8"))
    demo = ROOT / "configs/gateway.yaml"
    assert "demo only" in demo.read_text(encoding="utf-8").splitlines()[0].lower()
    assert load_config(demo).auth == "off"
    path = tmp_path / "gateway.yaml"
    keys_path = tmp_path / "tenants.yaml"
    deployment.update(tenants_file=str(keys_path), slos_path=str(ROOT / "configs/slos.yaml"),
                      log_path=str(tmp_path / "requests.jsonl"))
    path.write_text(yaml.safe_dump(deployment), encoding="utf-8")
    with pytest.raises(ValueError, match="Gateway tenant key file"):
        load_config(path)
    keys_path.write_text("tenants: []\n", encoding="utf-8")
    with pytest.raises(ValueError, match="at least one key"):
        load_config(path)
    first, second = token_urlsafe(), token_urlsafe()
    def write_keys(destination, key):
        config = {"tenants": [{"name": "alpha", "keys": [entry(key)]}]}
        destination.write_text(yaml.safe_dump(config), encoding="utf-8")

    write_keys(keys_path, first)
    monkeypatch.setattr(gateway.app, "AUTH_RELOAD_SECONDS", 0.03)

    async def run():
        async with serve(mock_app()) as upstream:
            deployment["upstream_url"] = upstream
            path.write_text(yaml.safe_dump(deployment), encoding="utf-8")
            demo_config = replace(load_config(demo), upstream_url=upstream, log_path=tmp_path / "demo.jsonl")
            async with serve(create_app(demo_config)) as url, aiohttp.ClientSession() as client:
                assert (await post(client, url))[0] == 200
            async with serve(create_app(load_config(path))) as url, aiohttp.ClientSession() as client:
                assert (await post(client, url))[0] == 401
                assert (await post(client, url, first))[0] == 200
                replacement = keys_path.with_suffix(".new")
                write_keys(replacement, second)
                replacement.replace(keys_path)
                async with asyncio.timeout(4):
                    while (await post(client, url, second))[0] != 200:
                        await asyncio.sleep(0.02)
                assert (await post(client, url, first))[0] == 401
    asyncio.run(run())



def test_docker_smoke_script_has_valid_shell_syntax():
    script = DEPLOY / "smoke.sh"
    assert script.is_file()
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Bash required for smoke script syntax check")
    subprocess.run([bash, "-n", str(script.relative_to(ROOT))], cwd=ROOT, check=True)


def test_kubernetes_manifests_match_the_code(tmp_path):
    import gateway.app

    base = ROOT / "deploy/k8s/base"
    config = yaml.safe_load((base / "gateway.config.yaml").read_text(encoding="utf-8"))
    demo = yaml.safe_load((ROOT / "configs/gateway.yaml").read_text(encoding="utf-8"))
    assert config["buckets"] == demo["buckets"] and config["port"] == demo["port"]
    documents = [item for name in ("base/gateway", "base/postgres", "base/notifier", "base/monitoring", "base/console", "kind/mock-vllm")
                 for item in yaml.safe_load_all((ROOT / f"deploy/k8s/{name}.yaml").read_text(encoding="utf-8"))]
    workloads = {item["metadata"]["name"]: item["spec"] for item in documents if item["kind"] in {"Deployment", "StatefulSet"}}
    assert set(workloads) == {"gateway", "postgres", "backup", "notifier", "prometheus", "alertmanager", "console", "vllm"}
    assert workloads["postgres"]["replicas"] == workloads["backup"]["replicas"] == 1
    assert len(config["upstream_urls"]) == workloads["vllm"]["replicas"]
    for spec in workloads.values():
        pod = spec["template"]["spec"]
        assert pod["securityContext"]["runAsNonRoot"] and pod["automountServiceAccountToken"] is False
        assert pod["enableServiceLinks"] is False
        for container in pod["containers"] + pod.get("initContainers", []):
            context = container["securityContext"]
            assert context["readOnlyRootFilesystem"] and context["capabilities"] == {"drop": ["ALL"]}
            assert context["allowPrivilegeEscalation"] is False
    mounts = {mount["name"]: mount["mountPath"] for mount in workloads["gateway"]["template"]["spec"]["containers"][0]["volumeMounts"]}
    assert config["tenants_file"].startswith(mounts["keys"] + "/") and config["log_path"].startswith(mounts["state"] + "/")
    keys = tmp_path / "tenants.yaml"
    keys.write_text(yaml.safe_dump({"tenants": [{"name": "alpha", "keys": [entry(token_urlsafe())]}]}), encoding="utf-8")
    config.update(tenants_file=str(keys), slos_path=str(ROOT / "configs/slos.yaml"))
    (tmp_path / "gateway.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    assert gateway.app.load_config(tmp_path / "gateway.yaml").upstream_urls == tuple(config["upstream_urls"])


def test_kubernetes_notifier_configuration_matches_its_pod(tmp_path, monkeypatch):
    pytest.importorskip("asyncpg")
    base = ROOT / "deploy/k8s/base"
    spec = next(yaml.safe_load_all((base / "notifier.yaml").read_text(encoding="utf-8")))["spec"]
    mounts = {mount["name"]: mount["mountPath"] for mount in spec["template"]["spec"]["containers"][0]["volumeMounts"]}
    config = load_notifier_config(base / "notifier.config.yaml")
    assert spec["replicas"] == 2 and config["shared_state"] is True
    assert config["keys_file"].startswith(mounts["keys"] + "/")
    for path in (config["postmortems"], config["channels"][0]["path"]):
        assert path.startswith(mounts["state"] + "/")
    monkeypatch.setenv("OPS_DATABASE_URL", "postgresql://notifier@postgres/notifier")
    make_notifier(config)


def test_kubernetes_network_is_closed_unless_a_policy_opens_it():
    policies = {item["metadata"]["name"]: item["spec"] for item in
                yaml.safe_load_all((ROOT / "deploy/k8s/base/network.yaml").read_text(encoding="utf-8"))}
    assert policies["default-deny"] == {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}
    def peers(name, direction):
        return [(peer, [port["port"] for port in rule["ports"]]) for rule in policies[name].get(direction, []) for peer in rule[
            "from" if direction == "ingress" else "to"]]
    def app(name):
        return {"podSelector": {"matchLabels": {"app": name}}}
    clients = {"namespaceSelector": {"matchLabels": {"ops-preflight/clients": "true"}}}
    databases = {"podSelector": {"matchExpressions": [
        {"key": "app", "operator": "In", "values": ["postgres", "postgres-standby"]},
    ]}}
    assert peers("vllm", "ingress") == [(app("gateway"), [8000]), (app("prometheus"), [8000])]
    assert peers("gateway", "ingress") == [(clients, [8001]), (app("prometheus"), [8001])]
    assert peers("gateway", "egress") == [(app("vllm"), [8000]), (databases, [5432])]
    assert policies["postgres"]["podSelector"] == databases["podSelector"]
    assert peers("postgres", "ingress") == [(app("gateway"), [5432]), (app("notifier"), [5432]), (app("console"), [5432]),
                                            (app("backup"), [5432]), (app("postgres-standby"), [5432])]
    assert policies["postgres-standby-streaming"]["podSelector"] == app("postgres-standby")["podSelector"]
    assert peers("postgres-standby-streaming", "egress") == [(app("postgres"), [5432])]
    assert peers("postgres-standby-streaming", "ingress") == []
    assert peers("notifier", "ingress") == [(app("alertmanager"), [8010]), (app("prometheus"), [8010])]
    assert peers("notifier", "egress") == [(databases, [5432])]
    assert peers("backup", "egress") == [(databases, [5432])] and peers("backup", "ingress") == []
    assert peers("console", "ingress") == [(clients, [13001])]
    assert peers("console", "egress") == [(app("prometheus"), [9090]), (databases, [5432])]
    assert peers("prometheus", "ingress") == [(app("console"), [9090]), (app("prometheus"), [9090])]
    assert peers("alertmanager", "ingress") == [(app("prometheus"), [9093]), (app("alertmanager"), [9094, 9094])]
    for spec in policies.values():
        for rule in spec.get("ingress", []) + spec.get("egress", []):
            assert rule["ports"] and (rule.get("from") or rule.get("to")), "an empty rule opens everything"


def test_kubernetes_console_keeps_its_audit_log():
    console_yaml = list(yaml.safe_load_all((ROOT / "deploy/k8s/base/console.yaml").read_text(encoding="utf-8")))
    pod = console_yaml[0]["spec"]["template"]["spec"]
    env = {item["name"]: item["value"] for item in pod["containers"][0]["env"]}
    mounts = {mount["name"]: mount["mountPath"] for mount in pod["containers"][0]["volumeMounts"]}
    assert [claim["metadata"]["name"] for claim in console_yaml[0]["spec"]["volumeClaimTemplates"]] == ["state"]
    assert env["OPS_AUDIT_LOG"].startswith(mounts["state"] + "/")
    assert console_yaml[0]["spec"]["replicas"] == 2 and env["OPS_DATABASE_URL_FILE"].startswith(mounts["database"] + "/")


def test_kubernetes_monitoring_asks_every_pod_and_uses_the_reviewed_routes():
    base = ROOT / "deploy/k8s/base"
    def read(path):
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    ours, reviewed = read(base / "alertmanager.config.yaml"), read(ROOT / "monitoring/alertmanager.yml")
    assert (ours["route"], ours["inhibit_rules"]) == (reviewed["route"], reviewed["inhibit_rules"])
    assert [receiver["name"] for receiver in ours["receivers"]] == [receiver["name"] for receiver in reviewed["receivers"]]
    documents = [item for path in base.glob("*.yaml") for item in yaml.safe_load_all(path.read_text(encoding="utf-8"))]
    headless = {item["metadata"]["name"] for item in documents if item.get("kind") == "Service" and item["spec"].get("clusterIP") == "None"}
    sets = {item["metadata"]["name"]: item["spec"] for item in documents if item.get("kind") == "StatefulSet"}
    config = read(base / "prometheus.config.yaml")
    jobs = {job["job_name"]: job["static_configs"][0]["targets"] for job in config["scrape_configs"]}
    jobs["alerts go to"] = config["alerting"]["alertmanagers"][0]["static_configs"][0]["targets"]
    assert jobs["alerts go to"] == jobs["alertmanager"]
    for name in ("gateway", "notifier", "prometheus", "alertmanager"):
        service = sets[name]["serviceName"]
        assert service in headless
        assert [target.partition(":")[0] for target in jobs[name]] == [f"{name}-{n}.{service}" for n in range(sets[name]["replicas"])]
