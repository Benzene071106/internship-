"""Run the offline report, F1 fit and validation, F2 preflight, and F3 attribution."""
from argparse import ArgumentParser
from collections import Counter
import json
from math import isfinite
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import run_report
from twinloop.audit import SQLiteAuditStore
from twinloop.f2_preflight import Prediction, evaluate
from twinloop.f3_blame import explain_replay
from twinloop.mechanism import Mechanism as ServingMechanism
from twinpipe import cli
from twinpipe.b200_import import import_points
from twinpipe.contracts import Mechanism, ScenarioResult
from twinpipe.curves import MechanismModel
from twinpipe.measurements import excluded_path
from twinpipe.outcomes import SLOs, group_key
from twinpipe.traffic import load_traffic, meta_path


TERMINAL = {"completed", "failed", "skipped"}
SLOS = ROOT / "configs/slos.yaml"


def required(root, relative, step):
    path = run_report.archive_path(root, relative)
    if path is None or not path.is_file():
        raise ValueError(f"{step}: missing or unsafe input {relative} under {root}")
    return path


def queue_inputs(root, rehearsal):
    manifest_path = required(root, "queue_manifest.json", "Queue report")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    settings = manifest.get("settings", {})
    if not rehearsal and settings.get("dry_run") is True:
        raise ValueError("Queue report: dry, functional, or invalid input requires --rehearsal")
    if type(settings.get("dry_run")) is not bool:
        raise ValueError("Queue report: queue_manifest.json lacks boolean settings.dry_run")
    jobs = manifest.get("jobs", {})
    if (not jobs or not isinstance(manifest.get("server_attempts"), list)
            or set(manifest.get("job_order", [])) != set(jobs) or manifest.get("current") != {}
            or any(entry.get("status") not in TERMINAL for entry in jobs.values())):
        raise ValueError("Queue report: queue_manifest.json does not describe a finished queue")
    required(root, "STATUS.md", "Queue report")
    sweep = jobs.get("sweep", {})
    if sweep.get("status") != "completed" or not sweep.get("steps"):
        raise ValueError("F1 import: queue_manifest.json needs a completed sweep job with point CSVs")
    steps = sweep["steps"]
    if any(step.get("status") != "completed" or not isinstance(step.get("result"), str) for step in steps.values()):
        raise ValueError("F1 import: queue_manifest.json has an incomplete sweep step")
    summary = run_report.archive_path(root, sweep.get("summary"))
    if sweep.get("summary") and summary is None:
        raise ValueError("F1 import: unsafe sweep summary path in queue_manifest.json")
    summaries = sorted(summary.glob("points_*.csv")) if summary else []
    if summaries:
        paths = [required(root, str(path.relative_to(root)), "F1 import") for path in summaries]
    else:
        paths = [required(root, f"{step['result']}/point.csv", "F1 import") for step in steps.values()]
    if not rehearsal and any(excluded_path(path) for path in paths):
        raise ValueError("F1 import: an invalid sweep point path requires --rehearsal")
    return manifest, paths


def downstream_inputs(root, rehearsal):
    serving_path = required(root, "serving.json", "F2 preflight")
    change_path = required(root, "preflight_change.json", "F2 preflight")
    try:
        serving = ServingMechanism.from_config(json.loads(serving_path.read_text(encoding="utf-8")))
    except (ValueError, TypeError) as exc:
        raise ValueError(f"F2 preflight: invalid serving.json: {exc}") from exc
    change = json.loads(change_path.read_text(encoding="utf-8"))
    shape = change.get("shape", [])
    if (not isinstance(shape, list) or len(shape) != 2
            or any(type(n) is not int or n <= 0 for n in (*shape, change.get("concurrency")))
            or change.get("group") not in SLOs.load(SLOS).targets or "serving" not in change):
        raise ValueError("F2 preflight: preflight_change.json needs shape, concurrency, group, and serving")
    traffic = required(root, "traffic.jsonl", "Validation and F3 attribution")
    traffic_meta = required(root, meta_path(traffic).name, "Validation and F3 attribution")
    measured_path = required(root, "measured/baseline.json", "Validation")
    if not rehearsal and any(excluded_path(p) for p in (serving_path, change_path, traffic, traffic_meta, measured_path)):
        raise ValueError("Validation or preflight: invalid input path requires --rehearsal")
    meta, requests = load_traffic(traffic)
    if (not requests or meta.n_requests != len(requests) or not isfinite(meta.duration_s)
            or meta.duration_s <= 0 or len({row.req_id for row in requests}) != len(requests)
            or any(not isfinite(row.ts) or not 0 <= row.ts <= meta.duration_s for row in requests)):
        raise ValueError("Validation and F3 attribution: traffic.jsonl and its metadata describe different or invalid cohorts")
    if meta.source == "synthetic" and not rehearsal:
        raise ValueError("Validation and F3 attribution: synthetic traffic.jsonl requires --rehearsal")
    measured = ScenarioResult.model_validate_json(measured_path.read_text(encoding="utf-8"))
    groups = Counter(group_key(row.tenant, row.workload) for row in requests)
    if (measured.kind != "measured" or measured.policy != "baseline" or measured.traffic != meta.name
            or len(measured.groups) != len(groups)
            or {row.group: row.n for row in measured.groups} != groups
            or any(not isfinite(row.ttft_p95_s) for row in measured.groups)):
        raise ValueError("Validation: measured/baseline.json must contain finite TTFT for the same traffic and groups")
    return serving, change, traffic, meta, requests, measured_path


