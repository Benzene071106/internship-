from eval.idle_watch import idle_windows, main

import pytest


def test_qualifying_windows_boundaries_gaps_and_longest(tmp_path, monkeypatch, capsys):
    log = tmp_path / "idle_watch.log"
    log.write_text(
        "UTC time,memory MiB,util %\n"
        "12:00:00,953 MiB,4%\n12:00:05,0,0\n12:00:10,2,0\n"
        "12:00:15,954,0\n"                 # Memory boundary breaks the first window.
        "12:00:20,0,0\n12:00:25,0,0\n"  # A sampling gap breaks this two-sample run.
        "12:00:45,0,0\n12:00:50,0,0\n12:00:55,0,0\n12:01:00,0,0\n"
        "12:01:05,0,5\n", encoding="utf-8")
    windows = idle_windows(log)
    assert [(w.seconds, w.samples) for w in windows] == [(10, 3), (15, 4)]
    monkeypatch.setattr("sys.argv", ["idle_watch", str(log)])
    main()
    assert "Longest: day 1 12:00:45 UTC -> day 1 12:01:00 UTC | 15 s | 4 samples" in capsys.readouterr().out


def test_time_only_midnight_rollover(tmp_path):
    log = tmp_path / "idle_watch.log"
    log.write_text("23:59:55,0,0\n00:00:00,0,0\n00:00:05,0,0\n", encoding="utf-8")
    [window] = idle_windows(log)
    assert window.seconds == 10 and window.end.date() > window.start.date()


def test_dated_utc_timestamps_and_malformed_counters(tmp_path):
    log = tmp_path / "idle_watch.log"
    log.write_text("2026-12-09T00:00:00Z,0,0\n"
                   "2026-12-09 00:00:05+00:00,0,0\n"
                   "2026-12-09T00:00:10Z,0,0\n", encoding="utf-8")
    [window] = idle_windows(log)
    assert window.dated and window.seconds == 10
    log.write_text("12:00:00,0,NaN\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid idle-watch row"):
        idle_windows(log)
