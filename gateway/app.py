from dataclasses import dataclass, field
from asyncio import Lock, CancelledError, create_task, sleep, to_thread
from collections import deque
from contextlib import suppress
from hashlib import sha256
import json
import logging
import math
import os
from pathlib import Path
from time import monotonic, perf_counter, time
from uuid import uuid4

import aiohttp
from aiohttp import web
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from prometheus_client.exposition import CONTENT_TYPE_LATEST
import yaml

from audit.log import AuditFull, append
from audit.secrets import read_secret
from b200.functional_mode import MARKERS

from .auth import REASONS, Credential, authenticate, bearer, parse_tenants
from .oidc import Oidc, OidcError, looks_like_jwt
from .quota import Quotas
from .sse import Completion, Events, decode_event, has_text
from .tracing import RequestTrace


LATENCIES = ("ttft", "itl", "e2e")
TRACE_HEADER = "X-Trace-Id"
AUTH_RELOAD_SECONDS = 5


@dataclass(frozen=True)
class Config:
    upstream_url: str
    port: int
    timeout_s: float
    log_path: Path
    buckets: dict[str, tuple[float, ...]]
    group_limits: dict[str, int] = field(default_factory=dict)
    daily_token_budget: dict[str, int] = field(default_factory=dict)
    auth: str = "required"
    credentials: tuple[Credential, ...] = field(default=(), repr=False)
    source: Path | None = None
    source_version: tuple[int, int, int] | None = None
    tenants_file: Path | None = None
    tenants_version: tuple[int, int, int] | None = None
    oidc: Oidc | None = field(default=None, repr=False)


class GatewayConfigLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise ValueError("Duplicate gateway configuration keys")
        # PyYAML treats bare 'off' as a boolean. Only that spelling opts out.
        if mapping.get("auth") is False and any(key.value == "auth" and value.value == "off"
                                               for key, value in node.value):
            mapping["auth"] = "off"
        return mapping


def config_data(path):
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=GatewayConfigLoader)
    except (UnicodeError, yaml.YAMLError):
        raise ValueError("Invalid gateway configuration YAML") from None
    if not isinstance(data, dict):
        raise ValueError("Gateway configuration must be a mapping")
    return data


