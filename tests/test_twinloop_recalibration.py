from pathlib import Path
import unittest
from twinloop.mechanism import Mechanism
from twinloop.recalibration import MAX_LOSO_APE, evaluate_recalibration


class RecalibrationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(gpu_name="B200", model="synthetic-model", vllm_version="0.11.1", flags={"seed": 7}, max_num_batched_tokens=8192, max_model_len=4096, gpu_memory_utilization=0.85)
        self.mech = Mechanism.from_config(self.cfg)

    def test_acceptance_uses_locked_ape_only_and_constant_threshold(self):
        self.assertAlmostEqual(MAX_LOSO_APE, 0.30)
        acc = evaluate_recalibration(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, in_distribution=True, c_over_kv=1.5, upper_bound_s=9.9, slo_target_s=1.0, nested_loso_ape=0.25)
        self.assertEqual(acc.verdict, "RISKY")
        self.assertTrue(acc.accepted)
        rej = evaluate_recalibration(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, in_distribution=True, c_over_kv=0.2, upper_bound_s=0.5, slo_target_s=2.5, nested_loso_ape=0.35)
        self.assertFalse(rej.accepted)


if __name__ == "__main__":
    unittest.main()
