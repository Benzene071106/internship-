from dataclasses import dataclass, field
from asyncio import CancelledError, create_task, current_task, sleep, to_thread
from collections import Counter as Count
from contextlib import suppress
from hashlib import sha256
import json
import logging
import math
import os
from pathlib import Path
import re
from time import monotonic, perf_counter, time
from uuid import uuid4

import aiohttp
from aiohttp import web
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, ProcessCollector
from prometheus_client.exposition import choose_encoder
import yaml

from audit.secrets import read_secret
from audit.trail import AuditTrail, where
from b200.functional_mode import MARKERS

from . import request_fields
from .auth import REASONS, Credential, authenticate, bearer, parse_tenants
from .debug_log import DebugLog
from .demand import MAX_COUNT, Usage, isolate, output_cap as cap_of, sequences
from .fair_queue import Turnstile, parse_fair_queue, prompt_tokens
from .late import LateWarning, Unread, parse_late_warning
from .oidc import Oidc, OidcError, looks_like_jwt
from .quota import Quotas, tokens as used_tokens
from .rates import Rates, parse_limits, parse_rates
from .replicas import CONNECT_SECONDS, Replicas, replica_urls
from .request_log import RequestLog
from .sse import Completion, Events, decode_event, has_text
from .tracing import RequestTrace


LATENCIES = ("ttft", "itl", "e2e")
TRACE_HEADER = "X-Trace-Id"
TRACE_ID = re.compile(r"[A-Za-z0-9._:/-]{1,128}")
MAX_NAME = 128  # Of an unauthenticated group.
MAX_MODEL = 256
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
    tokens_per_minute: dict[str, int] = field(default_factory=dict)
    requests_per_minute: dict[str, int] = field(default_factory=dict)
    upstream_urls: tuple[str, ...] = ()  # Set only with several replicas; upstream_url is then the first one.
    log_keep_days: int | None = None  # With a number: one file per UTC day, deleted after this many days.
    digest: str = "unknown"  # Of the configuration, SLO and policy files. Tenant keys are left out.
    max_output_tokens: dict[str, int] = field(default_factory=dict)  # Longest answer a tenant may ask for.
    default_max_tokens: int | None = None  # For tenants with a token limit or a fair queue, when a request sets no cap itself.
    isolate_prefix_cache: bool = True  # With auth: required, one cache salt for each tenant.
    fair_queue: tuple | None = None  # (max_pending_tokens, weights[, slots])
    late_warning: LateWarning | None = None
    debug_log: DebugLog | None = None  # The shape of some tenants' requests, for at most a day.
    request_fields: tuple = (frozenset(), None)  # (fields allowed beyond request_fields.FIELDS, vocabulary size)
    fixed: dict = field(default_factory=dict, repr=False)  # The file's settings that only a restart changes.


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


def limits_from(data):
    limits = data.get("group_limits", {})
    if not isinstance(limits, dict) or any(not isinstance(k, str) or type(v) is not int or v < 0 for k, v in limits.items()):
        raise ValueError("group_limits must map groups to non-negative request counts")
    return limits


def digest_of(path, data):
    files = [path, path.parent / data.get("slos_path", "slos.yaml"), *([path.parent / data["policy_path"]] if data.get("policy_path") else [])]
    return sha256(b"\0".join(file.read_bytes() for file in files)).hexdigest()[:12]


