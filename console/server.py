"""Ops Console: one page for live operations and the causal twin.

    python -m console.server            # http://127.0.0.1:13001

Environment:
    PROM_URL            Prometheus base URL (default http://127.0.0.1:9090).
                        Grafana Cloud: https://prometheus-prod-…grafana.net/api/prom
    PROM_USER           Basic-auth user (Grafana Cloud instance ID), optional.
    PROM_PASSWORD_FILE  File holding the read token, optional. Read server-side only;
                        the browser never sees it.
    CONSOLE_PORT        Port to listen on (default 13001).
    OPS_DATABASE_URL    PostgreSQL for the sign-ins and the history of several Consoles, optional (or OPS_DATABASE_URL_FILE).

Every value the page shows carries its source: "live" (from Prometheus), "model"
(the locked F1 twin), or "synthetic" (demo fixtures). Nothing is filled in when a
source is missing; the page says what is not connected instead.
"""
from __future__ import annotations

import asyncio
import base64
from functools import lru_cache
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from audit.database import DatabaseAway
from console.auth import ConsoleAuth
from console.shared import SharedSessions
from console.sso import CALLBACK
from console.studio import add_routes
from gateway.oidc import from_file

AUTH_RELOAD_SECONDS = 5
STATE_SECONDS = 2
MAX_LOAD = 10_000_000
from audit.secrets import read_secret

STATIC = Path(__file__).resolve().parent / "static"
SHAPES = [(256, 64), (256, 512), (2048, 64), (2048, 512)]
PREDICTIVE = "HostDiskWillFillIn4h|HostMemoryWillExhaustIn1h|KVCacheWillSaturateIn10m|RequestQueueBuilding"
FS = 'fstype!~"tmpfs|overlay|squashfs|ramfs|nsfs"'

INSTANT = {
    "hosts_up": 'sum(up{job="node"})',
    "hosts_total": 'count(up{job="node"})',
    "paging": 'count(ALERTS{alertstate="firing",severity="page"})',
    "incidents_open": "max(incidents_open)",
    "requests": 'sum(rate(gateway_requests_total{probe="0"}[5m]))',
    "server_errors": 'sum(rate(gateway_server_errors_total{probe="0"}[5m]))',
    "not_ok": 'sum(rate(gateway_requests_total{probe="0",status!="ok"}[5m]))',
    "inflight": "sum(gateway_inflight)",
    "cpu": '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))',
    "mem_avail": "100 * sum(node_memory_MemAvailable_bytes) / sum(node_memory_MemTotal_bytes)",
    "mem_avail_1h": "100 * sum(predict_linear(node_memory_MemAvailable_bytes[30m], 3600)) "
                    "/ sum(node_memory_MemTotal_bytes)",
    "disk_free": f"min(100 * node_filesystem_avail_bytes{{{FS}}} / node_filesystem_size_bytes{{{FS}}})",
    "disk_free_4h": f"min(100 * predict_linear(node_filesystem_avail_bytes{{{FS}}}[1h], 4 * 3600) "
                    f"/ node_filesystem_size_bytes{{{FS}}})",
    "gpu_util": "max(nvml_gpu_utilization_percent)",
    "gpu_mem": "100 * max(nvml_memory_used_bytes / nvml_memory_total_bytes)",
    "gpu_mem_30m": "100 * max(predict_linear(nvml_memory_used_bytes[15m], 1800) / nvml_memory_total_bytes)",
    "gpu_power": "max(nvml_power_watts)",
    "gpu_temp": "max(nvml_temperature_celsius)",
    "kv_cache": "100 * max(vllm:kv_cache_usage_perc)",
}
VECTORS = {
    "ttft_p95": 'histogram_quantile(0.95, sum by (group, le) (rate(gateway_ttft_seconds_bucket{probe="0"}[5m])))',
    "group_rate": 'sum by (group) (rate(gateway_requests_total{probe="0",status="ok"}[5m]))',
    "group_inflight": "sum by (group) (gateway_inflight)",
    "group_tokens": "sum by (group) (increase(gateway_tokens_total[1h]))",
    "group_rejected": 'sum by (group) (rate(gateway_requests_total{probe="0",status!="ok"}[5m]))',
    "alerts": 'max by (alertname, severity, group) (ALERTS{alertstate="firing", alertname!="Watchdog", '
              'severity!="info"})',
    "predictive": f'max by (alertname, alertstate) (ALERTS{{alertname=~"{PREDICTIVE}"}})',
}
RANGES = {
    "cpu": INSTANT["cpu"],
    "mem_avail": INSTANT["mem_avail"],
    "gpu_util": INSTANT["gpu_util"],
    "gpu_mem": INSTANT["gpu_mem"],
    "requests": INSTANT["requests"],
}


