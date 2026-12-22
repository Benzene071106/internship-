"""Check OIDC against a real Keycloak. Not part of the test suite, because it needs Java 21 and a Keycloak download.

    python tests/keycloak_check.py /path/to/keycloak-26.8.4 [--serve]

It starts Keycloak in development mode with a throwaway realm, then a Gateway and a Console that trust it, and tries tokens
and browser sign-ins, good and bad. --serve keeps all three running for a look with a browser (user ann, password ann).
"""
import argparse
import asyncio
import base64
from contextlib import asynccontextmanager
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import aiohttp
from aiohttp import web
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from console.server import create_app as create_console  # noqa: E402
from gateway.app import create_app, load_config  # noqa: E402
from test_gateway import CONFIG, mock_app, serve  # noqa: E402

IDP, CONSOLE = "http://localhost:18080", "http://localhost:18301"
REALM = f"{IDP}/realms/ops"


def mapper(name, kind, **config):
    return {"name": name, "protocol": "openid-connect", "protocolMapper": kind,
            "config": {"access.token.claim": "true", "id.token.claim": "true", **config}}


def user(name, team, roles):
    return {"username": name, "enabled": True, "email": f"{name}@example.invalid", "emailVerified": True, "firstName": name,
            "lastName": name, "attributes": {"team": [team]} if team else {}, "realmRoles": roles,
            "credentials": [{"type": "password", "value": name}]}


def realm():
    claims = [mapper("team", "oidc-usermodel-attribute-mapper", **{"user.attribute": "team", "claim.name": "team"}),
              mapper("roles", "oidc-usermodel-realm-role-mapper", **{"claim.name": "roles", "multivalued": "true"})]
    audience = mapper("audience", "oidc-audience-mapper", **{"included.custom.audience": "ops-gateway", "id.token.claim": "false"})
    client = {"publicClient": True, "directAccessGrantsEnabled": True, "redirectUris": [f"{CONSOLE}/login/oidc/callback"]}
    return {"realm": "ops", "enabled": True, "roles": {"realm": [{"name": "ops"}, {"name": "view"}]},
            "components": {"org.keycloak.userprofile.UserProfileProvider": [{"providerId": "declarative-user-profile", "config": {
                "kc.user.profile.config": [json.dumps({"unmanagedAttributePolicy": "ENABLED", "attributes": [
                    {"name": "username"}, {"name": "email"}, {"name": "firstName"}, {"name": "lastName"}]})]}}]},
            "clients": [{"clientId": "ops-console", **client, "attributes": {"pkce.code.challenge.method": "S256"},
                         "protocolMappers": [*claims, audience]},
                        {"clientId": "other-app", **client, "protocolMappers": claims}],
            "users": [user("ann", "acme", ["ops"]), user("bob", "acme", ["view"]), user("eve", None, ["ops"]),
                      user("kim", "acme", [])]}


@asynccontextmanager
async def keycloak(home):
    folder = home / "data" / "import"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ops-realm.json").write_text(json.dumps(realm()), encoding="utf-8")
    shutil.rmtree(home / "data" / "h2", ignore_errors=True)
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen([home / "bin" / "kc.sh", "start-dev", "--http-port=18080", "--import-realm"],
                                   stdout=log, stderr=subprocess.STDOUT)
        try:
            async with aiohttp.ClientSession() as client:
                for _ in range(180):
                    if process.poll() is not None:
                        break
                    try:
                        async with client.get(f"{REALM}/.well-known/openid-configuration") as reply:
                            if reply.status == 200:
                                break
                    except aiohttp.ClientError:
                        pass
                    await asyncio.sleep(1)
                else:
                    process.terminate()
            if process.poll() is not None:
                log.seek(0)
                sys.exit("Keycloak did not start:\n" + log.read().decode(errors="replace")[-3000:])
            yield
        finally:
            process.terminate()
            process.wait(30)


async def token(client, name, client_id="ops-console", kind="access_token"):
    form = {"grant_type": "password", "client_id": client_id, "username": name, "password": name, "scope": "openid"}
    async with client.post(f"{REALM}/protocol/openid-connect/token", data=form) as reply:
        assert reply.status == 200, await reply.text()
        return (await reply.json())[kind]


