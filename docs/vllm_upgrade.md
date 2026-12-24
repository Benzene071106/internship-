# Upgrade vLLM

**Move the DGX from vLLM 0.11.1 to 0.35.0, after the queued GPU tests have ended.** 0.11.1 has [65 known vulnerabilities](vllm_vulnerabilities.md) and `pip-audit` lists none for 0.35.0 (2026-12-24). The price: F1 and F2 were measured on 0.11.1 and must be measured again. Tiwari decided this on 2026-12-24.

**Nothing has run on a GPU yet.** On a computer without a GPU, the installation worked, all our modules imported, and the test suite passed inside the new environment.

## Why 0.35.0

| Version | Known vulnerabilities | Works with the lab driver (570, by `b200/setup.sh`) |
|---|---|---|
| 0.11.1, today | 65 | Yes |
| 0.32.0 | None listed by `pip-audit`, but [three fixes came only in 0.33.0](https://github.com/gladiaio/vllm/releases/tag/v0.32.0-gladia.cve1) | Yes, with its CUDA 12.9 build. No more fixes will come. |
| **0.35.0** | None listed | Only with NVIDIA's compatibility libraries |

vLLM 0.33.0 and later need CUDA 13, and that normally needs driver 580. NVIDIA's `cuda-compat` libraries let a data center GPU use it with an older driver, and [their table](https://docs.nvidia.com/deploy/cuda-compatibility/forward-compatibility.html) lists driver 570 as compatible. It needs no root and does not change the driver. Step 1 shows in about two minutes whether it works on ours.

## Steps

Start only when no GPU test is running or waiting, the holiday tests and the worst-case test of 27 December included, and nobody else needs the GPU.

**1. Install into a new environment.** `~/venvs/ops` stays as it is. This downloads about 4 GB and needs about 10 GB of disk.

```bash
bash security/vllm_upgrade.sh ~/venvs/vllm-0.35.0
```

It stops if a job of ours is running or waiting. It must end with `GPU works` and `INSTALLED`. After `PyTorch cannot use the GPU`, go to "If the GPU check fails".

**2. Scan it.** Use a separate environment for the scanner.

```bash
export PIP_USER=0
python3 -m venv /tmp/audit && /tmp/audit/bin/python -m pip install -q pyyaml pip-audit==2.10.1
/tmp/audit/bin/python security/pip_audit_gate.py --path ~/venvs/vllm-0.35.0/lib/python3.12/site-packages --desc off
```

Expect a FAIL with only these two packages. Anything else is new: look at it before going on.

| Package | Why it stays |
|---|---|
| `orjson` 3.13.0, four flaws | No fixed version exists. vLLM requires the package. |
| `setuptools` 80.10.2, two flaws | vLLM requires a version below 81. One flaw is about building packages on macOS, the other about Windows. |

**3. Serve and compare.** Start a new shell first.

```bash
source ~/venvs/vllm-0.35.0/bin/activate
bash b200/smoke_test.sh
```

Then read the `KV cache size` line in vLLM's log. Under 0.11.1 our F1 settings gave 443,536 tokens. Another number is likely, and F1 needs the new one.

**4. Measure again**, in this order. Old results stay valid for 0.11.1 and must be quoted with that version.

1. `stress/security_gpu.py`: the security attacks against the real server.
2. F1: a new calibration, then a new blind test.
3. F2: a new blind test with the new F1.
4. F3 and F4: only if their results on 0.11.1 are to be quoted for the new version.

**5. Update the repository**, in one pull request: every place that names 0.11.1.

```bash
git grep -n "0\.11\.1" -- '*.py' '*.sh' '*.json' '*.toml' '*.yaml'
```

Keep the Gateway's list of allowed request fields. It also protects against flaws that nobody has found yet.

## What changes for our code

Compared in the source code of both versions. Every metric we read, every option we pass, and the benchmark classes we import still exist.

| Change | Effect |
|---|---|
| `async_scheduling` was off by default. Now vLLM decides. | Step times change. This is the main reason to measure F1 again. |
| The default GPU memory share went from 0.90 to 0.92 | None: our scripts set it |
| Old metric names are gone | None: we ask for the new names first |
| Needs other versions than `requirements-ops.txt` pins | It gets its own lock, `requirements-vllm.lock`, and its own environment |

## The way back

Stop the new server, then use the old environment. Nothing in it was changed.

```bash
source ~/venvs/ops/bin/activate
```

Delete `~/venvs/vllm-0.35.0` when it is not needed. Going back also brings the 65 vulnerabilities back.

## If the GPU check fails

1. Ask the lab for driver 580 or newer. This is the better answer, because every later vLLM needs it.
2. Otherwise use vLLM 0.32.0 with its CUDA 12.9 build. It needs [`torchcodec` 0.16.0 for CUDA 12.9](https://github.com/vllm-project/vllm/issues/63121), or the server stops at the start. The three missing fixes concern image links, a start option we do not use (`--skip-tokenizer-init`) and untrusted model files. This path has not been tried.