def invoke(step, *args):
    try:
        cli.main(list(map(str, args)))
    except (SystemExit, OSError, ValueError) as exc:
        raise ValueError(f"{step}: {exc}") from exc


def fitted_predictor(mechanism):
    def predict(shape, concurrency):
        for curves in mechanism.shapes:
            if (curves.prompt_tokens, curves.max_tokens) == shape:
                fit = curves.curves["ttft_p95_s"]
                if min(fit.concurrency) <= concurrency <= max(fit.concurrency):
                    single_shape = mechanism.model_copy(update={"shapes": [curves]})
                    ttft = MechanismModel(single_shape).predict("ttft_p95_s", concurrency, shape[0]).value
                    # The fitter supplies neither a reviewed upper bound nor a throughput curve.
                    return Prediction(in_distribution=True, ttft_p95_s=ttft)
        return Prediction(False)
    return predict


def save_json(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def run(run_dir, out, *, rehearsal=False):
    if not rehearsal and excluded_path(run_dir):
        raise ValueError("Queue report: functional or invalid input requires --rehearsal")
    root, out = run_dir.resolve(), out.resolve()
    if out.exists() or out.is_relative_to(root):
        raise ValueError("--out must be a new directory outside the input run")
    manifest, points = queue_inputs(root, rehearsal)
    serving, change, traffic, meta, requests, measured = downstream_inputs(root, rehearsal)
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".post-run-", dir=out.parent) as work:
        work = Path(work)
        artifacts, fit = work / "artifacts", work / "artifacts/f1"
        try:
            run_report.build(root, artifacts / "queue", rehearsal=rehearsal)
        except (OSError, ValueError) as exc:
            raise ValueError(f"Queue report: {exc}") from exc
        if rehearsal:
            try:
                import_points(points, fit, rehearsal=True)
            except (OSError, ValueError) as exc:
                raise ValueError(f"F1 import: {exc}") from exc
        else:
            invoke("F1 import", "import-b200", "--out", fit, "--points", *points)
        invoke("F1 fit (sweep_points.csv)", "fit", "--run", fit)
        mechanism = Mechanism.model_validate_json((fit / "mechanism.json").read_text(encoding="utf-8"))
        if "no held-out error available; using 15% as a cautious default" in mechanism.notes:
            raise ValueError("F1 fit: sweep_points.csv needs at least four usable levels for a measured fit error")
        if json.loads(serving.canonical_config)["model"] != mechanism.labels.get("model"):
            raise ValueError("F2 preflight: serving.json model differs from the imported sweep")

        (fit / "measured").mkdir()
        shutil.copyfile(measured, fit / "measured/baseline.json")
        invoke("Validation prediction (traffic.jsonl)", "simulate", "--run", fit, "--traffic", traffic, "--slos", SLOS)
        invoke("Validation (baseline predicted and measured)", "validate", "--run", fit)
        if not (fit / "validation_baseline.json").is_file():
            raise ValueError("Validation: no matched predicted and measured baseline results")

        audit = SQLiteAuditStore(artifacts / "f2-audit.sqlite")
        result = evaluate(change, mechanism=serving, slo_path=SLOS,
                          gate_path=ROOT / "configs/f1_gate_state.json",
                          lock_path=ROOT / "configs/f1_deployment_lock.json", audit=audit,
                          model_loader=lambda _lock: fitted_predictor(mechanism))
        save_json(artifacts / "f2.json", {**result, "fit_mechanism_id": mechanism.mechanism_id,
                                        "prediction_source": "fitted queue TTFT curve",
                                        "throughput_source": None})
        try:
            attribution = explain_replay(mechanism, meta, requests, SLOs.load(SLOS))
        except (OSError, ValueError, RuntimeError) as exc:
            raise ValueError(f"F3 attribution (traffic.jsonl): {exc}") from exc
        save_json(artifacts / "f3.json", attribution)
        save_json(artifacts / "provenance.json", {
            "input": str(root), "queue_commit": manifest["settings"].get("commit"),
            "sweep_points": [p.relative_to(root).as_posix() for p in points],
            "traffic": traffic.relative_to(root).as_posix(), "fit_mechanism_id": mechanism.mechanism_id,
            **({"mode": "functional", "measurements_valid": False, "rehearsal": True} if rehearsal else {}),
        })

        if rehearsal:
            for path in sorted(artifacts.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                if not path.name.startswith("REHEARSAL-"):
                    path.rename(path.with_name("REHEARSAL-" + path.name))
            out.mkdir()
            artifacts.rename(out / "functional-REHEARSAL")
            return out / "functional-REHEARSAL"
        if out.exists():
            raise FileExistsError(out)
        artifacts.rename(out)
    return out


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--rehearsal", action="store_true")
    args = parser.parse_args()
    try:
        result = run(args.run_dir, args.out, rehearsal=args.rehearsal)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"post-run: {exc}\n")
    print(f"{'REHEARSAL ' if args.rehearsal else ''}Artifacts: {result}")


if __name__ == "__main__":
    main()