def fixed_settings(data):
    """What only a restart changes."""
    return {key: value for key, value in data.items() if key not in ("tenants", "group_limits")}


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
    group_limits = limits_from(data)
    policy = {}
    if data.get("policy_path"):
        policy = yaml.safe_load((path.parent / data["policy_path"]).read_text(encoding="utf-8"))
    budgets = policy.get("daily_token_budget", {})
    if not isinstance(budgets, dict) or any(not isinstance(k, str) or type(v) is not int or v < 0
                                            for k, v in budgets.items()):
        raise ValueError("daily_token_budget must map tenant names to non-negative token counts")
    urls = replica_urls(data)
    keep_days = data.get("log_keep_days")
    if keep_days is not None and (type(keep_days) is not int or keep_days < 1):
        raise ValueError("log_keep_days must be a positive whole number")
    default_cap = data.get("default_max_tokens")
    if default_cap is not None and (type(default_cap) is not int or not 1 <= default_cap <= MAX_COUNT):
        raise ValueError("default_max_tokens must be a positive whole number")
    isolated = data.get("isolate_prefix_cache", True)
    if type(isolated) is not bool:
        raise ValueError("isolate_prefix_cache must be true or false")
    if data.get("late_warning") is not None and data.get("fair_queue") is not None:
        raise ValueError("late_warning assumes order of arrival, which fair_queue changes: use one of them")
    return Config(urls[0], int(data.get("port", 8001)),
                  timeout, Path(data["log_path"]), buckets, group_limits, budgets,
                  auth, credentials, path, version, keys_path, keys_version,
                  Oidc(data["oidc"]) if "oidc" in data else None, *parse_rates(policy), urls if len(urls) > 1 else (), keep_days, digest_of(path, data),
                  parse_limits(policy, "max_output_tokens"), default_cap, isolated,
                  late_warning=parse_late_warning(data.get("late_warning")),
                  fair_queue=parse_fair_queue(data.get("fair_queue")), request_fields=request_fields.parse_fields(data), fixed=fixed_settings(data),
                  debug_log=DebugLog(data["debug_log"]) if data.get("debug_log") else None)


TOKEN_BUCKETS = (8, 16, 32, 64, 96, 128, 192, 256, 384, 512, 896, 1024, 1536, 2048, 4096)
SHAPE_SERIES_LIMIT = 64
GROUP_SERIES_LIMIT = 64


