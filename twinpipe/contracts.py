"""Versioned data contracts shared by every stage of the pipeline.

Every record carries ``schema_version`` so files written today stay readable
after the shapes evolve. Stages talk to each other only through these models.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

SCHEMA_VERSION = "1.0"


# --------------------------------------------------------------------------- #
# Load sweep
# --------------------------------------------------------------------------- #
class Shape(BaseModel):
    """A request shape: how long the prompt is and how many tokens come back."""

    name: str
    prompt_tokens: int = Field(gt=0)
    max_tokens: int = Field(gt=1)


class SweepConfig(BaseModel):
    schema_version: str = SCHEMA_VERSION
    base_url: str = "http://127.0.0.1:8000"
    model: Optional[str] = None  # None -> read from /v1/models
    shapes: list[Shape]
    concurrency_levels: list[int]
    warmup_s: float = 2.0
    measure_s: float = 10.0
    metrics_interval_s: float = 0.5
    request_timeout_s: float = 300.0
    # Safety guards so a sweep on a shared server stops before it hurts anyone.
    abort_error_rate: float = 0.05
    abort_ttft_p95_s: float = 60.0
    # Free-text labels stored with the mechanism (model, precision, vllm version ...)
    labels: dict[str, str] = Field(default_factory=dict)


class RequestSample(BaseModel):
    """One measured request (sweep or replay)."""

    shape: str = ""
    concurrency: int = 0
    ok: bool
    error: str = ""
    start_t: float
    ttft_s: Optional[float] = None
    itl_s: Optional[float] = None
    e2e_s: Optional[float] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None


class SweepPoint(BaseModel):
    """Aggregated result of one (shape, concurrency) step."""

    schema_version: str = SCHEMA_VERSION
    shape: str
    prompt_tokens: float
    max_tokens: int
    concurrency: int
    n_requests: int
    error_rate: float
    ttft_p50_s: float
    ttft_p95_s: float
    itl_p50_s: float
    itl_p95_s: float
    e2e_p50_s: float
    throughput_tok_s: float
    requests_s: float
    kv_usage_mean: Optional[float] = None
    kv_usage_max: Optional[float] = None
    waiting_mean: Optional[float] = None
    running_mean: Optional[float] = None
    preemptions: Optional[float] = None
    gpu_util_mean: Optional[float] = None
    gpu_mem_used_gb_max: Optional[float] = None
    itl_p50_source: Optional[Literal["histogram", "mean_fallback", "client_stream"]] = None
    kv_capacity_seqs: Optional[float] = None
    beyond_kv_capacity: Optional[bool] = None


# --------------------------------------------------------------------------- #
# Mechanism (fitted response curves)
# --------------------------------------------------------------------------- #
class CurveFit(BaseModel):
    """Monotone curve for one metric of one shape, defined on concurrency."""

    metric: str
    concurrency: list[float]
    values: list[float]
    loo_mape: Optional[float] = None  # leave-one-out mean absolute % error


class ShapeCurves(BaseModel):
    shape: str
    prompt_tokens: float
    max_tokens: int
    curves: dict[str, CurveFit]
    knee_concurrency: Optional[int] = None
    max_measured_concurrency: int


class Mechanism(BaseModel):
    """The twin's GPU-node mechanism: measured, versioned response curves."""

    schema_version: str = SCHEMA_VERSION
    mechanism_id: str
    created_at: str
    labels: dict[str, str] = Field(default_factory=dict)
    shapes: list[ShapeCurves]
    fit_error_mape: float  # overall held-out error, used for confidence bands
    notes: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Traffic
# --------------------------------------------------------------------------- #
class TrafficRequest(BaseModel):
    schema_version: str = SCHEMA_VERSION
    req_id: str
    ts: float  # seconds since the start of the recording
    tenant: str  # department
    workload: str
    prompt_tokens: int
    max_tokens: int


class TrafficMeta(BaseModel):
    schema_version: str = SCHEMA_VERSION
    name: str
    start_clock: str = "00:00"  # wall-clock time of ts=0, used by policy windows
    duration_s: float
    source: Literal["synthetic", "imported"]
    n_requests: int


# --------------------------------------------------------------------------- #
# Policy
# --------------------------------------------------------------------------- #
class Match(BaseModel):
    tenant: Optional[str] = None
    workload: Optional[str] = None


class Rule(BaseModel):
    match: Match
    max_inflight: Optional[int] = Field(default=None, ge=1)
    priority: int = 5  # higher number = served first
    windows: list[str] = Field(default_factory=list)  # "09:00-17:00"; empty = always


class Policy(BaseModel):
    schema_version: str = SCHEMA_VERSION
    name: str
    description: str = ""
    global_max_inflight: Optional[int] = Field(default=None, ge=1)
    default_priority: int = 5
    rules: list[Rule] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Outcomes
# --------------------------------------------------------------------------- #
class RequestOutcome(BaseModel):
    req_id: str
    tenant: str
    workload: str
    arrival_t: float
    admit_t: float
    first_token_t: Optional[float]
    done_t: Optional[float]
    ok: bool = True

    @property
    def gateway_wait_s(self) -> float:
        return self.admit_t - self.arrival_t

    @property
    def ttft_total_s(self) -> Optional[float]:
        return None if self.first_token_t is None else self.first_token_t - self.arrival_t


class GroupSummary(BaseModel):
    group: str  # "tenant/workload"
    n: int
    ok_rate: float
    ttft_p50_s: float
    ttft_p95_s: float
    gateway_wait_p95_s: float
    e2e_p95_s: float
    finish_t_s: float  # when the last request of this group completed
    slo_breach_minutes: Optional[float] = None


class Band(BaseModel):
    low: float
    mid: float
    high: float


class ScenarioResult(BaseModel):
    schema_version: str = SCHEMA_VERSION
    kind: Literal["predicted", "measured"]
    policy: str
    traffic: str
    mechanism_id: Optional[str] = None
    runs: int = 1
    groups: list[GroupSummary]
    # Only for predictions: p10/p50/p90 band per group and metric.
    bands: dict[str, dict[str, Band]] = Field(default_factory=dict)
    mean_inflight: Optional[float] = None
    extrapolated_share: Optional[float] = None  # share of time beyond measured load
    notes: list[str] = Field(default_factory=list)
