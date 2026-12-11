from pathlib import Path
import tempfile
import unittest
from twinloop.mechanism import Mechanism
from twinloop.recalibration import MAX_LOSO_APE, evaluate_recalibration


class RecalibrationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(gpu_name="B200", model="synthetic-model", vllm_version="0.11.1", flags={"seed": 7}, max_num_batched_tokens=8192, max_model_len=4096, gpu_memory_utilization=0.85)
        self.mech = Mechanism.from_config(self.cfg)

    def test_acceptance_requires_pass_gate_and_locked_model_ape(self):
        self.assertAlmostEqual(MAX_LOSO_APE, 0.30)
        with tempfile.TemporaryDirectory() as tmp:
            pass_gate = Path(tmp) / "pass.json"
            pass_gate.write_text('{"gate_state": "PASS"}', encoding="utf-8")
            acc = evaluate_recalibration(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, in_distribution=True, gate_state_path=pass_gate, c_over_kv=1.5, upper_bound_s=9.9, slo_target_s=1.0, locked_model_ape=0.25, nested_loso_ape=0.80)
            self.assertEqual(acc.verdict, "RISKY")
            self.assertTrue(acc.accepted)
            cand = evaluate_recalibration(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, in_distribution=True, c_over_kv=0.2, upper_bound_s=0.5, slo_target_s=2.5, locked_model_ape=0.20, nested_loso_ape=0.20)
            self.assertFalse(cand.accepted)
            fail_gate = Path(tmp) / "fail.json"
            fail_gate.write_text('{"gate_state": "FAIL"}', encoding="utf-8")
            failed = evaluate_recalibration(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, in_distribution=True, gate_state_path=fail_gate, c_over_kv=0.2, upper_bound_s=0.5, slo_target_s=2.5, locked_model_ape=0.20)
            self.assertFalse(failed.accepted)
            rej = evaluate_recalibration(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, in_distribution=True, gate_state_path=pass_gate, c_over_kv=0.2, upper_bound_s=0.5, slo_target_s=2.5, locked_model_ape=0.35, nested_loso_ape=0.10)
            self.assertFalse(rej.accepted)

    def test_recalibration_rejects_negative_bounds(self):
        for kwargs in (
            dict(c_over_kv=-0.1, upper_bound_s=1.0, slo_target_s=2.5),
            dict(c_over_kv=0.2, upper_bound_s=-1.0, slo_target_s=2.5),
            dict(c_over_kv=0.2, upper_bound_s=1.0, slo_target_s=-2.5),
        ):
            res = evaluate_recalibration(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, in_distribution=True, locked_model_ape=0.20, **kwargs)
            self.assertFalse(res.ok)
            self.assertFalse(res.accepted)


if __name__ == "__main__":
    unittest.main()