def config_version(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


def tenant_file(source, data):
    value = data.get("tenants_file")
    if value is None:
        return None
    if not isinstance(value, str) or not value or "tenants" in data or data.get("auth", "required") != "required":
        raise ValueError("tenants_file requires auth: required and excludes inline tenants")
    return source.parent / value


def tenant_file_version(path):
    try:
        return config_version(path)
    except OSError:
        raise ValueError("Gateway tenant key file is missing or unreadable") from None


def credentials_from(data, path):
    if path is None:
        return parse_tenants(data.get("tenants", []))
    try:
        keys = config_data(path)
        if keys.keys() != {"tenants"}:
            raise ValueError
        return parse_tenants(keys["tenants"])
    except (OSError, ValueError):
        raise ValueError("Gateway tenant key file is unreadable or invalid") from None


def load_config(path):
    path = Path(path).absolute()
    version = config_version(path)
    data = config_data(path)
    auth = data.get("auth", "required")
    if auth not in ("required", "off"):
        raise ValueError("auth must be required or off")
    keys_path = tenant_file(path, data)
    keys_version = tenant_file_version(keys_path) if keys_path else None
    credentials = credentials_from(data, keys_path)
    if keys_path and not credentials:
        raise ValueError("Gateway tenant key file must contain at least one key")
    slos = path.parent / data.get("slos_path", "slos.yaml")
    targets = yaml.safe_load(slos.read_text(encoding="utf-8"))["targets"]
    buckets = {}
    for metric in LATENCIES:
        edges = tuple(float(edge) for edge in data["buckets"][metric])
        if (not edges or any(not math.isfinite(edge) or edge <= 0 for edge in edges)
                or tuple(sorted(set(edges))) != edges):
            raise ValueError(f"{metric} buckets must be finite, positive and strictly increasing")
        for target, limits in targets.items():
            for field, threshold in limits.items():
                if field.startswith(metric + "_") and field.endswith("_s") and threshold not in edges:
                    raise ValueError(f"{target} {field}={threshold} must be a {metric} bucket edge")
        buckets[metric] = edges
    timeout = float(data.get("timeout_s", 600))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout_s must be finite and positive")
    group_limits = data.get("group_limits", {})
    if not isinstance(group_limits, dict) or any(not isinstance(k, str) or type(v) is not int or v < 0
                                                for k, v in group_limits.items()):
        raise ValueError("group_limits must map groups to non-negative request counts")
    policy = {}
    if data.get("policy_path"):
        policy = yaml.safe_load((path.parent / data["policy_path"]).read_text(encoding="utf-8"))
    budgets = policy.get("daily_token_budget", {})
    if not isinstance(budgets, dict) or any(not isinstance(k, str) or type(v) is not int or v < 0
                                            for k, v in budgets.items()):
        raise ValueError("daily_token_budget must map tenant names to non-negative token counts")
    return Config(data["upstream_url"].rstrip("/"), int(data.get("port", 8001)),
                  timeout, Path(data["log_path"]), buckets, group_limits, budgets,
                  auth, credentials, path, version, keys_path, keys_version,
                  Oidc(data["oidc"]) if "oidc" in data else None)


TOKEN_BUCKETS = (8, 16, 32, 64, 96, 128, 192, 256, 384, 512, 896, 1024, 1536, 2048, 4096)
SHAPE_SERIES_LIMIT = 64
GROUP_SERIES_LIMIT = 64


class Gateway:
    def __init__(self, config, tracer_provider=None):
        self.config = config
        self.tracer_provider = tracer_provider
        self.quotas = Quotas(config.daily_token_budget)
        self.group_active = dict.fromkeys(config.group_limits, 0)
        self.functional = os.environ.get("FUNCTIONAL") == "1"
        self.test_delay_s = float(os.environ.get("OPS_GATEWAY_TEST_DELAY_MS", "0")) / 1000
        if not math.isfinite(self.test_delay_s) or self.test_delay_s < 0:
            raise ValueError("OPS_GATEWAY_TEST_DELAY_MS must be finite and nonnegative")
        self.registry = CollectorRegistry()
        self.credentials = config.credentials
        self.auth_rejected = Counter("gateway_auth_rejected_total", "Rejected gateway authentication",
                                     ("reason",), registry=self.registry)
        self.auth_reload_failures = Counter(
            "gateway_auth_reload_failures_total",
            "Tenant configuration reload failures that kept the previous configuration",
            registry=self.registry,
        )
        self.audit_suppressed = Counter("gateway_audit_suppressed_total", "Throttled gateway audit records",
                                        ("reason",), registry=self.registry)
        self.audit_dropped = Counter("gateway_audit_dropped_total", "Gateway audit records that could not be written",
                                     registry=self.registry)
        self.audit_rotations = Counter("gateway_audit_rotations_total", "Completed gateway audit rotations",
                                       registry=self.registry)
        self.audit_rotation_failures = Counter("gateway_audit_rotation_failures_total", "Failed gateway audit rotations",
                                               registry=self.registry)
        self.last_rejection_audit = {}
        self.rotation_failed = False
        self.audit_lock = Lock()
        self.pending_reloads = deque()
        for reason in REASONS:
            self.auth_rejected.labels(reason)
            self.audit_suppressed.labels(reason)
        self.latency = {
            metric: Histogram(f"gateway_{metric}_seconds", f"Gateway {metric.upper()} in seconds",
                              ("group", "probe"), buckets=edges, registry=self.registry)
            for metric, edges in config.buckets.items()
        }
        self.requests = Counter("gateway_requests_total", "Finished requests",
                                ("group", "probe", "status"), registry=self.registry)
        self.server_errors = Counter("gateway_server_errors_total",
                                     "Requests that failed with an HTTP 5xx from the gateway or upstream; "
                                     "excludes 4xx rejections and client disconnects",
                                     ("group", "probe", "code"), registry=self.registry)
        self.tokens = Counter("gateway_tokens_total", "Reported tokens",
                              ("group", "direction"), registry=self.registry)
        self.prompt_size = Histogram("gateway_request_prompt_tokens", "Observed prompt tokens",
                                     ("group", "probe"), buckets=TOKEN_BUCKETS, registry=self.registry)
        self.output_size = Histogram("gateway_request_output_tokens", "Observed completion tokens",
                                     ("group", "probe"), buckets=TOKEN_BUCKETS, registry=self.registry)
        self.completed = Counter("gateway_completed_requests_total", "Successful completed requests",
                                 ("group", "probe"), registry=self.registry)
        self.shapes = Counter("gateway_request_shapes_total", "Completed requests by exact observed prompt and requested cap",
                              ("group", "probe", "shape"), registry=self.registry)
        self.known_shapes = set()
        self.known_groups = set(config.group_limits) | set(config.daily_token_budget)
        self.inflight_by_probe = Gauge("gateway_inflight_by_probe", "In-flight requests by group and probe",
                                       ("group", "probe"), registry=self.registry)
        self.inflight = Gauge("gateway_inflight", "In-flight requests", ("group",),
                              registry=self.registry)

    def report_rotation(self, success):
        if success:
            self.audit_rotations.inc()
            self.rotation_failed = False
        else:
            self.audit_rotation_failures.inc()
            if not self.rotation_failed:
                logging.getLogger(__name__).error("Gateway audit rotation failed")
                self.rotation_failed = True

    async def write_audit(self, actor, action, outcome):
        try:
            await to_thread(append, self.audit_path, actor=actor, action=action, target="gateway",
                            outcome=outcome, max_bytes=self.audit_max_bytes, keep=self.audit_keep,
                            on_rotation=self.report_rotation)
            return True
        except AuditFull:
            return False
        except (OSError, ValueError):
            logging.getLogger(__name__).error("Gateway authentication audit write failed")
            return False

    async def auth_audit(self, actor, action, outcome):
        if not self.audit_path:
            return
        if action == "auth_rejected":
            slot = outcome, actor
            now = monotonic()
            previous = self.last_rejection_audit.get(slot)
            if previous is not None and now - previous < 1:
                self.audit_suppressed.labels(outcome).inc()
                return
            self.last_rejection_audit[slot] = now

        async with self.audit_lock:
            if action == "key_reload":
                self.pending_reloads.append(outcome)
            # If even the active file was unwritable, retry pending reloads before new requests.
            while self.pending_reloads:
                if not await self.write_audit("service", "key_reload", self.pending_reloads[0]):
                    break
                self.pending_reloads.popleft()
            if action == "auth_rejected" and not await self.write_audit(actor, action, outcome):
                self.audit_dropped.inc()

    async def reload_tenants(self):
        path = self.config.source
        keys_path = self.config.tenants_file
        version = self.config.source_version, self.config.tenants_version
        logger = logging.getLogger(__name__)
        while True:
            await sleep(AUTH_RELOAD_SECONDS)
            try:
                current = await to_thread(config_version, path), (
                    await to_thread(tenant_file_version, keys_path) if keys_path else None
                )
                if current == version:
                    continue
                data = await to_thread(config_data, path)
                if data.get("auth", "required") != "required":
                    raise ValueError("Changing authentication mode requires a restart")
                if tenant_file(path, data) != keys_path:
                    raise ValueError("Changing the tenant key file path requires a restart")
                self.credentials = await to_thread(credentials_from, data, keys_path)
                actors = {"anonymous"} | {credential.tenant for credential in self.credentials}
                self.last_rejection_audit = {
                    slot: seen for slot, seen in self.last_rejection_audit.items() if slot[1] in actors
                }
                version = current
            except (OSError, ValueError):
                self.auth_reload_failures.inc()
                logger.error("Gateway tenant reload failed; keeping previous configuration")
                await self.auth_audit("service", "key_reload", "failed")
            else:
                await self.auth_audit("service", "key_reload", "ok")

    async def resources(self, app):
        if self.config.auth == "off":
            logging.getLogger(__name__).warning("Gateway authentication is off")
        if self.test_delay_s:
            logging.getLogger(__name__).warning("TEST DELAY ACTIVE")
        key = read_secret("OPS_API_KEY")
        self.audit_path = os.environ.get("OPS_AUDIT_LOG")
        for setting, default, attr in (
            ("OPS_AUDIT_MAX_BYTES", 64 * 1024 * 1024, "audit_max_bytes"),
            ("OPS_AUDIT_KEEP", 5, "audit_keep"),
        ):
            try:
                value = int(os.environ.get(setting, default))
                if value <= 0:
                    raise ValueError
            except ValueError:
                raise ValueError(f"{setting} must be a positive integer") from None
            setattr(self, attr, value)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        headers["Accept-Encoding"] = "identity"
        self.config.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.quotas.restore(self.config.log_path, time(), authenticated_only=self.config.auth == "required")
        with self.config.log_path.open("a", encoding="utf-8") as self.log:
            async with aiohttp.ClientSession(
                headers=headers, timeout=aiohttp.ClientTimeout(total=self.config.timeout_s),
                connector=aiohttp.TCPConnector(limit=0),
            ) as self.session:
                task = None
                if self.config.auth == "required" and self.config.source is not None:
                    task = create_task(self.reload_tenants())
                try:
                    yield
                finally:
                    if task is not None:
                        task.cancel()
                        with suppress(CancelledError):
                            await task

    async def health(self, request):
        try:
            async with self.session.get(self.config.upstream_url + "/health",
                                        allow_redirects=False) as upstream:
                return web.Response(status=200 if 200 <= upstream.status < 300 else 503)
        except (aiohttp.ClientError, TimeoutError):
            return web.Response(status=503)

    async def metrics(self, request):
        return web.Response(body=generate_latest(self.registry),
                            headers={"Content-Type": CONTENT_TYPE_LATEST})

    def metric_group(self, group):
        """Unauthenticated X-Group values must not create unbounded series (stress finding GW-ST-04)."""
        if group in self.known_groups or len(self.known_groups) < GROUP_SERIES_LIMIT:
            self.known_groups.add(group)
            return group
        return "other"

    def record_shape(self, group, probe, prompt, output, maximum):
        self.completed.labels(group, probe).inc()
        if prompt is not None:
            self.prompt_size.labels(group, probe).observe(prompt)
        if output is not None:
            self.output_size.labels(group, probe).observe(output)
        if not (prompt and type(maximum) is int and maximum > 0):
            return
        pair = (prompt, maximum)
        label = "other"
        if pair in self.known_shapes or len(self.known_shapes) < SHAPE_SERIES_LIMIT:
            self.known_shapes.add(pair)
            label = f"{prompt}:{maximum}"
        self.shapes.labels(group, probe, label).inc()

    def record(self, record, requested_max=None, server_error=None):
        group, probe = self.metric_group(record["group"]), record["probe"]
        status = record["status"]
        self.requests.labels(group, probe, status).inc()
        code = server_error or record["http_code"]
        if status != "ok" and isinstance(code, int) and code >= 500:
            self.server_errors.labels(group, probe, str(code)).inc()
        self.quotas.record(record, time())
        for direction, key in (("prompt", "prompt_tokens"), ("output", "output_tokens")):
            if record[key] is not None:
                self.tokens.labels(group, direction).inc(record[key])
        if status == "ok":
            self.record_shape(group, probe, record["prompt_tokens"], record["output_tokens"], requested_max)
            for metric, key in (("ttft", "ttft_s"), ("itl", "itl_mean_s"), ("e2e", "e2e_s")):
                if record[key] is not None:
                    self.latency[metric].labels(group, probe).observe(record[key])
        if self.functional:
            record.update(MARKERS)
        self.log.write(json.dumps(record) + "\n")
        self.log.flush()

    async def proxy(self, request):
        start = perf_counter()
        request_headers = request.headers
        token = None
        digest_hex = None
        if self.config.auth == "off":
            group = request_headers.get("X-Group") or "default"
        else:
            supplied = request_headers.getall("Authorization", [])
            token = bearer(supplied)
            if token is None:
                reason = "unknown" if supplied else "missing"
            elif self.config.oidc and looks_like_jwt(token):
                digest_hex = sha256(token.encode()).hexdigest()
                try:
                    group, _ = await self.config.oidc.verify(token)
                    reason = None
                    if group == "-":
                        reason = "tenant"
                    elif any(claimed != group for claimed in request_headers.getall("X-Group", [])):
                        reason = "group_mismatch"
                except OidcError as error:
                    group, reason = None, "unknown" if error.reason == "invalid" else "tenant"
            else:
                group, reason, digest = authenticate(
                    self.credentials, token, request_headers.getall("X-Group", []), time())
                digest_hex = digest.hex()
            if reason is not None:
                self.auth_rejected.labels(reason).inc()
                if self.audit_path:
                    actor = "anonymous"
                    if reason in {"scope", "group_mismatch"} and token not in group and digest_hex not in group.lower():
                        actor = group
                    await self.auth_audit(actor, "auth_rejected", reason)
                if reason in {"scope", "group_mismatch", "tenant"}:
                    return web.json_response({"error": {"message": "Forbidden"}}, status=403)
                return web.json_response({"error": {"message": "Authentication required"}}, status=401,
                                         headers={"WWW-Authenticate": "Bearer"})

        def loggable(value):
            if isinstance(value, str) and (token is None or
                                          (token not in value and digest_hex not in value.lower())):
                return value
            return None

        probe = "1" if request_headers.get("X-Probe") == "1" else "0"
        trace = loggable(request_headers.get(TRACE_HEADER)) or str(uuid4())
        headers = {TRACE_HEADER: trace}
        record = dict(schema_version="1", trace_id=trace, ts_start=time(), group=group, probe=probe,
                      model=None, prompt_tokens=None, output_tokens=None, ttft_s=None, itl_mean_s=None,
                      e2e_s=None, status="error", http_code=None)
        trace_headers = request_headers
        if token is not None:
            record["authenticated"] = True
            trace_headers = {name.lower(): value for name, value in request_headers.items()
                             if name.lower() in {"traceparent", "tracestate", "baggage"} and loggable(value)}
        spans = RequestTrace(trace_headers, request.path, group, probe, self.tracer_provider)
        if spans.otel_trace_id:
            record["otel_trace_id"] = spans.otel_trace_id
        inflight = self.inflight.labels(self.metric_group(group))
        inflight.inc()
        group_inflight = self.inflight_by_probe.labels(self.metric_group(group), probe)
        group_inflight.inc()
        requested_max = None
        downstream = None

        server_error = None

        def error(status, message):
            nonlocal server_error
            if status >= 500:
                server_error = status
            if downstream is not None:
                # Headers were sent. The client receives an SSE stream without [DONE].
                downstream.force_close()
                return downstream
            record["http_code"] = status
            return web.json_response({"error": {"message": message}}, status=status, headers=headers)

        limit = self.config.group_limits.get(group)
        admitted = False
        held = 0
        try:
            retry = self.quotas.retry_after(group, time())
            if retry is not None:
                headers["Retry-After"] = str(retry)
                return error(429, "Daily token budget exhausted")
            if limit is not None:
                if self.group_active[group] >= limit:
                    return error(429, "Group in-flight limit reached")
                self.group_active[group] += 1
                admitted = True
            try:
                body = await request.json()
                if not isinstance(body, dict) or not isinstance(body.get("stream", False), bool):
                    raise ValueError
                options = body.get("stream_options")
                if options is not None and not isinstance(options, dict):
                    raise ValueError
            except (ValueError, RecursionError, web.HTTPBadRequest):
                return error(400, "Expected a JSON object with valid stream options")
            except web.HTTPRequestEntityTooLarge:
                return error(413, "Request body too large")

            record["model"] = loggable(body.get("model"))
            requested_max = body.get("max_completion_tokens", body.get("max_tokens"))
            retry = self.quotas.retry_after(group, time())
            if retry is not None:
                headers["Retry-After"] = str(retry)
                return error(429, "Daily token budget exhausted")
            held = self.quotas.reserve(group, requested_max if type(requested_max) is int and requested_max > 0 else 1)
            streaming = body.get("stream", False)
            body.update(stream=True, stream_options=dict(options or {}, include_usage=True))
            completion = None if streaming else Completion(request.path.endswith("/chat/completions"))
            events = Events()
            if self.test_delay_s:
                await sleep(self.test_delay_s)
            upstream_url = self.config.upstream_url + request.path
            async with self.session.post(upstream_url, json=body, headers=spans.start_upstream(upstream_url),
                                         allow_redirects=False) as upstream:
                if not 200 <= upstream.status < 300:
                    record["http_code"] = upstream.status
                    error_headers = dict(headers)
                    if "Content-Type" in upstream.headers:
                        error_headers["Content-Type"] = upstream.headers["Content-Type"]
                    return web.Response(body=await upstream.read(), status=upstream.status,
                                        headers=error_headers)
                done = False
                saw_choice = False
                async for chunk in upstream.content.iter_any():
                    received = perf_counter()
                    if streaming:
                        if downstream is None:
                            response = web.StreamResponse(status=upstream.status, headers={
                                **headers, "Content-Type": upstream.headers.get(
                                    "Content-Type", "text/event-stream"),
                            })
                            await response.prepare(request)
                            downstream = response
                            record["http_code"] = response.status
                        await downstream.write(chunk)
                    for data in events.feed(chunk):
                        if data == b"[DONE]":
                            done = True
                            record["e2e_s"] = received - start
                            break
                        # Decode every event: a malformed event must fail the request even after
                        # the first token (stress finding GW-ST-03).
                        event = decode_event(data)
                        if "error" in event:
                            return error(502, "Upstream sent an SSE error")
                        if event.get("choices"):
                            saw_choice = True
                        if record["ttft_s"] is None and any(has_text(choice) for choice in event.get("choices", [])):
                            record["ttft_s"] = received - start
                            spans.first_token()
                        usage = event.get("usage") or {}
                        for field, key in (("prompt_tokens", "prompt_tokens"), ("completion_tokens", "output_tokens")):
                            count = usage.get(field)
                            if type(count) is int and count >= 0:
                                record[key] = count
                        if completion is not None:
                            completion.add(event)
                    if done:
                        break
                if not done:
                    return error(502, "Upstream stream ended before [DONE]")
                if not saw_choice:
                    # [DONE] without a single completion choice is not a success (GW-ST-01).
                    return error(502, "Upstream stream had no completion choices")

                if completion is not None:
                    response = web.json_response(completion.response(), headers=headers, status=upstream.status)
                    record["http_code"] = response.status
                else:
                    response = downstream
                    await response.write_eof()
                record["status"] = "ok"
                return response
        except TimeoutError:
            return error(504, "Upstream request timed out")
        except (aiohttp.ClientError, ConnectionError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
            return error(502, "Upstream request failed")
        finally:
            if record["e2e_s"] is None:
                record["e2e_s"] = perf_counter() - start
            if record["ttft_s"] is not None and record["output_tokens"] is not None:
                record["itl_mean_s"] = (record["e2e_s"] - record["ttft_s"]) / max(record["output_tokens"] - 1, 1)
            self.quotas.release(group, held)
            if admitted:
                self.group_active[group] -= 1
            inflight.dec()
            group_inflight.dec()
            self.record(record, requested_max, server_error)
            spans.finish(record)


def create_app(config, tracer_provider=None):
    gateway = Gateway(config, tracer_provider)
    app = web.Application()
    app.cleanup_ctx.append(gateway.resources)
    app.router.add_post("/v1/completions", gateway.proxy)
    app.router.add_post("/v1/chat/completions", gateway.proxy)
    app.router.add_get("/metrics", gateway.metrics)
    app.router.add_get("/health", gateway.health)
    return app
