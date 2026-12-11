from pathlib import Path
import tempfile
import unittest

from twinloop.audit import AuditFilter, SQLiteAuditStore
from twinloop.mechanism import Mechanism
from twinloop.preflight import CLEAN_DATA_NOTICE
from twinloop.verdict import TwinVerdictRunner


class VerdictRunnerTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(gpu_name="B200", model="synthetic-model", vllm_version="0.11.1", flags={"seed": 7}, max_num_batched_tokens=8192, max_model_len=4096, gpu_memory_utilization=0.85)
        self.mech = Mechanism.from_config(self.cfg)

    def test_candidate_provisional_safe_and_audit_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteAuditStore(Path(tmp) / "audit.sqlite")
            runner = TwinVerdictRunner(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, audit_store=store)
            res = runner.evaluate(live_config=self.cfg, subject="batch-1", c_over_kv=0.35, upper_bound_s=1.8, slo_target_s=2.5)
            self.assertTrue(res.ok)
            self.assertEqual(res.gate_state, "CANDIDATE")
            self.assertEqual(res.verdict, "SAFE (provisional)")
            self.assertIn(CLEAN_DATA_NOTICE, res.format_summary())
            records = store.query(AuditFilter(kind="verdicts", subject="batch-1"))
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].payload["verdict"], "SAFE (provisional)")
            self.assertEqual(records[0].payload["notice"], CLEAN_DATA_NOTICE)

    def test_mechanism_mismatch_blocks_verdict_and_keeps_notice(self):
        bad_cfg = dict(self.cfg, gpu_name="H100")
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteAuditStore(Path(tmp) / "audit.sqlite")
            runner = TwinVerdictRunner(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, audit_store=store)
            res = runner.evaluate(live_config=bad_cfg, subject="batch-2", c_over_kv=0.2, upper_bound_s=1.0, slo_target_s=2.5)
            self.assertFalse(res.ok)
            self.assertIn(CLEAN_DATA_NOTICE, res.format_summary())
            self.assertTrue(any("gpu_name" in e for e in res.errors))


if __name__ == "__main__":
    unittest.main()
