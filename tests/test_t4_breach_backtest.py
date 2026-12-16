import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.t4_breach_backtest import main, score_predictions


class TestT4BreachBacktest(unittest.TestCase):
    def test_score_predictions_and_boundaries(self):
        rows = [
            {"observed": 4.5, "predicted": 3.2},
            {"observed": 4.0, "predicted": 3.0},
            {"observed": 3.0, "predicted": 3.5},
            {"observed": 2.1, "predicted": 1.8},
        ]
        self.assertEqual(
            score_predictions(rows, slo=3.0),
            {"total": 4, "tp": 1, "fn": 1, "fp": 1, "tn": 1},
        )

    def test_cli_custom_slo(self):
        sample = {
            "predictions": [
                {"observed": 2.5, "predicted": 2.2},
                {"observed": 1.5, "predicted": 2.4},
                {"observed": 1.0, "predicted": 0.9},
            ]
        }
        buf = io.StringIO()
        real_open = open

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_file = Path(tmpdir) / "test_t4_validation.json"
            tmp_file.write_text(json.dumps(sample), encoding="utf-8")

            def fake_open(file, *args, **kwargs):
                if str(file) == "docs/evidence/t4_validation.json":
                    return real_open(tmp_file, *args, **kwargs)
                return real_open(file, *args, **kwargs)

            with patch("builtins.open", side_effect=fake_open), redirect_stdout(buf):
                rc = main(["2.0"])

        self.assertEqual(rc, 0)
        self.assertEqual(
            buf.getvalue().strip(),
            "SLO 2 s, 3 held-out points: caught 1, missed 0, false alarms 1, correct clear 1",
        )


if __name__ == "__main__":
    unittest.main()
