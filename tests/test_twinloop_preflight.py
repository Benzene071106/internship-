from pathlib import Path
import tempfile
import unittest

from twinloop.audit import SQLiteAuditStore
from twinloop.mechanism import Mechanism
from twinloop.preflight import CLEAN_DATA_NOTICE, evaluate_verdict, load_slo_config, run_preflight


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(gpu_name="B200", model="synthetic-model", vllm_version="0.11.1", flags={"seed": 7}, max_num_batched_tokens=8192, max_model_len=4096, gpu_memory_utilization=0.85)
        self.mech = Mechanism.from_config(self.cfg)

    def test_load_slo_config_and_default_candidate_gate(self):
        window_s, targets = load_slo_config(Path("configs/slos.yaml"))
        self.assertEqual(window_s, 10.0)
        self.assertIn("ChatGPT-API log", targets)
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteAuditStore(Path(tmp) / "audit.sqlite")
            res = run_preflight(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, audit_store=store)
            self.assertTrue(res.ok)
            self.assertEqual(res.gate_state, "CANDIDATE")
            self.assertEqual(res.verdict, "UNKNOWN")
            self.assertIn(CLEAN_DATA_NOTICE, res.format_summary())
            events = store.query()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].payload["gate_state"], "CANDIDATE")
            self.assertEqual(events[0].payload["notice"], CLEAN_DATA_NOTICE)

    def test_provisional_safe_and_non_pass_verdicts(self):
        self.assertEqual(evaluate_verdict("CANDIDATE", c_over_kv=0.4, upper_bound_s=2.5, slo_target_s=3.0), "SAFE (provisional)")
        self.assertEqual(evaluate_verdict("CANDIDATE", c_over_kv=0.6, upper_bound_s=2.5, slo_target_s=3.0), "UNKNOWN")
        self.assertEqual(evaluate_verdict("CANDIDATE", c_over_kv=0.4, upper_bound_s=3.5, slo_target_s=3.0), "RISKY")
        self.assertEqual(evaluate_verdict("FAIL", c_over_kv=0.2, upper_bound_s=1.0, slo_target_s=3.0), "UNKNOWN")
        self.assertEqual(evaluate_verdict("PASS", c_over_kv=0.8, upper_bound_s=2.0, slo_target_s=3.0), "SAFE")

    def test_mechanism_mismatch_is_reported_and_audited(self):
        bad_cfg = dict(self.cfg, gpu_name="H100")
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteAuditStore(Path(tmp) / "audit.sqlite")
            res = run_preflight(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=bad_cfg, audit_store=store)
            self.assertFalse(res.ok)
            self.assertTrue(any("gpu_name" in err for err in res.errors))
            self.assertIn(CLEAN_DATA_NOTICE, res.format_summary())


if __name__ == "__main__":
    unittest.main()
