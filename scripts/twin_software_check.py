"""Do policy simulation, shadow mode, drift detection and refit work on what a real B200 did? See docs/twin_lifecycle.md.

    python scripts/twin_software_check.py

Data: the 18 December fairness logs. Three floods from CSE in three launches, each with no policy and with CSE capped at
16 requests in flight, three repeats of each. Not an independent test: the server model's step constants were read from
these same logs. The policy rules, the drift thresholds and the refit were not.
"""
import json
from pathlib import Path
from statistics import median
import sys
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from enginesim import quantile
from scripts.f3_cases import SERVER
from twinloop.audit import SQLiteAuditStore
from twinloop.drift import assess, load_drift_config
from twinloop.mechanism import Mechanism
from twinloop.models import Models, faster_or_slower, refit
from twinloop.policy_sim import Policy, dispatch
from twinloop.shadow import Served, shadow

LAUNCHES = ROOT / "docs/evidence/dgx_fairness_distinct/raw"
POLICIES = [Policy("no policy")] * 3 + [Policy("cap 16", {"CSE": 16})] * 3
WINDOW = {"window_s": 10.0, "min_requests": 16}  # a burst lasts 2 s, and the cap leaves 16 requests of CSE
WRONG = (0.6, 1.5)  # models made too fast and too slow on purpose
PROMPT, OUTPUT = 287, 128  # of every CSE request; the log has no token counts for a rejected one


def trials(text):
    """The log's six bursts, told apart by the pause between them."""
    rows, out = sorted(map(json.loads, text.splitlines()), key=lambda r: r["ts_start"]), []
    for before, row in zip([None, *rows], rows):
        if before is None or row["ts_start"] - before["ts_start"] > 2.5:
            out.append([])
        out[-1].append(row)
    if len(out) != 6:
        raise ValueError(f"expected 6 trials, found {len(out)}")
    return out


def outcome(requests):
    """`requests`: (team, TTFT or None if rejected). Seconds for AIML and the share of CSE that was served."""
    cse = [ttft is not None for team, ttft in requests if team == "CSE"]
    return quantile([ttft for team, ttft in requests if team == "AIML" and ttft is not None], 0.95), sum(cse) / len(cse)


def logs():
    """(launch, flood, text) of every log."""
    for path in sorted(LAUNCHES.glob("*.zip")):
        with ZipFile(path) as archive:
            for name in sorted(n for n in archive.namelist() if n.endswith("/gateway.jsonl")):
                yield path.stem[-6:], int(name.split("/")[-2].removeprefix("flood")), archive.read(name).decode()


def lifecycle():
    """What shadow mode says about the right model and two wrong ones, and what a refit makes of the wrong ones."""
    rows = sorted((Served(r["group"], r["ts_start"], r["prompt_tokens"], r["output_tokens"], r["ttft_s"], r["ts_start"] + r["e2e_s"])
                   for _, _, text in logs() for r in map(json.loads, text.splitlines()) if r["status"] == "ok"), key=lambda r: r.arrival)
    config, serving = load_drift_config(), json.loads((ROOT / "configs/serving_b200.json").read_text(encoding="utf-8"))
    out = {"right": assess(shadow(rows, SERVER, **WINDOW), config)}
    for scale in WRONG:
        with tempfile.TemporaryDirectory() as folder:
            models = Models(SQLiteAuditStore(Path(folder) / "audit.sqlite"), Mechanism.from_config(serving))
            models.activate(models.register(faster_or_slower(SERVER, scale), "check", [Path(__file__)]), "check")
            fit = refit(models, rows, config, "check", **WINDOW)
        out[scale] = {**assess(shadow(rows, faster_or_slower(SERVER, scale), **WINDOW), config), "refit": fit}
    return out


def check():
    table = []
    for launch, flood, text in logs():
        for policy, trial in zip(POLICIES, trials(text)):
            measured = outcome([(r["group"], r["ttft_s"] if r["status"] == "ok" else None) for r in trial])
            done = dispatch([(r["ts_start"], r["prompt_tokens"] or PROMPT, r["output_tokens"] or OUTPUT, r["group"])
                             for r in trial], policy, SERVER)
            modeled = outcome([(row[3], r.first_token - row[0] if r else None) for row, r in done])
            table.append({"launch": launch, "flood": flood,
                          "policy": policy.name, "measured_ttft_s": measured[0], "modeled_ttft_s": modeled[0],
                          "measured_served": measured[1], "modeled_served": modeled[1]})
    return table


def main():
    policies()
    print("\n| Model | Shadow verdict | Median error | Inside its range | Refit found steps | Error on later windows | May be used |\n|---|---|---:|---:|---|---|---|")
    for name, found in lifecycle().items():
        fit = found.get("refit")
        print(f"| {'as reviewed' if name == 'right' else f'steps made {name} times as long'} | {found['state']} | {found['median_ape']:.1%} | {found['coverage']:.0%} | "
              + (f"{fit['scale']:.2f} times as long (right: {1 / name:.2f}) | {fit['old']['median_ape']:.1%} to {fit['new']['median_ape']:.1%} | "
                 f"{'yes, after activation' if fit['better'] else 'no'} |" if fit else "- | - | - |"))


def policies():
    table = check()
    print("| Flood | Policy | AIML TTFT p95, B200 | modeled | CSE served, B200 | modeled |\n|---:|---|---:|---:|---:|---:|")
    better = 0
    for flood in sorted({r["flood"] for r in table}):
        for policy in ("no policy", "cap 16"):
            rows = [r for r in table if r["flood"] == flood and r["policy"] == policy]
            m = {key: median(r[key] for r in rows) for key in rows[0] if key[:7] in ("measure", "modeled")}
            print(f"| {flood} | {policy} | {m['measured_ttft_s']:.2f} s | {m['modeled_ttft_s']:.2f} s | "
                  f"{m['measured_served']:.1%} | {m['modeled_served']:.1%} |")
    pairs = {}
    for r in table:
        pairs.setdefault((r["launch"], r["flood"]), {}).setdefault(r["policy"], []).append(r)
    for both in pairs.values():
        said, was = ({p: median(r[key] for r in rows) for p, rows in both.items()} for key in ("modeled_ttft_s", "measured_ttft_s"))
        better += (said["cap 16"] < said["no policy"]) == (was["cap 16"] < was["no policy"])
    errors = {p: median(abs(r["modeled_ttft_s"] / r["measured_ttft_s"] - 1) for r in table if r["policy"] == p) for p in ("no policy", "cap 16")}
    worst = max(abs(r["modeled_served"] - r["measured_served"]) for r in table)
    print(f"\nSame policy better for AIML as on the B200: {better} of {len(pairs)}. Median TTFT p95 error: "
          f"{errors['no policy']:.1%} without a policy, {errors['cap 16']:.1%} with the cap. "
          f"Largest error in CSE's served share: {worst * 100:.1f} points.")


if __name__ == "__main__":
    main()
