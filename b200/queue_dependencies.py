"""Check job dependencies before acquiring any vLLM server."""
import os
import subprocess
import sys

from bench.guidellm_crosscheck import VERSION, venv_bin


BENCH_INSTALL = "python -m pip install -e '.[bench]'"
GUIDE_INSTALL = f"~/venvs/guidellm/bin/python -m pip install 'guidellm=={VERSION}'"
JOB_IMPORTS = {
    "server-smoke": {"aiohttp": "pip install aiohttp"},
    "gateway-smoke": {"yaml": "pip install pyyaml", "prometheus_client": "pip install prometheus_client"},
    "telemetry": {"duckdb": "install DuckDB in the Ops venv before scheduling functional mode"},
    "crosscheck": {"pandas": BENCH_INSTALL, "transformers": BENCH_INSTALL,
                   "vllm.benchmarks.datasets": BENCH_INSTALL},
    "openloop": {"pandas": BENCH_INSTALL, "transformers": BENCH_INSTALL,
                 "vllm.benchmarks.datasets": BENCH_INSTALL},
    "gateway": {"aiohttp": "pip install aiohttp", "yaml": "pip install pyyaml",
                "prometheus_client": "pip install prometheus_client", "pynvml": "pip install nvidia-ml-py"},
    "sweep": {"aiohttp": "pip install aiohttp", "pynvml": "pip install nvidia-ml-py"},
}
JOB_IMPORTS["gateway-controls"] = JOB_IMPORTS["gateway"]
JOB_IMPORTS["repeats"] = JOB_IMPORTS["sweep"]
TOKENIZER = (
    "import sys; from transformers import AutoTokenizer; "
    "AutoTokenizer.from_pretrained(sys.argv[1], local_files_only=True)"
)


def offline_model_env():
    return {"HF_HOME": os.environ.get("HF_HOME") or os.path.expanduser("~/hf"),
            "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}


def probe(python, script, *args):
    env = {**os.environ, **offline_model_env()}
    try:
        result = subprocess.run([str(python), "-I", "-c", script, *args], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def preflight(jobs, model):
    check_guide = "guidellm-check" in jobs
    if check_guide:
        binaries = venv_bin()
        if not all((binaries / name).is_file() for name in ("python", "guidellm")):
            raise ValueError(f"missing dependency: guidellm venv (create ~/venvs/guidellm; {GUIDE_INSTALL})")
    modules = {}
    for job in jobs:
        modules.update(JOB_IMPORTS.get(job, {}))
    if {"crosscheck", "openloop"} & set(jobs):
        modules["vllm.benchmarks.serve"] = BENCH_INSTALL
        modules["aiohttp"] = "pip install aiohttp"
    modules["vllm"] = "python -m pip install 'vllm==0.11.1'"
    for name, install in modules.items():
        if not probe(sys.executable, "import importlib, sys; importlib.import_module(sys.argv[1])", name):
            raise ValueError(f"missing dependency: {name} ({install})")
    if {"crosscheck", "openloop"} & set(jobs) and not probe(sys.executable, TOKENIZER, model):
        raise ValueError(f"missing dependency: offline tokenizer for {model} (cache the model tokenizer first)")
    if check_guide:
        check = ("from guidellm.__main__ import cli; import sys; from importlib.metadata import version; "
                 "sys.exit(version('guidellm') != sys.argv[1])")
        if not probe(binaries / "python", check, VERSION):
            raise ValueError(f"missing dependency: guidellm=={VERSION} ({GUIDE_INSTALL})")
        if not probe(binaries / "python", TOKENIZER, model):
            raise ValueError(f"missing dependency: GuideLLM offline tokenizer for {model} ({GUIDE_INSTALL}; cache the tokenizer)")
