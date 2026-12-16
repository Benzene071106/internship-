# F3 known-answer check on the fairness flood

**Verdict: FAIL.** CSE was the known flood source. F3 returned equal shares for AIML and CSE, so it did not identify a unique top-blamed tenant. The result stayed tied under both built-in load perturbations. The returned confidence of `OK` means the ranking stayed stable, including ties.

## Inputs and protocol

- Offered traffic came directly from [`scripts/fairness.py::workload`](../../scripts/fairness.py) with all 720 requests. AIML offered 60 requests/s and CSE offered 300 requests/s for 2 seconds. The requests used the workload's original timestamps, tenant names, and 8:4 token shape. CSE is the known culprit because the workload increases CSE's offered rate while leaving AIML's rate fixed. [Fairness evidence](fairness.md)
- The CPU mock proxy assigned TTFT equal to `ceil(concurrency / 32) * 0.12 s`, using the fairness mock's 32 backend slots and 120 ms delay. It used the same proxy for p50 and p95, a 10 ms ITL as a positive simulator-step proxy for the mock's immediate token emission, and no injected fit error. These are model assumptions, not fitted curves or measured TTFT.
- Both groups used the historical campus AIML TTFT p95 target of 1.5 s. CSE has no committed TTFT target for this workload, so the experiment applied that same target symmetrically. The execution used the unchanged `explain_replay` baseline and sensitivity runs. [Historical campus targets](https://github.com/Benzene071106/internship-/blob/c999da3ad8e2a8ec4796f8d2e614f8f3969f7696/configs/slos.yaml) · [F3 implementation](../../twinloop/f3_blame.py)

The modeled scenario had zero TTFT SLO excess. F3 apportions that excess, so it cannot distinguish the flood source in this case. This result documents a known-answer miss under the stated mock assumptions. It is not evidence of a wrong rank on a measured GPU incident.

## Raw F3 output

```json
{
  "source": "synthetic",
  "mechanism_id": "fairness-mock-wave-proxy",
  "status": "MODELED",
  "excess_s": 0.0,
  "non_load_excess_s": 0.0,
  "shares_s": {
    "AIML": 0.0,
    "CSE": 0.0
  },
  "confidence": "OK",
  "sensitivity_shares_s": {
    "minus_10_pct": {
      "AIML": 0.0,
      "CSE": 0.0
    },
    "plus_10_pct": {
      "AIML": 0.0,
      "CSE": 0.0
    }
  },
  "explanation": "Shares are modeled changes in worst-group TTFT SLO excess. Rankings agree under the load perturbations."
}
```

## Reproduce

From a full clone, run this snippet with the repository's existing Python dependencies.

```python
import json
from math import ceil
from subprocess import check_output

import yaml

from scripts.fairness import workload
from twinloop.f3_blame import explain_replay
from twinpipe.contracts import CurveFit, Mechanism, ShapeCurves, TrafficMeta
from twinpipe.outcomes import SLOs

requests = [arrival.req for arrival in workload()]
mock_slots = 32
mock_latency_s = 0.12
levels = list(range(1, len(requests) + 1))
ttft = [ceil(level / mock_slots) * mock_latency_s for level in levels]
itl = [0.01] * len(levels)
curves = {metric: CurveFit(metric=metric, concurrency=levels, values=values)
          for metric, values in {"ttft_p50_s": ttft, "ttft_p95_s": ttft,
                                 "itl_p50_s": itl, "itl_p95_s": itl}.items()}
shape = ShapeCurves(shape="p8_o4", prompt_tokens=requests[0].prompt_tokens,
                    max_tokens=requests[0].max_tokens, curves=curves,
                    max_measured_concurrency=len(requests))
mechanism = Mechanism(mechanism_id="fairness-mock-wave-proxy", created_at="2026-12-16",
                      shapes=[shape], fit_error_mape=0)
historical = yaml.safe_load(check_output(["git", "show",
                                          "c999da3:configs/slos.yaml"], text=True))
aiml_slo = historical["targets"]["AIML/ai-tutor"]["ttft_p95_s"]
slos = SLOs(window_s=historical["window_s"], targets={"AIML": aiml_slo, "CSE": aiml_slo})
meta = TrafficMeta(name="fairness-flood", source="synthetic", n_requests=len(requests),
                   start_clock="12:00", duration_s=2)
print(json.dumps(explain_replay(mechanism, meta, requests, slos), indent=2, allow_nan=False))
```