class Prometheus:
    def __init__(self, url, user=None, password_file=None):
        endpoint = urlsplit(url)
        if endpoint.username is not None or endpoint.password is not None:
            raise ValueError("Use a file for the Prometheus credential")
        self.url = url.rstrip("/")
        self.auth = None
        password = read_secret("PROM_PASSWORD", file_path=password_file)
        if user and password is not None:
            self.auth = aiohttp.BasicAuth(user, password)
        self.label = "Grafana Cloud" if "grafana.net" in (endpoint.hostname or "") else endpoint.hostname

    async def _get(self, session, path, params):
        try:
            async with session.get(self.url + path, params=params, auth=self.auth, allow_redirects=False,
                                   timeout=aiohttp.ClientTimeout(total=8)) as response:
                if response.status != 200:
                    return None
                body = await response.json()
                return body["data"]["result"] if body.get("status") == "success" else None
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError):
            return None

    async def instant(self, session, expr):
        return await self._get(session, "/api/v1/query", {"query": expr})

    async def range(self, session, expr, seconds=3600, step=60):
        end = time.time()
        return await self._get(session, "/api/v1/query_range",
                               {"query": expr, "start": end - seconds, "end": end, "step": step})


def number(result):
    if not result:
        return None
    value = float(result[0]["value"][1])
    return value if math.isfinite(value) else None


@lru_cache(maxsize=1)
def twin():
    """Load the locked F1 predictor and the measured historical sweep once."""
    from twin import f1_validation
    from twinloop.f2_preflight import load_predictor

    lock = json.loads((ROOT / "configs/f1_deployment_lock.json").read_text(encoding="utf-8"))
    predict = load_predictor(lock)
    points, _, _ = f1_validation.screen(f1_validation.load_sweep())
    gate = json.loads((ROOT / "configs/f1_gate_state.json").read_text(encoding="utf-8"))["gate_state"]
    return predict, points, gate, lock


def slo_targets():
    data = yaml.safe_load((ROOT / "configs/slos.yaml").read_text(encoding="utf-8"))
    return {group: float(cfg["ttft_p95_s"]) for group, cfg in data["targets"].items()}


def curves():
    predict, points, gate, lock = twin()
    out = []
    for shape in SHAPES:
        measured = sorted((p.c, p.ttft) for p in points if (p.prompt, p.output) == shape)
        if not measured:
            continue
        lo, hi = measured[0][0], measured[-1][0]
        grid = sorted({round(lo + (hi - lo) * i / 40) for i in range(41)})
        model = []
        for c in grid:
            p = predict(shape, c)
            if p.in_distribution and p.ttft_p95_s:
                model.append({"c": c, "p95": p.ttft_p95_s, "upper": p.ttft_upper_s, "kv": p.c_over_kv,
                              "tput": p.throughput_tok_s})
        out.append({"shape": f"{shape[0]}:{shape[1]}", "prompt": shape[0], "output": shape[1],
                    "measured": [{"c": c, "p95": t} for c, t in measured], "model": model})
    return {"curves": out, "gate": gate, "model": lock["selected"]["name"],
            "inner_median_ape": lock["inner_median_ape"], "historical_source": lock["historical_source"][:7]}


@lru_cache(maxsize=1)
def whatif_history():
    """Where What-if verdicts are recorded. Without CONSOLE_AUDIT it is a private folder for this run, because on a shared
    host anyone could plant a file at a fixed name in the temporary folder."""
    chosen = os.environ.get("CONSOLE_AUDIT")
    return Path(chosen) if chosen else Path(tempfile.mkdtemp(prefix="ops-console-")) / "audit.sqlite"


def history():
    """The history of verdicts and decisions: in the database that several Consoles share, or in a file."""
    if url := read_secret("OPS_DATABASE_URL"):
        from twinloop.postgres_audit import PostgresAuditStore
        return PostgresAuditStore(url)
    from twinloop.audit import SQLiteAuditStore
    return SQLiteAuditStore(whatif_history())


def whatif(prompt, output, concurrency, group):
    """F2 verdict for a proposed load, using the same evaluate() as the CI gate."""
    from twinloop.f2_preflight import evaluate
    from twinloop.mechanism import Mechanism

    serving = json.loads((ROOT / "configs/serving_b200.json").read_text(encoding="utf-8"))
    audit = history()
    change = {"shape": [prompt, output], "concurrency": concurrency, "group": group, "serving": serving}
    result = evaluate(change, mechanism=Mechanism.from_config(serving), slo_path=ROOT / "configs/slos.yaml",
                      gate_path=ROOT / "configs/f1_gate_state.json",
                      lock_path=ROOT / "configs/f1_deployment_lock.json", audit=audit)
    return {"verdict": result["verdict"], "reason": result["reason"], "prediction": result["prediction"],
            "slo_s": slo_targets().get(group)}