async def browser_sign_in(name):
    """Follow the real sign-in pages. Returns (callback status, client that holds the session)."""
    client = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
    jars = {IDP: {}, CONSOLE: {}}

    async def step(method, url, **options):
        jar = next(value for origin, value in jars.items() if url.startswith(origin))
        headers = {"Cookie": "; ".join(f"{key}={value}" for key, value in jar.items())}
        async with client.request(method, url, headers=headers, allow_redirects=False, **options) as reply:
            jar.update({key: morsel.value for key, morsel in reply.cookies.items()})
            return reply.status, reply.headers.get("Location"), await reply.text()
    _, location, _ = await step("GET", f"{CONSOLE}/login/oidc")
    _, _, page = await step("GET", location)
    action = html.unescape(re.search(r'<form[^>]*action="([^"]+)"', page)[1])
    status, location, page = await step("POST", action, data={"username": name, "password": name})
    assert status == 302, page[:500]
    assert location.startswith(f"{CONSOLE}/login/oidc/callback?")
    status, _, _ = await step("GET", location)
    replay, _, _ = await step("GET", location)
    assert replay == 401, "a used callback address worked twice"

    async def get(path):
        return (await step("GET", CONSOLE + path))[0]
    seen = {path: await get(path) for path in ("/", "/api/state", "/api/twin/blame")}
    await client.close()
    return status, seen


def edited(value):
    head, body, signature = value.split(".")
    claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return ".".join((head, base64.urlsafe_b64encode(json.dumps({**claims, "team": "root"}).encode()).rstrip(b"=").decode(), signature))


async def check(gateway):
    failures = 0

    def expect(what, got, wanted):
        nonlocal failures
        failures += got != wanted
        print(f"{'ok  ' if got == wanted else 'FAIL'} {what}: {got}" + ("" if got == wanted else f", expected {wanted}"))
    async with aiohttp.ClientSession() as client:
        async def infer(value, **headers):
            async with client.post(gateway + "/v1/completions", json={"prompt": "x"},
                                   headers={"Authorization": f"Bearer {value}", **headers}) as reply:
                return reply.status

        async def console(value, path):
            async with client.get(CONSOLE + path, headers={"Authorization": f"Bearer {value}"}) as reply:
                return reply.status
        ann, bob, eve, kim = [await token(client, name) for name in ("ann", "bob", "eve", "kim")]
        expect("Gateway, valid token", await infer(ann), 200)
        expect("Gateway, valid token naming another tenant", await infer(ann, **{"X-Group": "beta"}), 403)
        expect("Gateway, user without a team", await infer(eve), 403)
        expect("Gateway, token of another application", await infer(await token(client, "ann", "other-app")), 401)
        expect("Gateway, ID token instead of an access token", await infer(await token(client, "ann", kind="id_token")), 401)
        expect("Gateway, edited token", await infer(edited(ann)), 401)
        expect("Console, operator token", await console(ann, "/api/state"), 200)
        expect("Console, viewer token on an operator route", await console(bob, "/api/twin/whatif?prompt=1&output=1&concurrency=1"), 403)
        expect("Console, user without a role", await console(kim, "/"), 403)
    expect("Browser sign-in, operator", await browser_sign_in("ann"), (200, {"/": 200, "/api/state": 200, "/api/twin/blame": 403}))
    expect("Browser sign-in, user without a team", (await browser_sign_in("eve"))[0], 403)
    expect("Browser sign-in, user without a role", (await browser_sign_in("kim"))[0], 403)
    return failures


async def main(home, keep):
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        oidc = {"issuer": REALM, "audience": "ops-gateway", "jwks_uri": f"{REALM}/protocol/openid-connect/certs",
                "tenant_claim": "team", "tenants": {"acme": "alpha", "root": "-"}, "roles_claim": "roles",
                "roles": {"ops": "operator", "view": "viewer"}}
        endpoint = f"{REALM}/protocol/openid-connect"
        login = {"client_id": "ops-console", "authorization_endpoint": f"{endpoint}/auth", "token_endpoint": f"{endpoint}/token",
                 "redirect_uri": f"{CONSOLE}/login/oidc/callback"}
        (folder / "oidc.yaml").write_text(yaml.safe_dump({**oidc, "login": login}), encoding="utf-8")
        os.environ["OPS_CONSOLE_OIDC_FILE"] = str(folder / "oidc.yaml")
        async with keycloak(home), serve(mock_app(delay=False)) as upstream:
            data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
            data.update(auth="required", slos_path=str(CONFIG.with_name("slos.yaml")), log_path=str(folder / "log.jsonl"),
                        upstream_url=upstream, oidc=oidc)
            (folder / "gateway.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
            runner = web.AppRunner(create_console(), access_log=None)
            await runner.setup()
            await web.TCPSite(runner, "localhost", 18301).start()
            try:
                async with serve(create_app(load_config(folder / "gateway.yaml"))) as gateway:
                    failures = await check(gateway)
                    print(f"{failures} failed", flush=True)
                    if keep:
                        print(f"Console: {CONSOLE}/login  Gateway: {gateway}  (Ctrl+C stops everything)", flush=True)
                        await asyncio.Event().wait()
            finally:
                await runner.cleanup()
    return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("keycloak", type=Path, help="unpacked Keycloak folder")
    parser.add_argument("--serve", action="store_true", help="keep running after the checks")
    options = parser.parse_args()
    sys.exit(bool(asyncio.run(main(options.keycloak.absolute(), options.serve))))
