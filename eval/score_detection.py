"""Score Stage 9 injections against timestamped Alertmanager webhook captures."""
import argparse
from collections import defaultdict, deque
import csv
from dataclasses import dataclass, field
from datetime import datetime
import json
import math
from pathlib import Path
from statistics import mean, median


@dataclass(frozen=True)
class Incident:
    incident_id: str
    kind: str
    group: str
    start: float
    end: float


@dataclass
class Alert:
    name: str
    group: str | None
    kind: str | None
    starts_at: str
    first_received: float = math.inf
    firing_deliveries: int = 0
    resolutions: dict[float, float] = field(default_factory=dict)


def finite_number(value):
    if isinstance(value, bool):
        raise ValueError("timestamps and compression must be numbers")
    try:
        result = float(value)
    except (TypeError, OverflowError) as exc:
        raise ValueError("timestamps and compression must be numbers in range") from exc
    if not math.isfinite(result):
        raise ValueError("timestamps and compression must be finite")
    return result


def load_truth(path: Path, *, compression: float, trace_origin_wall: float | None = None) -> list[Incident]:
    """Read Unix seconds by default, or replay-relative trace seconds if an origin is supplied."""
    incidents = []
    ids = set()
    with path.open(encoding="utf-8", newline="") as file:
        rows = csv.DictReader(file)
        fields = set(rows.fieldnames or ())
        if not {"incident_id", "type", "start_ts", "end_ts"} <= fields or not fields & {"tenant", "group"}:
            raise ValueError("ground truth needs incident_id, type, tenant or group, start_ts, and end_ts")
        for row in rows:
            try:
                incident_id = (row["incident_id"] or "").strip()
                kind = (row["type"] or "").strip()
                group, tenant = (row.get("group") or "").strip(), (row.get("tenant") or "").strip()
                if group and tenant and group != tenant:
                    raise ValueError("group and tenant disagree")
                start, end = finite_number(row["start_ts"]), finite_number(row["end_ts"])
                if trace_origin_wall is not None:
                    start = trace_origin_wall + start / compression
                    end = trace_origin_wall + end / compression
                if not incident_id or incident_id in ids or not kind or not (group or tenant):
                    raise ValueError("incident must have unique ID, type and group")
                if not math.isfinite(start) or not math.isfinite(end) or not start < end:
                    raise ValueError("incident start must precede end")
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid ground-truth row {rows.line_num}") from exc
            ids.add(incident_id)
            incidents.append(Incident(incident_id, kind, group or tenant, start, end))
    return incidents


def load_alerts(path: Path) -> tuple[list[Alert], int]:
    """Read JSONL envelopes with received_ts (Unix seconds) and an Alertmanager payload."""
    episodes = {}
    truncated = 0
    with path.open(encoding="utf-8") as file:
        for line_no, line in enumerate(file, 1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                received = finite_number(event["received_ts"])
                payload = event["payload"]
                omitted = payload.get("truncatedAlerts", 0)
                if type(omitted) is not int or omitted < 0 or not isinstance(payload["alerts"], list):
                    raise ValueError("invalid webhook alert list or truncation count")
                truncated += omitted
                for entry in payload["alerts"]:
                    labels = entry["labels"]
                    name = labels["alertname"]
                    if name == "Watchdog" or labels.get("probe") == "1":
                        continue
                    started = entry["startsAt"]
                    status = entry["status"]
                    if (not isinstance(name, str) or not name or not isinstance(started, str) or not started
                            or status not in ("firing", "resolved")
                            or not all(isinstance(value, str) for value in labels.values())):
                        raise ValueError("invalid alert identity or status")
                    fingerprint = entry.get("fingerprint") or json.dumps(labels, sort_keys=True)
                    if not isinstance(fingerprint, str):
                        raise ValueError("invalid fingerprint")
                    episode = episodes.setdefault(
                        (fingerprint, started), Alert(name, labels.get("group"), labels.get("incident_type"), started))
                    if (episode.name, episode.group, episode.kind) != (
                            name, labels.get("group"), labels.get("incident_type")):
                        raise ValueError("inconsistent labels for alert identity")
                    if status == "firing":
                        episode.firing_deliveries += 1
                        episode.first_received = min(episode.first_received, received)
                    else:
                        ended = datetime.fromisoformat(entry["endsAt"].replace("Z", "+00:00"))
                        if ended.tzinfo is None:
                            raise ValueError("alert end needs a timezone")
                        end_ts = ended.timestamp()
                        episode.resolutions[end_ts] = min(episode.resolutions.get(end_ts, math.inf), received)
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"invalid Alertmanager capture at line {line_no}") from exc
    alerts = [alert for alert in episodes.values() if alert.firing_deliveries]
    return sorted(alerts, key=lambda alert: (alert.first_received, alert.name, alert.starts_at)), truncated


