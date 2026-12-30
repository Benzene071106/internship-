"""The PostgreSQL server of one test."""
import signal

import pytest

from stress.postgres import PROGRAMS, Postgres


@pytest.fixture
def postgres(tmp_path):
    pytest.importorskip("asyncpg")
    if not PROGRAMS:
        pytest.skip("PostgreSQL is not installed")
    folder = tmp_path / "postgres"
    folder.mkdir()
    server = Postgres(folder)
    server.create()
    server.start()
    yield server
    if (server.data / "postmaster.pid").exists():
        server.signal(signal.SIGCONT)
        server.kill()
