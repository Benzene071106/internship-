from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _load_records(path: Path) -> list[dict[str, Any]]:
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [x for x in parsed if isinstance(x, dict)]
        if isinstance(parsed, dict):
            for key in ("records", "rows", "results", "entries", "items", "sweep"):
                if isinstance(parsed.get(key), list):
                    return [x for x in parsed[key] if isinstance(x, dict)]
            return [parsed]
    except json.JSONDecodeError:
        pass

    out: list[dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if line:
            obj = json.loads(line)
            if isinstance(obj, dict):
                out.append(obj)
    return out


def _read_manifest(manifest_path: Path) -> dict[str, Any]:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "measurements_valid" not in data:
        raise ValueError("Manifest JSON must contain boolean 'measurements_valid'.")
    valid = bool(data["measurements_valid"])
    return {
        "measurements_valid": valid,
        "manifest_id": data.get("manifest_id") or data.get("run_id") or manifest_path.stem,
        "status_label": "verified" if valid else "unverified",
    }


def _assert_no_forbidden_measured(valid: bool, text: str) -> None:
    if not valid and "measured" in text.lower():
        raise ValueError("Refusing to write 'measured' when measurements_valid is false.")


def _f1_table(rows: list[dict[str, Any]], valid: bool, status_label: str) -> str:
    lines = [
        "## F1 Curves",
        f"- `measurements_valid`: `{str(valid).lower()}`",
        "",
        "| Series / Curve | Window / Step | Metric | Value |",
        "|---|---|---|---:|",
    ]
    added = False
    for i, r in enumerate(rows):
        pts = r.get("points") or r.get("curve_points") or r.get("values")
        series = r.get("curve") or r.get("series") or r.get("group") or f"series_{i}"
        if isinstance(pts, list) and pts:
            added = True
            for j, pt in enumerate(pts):
                if isinstance(pt, dict):
                    w = pt.get("window_s", pt.get("t", pt.get("step", j)))
                    m = pt.get("metric", "ttft_p95_s")
                    v = pt.get("value", pt.get("ttft_p95_s", pt.get("y", "")))
                else:
                    w, m, v = j, "ttft_p95_s", pt
                lines.append(f"| `{series}` | `{w}` | `{m}` | `{v}` |")
        elif any(k in r for k in ("curve", "series", "f1", "ttft_p95_s")):
            added = True
            w = r.get("window_s", r.get("t", i))
            m = r.get("metric", "ttft_p95_s")
            v = r.get("value", r.get("ttft_p95_s", r.get("f1", "")))
            lines.append(f"| `{series}` | `{w}` | `{m}` | `{v}` |")
    if not added:
        lines.append(f"| `none` | `0` | `{status_label}` | `0` |")
    out = "\n".join(lines)
    _assert_no_forbidden_measured(valid, out)
    return out


def _f2_table(rows: list[dict[str, Any]], valid: bool, status_label: str) -> str:
    lines = [
        "## F2 Thresholds",
        f"- `measurements_valid`: `{str(valid).lower()}`",
        "",
        "| Group / Target | Threshold | Rule | Status |",
        "|---|---:|---|---|",
    ]
    added = False
    for i, r in enumerate(rows):
        tmap = r.get("thresholds") or r.get("f2_thresholds")
        if isinstance(tmap, dict):
            added = True
            for grp, th in tmap.items():
                lines.append(f"| `{grp}` | `{th}` | `sweep` | `{status_label}` |")
        elif any(k in r for k in ("threshold", "target_ttft_p95_s", "p99_target", "slo_target")):
            added = True
            grp = r.get("group") or r.get("target") or f"item_{i}"
            th = (
                r.get("threshold")
                if r.get("threshold") is not None
                else r.get("target_ttft_p95_s", r.get("p99_target", r.get("slo_target")))
            )
            rule = r.get("rule") or r.get("mode") or "sweep"
            lines.append(f"| `{grp}` | `{th}` | `{rule}` | `{status_label}` |")
    if not added:
        lines.append(f"| `none` | `null` | `none` | `{status_label}` |")
    out = "\n".join(lines)
    _assert_no_forbidden_measured(valid, out)
    return out


def _f3_table(rows: list[dict[str, Any]], valid: bool, status_label: str) -> str:
    lines = [
        "## F3 Blame",
        f"- `measurements_valid`: `{str(valid).lower()}`",
        "",
        "| Incident / Window | Blamed Target | Score | Status |",
        "|---|---|---:|---|",
    ]
    added = False
    for i, r in enumerate(rows):
        items = r.get("blame") or r.get("f3_blame") or r.get("attributions")
        if isinstance(items, list) and items:
            added = True
            for b in items:
                if isinstance(b, dict):
                    inc = b.get("incident") or b.get("window") or r.get("window", i)
                    tgt = b.get("component") or b.get("cause") or b.get("target") or "unknown"
                    sc = b.get("score", b.get("weight", b.get("blame_score", "")))
                    lines.append(f"| `{inc}` | `{tgt}` | `{sc}` | `{status_label}` |")
        elif any(k in r for k in ("blame_target", "blamed", "root_cause", "component")):
            added = True
            inc = r.get("incident") or r.get("window") or r.get("t", i)
            tgt = r.get("blame_target") or r.get("blamed") or r.get("root_cause") or r.get("component")
            sc = r.get("blame_score", r.get("score", r.get("weight", "")))
            lines.append(f"| `{inc}` | `{tgt}` | `{sc}` | `{status_label}` |")
    if not added:
        lines.append(f"| `none` | `none` | `0` | `{status_label}` |")
    out = "\n".join(lines)
    _assert_no_forbidden_measured(valid, out)
    return out


def build_report(manifest_path: Path, sweep_paths: list[Path]) -> str:
    meta = _read_manifest(manifest_path)
    valid = meta["measurements_valid"]
    status_label = meta["status_label"]
    rows: list[dict[str, Any]] = []
    for sp in sweep_paths:
        rows.extend(_load_records(sp))

    md = "\n".join([
        "# Night-Queue F1 / F2 / F3 Report",
        "",
        f"- `manifest_id`: `{meta['manifest_id']}`",
        f"- `measurements_valid`: `{str(valid).lower()}`",
        "",
        _f1_table(rows, valid, status_label),
        "",
        _f2_table(rows, valid, status_label),
        "",
        _f3_table(rows, valid, status_label),
        "",
    ])
    _assert_no_forbidden_measured(valid, md)
    return md


def main() -> None:
    parser = argparse.ArgumentParser(description="Write F1 curves, F2 thresholds, and F3 blame markdown.")
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--sweeps", nargs="+", required=True, type=Path)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    md = build_report(args.manifest, args.sweeps)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()