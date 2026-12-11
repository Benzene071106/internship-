from pathlib import Path
import tempfile
import unittest
from twinloop.mechanism import Mechanism
from twinloop.preflight import CLEAN_DATA_NOTICE, evaluate_verdict, run_preflight


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(gpu_name="B200", model="synthetic-model", vllm_version="0.11.1", flags={"seed": 7}, max_num_batched_tokens=8192, max_model_len=4096, gpu_memory_utilization=0.85)
        self.mech = Mechanism.from_config(self.cfg)

    def test_c_over_kv_gt_1_is_risky_first_in_all_gate_states(self):
        for g in ("PASS", "CANDIDATE", "FAIL"):
            self.assertEqual(evaluate_verdict(in_distribution=True, c_over_kv=1.2, upper_bound_s=0.1, slo_target_s=5.0, _gate_state=g), "RISKY")

    def test_in_distribution_false_never_safe(self):
        self.assertEqual(evaluate_verdict(in_distribution=False, c_over_kv=0.2, upper_bound_s=1.0, slo_target_s=2.5, _gate_state="PASS"), "UNKNOWN")
        self.assertEqual(evaluate_verdict(in_distribution=False, c_over_kv=0.2, upper_bound_s=1.0, slo_target_s=2.5, _gate_state="CANDIDATE"), "UNKNOWN")

    def test_rejects_negative_c_over_kv_upper_bound_and_slo_target(self):
        self.assertEqual(evaluate_verdict(in_distribution=True, c_over_kv=-0.1, upper_bound_s=1.0, slo_target_s=2.5, _gate_state="PASS"), "INVALID")
        self.assertEqual(evaluate_verdict(in_distribution=True, c_over_kv=0.2, upper_bound_s=-1.0, slo_target_s=2.5, _gate_state="PASS"), "INVALID")
        self.assertEqual(evaluate_verdict(in_distribution=True, c_over_kv=0.2, upper_bound_s=1.0, slo_target_s=-2.5, _gate_state="PASS"), "INVALID")
        neg_preflight = run_preflight(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, in_distribution=True, c_over_kv=-0.5, upper_bound_s=-0.2, slo_target_s=-1.0)
        self.assertFalse(neg_preflight.ok)
        self.assertEqual(neg_preflight.verdict, "INVALID")

    def test_gate_state_from_file_and_missing_file_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "gate.json"
            p.write_text('{"gate_state": "CANDIDATE"}', encoding="utf-8")
            res = run_preflight(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, in_distribution=True, gate_state_path=p, c_over_kv=0.3, upper_bound_s=1.0, slo_target_s=2.5)
            self.assertTrue(res.ok)
            self.assertEqual(res.gate_state, "CANDIDATE")
            self.assertEqual(res.verdict, "SAFE (provisional)")
            self.assertIn(CLEAN_DATA_NOTICE, res.format_summary())
            missing = run_preflight(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, in_distribution=True, gate_state_path=Path(tmp) / "nope.json")
            self.assertFalse(missing.ok)
            self.assertEqual(missing.gate_state, "FAIL")


if __name__ == "__main__":
    unittest.main()
