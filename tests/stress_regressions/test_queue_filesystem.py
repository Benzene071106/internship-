import errno

import pytest

from stress.queue_stress import injected_write


@pytest.mark.xfail(strict=True, reason="Q-ST-01")
def test_status_write_error_returns_a_controlled_failure(tmp_path):
    assert injected_write(tmp_path / "out", errno.ENOSPC) != 0
