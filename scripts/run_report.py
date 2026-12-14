"""Build a report from one copied queue run, without contacting the DGX."""
from argparse import ArgumentParser
from collections import defaultdict
from functools import partial
import csv
import json
from math import isfinite
from pathlib import Path
import re
from statistics import median

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure


CROSS = {"ttft_p95_ms": "TTFT p95 (ms)", "throughput_req_per_s": "Throughput (req/s)"}
REPEAT = {"ttft_p95_s_client": "Client TTFT p95 (s)", "out_tok_per_s_client": "Output throughput (tok/s)"}


def excluded(record):
    return (record.get("mode") == "functional"
            or str(record.get("measurements_valid")).lower() == "false")


def read_json(path, *, rehearsal=False):
    record = json.loads(path.read_text(encoding="utf-8"))
    if not rehearsal and isinstance(record, dict) and (excluded(record) or excluded(record.get("settings", {}))):
        raise ValueError(f"Functional or invalid measurements cannot be reported: {path}")
    return record


def num(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if isfinite(result) and result >= 0 else None


def fmt(value, multiplier=1):
    v = num(value)
    return "not available" if v is None else f"{v * multiplier:.4g}"


def table(title, headers, rows, sources):
    lines = [f"## {title}", ""]
    if rows:
        lines.extend(["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"])
        for row in rows:
            lines.append("| " + " | ".join(str(item).replace("|", r"\|").replace("\n", " ") for item in row) + " |")
    else:
        lines.append("not available")
    lines.extend(["", "Source files " + (", ".join(f"`{p}`" for p in sorted(set(sources))) or "not available"), ""])
    return lines


def status_rows(path):
    for line in path.read_text(encoding="utf-8").splitlines():
        if not (line.startswith("|") and line.endswith("|")):
            continue
        cells = [cell.strip().replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", line[1:-1])]
        if len(cells) == 4 and cells[2].isdecimal():
            job, state, steps, reason = cells
            yield job, state, steps, f'"{reason}"' if reason else ""


def archive_path(root, relative):
    if not isinstance(relative, str):
        return None
    candidate = (root / relative).resolve()
    return candidate if candidate.is_relative_to(root) else None


def summaries(root, manifest, job, filename):
    entry = manifest.get("jobs", {}).get(job, {})
    preferred = archive_path(root, entry.get("summary"))
    if preferred and (preferred / filename).is_file():
        return [preferred / filename]
    return sorted((root / job).glob(f"report-*/{filename}"))


def attempt_dirs(root, manifest, job):
    steps = manifest.get("jobs", {}).get(job, {}).get("steps")
    if steps is not None:
        return [p for entry in steps.values() if entry.get("status") == "completed"
                if (p := archive_path(root, entry.get("result"))) is not None and p.is_dir()]
    return sorted(path for path in (root / job).glob("*/attempt-*") if path.is_dir())


def caveats(root, manifest, log):
    commit = manifest.get("settings", {}).get("commit") or manifest.get("git_commit")
    lines = ["## Run caveats", "", f"Recorded commit `{commit}` (queue_manifest.json)." if commit
             else "Recorded commit not available.", ""]
    if not log.is_file():
        return lines + [f"DGX_LOG evidence not available (`{log}`).", ""]
    day = re.search(r"\d{4}-\d{2}-\d{2}", root.name)
    dry = manifest.get("settings", {}).get("dry_run", "-dry-run" in root.name)
    matches = []
    for line in log.read_text(encoding="utf-8").splitlines():
        exact = re.search(rf"(?<![\w-]){re.escape(root.name)}(?![\w-])", line)
        mode = line.lower().replace("-", " ")
        same_start = (day and day.group() in line and commit and commit[:7] in line
                      and ("dry run" in mode if dry else "real run" in mode))
        if (exact or same_start) and any(term in mode for term in ("strict", "pending", "shared", "gate", "force")):
            matches.append(line.rstrip())
    lines.extend([*(f"> {line}" for line in matches), ""] if matches else ["Run-specific DGX_LOG caveats not available.", ""])
    return lines + [f"Source file `{log}`", ""]


def crosscheck(root, manifest, read=read_json):
    rows = []
    for path in summaries(root, manifest, "crosscheck", "comparison_summary.json"):
        for row in read(path).get("rows", []):
            for key, label in CROSS.items():
                data = row.get(key)
                if isinstance(data, dict):
                    rows.append({"level": row.get("concurrency"), "metric": label, "ours": num(data.get("ours")),
                                 "native": num(data.get("vllm_bench_serve")), "limit": num(data.get("relative_limit")),
                                 "status": data.get("status", row.get("verdict")), "file": path.relative_to(root)})
    return rows


def repeats(root, manifest, read=read_json):
    rows = []
    for path in summaries(root, manifest, "repeats", "repeats_summary.json"):
        for row in read(path).get("rows", []):
            for key, label in REPEAT.items():
                metric = row.get("metrics", {}).get(key, {})
                rows.append({"shape": ":".join(map(str, row.get("shape", []))), "level": row.get("level"),
                             "metric": label, **{k: num(metric.get(k)) for k in ("median", "min", "max")},
                             "n": metric.get("eligible_trials"), "files": [path.relative_to(root)]})
    if rows:
        return rows

    values = defaultdict(list)
    csvs = [path for attempt in attempt_dirs(root, manifest, "repeats") for path in attempt.glob("point*.csv")
            if not path.name.endswith("_requests.csv")]
    if not csvs:
        csvs = sorted((root / "repeats").glob("points*.csv"))
    for path in csvs:
        with path.open(encoding="utf-8-sig", newline="") as file:
            for row in (row for row in csv.DictReader(file) if not excluded(row)):
                if row.get("valid", "true").lower() != "true":
                    continue
                p, o, c = (num(row.get(key)) for key in ("prompt_len", "max_tokens", "concurrency"))
                if None in (p, o, c):
                    continue
                for key, label in REPEAT.items():
                    if (v := num(row.get(key))) is not None:
                        values[f"{p:g}:{o:g}", c, label].append((v, path.relative_to(root)))
    for (shape, c, label), observations in sorted(values.items()):
        samples = [v for v, _ in observations]
        rows.append({"shape": shape, "level": c, "metric": label, "median": median(samples),
                     "min": min(samples), "max": max(samples), "n": len(samples),
                     "files": [path for _, path in observations]})
    return rows


def arg_value(command, flag):
    try:
        return num(command[command.index(flag) + 1])
    except (ValueError, IndexError):
        return None


def openloop(root, manifest, read=read_json):
    rows = []
    attempts = attempt_dirs(root, manifest, "openloop")
    csvs = sorted((root / "openloop").glob("points*.csv"))
    for attempt in attempts:
        csvs.extend(sorted(attempt.glob("point*.csv")))
        workload, result = attempt / "workload.json", attempt / "vllm.json"
        if not workload.is_file() or not result.is_file():
            continue
        work, data = read(workload), read(result)
        options = work.get("command", [])
        p, o = (arg_value(options, flag) for flag in ("--random-input-len", "--random-output-len"))
        rate, ttft = num(work.get("rate")), num(data.get("p95_ttft_ms"))
        if None not in (p, o, rate, ttft) and not data.get("failed"):
            rows.append((f"{p:g}:{o:g}", rate, ttft, (workload.relative_to(root), result.relative_to(root))))
    for path in sorted(set(csvs)):
        if path.name.endswith("_requests.csv"):
            continue
        with path.open(encoding="utf-8-sig", newline="") as file:
            for row in (row for row in csv.DictReader(file) if not excluded(row)):
                p, o = (num(row.get(key)) for key in ("prompt_len", "max_tokens"))
                rate = num(row.get("arrival_rate_req_per_s", row.get("offered_rate_req_s")))
                ttft = num(row.get("ttft_p95_s_client"))
                if None not in (p, o, rate, ttft) and row.get("valid", "true").lower() == "true":
                    rows.append((f"{p:g}:{o:g}", rate, 1000 * ttft, (path.relative_to(root),)))
    return sorted(set(rows))


def acceptance(root, manifest, read=read_json):
    paths = summaries(root, manifest, "gateway", "acceptance.json")
    paths.extend(sorted((root / "gateway-controls").glob("**/acceptance.json")))
    rows = []
    for path in paths:
        data = read(path)
        for row in data.get("rows", []):
            rows.append((data.get("control", "none"), row.get("rate"), row.get("verdict", "not available"),
                         data.get("verdict", "not available"), path.relative_to(root)))
    return rows, [p.relative_to(root) for p in paths]


def unavailable(ax):
    ax.text(0.5, 0.5, "not available", transform=ax.transAxes, ha="center", va="center")
    ax.set_axis_off()


def chart(path, title, panels, paint, title_prefix=""):
    fig = Figure(figsize=(6 * len(panels), 4), layout="constrained")
    FigureCanvasAgg(fig)
    axes = fig.subplots(1, len(panels), squeeze=False)[0]
    for ax, panel in zip(axes, panels):
        paint(ax, panel)
        ax.set_title(title_prefix + panel)
    fig.suptitle(title_prefix + title)
    fig.savefig(path, dpi=160)


def write_charts(out, cross, repeat, opened, *, rehearsal=False):
    prefix, title_prefix = ("REHEARSAL-", "REHEARSAL ") if rehearsal else ("", "")
    def cross_plot(ax, metric):
        points = [p for p in cross if p["metric"] == metric and p["ours"] is not None and p["native"] is not None]
        if not points:
            return unavailable(ax)
        xs = list(range(len(points)))
        ax.bar([x - 0.18 for x in xs], [p["ours"] for p in points], width=0.36, label="Project client")
        ax.bar([x + 0.18 for x in xs], [p["native"] for p in points], width=0.36, label="Native vLLM")
        for x, p in zip(xs, points):
            if p["limit"] is not None:
                tolerance = p["native"] * p["limit"]
                ax.fill_between([x - 0.40, x + 0.40], p["native"] - tolerance, p["native"] + tolerance,
                                color="black", alpha=0.16)
        ax.set(xticks=xs, xticklabels=[str(p["level"] or "n/a") for p in points],
               xlabel="Concurrency ? shaded region shows recorded limits")
        ax.legend()

    def repeat_plot(ax, metric):
        points = [p for p in repeat if p["metric"] == metric and p["level"] is not None
                  and None not in (p["median"], p["min"], p["max"]) and p["min"] <= p["median"] <= p["max"]]
        if not points:
            return unavailable(ax)
        for shape in sorted({p["shape"] for p in points}):
            rows = sorted((p for p in points if p["shape"] == shape), key=lambda p: p["level"])
            ax.errorbar([r["level"] for r in rows], [r["median"] for r in rows],
                        yerr=[[r["median"] - r["min"] for r in rows], [r["max"] - r["median"] for r in rows]],
                        marker="o", capsize=4, label=shape)
        ax.set_xlabel("Concurrency")
        ax.legend(title="Shape")

    def open_plot(ax, _):
        if not opened:
            return unavailable(ax)
        for shape in sorted({p[0] for p in opened}):
            points = [(rate, ttft) for name, rate, ttft, _ in opened if name == shape]
            ax.plot([p[0] for p in points], [p[1] for p in points], marker="o", label=shape)
        ax.set(xlabel="Offered rate (req/s)", ylabel="Client TTFT p95 (ms)")
        ax.legend(title="Shape")

    chart(out / f"{prefix}crosscheck.png", "Cross-check", tuple(CROSS.values()), cross_plot, title_prefix)
    chart(out / f"{prefix}repeats.png", "Repeats median and observed range", tuple(REPEAT.values()), repeat_plot, title_prefix)
    chart(out / f"{prefix}openloop.png", "Open-loop", ("TTFT p95 by offered rate",), open_plot, title_prefix)


def build(root, out_root, dgx_log=None, *, rehearsal=False):
    if not rehearsal and any(part.startswith("functional-") for part in (*root.parts, *root.resolve().parts)):
        raise ValueError("Functional or invalid measurements cannot be reported")
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Expected one queue output folder")
    manifest_file, status_file = root / "queue_manifest.json", root / "STATUS.md"
    read = partial(read_json, rehearsal=rehearsal)
    manifest = read(manifest_file) if manifest_file.is_file() else {}
    for name in ("manifest.json", "sweep_manifest.json", "summary.json"):
        if (root / name).is_file():
            read(root / name)
    out = out_root / root.name
    out.mkdir(parents=True, exist_ok=False)
    cross, repeat, opened = crosscheck(root, manifest, read), repeats(root, manifest, read), openloop(root, manifest, read)
    gateway, sources = acceptance(root, manifest, read)
    lines = [f"# Queue report for {root.name}", "", *caveats(root, manifest, dgx_log or root / "DGX_LOG.md")]
    lines += table("Job status", ("Job", "Status", "Completed steps", "Recorded reason"),
                   list(status_rows(status_file)) if status_file.is_file() else [], ["STATUS.md"] if status_file.is_file() else [])
    lines += table("Gateway acceptance and controls", ("Mode", "Offered req/s", "Rate verdict", "Overall verdict", "Source"),
                   gateway, sources)
    lines += table("Cross-check", ("Concurrency", "Metric", "Project", "Native", "Limit (%)", "Verdict", "Source"),
                   [(fmt(p["level"]), p["metric"], fmt(p["ours"]), fmt(p["native"]), fmt(p["limit"], 100),
                     p["status"] or "not available", p["file"]) for p in cross], [p["file"] for p in cross])
    lines += table("Repeats", ("Shape", "Concurrency", "Metric", "Median", "Min", "Max", "Eligible trials", "Source"),
                   [(p["shape"], fmt(p["level"]), p["metric"], fmt(p["median"]), fmt(p["min"]), fmt(p["max"]),
                     fmt(p["n"]), ", ".join(map(str, p["files"]))) for p in repeat],
                   [path for row in repeat for path in row["files"]])
    evidence = [path for _, _, _, paths in opened for path in paths]
    if not evidence:
        evidence = [path.relative_to(root) for path in summaries(root, manifest, "openloop", "openloop_summary.json")]
    lines += table("Open-loop", ("Shape", "Offered req/s", "TTFT p95 (ms)", "Source"),
                   [(s, fmt(r), fmt(t), ", ".join(map(str, p))) for s, r, t, p in opened], evidence)
    write_charts(out, cross, repeat, opened, rehearsal=rehearsal)
    lines.extend(["## Charts", "", "![Cross-check](crosscheck.png)", "",
                  "![Repeats](repeats.png)", "", "![Open-loop](openloop.png)", ""])
    if rehearsal:
        lines = [re.sub(r"^(#+ )", r"\1REHEARSAL ", line)
                 for line in lines]
        for name in ("crosscheck.png", "repeats.png", "openloop.png"):
            lines = [line.replace(f"({name})", f"(REHEARSAL-{name})") for line in lines]
    report = out / ("REHEARSAL-report.md" if rehearsal else "report.md")
    report.write_text("\n".join(lines), encoding="utf-8")
    return report


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--out", type=Path, default=Path("out/run_report"))
    parser.add_argument("--dgx-log", type=Path)
    args = parser.parse_args(argv)
    print(build(args.run, args.out, args.dgx_log))


if __name__ == "__main__":
    main()
