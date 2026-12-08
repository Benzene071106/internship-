"""Load verified BurstGPT trace partitions without mixing held-out traffic into fit."""
from collections.abc import Mapping
import csv
from dataclasses import dataclass
from hashlib import sha256
import io
import logging
import math
from pathlib import Path
from typing import NamedTuple

import yaml


class BurstGPTRow(NamedTuple):
    timestamp: int
    model: str
    request_tokens: int
    response_tokens: int
    total_tokens: int
    log_type: str
    group: str


@dataclass
class Counts:
    rows: int = 0
    failures: int = 0
    over_context: int = 0
    excluded: int = 0

    @property
    def load_rows(self):
        return self.rows - self.excluded


class Partition(NamedTuple):
    rows: list[BurstGPTRow]
    counts: dict[str, Counts]


def load(path, config, part="fit") -> Partition:
    """Return one partition plus exclusion counts for both windows and the total.

    The two exclusion counts can overlap. The combined excluded count is unique.
    Held-out counts are available without returning held-out requests.
    """
    if part not in ("fit", "heldout"):
        raise ValueError("part must be 'fit' or 'heldout'")
    if not isinstance(config, Mapping):
        config = yaml.safe_load(Path(config).read_text(encoding="utf-8"))
    start, boundary = config["fit"]
    heldout_start, heldout_end = config["heldout"]
    if not start < boundary or heldout_start != boundary or heldout_end is not None:
        raise ValueError("Expected contiguous fit and heldout windows through EOF")
    failed_value = config["exclude_from_load"]["response_tokens_equals"]
    token_limit = config["exclude_from_load"]["total_tokens_gt"]
    group_format = config["group"]
    counts = {name: Counts() for name in ("fit", "heldout")}
    groups = {}
    rows = []

    with Path(path).open("rb") as raw:
        digest = sha256()
        for chunk in iter(lambda: raw.read(1024 * 1024), b""):
            digest.update(chunk)
        if digest.hexdigest() != config["sha256"]:
            raise ValueError(f"BurstGPT SHA-256 mismatch for {path}")
        raw.seek(0)
        with io.TextIOWrapper(raw, encoding="utf-8", newline="") as file:
            reader = csv.reader(file)
            header = next(reader, None)
            if header != config["columns"]:
                raise ValueError(f"BurstGPT column mismatch for {path}: {header!r}")
            actual_rows = sum(1 for _ in reader)
            if actual_rows != config["rows"]:
                raise ValueError(f"BurstGPT row count mismatch: expected {config['rows']}, got {actual_rows}")
            if part == "heldout":
                logging.getLogger(__name__).warning("Reading held-out BurstGPT traffic from %s", path)

            file.seek(0)
            reader = csv.reader(file)
            next(reader)
            for timestamp, model, prompt, response, total, log_type in reader:
                timestamp, response, total = int(timestamp), int(response), int(total)
                if timestamp < start:
                    raise ValueError(f"BurstGPT timestamp precedes the trace start: {timestamp}")
                window = "fit" if timestamp < boundary else "heldout"
                tally = counts[window]
                failed, over_context = response == failed_value, total > token_limit
                tally.rows += 1
                tally.failures += failed
                tally.over_context += over_context
                if failed or over_context:
                    tally.excluded += 1
                    continue
                if window == part:
                    key = (model, log_type)
                    if key not in groups:
                        group = group_format.format(**{"Model": model, "Log Type": log_type})
                        groups[key] = model, log_type, group
                    model, log_type, group = groups[key]
                    rows.append(BurstGPTRow(timestamp, model, int(prompt), response, total, log_type, group))

    fit, heldout = counts["fit"], counts["heldout"]
    counts["total"] = Counts(fit.rows + heldout.rows, fit.failures + heldout.failures,
                             fit.over_context + heldout.over_context, fit.excluded + heldout.excluded)
    return Partition(rows, counts)


def hourly_rates(rows, window):
    """Return mean, nearest-rank p95, and max over fit hours, including empty hours."""
    start, end = window
    hours = [0] * math.ceil((end - start) / 3600)
    for row in rows:
        hours[(row.timestamp - start) // 3600] += 1
    hours.sort()
    return len(rows) / len(hours), hours[math.ceil(len(hours) * 0.95) - 1], hours[-1]