class Gateway:
    def __init__(self, config, tracer_provider=None):
        self.config = config
        self.tracer_provider = tracer_provider
        self.quotas = Quotas(config.daily_token_budget)
        self.rates = Rates(config.tokens_per_minute, config.requests_per_minute, monotonic())
        self.limits = config.group_limits
        self.group_active = Count()  # Completions in flight, for every group: a limit may come later.
        self.waiting = {}  # {group: {task: completions}} of requests without a first piece yet, oldest first.
        self.refused = set()  # Tasks that a new limit stopped.
        self.functional = os.environ.get("FUNCTIONAL") == "1"
        self.test_delay_s = float(os.environ.get("OPS_GATEWAY_TEST_DELAY_MS", "0")) / 1000
        if not math.isfinite(self.test_delay_s) or self.test_delay_s < 0:
            raise ValueError("OPS_GATEWAY_TEST_DELAY_MS must be finite and nonnegative")
        self.registry = CollectorRegistry()
        ProcessCollector(registry=self.registry)  # Its start time shows restarts.
        self.config_info = Gauge("gateway_config_info", "Always 1. The digest changes with the configuration, SLO or policy file.",
                                 ("digest",), registry=self.registry)
        self.config_info.labels(config.digest).set(1)
        self.credentials = config.credentials
        self.auth_rejected = Counter("gateway_auth_rejected_total", "Rejected gateway authentication",
                                     ("reason",), registry=self.registry)
        self.auth_reload_failures = Counter(
            "gateway_auth_reload_failures_total",
            "Tenant configuration reload failures that kept the previous configuration",
            registry=self.registry,
        )
        self.log = RequestLog(config.log_path, config.log_keep_days, self.registry)
        self.audit = AuditTrail("gateway", REASONS, self.registry)
        self.replicas = Replicas(config.upstream_urls or (config.upstream_url,), self.registry)
        for reason in REASONS:
            self.auth_rejected.labels(reason)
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
        self.known_groups = (set(config.group_limits) | set(config.daily_token_budget)
                             | set(config.tokens_per_minute) | set(config.requests_per_minute))
        self.inflight_by_probe = Gauge("gateway_inflight_by_probe", "In-flight requests by group and probe",
                                       ("group", "probe"), registry=self.registry)
        self.progress = Counter("gateway_upstream_chunks_total", "Response pieces received from vLLM, by group",
                                ("group",), registry=self.registry)
        self.inflight = Gauge("gateway_inflight", "In-flight requests", ("group",),
                              registry=self.registry)

        self.turnstile = None
        if config.fair_queue:
            self.known_groups |= set(config.fair_queue[1])
            waiting = Gauge("gateway_fair_queue_waiting", "Requests held in the Gateway by fair queueing", ("group",),
                            registry=self.registry)
            self.turnstile = Turnstile(*config.fair_queue[:2], lambda group: waiting.labels(self.metric_group(group)), *config.fair_queue[2:])
        self.unread = None
        if config.late_warning:
            self.unread = Unread(config.late_warning.seconds_per_token)
            self.expected_late = Counter("gateway_expected_late_total", "Requests expected on arrival to miss the first-token target",
                                         ("group",), registry=self.registry)

    def set_limits(self, limits):
        """Use other limits from now on. A flood that already waits at vLLM would hold everybody up long after its team got a limit,
        so its newest waiting requests are refused like new ones. An answer that has begun is never cut."""
        self.limits = limits
        self.known_groups |= set(limits)
        for group, limit in limits.items():
            excess = self.group_active[group] - limit
            for task, count in reversed(list(self.waiting.get(group, {}).items())):
                if excess <= 0:
                    break
                excess -= count
                del self.waiting[group][task]
                self.refused.add(task)
                task.cancel()

    async def reload(self):
        """Follow the tenant keys and group_limits in the files."""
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
                if data.get("auth", "required") != self.config.auth:
                    raise ValueError("Changing authentication mode requires a restart")
                if tenant_file(path, data) != keys_path:
                    raise ValueError("Changing the tenant key file path requires a restart")
                limits = limits_from(data)
                credentials = await to_thread(credentials_from, data, keys_path)
                digest = await to_thread(digest_of, path, data)
                before, self.credentials = self.credentials, credentials
                self.audit.keep_actors({"anonymous"} | {credential.tenant for credential in self.credentials}
                                       | set(self.config.oidc.tenants.values() if self.config.oidc else ()))
                version = current
                if fixed_settings(data) != self.config.fixed:
                    logger.warning("Gateway settings other than keys and group_limits changed: they need a restart")
                elif limits != self.limits:
                    self.config_info.clear()
                    self.config_info.labels(digest).set(1)
                    await self.audit.record("service", "config_loaded", digest)
                if limits != self.limits:
                    self.set_limits(limits)
            except (OSError, ValueError):
                self.auth_reload_failures.inc()
                logger.error("Gateway tenant reload failed; keeping previous configuration")
                await self.audit.record("service", "key_reload", "failed")
            else:
                if self.config.auth == "off":
                    continue
                await self.audit.record("service", "key_reload", "ok")
                await self.audit.key_changes(*({key.label: (key.label, key) for key in keys} for keys in (before, self.credentials)))

    async def resources(self, app):
        if self.config.auth == "off":
            logging.getLogger(__name__).warning("Gateway authentication is off")
        if self.test_delay_s:
            logging.getLogger(__name__).warning("TEST DELAY ACTIVE")
        key = read_secret("OPS_API_KEY")
        self.audit.configure()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        headers["Accept-Encoding"] = "identity"
        await self.audit.record("service", "config_loaded", self.config.digest)
        self.log.open(time())
        self.quotas.restore(self.config.log_path, time(), authenticated_only=self.config.auth == "required")
        async with aiohttp.ClientSession(
            headers=headers, timeout=aiohttp.ClientTimeout(total=self.config.timeout_s, sock_connect=CONNECT_SECONDS),
            connector=aiohttp.TCPConnector(limit=0),
        ) as self.session:
            tasks = []
            if self.config.source is not None:
                tasks.append(create_task(self.reload()))
            if self.config.debug_log:
                tasks.append(create_task(self.end_debug_log()))
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                    with suppress(CancelledError):
                        await task
                self.log.close()

    async def end_debug_log(self):
        try:
            await sleep(max(0, self.config.debug_log.until - time()))
        finally:  # Also when the Gateway stops, because nobody would delete the file later.
            self.config.debug_log.delete()

    async def health(self, request):
        return web.Response(status=200 if await self.replicas.healthy(self.session) else 503)

    async def metrics(self, request):
        # Prometheus asks for OpenMetrics, the only format that carries exemplars.
        encode, content_type = choose_encoder(request.headers.get("Accept", ""))
        return web.Response(body=encode(self.registry), headers={"Content-Type": content_type})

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
                    trace = record.get("otel_trace_id")
                    self.latency[metric].labels(group, probe).observe(record[key], {"trace_id": trace} if trace else None)
        if self.functional:
            record.update(MARKERS)
        self.log.write(record, time())

    async def proxy(self, request):
        start = perf_counter()
        request_headers = request.headers
        token = None
        digest_hex = None
        if self.config.auth == "off":
            group = request_headers.get("X-Group") or "default"
            scopes = {"probe"}
            if len(group) > MAX_NAME or not group.isprintable():  # A name that is not valid text would break /metrics.
                return web.json_response({"error": {"message": "Invalid X-Group"}}, status=400)
        else:
            scopes = frozenset()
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
                group, reason, digest, scopes = authenticate(
                    self.credentials, token, request_headers.getall("X-Group", []), time())
                digest_hex = digest.hex()
            # The digest already matched, so finding its key again says nothing to a client that guesses.
            key_id = next((key.label for key in self.credentials if key.digest.hex() == digest_hex), None
                          ) if self.audit.path and reason not in ("missing", "unknown") else None
            if key_id and (token in key_id or digest_hex in key_id.lower()):
                key_id = None
            if reason is not None:
                request_id = str(uuid4())
                self.auth_rejected.labels(reason).inc()
                if self.audit.path:
                    actor = "anonymous"
                    if reason in {"scope", "group_mismatch"} and token not in group and digest_hex not in group.lower():
                        actor = group
                    await self.audit.record(actor, "auth_rejected", reason, key_id=key_id, request_id=request_id, **where(request))
                if reason in {"scope", "group_mismatch", "tenant"}:
                    return web.json_response({"error": {"message": "Forbidden"}}, status=403, headers={TRACE_HEADER: request_id})
                return web.json_response({"error": {"message": "Authentication required"}}, status=401,
                                         headers={"WWW-Authenticate": "Bearer", TRACE_HEADER: request_id})
            if token not in group and digest_hex not in group.lower():
                await self.audit.used(group, key_id, request)

        def loggable(value):
            if isinstance(value, str) and (token is None or
                                          (token not in value and digest_hex not in value.lower())):
                return value
            return None

        probe = "1" if request_headers.get("X-Probe") == "1" and "probe" in scopes else "0"
        trace = loggable(request_headers.get(TRACE_HEADER))
        if trace is None or not TRACE_ID.fullmatch(trace):
            trace = str(uuid4())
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
        progress = self.progress.labels(self.metric_group(group))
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

        limit = self.limits.get(group)
        waiting = self.waiting.setdefault(group, {})
        task = current_task()
        admitted = 0
        held = 0
        usage_so_far = None
        charged = None
        leave = None
        try:
            retry = self.quotas.retry_after(group, time())
            if retry is not None:
                headers["Retry-After"] = str(retry)
                return error(429, "Daily token budget exhausted")
            if limit is not None and self.group_active[group] >= limit:
                return error(429, "Group in-flight limit reached")
            self.group_active[group] += 1
            admitted = waiting[task] = 1
            try:
                body = await request.json()
                if not isinstance(body, dict) or not isinstance(body.get("stream", False), bool):
                    raise ValueError
                options = body.get("stream_options")
                if options is not None and not isinstance(options, dict):
                    raise ValueError
                if self.config.debug_log:
                    self.config.debug_log.write(trace, group, body)
                parallel, each = sequences(body)
                most = cap_of(body, request.path.endswith("/chat/completions"))
                if self.config.auth == "required":
                    if body.get("priority") not in (None, 0):
                        raise ValueError
                    request_fields.check(body, *self.config.request_fields)
                    if self.config.isolate_prefix_cache:
                        isolate(body, group)
            except request_fields.Refused as refused:
                return error(400, str(refused))
            except (ValueError, LookupError, RecursionError, web.HTTPBadRequest):
                return error(400, "Expected a JSON object with valid options")
            except web.HTTPRequestEntityTooLarge:
                return error(413, "Request body too large")

            model = loggable(body.get("model"))
            record["model"] = model if model is None or len(model) <= MAX_MODEL else None
            if parallel > 1:
                if limit is not None and parallel > limit:
                    return error(400, f"This request runs {parallel} completions at once, but the group's limit is {limit}")
                if limit is not None and self.group_active[group] + parallel - 1 > limit:
                    return error(429, "Group in-flight limit reached")
                self.group_active[group] += parallel - 1
                admitted = waiting[task] = parallel
            retry = self.quotas.retry_after(group, time())
            if retry is not None:
                headers["Retry-After"] = str(retry)
                return error(429, "Daily token budget exhausted")
            metered = self.quotas.limits(group) or self.rates.limits_tokens(group)
            ceiling = self.config.max_output_tokens.get(group)
            if ceiling and most and most > ceiling:
                return error(400, f"max_tokens may be at most {ceiling}")
            if not most and (fallback := min(filter(None, (ceiling, (metered or self.turnstile) and self.config.default_max_tokens)), default=None)):
                most = body["max_tokens"] = fallback
            requested_max = most if "max_tokens" in body or "max_completion_tokens" in body else None
            cap = parallel * (most if most and most > 0 else 1)
            prompt = prompt_tokens(body, request.path.endswith("/chat/completions"))
            wait = self.rates.admit(group, prompt + cap, monotonic())
            if wait:
                headers["Retry-After"] = str(wait)
                return error(429, "Per-minute limit reached")
            charged = prompt + cap
            held = self.quotas.reserve(group, charged)
            streaming = body.get("stream", False)
            body.update(stream=True, stream_options=dict(options or {}, include_usage=True))
            if metered:
                # A client that hangs up never gets the final report, so ask for the count with every piece.
                body["stream_options"]["continuous_usage_stats"] = True
                usage_so_far = Usage(each)
            completion = None if streaming else Completion(request.path.endswith("/chat/completions"))
            events = Events()
            if self.test_delay_s:
                await sleep(self.test_delay_s)
            if self.turnstile:
                queued = perf_counter()
                try:
                    leave = await self.turnstile.enter(group, prompt, cap, self.config.timeout_s, parallel)
                finally:
                    record["queued_s"] = perf_counter() - queued
            if self.unread:
                late = self.config.late_warning
                expected = record["expected_wait_s"] = self.unread.expect(prompt, len(self.replicas.items))
                if expected > late.target_s:
                    self.expected_late.labels(self.metric_group(group)).inc()
                    if late.refuse and self.unread.tokens:  # alone at the server: trying later would not help
                        record["refused_late"] = True
                        headers["Retry-After"] = str(math.ceil(expected - late.target_s))
                        return error(503, "The server is too busy to answer in time")
                leave = self.unread.enter(prompt)
            async with self.replicas.post(self.session, request.path, body, spans.start_upstream) as (replica, upstream):
                if len(self.replicas.items) > 1:
                    record["replica"] = replica.name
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
                    progress.inc()
                    received = perf_counter()
                    waiting.pop(task, None)  # The answer has begun: a new limit no longer stops it.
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
                            if leave:
                                leave()
                        if record["ttft_s"] is None and any(has_text(choice) for choice in event.get("choices", [])):
                            record["ttft_s"] = received - start
                            spans.first_token()
                        usage = event.get("usage") or {}
                        if usage_so_far and usage and event.get("choices"):
                            usage_so_far.add(event)
                            usage = {}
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
        except CancelledError:
            if task not in self.refused or task.uncancel():
                raise
            return error(429, "Group in-flight limit reached")
        except TimeoutError:
            return error(504, "Upstream request timed out")
        except (aiohttp.ClientError, ConnectionError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
            return error(502, "Upstream request failed")
        finally:
            if leave:
                leave(ended=True) if self.turnstile else leave()
            if record["e2e_s"] is None:
                record["e2e_s"] = perf_counter() - start
            if usage_so_far:
                for field, key in (("prompt_tokens", "prompt_tokens"), ("completion_tokens", "output_tokens")):
                    if record[key] is None:
                        record[key] = usage_so_far.total(field)
            if record["ttft_s"] is not None and record["output_tokens"] is not None:
                record["itl_mean_s"] = (record["e2e_s"] - record["ttft_s"]) / max(record["output_tokens"] - 1, 1)
            self.quotas.release(group, held)
            if charged is not None:
                self.rates.settle(group, charged, used_tokens(record))
            self.refused.discard(task)
            waiting.pop(task, None)
            if not waiting and self.waiting.get(group) is waiting:
                del self.waiting[group]
            self.group_active[group] -= admitted
            if not self.group_active[group]:
                del self.group_active[group]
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