@lru_cache(maxsize=1)
def blame_example():
    """F3 v4 on one recorded DGX trial: the CSE flood at 300 req/s of 18 December 2026."""
    import tempfile
    from zipfile import ZipFile
    from scripts.f3_v4_fairness_check import SERVER, TARGETS, trials
    from twinloop.f3_incident import explain, read_log

    path = sorted((ROOT / "docs/evidence/dgx_fairness_distinct/raw").glob("*.zip"))[0]
    with ZipFile(path) as archive, tempfile.TemporaryDirectory() as folder:
        name, = [n for n in archive.namelist() if n.endswith("/flood300/gateway.jsonl")]
        log = Path(folder) / "gateway.jsonl"
        log.write_bytes(archive.read(name))
        return {"source": "recorded", **explain(trials(read_log(log))[0], TARGETS, SERVER)}


async def state(request):
    """Readers of the same view share one set of queries, because Prometheus also has to evaluate the alerts."""
    tenant, views = request["tenant"], request.app["views"]
    made, task = views.get(tenant, (0.0, None))
    if task is None or time.monotonic() - made > STATE_SECONDS or (task.done() and (task.cancelled() or task.exception())):
        task = asyncio.create_task(read_state(request.app, tenant))
        views[tenant] = time.monotonic(), task
    return web.json_response(await asyncio.shield(task))


async def read_state(app, tenant):
    prom: Prometheus = app["prom"]
    session = app["session"]
    names = INSTANT if tenant is None else ()
    vector_names = [key for key in VECTORS if tenant is None or key != "predictive"]
    range_names = RANGES if tenant is None else ()
    # All at once: one after another, a Prometheus that hangs would keep the reader waiting for every timeout in turn.
    values, vectors, ranges, up = await asyncio.gather(
        asyncio.gather(*(prom.instant(session, INSTANT[name]) for name in names)),
        asyncio.gather(*(prom.instant(session, VECTORS[key]) for key in vector_names)),
        asyncio.gather(*(prom.range(session, RANGES[key]) for key in range_names)),
        prom.instant(session, "up"))
    vectors, ranges = dict(zip(vector_names, vectors)), dict(zip(range_names, ranges))
    reachable = up is not None
    jobs = sorted({r["metric"].get("job", "") for r in up or []}) if tenant is None else []
    out = {"source": prom.label, "reachable": reachable, "jobs": jobs, "time": time.time(),
           "now": {n: number(v) for n, v in zip(names, values)},
           "groups": {}, "alerts": [], "predictive": [], "history": {}, "slos": slo_targets()}
    for key in ("ttft_p95", "group_rate", "group_inflight", "group_tokens", "group_rejected"):
        for row in vectors[key] or []:
            group = row["metric"].get("group")
            if tenant is not None and group != tenant:
                continue
            group = group or "?"
            value = float(row["value"][1])
            out["groups"].setdefault(group, {})[key] = value if math.isfinite(value) else None
    out["alerts"] = [r["metric"] for r in vectors["alerts"] or []]
    if tenant is None:
        out["predictive"] = [r["metric"] for r in vectors["predictive"] or []]
    else:
        out["alerts"] = [{key: labels[key] for key in ("alertname", "severity", "group") if key in labels}
                         for labels in out["alerts"] if labels.get("group") == tenant]
        out["slos"] = {tenant: out["slos"][tenant]} if tenant in out["slos"] else {}
    for key, rows in ranges.items():
        out["history"][key] = [[float(t), float(v)] for t, v in rows[0]["values"] if math.isfinite(float(v))] if rows else []
    return out


async def twin_curves(request):
    return web.json_response(await asyncio.to_thread(curves))


async def twin_whatif(request):
    q = request.query
    try:
        prompt, output, concurrency = int(q["prompt"]), int(q["output"]), int(q["concurrency"])
        group = request["tenant"] or q.get("group", "ChatGPT-API log")
        if not all(0 < value <= MAX_LOAD for value in (prompt, output, concurrency)) or not (
                0 < len(group) <= 128 and group.isprintable()):
            raise ValueError
    except (KeyError, ValueError):
        raise web.HTTPBadRequest(text="prompt, output and concurrency must be positive integers, and group a name")
    return web.json_response(await asyncio.to_thread(whatif, prompt, output, concurrency, group))


