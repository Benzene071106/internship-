from pathlib import Path
import tempfile
import unittest

from twinloop.audit import SQLiteAuditStore
from twinloop.mechanism import Mechanism
from twinloop.preflight import load_slo_config, run_preflight


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(gpu_name="B200", model="synthetic-model", vllm_version="0.11.1", flags={"seed": 7}, max_num_batched_tokens=8192, max_model_len=4096, gpu_memory_utilization=0.85)
        self.mech = Mechanism.from_config(self.cfg)

    def test_load_slo_config_and_passing_preflight(self):
        window_s, targets = load_slo_config(Path("configs/slos.yaml"))
        self.assertEqual(window_s, 10.0)
        self.assertIn("ChatGPT-API log", targets)
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteAuditStore(Path(tmp) / "audit.sqlite")
            res = run_preflight(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=self.cfg, audit_store=store)
            self.assertTrue(res.ok)
            self.assertEqual(res.errors, ())
            self.assertEqual(len(store.query()), 1)

    def test_mechanism_mismatch_is_reported_and_audited(self):
        bad_cfg = dict(self.cfg, gpu_name="H100")
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteAuditStore(Path(tmp) / "audit.sqlite")
            res = run_preflight(slo_path=Path("configs/slos.yaml"), expected_mechanism=self.mech, live_config=bad_cfg, audit_store=store)
            self.assertFalse(res.ok)
            self.assertTrue(any("gpu_name" in err for err in res.errors))
            records = store.query()
            self.assertEqual(len(records), 1)
            self.assertFalse(records[0].payload["ok"])


if __name__ == "__main__":
    unittest.main()
