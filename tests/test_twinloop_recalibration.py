from pathlib import Path
import tempfile
import unittest

from twinloop.audit import AuditFilter, SQLiteAuditStore
from twinloop.mechanism import Mechanism
from twinloop.preflight import CLEAN_DATA_NOTICE
from twinloop.recalibration import evaluate_recalibration


class RecalibrationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(gpu_name="B200", model="synthetic-model", vllm_version="0.11.1", flags={"seed": 7}, max_num_batched_tokens=8192, max_model_len=4096, gpu_memory_utilization=0.85)
        self.mech = Mechanism.from_config(self.cfg)

    def test_candidate_provisional_recalibration_records_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteAuditStore(Path(tmp) / "audit.sqlite")
            dec = evaluate_recalibration(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, audit_store=store, subject="recal-1", c_over_kv=0.35, upper_bound_s=1.8, slo_target_s=2.5, nested_loso_ape=0.2592)
            self.assertTrue(dec.ok)
            self.assertTrue(dec.accepted)
            self.assertEqual(dec.verdict, "SAFE (provisional)")
            self.assertIn(CLEAN_DATA_NOTICE, dec.format_summary())
            rows = store.query(AuditFilter(kind="recalibrations", subject="recal-1"))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].payload["notice"], CLEAN_DATA_NOTICE)
            self.assertAlmostEqual(rows[0].payload["nested_loso_ape"], 0.2592)

    def test_high_loso_ape_is_rejected_with_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteAuditStore(Path(tmp) / "audit.sqlite")
            dec = evaluate_recalibration(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, audit_store=store, subject="recal-2", c_over_kv=0.35, upper_bound_s=1.8, slo_target_s=2.5, nested_loso_ape=0.4949)
            self.assertTrue(dec.ok)
            self.assertFalse(dec.accepted)
            self.assertEqual(dec.format_summary().split(' — ')[0], "REJECTED [gate=CANDIDATE, verdict=SAFE (provisional)]")
            self.assertIn(CLEAN_DATA_NOTICE, dec.format_summary())


if __name__ == "__main__":
    unittest.main()
