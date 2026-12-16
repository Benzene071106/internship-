import io
from contextlib import redirect_stdout
import unittest
from unittest.mock import patch

from scripts import check_imports

class TestCheckImports(unittest.TestCase):
    def test_modules_filters_skips_and_sorts(self):
        fake_files = "tests/test_foo.py\nscripts/conftest.py\ngateway/__main__.py\ntwin/f4_trend.py\nscripts/usage_report.py\n"
        with patch("scripts.check_imports.subprocess.check_output", return_value=fake_files):
            self.assertEqual(check_imports.modules(), ["scripts.usage_report", "twin.f4_trend"])

    def test_main_allows_serving_only_and_catches_failures(self):
        def fake_import(name):
            if name == "mod_ok":
                return object()
            if name == "mod_vllm":
                raise ModuleNotFoundError("No module named vllm", name="vllm")
            if name == "mod_bad":
                raise ModuleNotFoundError("No module named missing_pkg", name="missing_pkg")
            raise RuntimeError("boom")

        buf_ok = io.StringIO()
        with patch("scripts.check_imports.modules", return_value=["mod_ok", "mod_vllm"]), patch("scripts.check_imports.importlib.import_module", side_effect=fake_import), redirect_stdout(buf_ok):
            self.assertEqual(check_imports.main(), 0)
        self.assertIn("serving-only, allowed: mod_vllm (needs vllm)", buf_ok.getvalue())

        buf_err = io.StringIO()
        with patch("scripts.check_imports.modules", return_value=["mod_ok", "mod_bad", "mod_boom"]), patch("scripts.check_imports.importlib.import_module", side_effect=fake_import), redirect_stdout(buf_err):
            self.assertEqual(check_imports.main(), 1)
        out_err = buf_err.getvalue()
        self.assertIn("FAIL mod_bad: missing package 'missing_pkg'" , out_err)
        self.assertIn("FAIL mod_boom: RuntimeError: boom", out_err)

if __name__ == "__main__":
    unittest.main()
