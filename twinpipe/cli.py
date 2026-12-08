"""Command line for the twin capacity pipeline.

    twinpipe mock-server                      # stand-in vLLM for testing
    twinpipe sweep     --config configs/sweep_mock.yaml --out runs/demo
    twinpipe import-b200 --points /path/to/points_*.csv --out runs/b200
    twinpipe fit       --run runs/demo
    twinpipe traffic   synth --config configs/traffic_burst_day.yaml --out runs/demo/traffic.jsonl
    twinpipe traffic   import --log gateway.jsonl --name monday --out runs/x/traffic.jsonl
    twinpipe simulate  --run runs/demo --policy configs/policies/burst_cap.yaml
    twinpipe replay    --run runs/demo --policy configs/policies/burst_cap.yaml --base-url ...
    twinpipe validate  --run runs/demo
    twinpipe report    --run runs/demo
    twinpipe demo                              # everything above against the mock server
"""
from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

import httpx
import yaml

from .contracts import Mechanism, ScenarioResult, SweepConfig
from .curves import fit_mechanism, load_points
from .outcomes import SLOs, summarize
from .policy import baseline_policy, load_policy
from .report import plot_curves, plot_scenarios, write_report
from .simulator import simulate
from .traffic import import_log, load_traffic, save_traffic, synthesize_file
from .validate import Validation, compare

ROOT = Path(__file__).resolve().parent.parent


def _log(msg: str) -> None:
    print(msg, flush=True)


def _policy(path: Optional[str]):
    return baseline_policy() if path in (None, "baseline") else load_policy(Path(path))


def _slug(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name)


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def cmd_mock_server(a: argparse.Namespace) -> None:
    from .mock_server import run

    _log(f"mock vLLM on http://{a.host}:{a.port}  (max_num_seqs={a.max_num_seqs})")
    run(host=a.host, port=a.port, max_num_seqs=a.max_num_seqs, kv_capacity_tokens=a.kv_capacity_tokens)


def cmd_sweep(a: argparse.Namespace) -> None:
    from .sweep import run_sweep

    cfg = SweepConfig.model_validate(yaml.safe_load(Path(a.config).read_text()))
    if a.base_url:
        cfg.base_url = a.base_url
    _log(f"sweep -> {cfg.base_url}  shapes={[s.name for s in cfg.shapes]}  levels={cfg.concurrency_levels}")
    asyncio.run(run_sweep(cfg, Path(a.out), log=_log))
    _log(f"wrote {a.out}/sweep_points.csv")


def cmd_import_b200(a: argparse.Namespace) -> None:
    from .b200_import import import_points

    try:
        count, skipped = import_points([Path(p) for p in a.points], Path(a.out))
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    _log(f"imported {count} B200 points into {a.out}/sweep_points.csv (skipped {skipped} rows)")


def cmd_burstgpt_summary(a: argparse.Namespace) -> None:
    from .burstgpt import hourly_rates, load

    try:
        config = yaml.safe_load(a.config.read_text(encoding="utf-8"))
        rows, counts = load(a.data, config)
    except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
        raise SystemExit(str(exc)) from exc

    for name, count in counts.items():
        _log(f"{name}: {count.rows:,} rows, {count.load_rows:,} eligible, "
             f"{count.failures:,} failures, {count.over_context:,} over context, "
             f"{count.excluded:,} unique exclusions")
    groups = {}
    for row in rows:
        groups[row.group] = groups.get(row.group, 0) + 1
    _log("Fit group shares (eligible requests)")
    for group, count in sorted(groups.items()):
        _log(f"  {group}: {count:,} ({count / len(rows):.2%})")
    mean, p95, maximum = hourly_rates(rows, config["fit"])
    _log(f"Fit requests/hour: mean={mean:.2f}, p95={p95:,}, max={maximum:,}")


