"""Refit the locked chunk-log-queue variant on a Kaggle T4 sweep with LOSO."""
import argparse
import csv
from hashlib import file_digest
from io import StringIO
import json
import math
import re
from pathlib import Path, PurePosixPath
from statistics import median
from zipfile import ZipFile

from twin import f1_nested
from twin.f1_validation import Point, ape, groups, optional_measurement, ttft_verdict
from twinpipe.measurements import excluded

ROOT = Path(__file__).resolve().parents[1]
MODEL = "Qwen/Qwen2.5-0.5B-Instruct"


def read_archive(path):
    points, exclusions, seen = [], [], set()
    with ZipFile(path) as archive:
        names = [name for name in archive.namelist() if not name.endswith("/")]
        if len(names) != len(set(names)):
            raise ValueError("duplicate archive members")
        manifests = [name for name in names if PurePosixPath(name).name == "manifest.json"]
        if len(manifests) != 1:
            raise ValueError("expected a single Kaggle sweep manifest")
        manifest = json.loads(archive.read(manifests[0]))
        if (manifest.get("hardware") not in {"T4", "T4 (Kaggle)"} or manifest.get("model") != MODEL
                or "T4" not in manifest.get("gpu", "") or excluded(manifest)):
            raise ValueError("expected a valid T4 Kaggle sweep of the pinned Qwen model")
        logs = [name for name in names if PurePosixPath(name).name == "vllm.log"]
        found = re.findall(r"Maximum concurrency for (\d+) tokens per request: ([\d.]+)x",
                           archive.read(logs[0]).decode("utf-8", "replace")) if logs else []
        # vLLM V0 (Kaggle T4) logs KV capacity only as max concurrency; loadtest left kv_capacity_seqs empty.
        kv_tokens = int(found[-1][0]) * float(found[-1][1]) if found else None
        manifest["kv_capacity_source"] = "derived from vllm.log" if kv_tokens else "csv"
        for name in sorted(names):
            member = PurePosixPath(name)
            if member.parent != PurePosixPath(manifests[0]).parent or not member.match("points_*.csv"):
                continue
            content = archive.read(name).decode("utf-8-sig")
            for line, row in enumerate(csv.DictReader(StringIO(content)), 2):
                try:
                    point = point_from_row(member.stem.removeprefix("points_"), row, kv_tokens)
                except (ValueError, KeyError, TypeError) as exc:
                    exclusions.append({"file": name, "line": line, "reason": str(exc)})
                    continue
                key = point.shape, point.c
                if key in seen:
                    raise ValueError(f"duplicate shape and concurrency: {key}")
                seen.add(key)
                points.append(point)
    expected = {f"p{prompt}_o{output}" for prompt, output in manifest.get("shapes", [])}
    if len(expected) < 2 or set(groups(points)) != expected:
        raise ValueError("every declared shape needs at least one qualifying point and LOSO needs multiple shapes")
    return tuple(points), exclusions, manifest


def point_from_row(shape, row, kv_tokens=None):
    if (row.get("model") != MODEL or excluded(row)
            or row.get("part", "").strip().lower() == "heldout"
            or row.get("valid", "").strip().lower() != "true"
            or row.get("invalid_reason", "").strip().lower() not in {"", "nan"}
            or row.get("load_mode") != "closed-loop"):
        raise ValueError("invalid or out-of-protocol T4 measurement")
    c, prompt, output = (int(row[key]) for key in ("concurrency", "prompt_len", "max_tokens"))
    cap = float(row["kv_capacity_seqs"]) if row.get("kv_capacity_seqs") else (kv_tokens or 0) / (prompt + output)
    ttft = float(row["ttft_p95_s_client"])
    tput = optional_measurement(row, "out_tok_per_s_server")
    if not tput:
        tput = float(row["out_tok_per_s_client"])
    if shape != f"p{prompt}_o{output}" or not all(
            math.isfinite(value) and value > 0 for value in (c, prompt, output, cap, ttft, tput)):
        raise ValueError("shape mismatch or nonpositive/nonfinite model input")
    return Point(shape, c, prompt, output, cap, ttft, tput,
                 waiting=optional_measurement(row, "waiting_avg"))


def evaluate(path, *, synthetic=False):
    points, exclusions, manifest = read_archive(path)
    lock = json.loads((ROOT / "configs/f1_deployment_lock.json").read_text(encoding="utf-8"))
    trial = lock["selected"]
    if trial["name"] != "chunk-log-queue":
        raise ValueError("locked variant differs from the preregistered T4 trial")
    # The Kaggle notebook sets --max-num-batched-tokens explicitly.
    config = {**lock["fixed_parameters"], "batch_token_limit": 8192}
    rows = f1_nested.inner_predictions(points, lambda train: f1_nested.fit_candidate(train, trial, config))
    predictions = [dict(shape=p.shape, concurrency=p.c, observed=p.ttft, predicted=estimate,
                        ape=ape(p.ttft, estimate)) for p, estimate in rows]
    errors = [row["ape"] for row in predictions]
    return dict(hardware="T4", model=MODEL, input_label="SYNTHETIC" if synthetic else "MEASURED",
                label="MODELED", source_sha256=file_hash(path), repo_commit=manifest.get("repo_commit"),
                variant=trial["name"], batch_token_limit=config["batch_token_limit"],
                median_ape=median(errors), verdict=ttft_verdict(errors), predictions=predictions,
                exclusions=exclusions)


def file_hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def write_reports(out, result):
    out.mkdir(parents=True, exist_ok=True)
    raw, report = out / "t4_validation.json", out / "t4_validation.md"
    if raw.exists() or report.exists():
        raise FileExistsError("choose a fresh output directory or archive earlier reports")
    raw.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    lines = ["# T4 validation", "", f"Hardware: T4. Model: {result['model']}.",
             f"Input TTFT label: {result['input_label']}. Refit predictions and errors: MODELED.",
             "", f"Leave-one-shape-out verdict: **{result['verdict']}**.",
             f"Median TTFT p95 APE: {result['median_ape']:.2%}. [Raw evidence](t4_validation.json)",
             "", "| Shape | Concurrency | Input TTFT p95 (s) | MODELED TTFT p95 (s) | APE |",
             "|---|---:|---:|---:|---:|"]
    for row in result["predictions"]:
        lines.append(f"| {row['shape']} | {row['concurrency']} | {row['observed']:.6g} | "
                     f"{row['predicted']:.6g} | {row['ape']:.2%} |")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "docs/evidence")
    parser.add_argument("--synthetic", action="store_true", help="label a fabricated fixture")
    args = parser.parse_args()
    if args.synthetic and args.out_dir.resolve() == (ROOT / "docs/evidence").resolve():
        parser.error("choose a scratch output directory for synthetic fixtures")
    write_reports(args.out_dir, evaluate(args.archive, synthetic=args.synthetic))


if __name__ == "__main__":
    main()
