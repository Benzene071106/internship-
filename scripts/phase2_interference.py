"""J1 group 2: prefill/decode interference. A decode-heavy victim runs beside a prefill-heavy aggressor.

Measurement only. Preregistered in docs/evidence/phase2_prereg.md: no model is fitted or scored here.
"""
import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep
from urllib.request import urlopen

VICTIM = (128, 512, 32)  # prompt tokens, output tokens, concurrency
AGGRESSOR = (2048, 16)
LEVELS = (0, 4, 16, 64)  # aggressor concurrency
WARMUP, DURATION = 30, 240
FIELDS = ("ttft_p95_s_client", "itl_p95_s_client", "ttft_samples_client", "itl_samples_client",
          "prefix_cache_hit_peak_pct", "valid")


def command(args, prompt, output, level, seed, out):
    return [sys.executable, "-m", "b200.loadtest", "--base", args.base, "--model", args.model,
            "--prompt-len", str(prompt), "--max-tokens", str(output), "--levels", str(level), "--seed", str(seed),
            "--cache-salt", f"j1-{out.parent.name}-{seed}", "--duration", str(DURATION), "--warmup", str(WARMUP),
            "--vllm-pid", str(args.pid), "--vllm-log", args.log, "--out", str(out), "--stream"]


def read_row(path):
    with path.open(encoding="utf-8", newline="") as handle:
        row, = csv.DictReader(handle)
    return {k: row.get(k) for k in FIELDS}


def idle(base, limit=300):
    end = monotonic() + limit
    while monotonic() < end:
        try:
            text = urlopen(base + "/metrics", timeout=5).read().decode()
        except OSError:
            sleep(1)
            continue
        values = [float(line.rsplit(" ", 1)[1]) for line in text.splitlines()
                  if line.startswith(("vllm:num_requests_running", "vllm:num_requests_waiting"))]
        if values and not any(values):
            return True
        sleep(1)
    return False


def run_level(args, level):
    folder = args.out / f"a{level}"
    folder.mkdir(parents=True)
    victim = command(args, *VICTIM[:2], VICTIM[2], 47, folder / "victim.csv")
    procs = [subprocess.Popen(victim, stdout=(folder / "victim.log").open("wb"), stderr=subprocess.STDOUT)]
    if level:
        aggressor = command(args, *AGGRESSOR, level, 48, folder / "aggressor.csv")
        procs.append(subprocess.Popen(aggressor, stdout=(folder / "aggressor.log").open("wb"), stderr=subprocess.STDOUT))
    codes = [p.wait() for p in procs]
    row = {"aggressor_concurrency": level, "exit_codes": codes}
    if (folder / "victim.csv").is_file():
        row["victim"] = read_row(folder / "victim.csv")
    if level and (folder / "aggressor.csv").is_file():
        row["aggressor"] = read_row(folder / "aggressor.csv")
    row["drained_after"] = idle(args.base)
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True)
    rows = []
    for level in LEVELS:
        if not idle(args.base):
            raise SystemExit("server did not drain before the next level")
        rows.append(run_level(args, level))
        (args.out / "interference.json").write_text(json.dumps(
            {"victim": {"prompt": VICTIM[0], "output": VICTIM[1], "concurrency": VICTIM[2]},
             "aggressor": {"prompt": AGGRESSOR[0], "output": AGGRESSOR[1]}, "levels": rows}, indent=2) + "\n")


if __name__ == "__main__":
    main()
