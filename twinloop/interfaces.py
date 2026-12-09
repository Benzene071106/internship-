"""Contracts between the serving twin and its validation tools."""
from typing import TYPE_CHECKING, Protocol, TypedDict

if TYPE_CHECKING:
    from pandas import DataFrame

Shape = tuple[int, int]


class Prediction(TypedDict):
    out_tok_per_s: float
    ttft_p95_s: float
    queue_time_s: float


class CurveModel(Protocol):
    def predict(self, shape: Shape, concurrency: int) -> Prediction: ...
    def kv_capacity(self, shape: Shape) -> float: ...


class CurveFitter(Protocol):
    def fit(self, points_df: "DataFrame") -> CurveModel: ...
