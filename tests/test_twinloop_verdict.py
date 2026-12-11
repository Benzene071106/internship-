from pathlib import Path
import tempfile
import unittest
from twinloop.mechanism import Mechanism
from twinloop.preflight import CLEAN_DATA_NOTICE
from twinloop.verdict import TwinVerdictRunner


class VerdictRunnerTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(gpu_name="B200", model="synthetic-model", vllm_version="0.11.1", flags={"seed": 7}, max_num_batched_tokens=8192, max_model_len=4096, gpu_memory_utilization=0.85)
        self.mech = Mechanism.from_config(self.cfg)

    def test_summary_uses_ok_blocked_closed_bracket_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = TwinVerdictRunner(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, gate_state_path=Path(tmp) / "missing_gate.json")
            res = runner.evaluate(live_config=self.cfg, subject="s1", in_distribution=True, c_over_kv=0.2, upper_bound_s=1.0, slo_target_s=2.5)
            summary = res.format_summary()
            self.assertFalse(res.ok)
            self.assertTrue(summary.startswith(f"BLOCKED [gate=FAIL, verdict={res.verdict}] ("))
            self.assertIn("] (", summary)
            self.assertNotIn("PASS", summary)
            self.assertIn(CLEAN_DATA_NOTICE, summary)

    def test_candidate_ok_summary_ood_and_negative_inputs(self):
        runner = TwinVerdictRunner(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech)
        ok_res = runner.evaluate(live_config=self.cfg, subject="s2", in_distribution=True, c_over_kv=0.3, upper_bound_s=1.0, slo_target_s=2.5)
        s2 = ok_res.format_summary()
        self.assertTrue(s2.startswith("OK [gate=CANDIDATE, verdict=SAFE (provisional)]"))
        self.assertNotIn("PASS", s2)
        ood_res = runner.evaluate(live_config=self.cfg, subject="s3", in_distribution=False, c_over_kv=0.3, upper_bound_s=1.0, slo_target_s=2.5)
        self.assertEqual(ood_res.verdict, "UNKNOWN")
        for kwargs in (
            dict(c_over_kv=-0.1, upper_bound_s=1.0, slo_target_s=2.5),
            dict(c_over_kv=0.2, upper_bound_s=-1.0, slo_target_s=2.5),
            dict(c_over_kv=0.2, upper_bound_s=1.0, slo_target_s=-2.5),
        ):
            bad = runner.evaluate(live_config=self.cfg, subject="s_neg", in_distribution=True, **kwargs)
            self.assertFalse(bad.ok)
            self.assertEqual(bad.verdict, "INVALID")


if __name__ == "__main__":
    unittest.main()
