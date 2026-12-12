# Optional GuideLLM cross-check

The queue requires its planned Python dependencies before vLLM starts.
In the existing vLLM 0.11.1 environment, install the repository benchmark
extra with `python -m pip install -e '.[bench]'`. The Qwen tokenizer must
already be cached locally. The check uses `HF_HOME` (default `~/hf`) with
Hugging Face offline mode.

GuideLLM is separately pinned to **0.9.0** (Apache-2.0, Python 3.11+).
Install it in its own environment. Provisioning is a separate operator
step from queue launch.

```bash
python3.11 -m venv ~/venvs/guidellm
~/venvs/guidellm/bin/pip install guidellm==0.9.0
```

That environment installs its own Torch dependency. A CPU-only PyTorch
wheel is sufficient for GuideLLM.

Preview the default queue, which excludes GuideLLM, or a queue that
includes it after the matched native comparison.

```bash
python -m b200.night_queue --plan
python -m b200.night_queue --plan --jobs crosscheck guidellm-check
```

GuideLLM uses the same running vLLM server and the same prompt texts as
the matched c=64, 256:64 comparison. It runs one concurrent profile with
2,048 planned requests (512 for dry run) and fixed 64-token generation.
Its readiness, warm-up and metric window differ from the matched clients.
Dry run targets 30 seconds and fails comparisons involving incomplete
request counts. A restarted server invalidates the same-server dependency.

GuideLLM sends its own per-attempt prefix-cache salt. The report records
the salt and the peak complete hit-rate sample logged while GuideLLM runs.
An observed rate above 5% marks the GuideLLM arm invalid for prefix cache
reuse and fails both pairs that use that arm.

The queue manifest and comparison report record the pinned version.
The comparison JSON retains the three clients and all pairs, with signed
deltas relative to the right-hand client. All pairs must pass 15% for
TTFT p95 and 10% for requests per second. The preset sample-count criterion
still applies. The saved test fixture is synthetic and uses the published
0.9.0 JSON field layout.

[GuideLLM 0.9.0 CLI](https://vllm-project.github.io/guidellm/0.9.0/getting-started/benchmark/)
and [dataset mapping](https://vllm-project.github.io/guidellm/0.9.0/guides/datasets/).

## CPU wire regression

Use the isolated GuideLLM environment from the setup section. The test
generates a tiny tokenizer locally, invokes the production CLI command
against a loopback mock, and checks the JSON received for each corpus
prompt. It runs with Hugging Face offline mode.

```bash
export OPS_TEST_GUIDELLM_BIN="$HOME/venvs/guidellm/bin"
python -m pytest -q -s tests/test_guidellm_cli.py
```
