from b200.loadtest import parse_args
from b200.prefix_cache import has_prefix_reuse, log_offset, window_peak_pct


def test_default_salt_is_fresh_and_explicit_salt_is_preserved():
    base = ["--model", "fixture"]
    assert parse_args(base).cache_salt != parse_args(base).cache_salt
    assert parse_args([*base, "--cache-salt", "arm-7"]).cache_salt == "arm-7"


def test_only_complete_samples_in_the_arm_log_window_are_scored(tmp_path):
    log = tmp_path / "vllm.log"
    log.write_bytes(b"warmup GPU Prefix cache hit rate: 99.8%\n")
    start = log_offset(log)
    with log.open("ab") as out:
        out.write(b"scored GPU Prefix cache hit rate: 5.0%\n")
    assert not has_prefix_reuse(window_peak_pct(log, start, log_offset(log)))
    with log.open("ab") as out:
        out.write(b"scored Prefix cache hit rate: 5.1%\npartial Prefix cache hit rate: 99.9%")
    end = log_offset(log)
    with log.open("ab") as out:
        out.write(b"\nnext arm Prefix cache hit rate: 100.0%\n")
    peak = window_peak_pct(log, start, end)
    assert peak == 5.1
    assert has_prefix_reuse(peak)
    assert window_peak_pct(log, None, end) is None
