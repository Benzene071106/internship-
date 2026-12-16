import csv
import json
from pathlib import Path
import tempfile
import unittest
from scripts.usage_report import report

class TestUsageReport(unittest.TestCase):
    def test_report_aggregates_csv_and_markdown(self):
        p = "|"
        rows = [
            {"ts_start": 1700000000, "group": "alpha", "prompt_tokens": 10, "completion_tokens": 5, "http_code": 200},
            {"ts_start": 1700000010, "group": "alpha", "prompt_tokens": 20, "completion_tokens": 10, "http_code": 429},
            {"ts_start": 1700086405, "group": "beta|team", "prompt_tokens": 30, "completion_tokens": 0, "http_code": 200},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            tp = Path(tmpdir)
            lp = tp / "requests.jsonl"
            lp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            od = tp / "nested" / "out"
            report(lp, od, label="mock|CPU")
            with (od / "usage.csv").open(encoding="utf-8", newline="") as fh:
                parsed = list(csv.reader(fh))
            self.assertEqual(parsed, [
                ["utc_date", "tenant", "requests", "tokens", "http_429", "source"],
                ["2023-11-14", "alpha", "2", "30", "1", "mock|CPU"],
                ["2023-11-15", "beta|team", "1", "30", "0", "mock|CPU"],
            ])
            md_text = (od / "usage.md").read_text(encoding="utf-8")
            self.assertIn("# Daily tenant usage (mock|CPU)", md_text)
            self.assertIn("2023-11-14 " + p + " alpha " + p + " 2 " + p + " 30 " + p + " 1 " + p + " mock&#124;CPU", md_text)
            self.assertIn("2023-11-15 " + p + " beta&#124;team " + p + " 1 " + p + " 30 " + p + " 0 " + p + " mock&#124;CPU", md_text)

if __name__ == "__main__":
    unittest.main()
