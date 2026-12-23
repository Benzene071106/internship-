import asyncio
from argparse import Namespace
import json
import sys

import pytest

import gateway.app
from stress import security_gpu
from stress.security_gpu import main, refuse_a_clash


@pytest.mark.parametrize("running, waiting, used, starts", [
    ("", "", 936, True), ("", "7 bash queue_j7.sh", 936, False), ("", "7 bash queue_j7.sh", 15324, True),
    ("8 python3 -m b200.f1_clean_sweep", "", 15324, False),
])
def test_it_never_takes_the_gpu_from_j7(monkeypatch, running, waiting, used, starts):
    monkeypatch.setattr(security_gpu, "ours", lambda pattern: waiting if "queue_j7" in pattern else running)
    if starts:
        refuse_a_clash({"memory_used_mib": used})
    else:
        with pytest.raises(SystemExit):
            refuse_a_clash({"memory_used_mib": used})


@pytest.mark.skipif(sys.platform != "linux", reason="uses process groups, as on the GPU host")
@pytest.mark.parametrize("broken", [False, True])
def test_rehearsal_passes_and_a_shared_cache_or_a_lost_count_fails(tmp_path, monkeypatch, broken):
    if broken:
        monkeypatch.setattr(gateway.app, "isolate", lambda body, tenant: None)
        monkeypatch.setattr(gateway.app.Usage, "total", lambda self, name: None)
    code = asyncio.run(main(Namespace(out=tmp_path / "functional-security", rehearse=True)))
    checks = json.loads((tmp_path / "functional-security/security.json").read_text())["checks"]
    assert code == broken and [row["passed"] for row in checks] == ([True, True, False, True, False, False, False] if broken else [True] * 7)
