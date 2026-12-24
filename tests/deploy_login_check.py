"""Check sign-in through the real deployment: nginx with TLS, the Compose containers, and Keycloak over HTTPS with a private CA.

    python tests/deploy_login_check.py /path/to/keycloak-26.8.4 [--serve]

Not part of the test suite. It needs Linux, Docker Compose, OpenSSL, Java 21 and an unpacked Keycloak. Everything it makes
is thrown away at the end. --serve keeps it running for a look with a browser: https://localhost:18443, user ann, password ann.
Accept its self-signed certificates there, and make the name host.docker.internal resolve to 127.0.0.1.
"""
import argparse
import asyncio
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
HOST = "host.docker.internal"  # The name under which containers reach the host. Tokens carry it in iss.
COMPOSE = ["docker", "compose", "-p", "ops-login-check", "-f", str(ROOT / "monitoring/deploy/compose.yml")]


def certificate(folder, name, host):
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1", "-subj", f"/CN={host}", "-addext",
                    f"subjectAltName=DNS:{host}", "-keyout", folder / f"{name}.key", "-out", folder / f"{name}.crt"],
                   check=True, capture_output=True)


def prepare(work):
    """Write the certificates, keys and configuration a person would provide. Returns the environment for Compose."""
    import yaml
    import keycloak_check as kc
    folders = {name: work / name for name in ("tls", "gateway", "console")}
    for name, folder in folders.items():
        folder.mkdir()
        if name != "tls":
            shutil.copy(work / "idp.crt", folder / "ca.crt")
    for suffix in ("crt", "key"):
        shutil.copy(work / f"proxy.{suffix}", folders["tls"] / f"dev.{suffix}")
    endpoint = f"{kc.REALM}/protocol/openid-connect"
    oidc = {"issuer": kc.REALM, "audience": "ops-gateway", "jwks_uri": f"{endpoint}/certs", "tenant_claim": "team",
            "tenants": {"acme": "alpha", "root": "-"}, "roles_claim": "roles", "roles": {"ops": "operator", "view": "viewer"}}
    login = {"client_id": "ops-console", "authorization_endpoint": f"{endpoint}/auth", "token_endpoint": f"{endpoint}/token",
             "redirect_uri": f"{kc.CONSOLE}/login/oidc/callback"}
    (folders["console"] / "oidc.yaml").write_text(yaml.safe_dump({**oidc, "login": login}), encoding="utf-8")
    (folders["console"] / "keys").write_text("", encoding="utf-8")
    config = yaml.safe_load((ROOT / "monitoring/deploy/gateway.yaml").read_text(encoding="utf-8"))
    (folders["gateway"] / "tenants.yaml").write_text(yaml.safe_dump(
        {"tenants": [{"name": "spare", "keys": [{"id": "k", "sha256": "0" * 64}]}]}), encoding="utf-8")
    config.update(oidc=oidc, slos_path="/repo/configs/slos.yaml")
    (folders["gateway"] / "gateway.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    work.chmod(0o755)  # The containers run as other users. These files live for minutes and protect nothing.
    for path in work.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    return {**os.environ, "OPS_DEPLOY_TLS_DIR": str(folders["tls"]), "OPS_DEPLOY_TENANTS_DIR": str(folders["gateway"]),
            "OPS_DEPLOY_CONSOLE_KEYS_DIR": str(folders["console"]), "OPS_DEPLOY_GATEWAY_CONFIG": "/run/gateway-keys/gateway.yaml",
            "OPS_DEPLOY_GATEWAY_CA": "/run/gateway-keys/ca.crt", "OPS_DEPLOY_CONSOLE_CA": "/run/console-keys/ca.crt",
            "OPS_CONSOLE_OIDC_FILE": "/run/console-keys/oidc.yaml"}


@contextmanager
def compose(env):
    try:
        subprocess.run([*COMPOSE, "up", "-d"], env=env, check=True)
        yield
    except BaseException:
        subprocess.run([*COMPOSE, "logs", "--tail", "30"], env=env, check=False)
        raise
    finally:
        subprocess.run([*COMPOSE, "down", "-v", "--rmi", "local"], env=env, check=False, capture_output=True)


async def main(home, keep, work):
    from aiohttp import web
    import aiohttp
    import keycloak_check as kc
    kc.IDP, kc.CONSOLE = f"https://{HOST}:18444", "https://localhost:18443"
    kc.REALM = f"{kc.IDP}/realms/ops"
    env = prepare(work)
    upstream = web.AppRunner(kc.mock_app(delay=False), access_log=None)
    await upstream.setup()
    await web.TCPSite(upstream, "0.0.0.0", 8000).start()
    try:
        async with kc.keycloak(home, ("--http-host=0.0.0.0", "--http-port=18445", "--https-port=18444",
                                      f"--https-certificate-file={work / 'idp.crt'}", f"--https-certificate-key-file={work / 'idp.key'}")):
            with compose(env):
                async with aiohttp.ClientSession() as client:
                    for _ in range(60):
                        try:
                            async with client.get(f"{kc.CONSOLE}/login") as reply:
                                if reply.status == 200:
                                    break
                        except aiohttp.ClientError:
                            pass
                        await asyncio.sleep(1)
                    else:
                        raise RuntimeError("the deployment did not start")
                    async with client.get(f"{kc.CONSOLE}/login") as reply:
                        text = await reply.text()
                        kc.expect("Sign-in page offers single sign-on, with HSTS and a CSP",
                                  ("/login/oidc" in text, *(name in reply.headers for name in (
                                      "Strict-Transport-Security", "Content-Security-Policy"))), (True, True, True))
                await kc.check(kc.CONSOLE)
                print(f"{kc.failures} failed", flush=True)
                if keep:
                    print("Running at https://localhost:18443/login (Ctrl+C stops everything)", flush=True)
                    await asyncio.Event().wait()
    finally:
        await upstream.cleanup()
    return kc.failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("keycloak", type=Path, help="unpacked Keycloak folder")
    parser.add_argument("--serve", action="store_true", help="keep running after the checks")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        certificate(folder, "idp", HOST)
        certificate(folder, "proxy", "localhost")
        # aiohttp reads this file when it is imported, so nothing above may import it.
        (folder / "trusted.crt").write_text("".join((folder / f"{name}.crt").read_text() for name in ("idp", "proxy")))
        os.environ["SSL_CERT_FILE"] = str(folder / "trusted.crt")
        lookup = socket.getaddrinfo
        socket.getaddrinfo = lambda host, *rest, **more: lookup("127.0.0.1" if host == HOST else host, *rest, **more)
        sys.exit(bool(asyncio.run(main(options.keycloak.absolute(), options.serve, folder))))