def cmd_fit(a: argparse.Namespace) -> None:
    run = Path(a.run)
    points = load_points(run / "sweep_points.csv")
    labels = {}
    cfg_path = run / "sweep_config.json"
    if cfg_path.exists():
        labels = json.loads(cfg_path.read_text()).get("labels", {})
    mech = fit_mechanism(points, labels)
    (run / "mechanism.json").write_text(mech.model_dump_json(indent=2))
    _log(f"mechanism {mech.mechanism_id}: held-out error {mech.fit_error_mape:.1%}")
    for s in mech.shapes:
        _log(f"  {s.shape}: knee at {s.knee_concurrency} in flight, measured up to {s.max_measured_concurrency}")


def cmd_traffic(a: argparse.Namespace) -> None:
    if a.action == "synth":
        meta, reqs = synthesize_file(Path(a.config))
    else:
        tenant_map = yaml.safe_load(Path(a.tenant_map).read_text()) if a.tenant_map else None
        meta, reqs = import_log(Path(a.log), a.name, tenant_map=tenant_map)
    save_traffic(Path(a.out), meta, reqs)
    by: dict[str, int] = {}
    for r in reqs:
        by[f"{r.tenant}/{r.workload}"] = by.get(f"{r.tenant}/{r.workload}", 0) + 1
    _log(f"traffic '{meta.name}': {len(reqs)} requests over {meta.duration_s:.0f}s  {by}")


def cmd_simulate(a: argparse.Namespace) -> None:
    run = Path(a.run)
    mech = Mechanism.model_validate_json((run / "mechanism.json").read_text())
    meta, reqs = load_traffic(Path(a.traffic) if a.traffic else run / "traffic.jsonl")
    slos = SLOs.load(Path(a.slos) if a.slos else None)
    out_dir = run / "predicted"
    out_dir.mkdir(exist_ok=True)
    for pol_path in a.policy:
        pol = _policy(pol_path)
        t0 = time.perf_counter()
        res = simulate(mech, meta, reqs, pol, slos, runs=a.runs, seed=a.seed, dt=a.dt,
                       mix=getattr(a, "mix", "inflight"))
        (out_dir / f"{_slug(pol.name)}.json").write_text(res.model_dump_json(indent=2))
        _log(f"predicted '{pol.name}' in {time.perf_counter() - t0:.1f}s ({a.runs} runs)")
        for g in res.groups:
            _log(f"  {g.group:<22} TTFT p95={g.ttft_p95_s:7.2f}s  wait p95={g.gateway_wait_p95_s:7.2f}s  "
                 f"done at {g.finish_t_s:7.1f}s  SLO breach={g.slo_breach_minutes}")
        for n in res.notes:
            _log(f"  note: {n}")


def cmd_replay(a: argparse.Namespace) -> None:
    from .replay import replay

    run = Path(a.run)
    meta, reqs = load_traffic(Path(a.traffic) if a.traffic else run / "traffic.jsonl")
    slos = SLOs.load(Path(a.slos) if a.slos else None)
    out_dir = run / "measured"
    out_dir.mkdir(exist_ok=True)
    for pol_path in a.policy:
        pol = _policy(pol_path)
        _log(f"replaying '{meta.name}' under '{pol.name}' against {a.base_url} (real time)")
        outcomes = asyncio.run(replay(a.base_url, meta, reqs, pol, model=a.model, log=_log))
        groups = summarize(outcomes, slos)
        res = ScenarioResult(kind="measured", policy=pol.name, traffic=meta.name, groups=groups)
        (out_dir / f"{_slug(pol.name)}.json").write_text(res.model_dump_json(indent=2))
        with (out_dir / f"{_slug(pol.name)}_requests.jsonl").open("w") as f:
            for o in outcomes:
                f.write(o.model_dump_json() + "\n")
        for g in groups:
            _log(f"  {g.group:<22} TTFT p95={g.ttft_p95_s:7.2f}s  wait p95={g.gateway_wait_p95_s:7.2f}s  "
                 f"done at {g.finish_t_s:7.1f}s  ok={g.ok_rate:.0%}")