def match_alerts(incidents: list[Incident], alerts: list[Alert]) -> dict[int, int]:
    """Maximum one-to-one matching, preserving earlier detection receipts when possible."""
    by_group = defaultdict(list)
    for index, incident in sorted(enumerate(incidents), key=lambda item: (item[1].end, item[1].incident_id)):
        by_group[incident.group].append(index)
    matches, owners = {}, {}
    for root in range(len(alerts)):
        queue = deque([root])
        visited = {root}
        parents = {}
        while queue:
            index = queue.popleft()
            alert = alerts[index]
            for candidate in by_group[alert.group]:
                truth = incidents[candidate]
                if (candidate in parents or not truth.start <= alert.first_received < truth.end
                        or (alert.kind is not None and alert.kind != truth.kind)):
                    continue
                parents[candidate] = index
                if candidate not in owners:
                    # Reassign a previous match if that preserves both detections.
                    while candidate is not None:
                        matched_alert = parents[candidate]
                        previous = matches.get(matched_alert)
                        matches[matched_alert] = candidate
                        owners[candidate] = matched_alert
                        candidate = previous
                    queue.clear()
                    break
                owner = owners[candidate]
                if owner not in visited:
                    visited.add(owner)
                    queue.append(owner)
    return matches


def metrics(tp, fp, fn, firing_deliveries, delays, recoveries, compression):
    def timing(values):
        if not values:
            return None
        ordered = sorted(values)
        wall = {"mean": mean(ordered), "median": median(ordered), "p90": ordered[math.ceil(len(ordered) * 0.9) - 1]}
        return {"wall_seconds": wall, "trace_equivalent_seconds": {key: val * compression for key, val in wall.items()}}

    return {
        "true_positives": tp, "false_positives": fp, "false_negatives": fn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "firing_deliveries": firing_deliveries, "alert_episodes": tp + fp,
        "alert_compression_ratio": firing_deliveries / (tp + fp) if tp + fp else None,
        "mttd": timing(delays), "mttr": timing(recoveries), "recoveries_observed": len(recoveries),
    }


def score(truth_csv: Path, alert_jsonl: Path, *, compression: float, trace_origin_wall: float | None = None) -> dict:
    compression = finite_number(compression)
    if compression <= 0:
        raise ValueError("compression must be positive")
    if trace_origin_wall is not None:
        trace_origin_wall = finite_number(trace_origin_wall)
    incidents = load_truth(truth_csv, compression=compression, trace_origin_wall=trace_origin_wall)
    alerts, truncated = load_alerts(alert_jsonl)
    matched = match_alerts(incidents, alerts)
    detections = []
    attributed = defaultdict(list)
    unmatched = []
    for index, alert in enumerate(alerts):
        if index not in matched:
            unmatched.append({"alertname": alert.name, "group": alert.group, "incident_type": alert.kind,
                              "received_ts": alert.first_received})
            attributed[alert.kind].append((alert, None, None))
            continue
        truth = incidents[matched[index]]
        delay = alert.first_received - truth.start
        resolved = min((received for ended, received in alert.resolutions.items()
                        if ended >= truth.end and received >= ended), default=None)
        recovery = resolved - truth.start if resolved is not None else None
        attributed[truth.kind].append((alert, delay, recovery))
        detections.append({"incident_id": truth.incident_id, "type": truth.kind, "group": truth.group,
                           "alertname": alert.name, "received_ts": alert.first_received,
                           "resolution_received_ts": resolved, "detection_wall_s": delay,
                           "recovery_wall_s": recovery})

    matched_incidents = set(matched.values())
    missed = [truth for index, truth in enumerate(incidents) if index not in matched_incidents]
    kinds = sorted({truth.kind for truth in incidents} | (attributed.keys() - {None}))
    def summarize(selected, missed_count):
        delays = [delay for _, delay, _ in selected if delay is not None]
        recovered = [recovery for _, _, recovery in selected if recovery is not None]
        return metrics(len(delays), len(selected) - len(delays), missed_count,
                       sum(alert.firing_deliveries for alert, _, _ in selected), delays, recovered, compression)

    return {
        "schema_version": 1, "compression": compression,
        "ground_truth_time_basis": "trace-relative" if trace_origin_wall is not None else "wall-epoch",
        "trace_origin_wall": trace_origin_wall, "capture_has_truncation": truncated > 0, "truncated_alert_entries": truncated,
        "overall": summarize([item for group in attributed.values() for item in group], len(missed)),
        "by_incident_type": {kind: summarize(attributed[kind], sum(item.kind == kind for item in missed))
                             for kind in kinds},
        "unclassified_alerts": summarize(attributed[None], 0),
        "detections": detections,
        "missed_incident_ids": [item.incident_id for item in missed],
        "unmatched_alerts": unmatched,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--truth", type=Path, required=True)
    parser.add_argument("--alerts", type=Path, required=True)
    parser.add_argument("--compression", type=float, required=True, help="trace seconds per replay wall second")
    parser.add_argument("--trace-origin-wall", type=float,
                        help="Unix wall time at replay start, only for trace-relative ground truth")
    args = parser.parse_args()
    try:
        result = score(args.truth, args.alerts, compression=args.compression, trace_origin_wall=args.trace_origin_wall)
        print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