async def twin_blame(request):
    try:
        return web.json_response(await asyncio.to_thread(blame_example))
    except Exception:
        return web.json_response({"status": "UNAVAILABLE", "reason": "The recorded trial is not available"})


async def index(request):
    return web.FileResponse(STATIC / "index.html")


def login_page():
    script = (STATIC / "session.js").read_text(encoding="utf-8")
    return (STATIC / "login.html").read_text(encoding="utf-8").replace("/* CONSOLE_SESSION_SCRIPT */", script)


def security_headers():
    """Headers for every response. Only the scripts of our own two pages may run, listed by their hash."""
    pages = (STATIC / "index.html").read_text(encoding="utf-8") + login_page()
    hashes = " ".join(f"'sha256-{base64.b64encode(sha256(script.encode()).digest()).decode()}'"
                      for script in re.findall(r"<script>(.*?)</script>", pages, re.DOTALL))
    return {"Content-Security-Policy": f"default-src 'none'; script-src 'self' {hashes}; style-src 'self' 'unsafe-inline'; "
                                       "img-src 'self' data:; connect-src 'self'; form-action 'self'; base-uri 'none'; "
                                       "frame-ancestors 'none'",
            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"}


def add_headers(headers):
    @web.middleware
    async def middleware(request, handler):
        try:
            response = await handler(request)
        except web.HTTPException as error:
            error.headers.update(headers)
            raise
        response.headers.update(headers)
        return response
    return middleware


@web.middleware
async def without_database(request, handler):
    try:
        return await handler(request)
    except DatabaseAway:
        raise web.HTTPServiceUnavailable(text="The Console's database does not answer. API keys still work.",
                                         headers={"Cache-Control": "no-store", "Retry-After": "5"}) from None


async def sign_in(request):
    page = login_page()
    if request.app["sso"]:
        page = page.replace("<!-- CONSOLE_SSO -->", '<p><a href="/login/oidc">Sign in with your organisation</a></p>')
    return web.Response(text=page, content_type="text/html", headers={"Cache-Control": "no-store"})


async def lifecycle(app):
    async with aiohttp.ClientSession() as session:
        app["session"] = session
        yield


def create_app(prom=None):
    oidc_file = os.environ.get("OPS_CONSOLE_OIDC_FILE")
    auth = ConsoleAuth(os.environ.get("OPS_CONSOLE_KEYS_FILE"), from_file(oidc_file) if oidc_file else None,
                       SharedSessions(url) if (url := read_secret("OPS_DATABASE_URL")) else None)
    app = web.Application(middlewares=[add_headers(security_headers()), without_database, auth.middleware])

    async def reload_keys(app):
        task = asyncio.create_task(auth.reload(AUTH_RELOAD_SECONDS))
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def close_sessions(app):
        yield
        await auth.shared.close()

    if auth.shared:
        app.cleanup_ctx.append(close_sessions)
    if auth.path:
        app.cleanup_ctx.append(reload_keys)
    app["prom"] = prom or Prometheus(os.environ.get("PROM_URL", "http://127.0.0.1:9090"),
                                     os.environ.get("PROM_USER"), os.environ.get("PROM_PASSWORD_FILE"))
    app["views"] = {}
    app.cleanup_ctx.append(lifecycle)
    app.router.add_get("/", index, name="index")
    app.router.add_get("/api/state", state, name="state")
    app.router.add_get("/api/twin/curves", twin_curves, name="curves")
    app.router.add_get("/api/twin/whatif", twin_whatif, name="whatif")
    app.router.add_get("/api/twin/blame", twin_blame, name="blame")
    add_routes(app, auth)
    app.router.add_static("/static", STATIC, name="static")
    app.router.add_get("/healthz", auth.health, name="healthz", allow_head=False)
    app.router.add_get("/login", sign_in, name="sign_in", allow_head=False)
    app.router.add_post("/login", auth.login, name="login")
    app.router.add_post("/logout", auth.logout, name="logout")
    app["sso"] = auth.sso is not None
    if auth.sso:
        app.router.add_get("/login/oidc", auth.sso_start, name="sso_start", allow_head=False)
        app.router.add_get(CALLBACK, auth.sso_callback, name="sso_callback", allow_head=False)
    return app


def main():
    port = int(os.environ.get("CONSOLE_PORT", "13001"))
    host = os.environ.get("CONSOLE_HOST", "127.0.0.1")
    web.run_app(create_app(), host=host, port=port, access_log=None)


if __name__ == "__main__":
    main()