def _load_results(folder: Path) -> list[ScenarioResult]:
    if not folder.exists():
        return []
    return [ScenarioResult.model_validate_json(p.read_text()) for p in sorted(folder.glob("*.json"))]


def cmd_validate(a: argparse.Namespace) -> list[Validation]:
    run = Path(a.run)
    preds = {r.policy: r for r in _load_results(run / "predicted")}
    meas = {r.policy: r for r in _load_results(run / "measured")}
    vals = []
    for name in sorted(set(preds) & set(meas)):
        v = compare(preds[name], meas[name])
        vals.append(v)
        (run / f"validation_{_slug(name)}.json").write_text(v.model_dump_json(indent=2))
        msg = []
        if v.ttft_p95_mape is not None:
            msg.append(f"TTFT p95 error {v.ttft_p95_mape:.0%}")
        if v.finish_mape is not None:
            msg.append(f"completion error {v.finish_mape:.0%}")
        if v.band_hit_rate is not None:
            msg.append(f"inside band {v.band_hit_rate:.0%}")
        _log(f"  '{name}': " + ", ".join(msg))
    if not vals:
        _log("nothing to validate: need predicted/ and measured/ results for the same policy")
    return vals


def cmd_report(a: argparse.Namespace) -> None:
    run = Path(a.run)
    mech = Mechanism.model_validate_json((run / "mechanism.json").read_text())
    points = load_points(run / "sweep_points.csv")
    preds = _load_results(run / "predicted")
    meas = _load_results(run / "measured")
    vals = [Validation.model_validate_json(p.read_text()) for p in sorted(run.glob("validation_*.json"))]
    imgs = [plot_curves(mech, points, run / "curves.png").name]
    if preds:
        imgs.append(plot_scenarios(preds, "ttft_p95_s", run / "scenario_ttft.png", meas,
                                   "Time to first token, p95 (s), per group and policy").name)
        imgs.append(plot_scenarios(preds, "finish_t_s", run / "scenario_finish.png", meas,
                                   "When each group's last request finishes (s)").name)
    path = write_report(run / "report.md", mech, preds, meas, vals, imgs)
    _log(f"report: {path}")


def cmd_demo(a: argparse.Namespace) -> None:
    """Full pipeline against the mock server: sweep, fit, traffic, simulate, replay, validate, report."""
    run = Path(a.out)
    run.mkdir(parents=True, exist_ok=True)
    cfg = ROOT / "configs"
    url = f"http://127.0.0.1:{a.port}"
    server = subprocess.Popen([sys.executable, "-m", "twinpipe", "mock-server", "--port", str(a.port)],
                              cwd=ROOT)
    try:
        for _ in range(100):
            try:
                if httpx.get(f"{url}/health", timeout=1).status_code == 200:
                    break
            except Exception:
                time.sleep(0.2)
        else:
            raise SystemExit("mock server did not start")
        ns = argparse.Namespace
        policies = ["baseline", str(cfg / "policies" / "burst_cap.yaml")]
        sim_policies = policies + [str(cfg / "policies" / "priority_only.yaml")]
        slos = str(cfg / "slos.yaml")
        _log("\n== 1. load sweep ==")
        cmd_sweep(ns(config=str(cfg / "sweep_mock.yaml"), out=str(run), base_url=url))
        _log("\n== 2. fit curves ==")
        cmd_fit(ns(run=str(run)))
        _log("\n== 3. traffic ==")
        cmd_traffic(ns(action="synth", config=str(cfg / "traffic_burst_day.yaml"), out=str(run / "traffic.jsonl")))
        _log("\n== 4. simulate (predict) ==")
        cmd_simulate(ns(run=str(run), traffic=None, policy=sim_policies, slos=slos, runs=a.runs, seed=0, dt=0.01,
                        mix="inflight"))
        if not a.skip_replay:
            _log("\n== 5. replay (measure) ==")
            cmd_replay(ns(run=str(run), traffic=None, policy=policies, slos=slos, base_url=url,
                          model=None))
            _log("\n== 6. validate ==")
            cmd_validate(ns(run=str(run)))
        _log("\n== 7. report ==")
        cmd_report(ns(run=str(run)))
    finally:
        server.terminate()
        server.wait(timeout=10)


# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="twinpipe", description="Causal Twin capacity pipeline")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("mock-server", help="run a stand-in vLLM server")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--max-num-seqs", type=int, default=32)
    s.add_argument("--kv-capacity-tokens", type=int, default=40_000)
    s.set_defaults(fn=cmd_mock_server)

    s = sub.add_parser("sweep", help="measure response curves")
    s.add_argument("--config", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--base-url")
    s.set_defaults(fn=cmd_sweep)

    s = sub.add_parser("import-b200", help="convert B200 CSVs to pipeline sweep points")
    s.add_argument("--points", nargs="+", required=True)
    s.add_argument("--out", required=True)
    s.set_defaults(fn=cmd_import_b200)

    s = sub.add_parser("burstgpt-summary", help="verify BurstGPT and summarize its fit workload")
    s.add_argument("--data", type=Path, required=True)
    s.add_argument("--config", type=Path, default=ROOT / "configs/burstgpt_split.yaml")
    s.set_defaults(fn=cmd_burstgpt_summary)

    s = sub.add_parser("fit", help="fit curves from a sweep")
    s.add_argument("--run", required=True)
    s.set_defaults(fn=cmd_fit)

    s = sub.add_parser("traffic", help="create traffic")
    s.add_argument("action", choices=["synth", "import"])
    s.add_argument("--config", help="synthetic traffic YAML")
    s.add_argument("--log", help="gateway access log (JSON Lines)")
    s.add_argument("--name", default="imported")
    s.add_argument("--tenant-map", help="YAML mapping api key/user -> department")
    s.add_argument("--out", required=True)
    s.set_defaults(fn=cmd_traffic)

    for name, fn, helptext in (("simulate", cmd_simulate, "predict policy effects"),
                               ("replay", cmd_replay, "measure policy effects on a live server")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("--run", required=True)
        s.add_argument("--traffic")
        s.add_argument("--policy", action="append", default=None,
                       help="policy YAML or 'baseline'; repeat for several")
        s.add_argument("--slos")
        if name == "simulate":
            s.add_argument("--runs", type=int, default=20)
            s.add_argument("--seed", type=int, default=0)
            s.add_argument("--dt", type=float, default=0.01)
            s.add_argument("--mix", choices=["inflight", "own"], default="inflight",
                           help="read curves at the batch's mean prompt length (default) or each request's own")
        else:
            s.add_argument("--base-url", required=True)
            s.add_argument("--model")
        s.set_defaults(fn=fn)

    s = sub.add_parser("validate", help="compare predicted vs measured")
    s.add_argument("--run", required=True)
    s.set_defaults(fn=cmd_validate)

    s = sub.add_parser("report", help="write report.md and charts")
    s.add_argument("--run", required=True)
    s.set_defaults(fn=cmd_report)

    s = sub.add_parser("demo", help="whole pipeline against the mock server")
    s.add_argument("--out", default="runs/demo")
    s.add_argument("--port", type=int, default=8077)
    s.add_argument("--runs", type=int, default=20)
    s.add_argument("--skip-replay", action="store_true")
    s.set_defaults(fn=cmd_demo)
    return p


def main(argv: Optional[list[str]] = None) -> None:
    args = build_parser().parse_args(argv)
    if getattr(args, "policy", "unset") is None:
        args.policy = ["baseline"]
    args.fn(args)


if __name__ == "__main__":
    main()
