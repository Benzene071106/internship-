"""Read vLLM's periodic prefix-cache samples from one benchmark arm."""
import re
from pathlib import Path


PREFIX_CACHE_LIMIT_PCT = 5.0
PREFIX_CACHE_REASON = "prefix cache reuse"
_HIT_RATE = re.compile(rb"(?:GPU )?Prefix cache hit rate:\s*(\d+(?:\.\d+)?)%", re.IGNORECASE)


def log_offset(path):
    if path is not None:
        try:
            return Path(path).stat().st_size
        except OSError:
            pass
    return None


def window_peak_pct(path, start, end):
    if start is None or end is None or start >= end:
        return None
    try:
        with Path(path).open("rb") as log:
            log.seek(start)
            window = log.read(end - start)
    except OSError:
        return None
    # Exclude an in-progress line at the closing boundary.
    complete, _, _ = window.rpartition(b"\n")
    return max((float(match) for match in _HIT_RATE.findall(complete)), default=None)


def has_prefix_reuse(peak):
    return peak is not None and peak > PREFIX_CACHE_LIMIT_PCT
