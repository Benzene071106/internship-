import asyncio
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
import pytest
import yaml

import console.server
from gateway.app import create_app, load_config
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


@pytest.mark.skipif(not shutil.which("nginx") or not shutil.which("openssl"), reason="nginx and openssl required")
def test_console_sign_in_and_out_through_the_real_proxy(tmp_path, monkeypatch):
    key = token_urlsafe(32)
    (tmp_path / "keys").write_text(f"viewer - {sha256(key.encode()).hexdigest()}\n", encoding="utf-8")
    monkeypatch.setenv("OPS_CONSOLE_KEYS_FILE", str(tmp_path / "keys"))
    subprocess.run(["bash", str(DEPLOY / "dev-cert.sh"), str(tmp_path)], check=True, capture_output=True)
    with socket.socket() as plain, socket.socket() as tls:
        plain.bind(("127.0.0.1", 0))
        tls.bind(("127.0.0.1", 0))
        ports = plain.getsockname()[1], tls.getsockname()[1]

    async def run():
        async with serve(console.server.create_app()) as upstream:
            config = (DEPLOY / "nginx.conf").read_text(encoding="utf-8")
            # /tmp/ goes first, because tmp_path itself usually contains it.
            for old, new in {"/tmp/": f"{tmp_path}/", "listen 8080;": f"listen 127.0.0.1:{ports[0]};", "listen 8443 ssl;": f"listen 127.0.0.1:{ports[1]} ssl;",
                             "/tls/": f"{tmp_path}/", "http://console:13001": upstream,
                             "http://gateway:8001": "http://127.0.0.1:9"}.items():
                assert old in config
                config = config.replace(old, new)
            (tmp_path / "nginx.conf").write_text(config, encoding="utf-8")
            proxy = await asyncio.create_subprocess_exec("nginx", "-c", str(tmp_path / "nginx.conf"), "-g", "daemon off;")
            try:
                base = f"https://localhost:{ports[1]}"
                context = ssl.create_default_context(cafile=str(tmp_path / "dev.crt"))
                async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=context)) as client:
                    async def call(method, path, **options):
                        async with client.request(method, base + path, **options) as reply:
                            return reply.status, await reply.text()
                    async with asyncio.timeout(10):
                        while True:
                            try:
                                assert (await call("GET", "/"))[0] == 401
                                break
                            except aiohttp.ClientConnectorError:
                                await asyncio.sleep(0.05)
                    assert (await call("GET", "/login"))[0] == 200
                    assert (await call("POST", "/login", json={"key": "wrong"}))[0] == 401
                    assert (await call("POST", "/login", json={"key": key}))[0] == 200
                    status, page = await call("GET", "/")
                    assert status == 200 and "console-sign-out" in page
                    assert (await call("POST", "/logout"))[0] == 204
                    assert (await call("GET", "/"))[0] == 401
                    for path in ("/healthz", "/metrics", "/health", "/login/x"):
                        assert (await call("GET", path))[0] == 404
            finally:
                if proxy.returncode is None:
                    proxy.terminate()
                    await proxy.wait()
    asyncio.run(run())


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
    documents = [item for name in ("base/gateway", "base/console", "kind/mock-vllm")
                 for item in yaml.safe_load_all((ROOT / f"deploy/k8s/{name}.yaml").read_text(encoding="utf-8"))]
    workloads = {item["metadata"]["name"]: item["spec"] for item in documents if item["kind"] in {"Deployment", "StatefulSet"}}
    assert set(workloads) == {"gateway", "console", "vllm"}
    assert workloads["gateway"]["replicas"] == 1 and workloads["gateway"]["strategy"] == {"type": "Recreate"}
    assert len(config["upstream_urls"]) == workloads["vllm"]["replicas"]
    for spec in workloads.values():
        pod = spec["template"]["spec"]
        assert pod["securityContext"]["runAsNonRoot"] and pod["automountServiceAccountToken"] is False
        assert pod["enableServiceLinks"] is False
        for container in pod["containers"]:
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
