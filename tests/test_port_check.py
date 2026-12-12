import socket
import time

import pytest

from b200.port_check import port_free, wait_port_free


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_time_wait_does_not_block_probe():
    port = free_port()
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen()
    client = socket.create_connection(("127.0.0.1", port))
    accepted, _ = server.accept()
    accepted.close()  # server side closes first, as on gateway shutdown -> TIME_WAIT
    time.sleep(0.1)
    client.close()
    server.close()
    assert port_free("127.0.0.1", port)


def test_live_listener_is_detected():
    port = free_port()
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen()
        assert not port_free("127.0.0.1", port)


def test_wait_times_out_with_clear_message():
    port = free_port()
    now = [0.0]
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen()
        with pytest.raises(RuntimeError, match=f"port {port} still in use after 30 s"):
            wait_port_free("127.0.0.1", port, timeout=30, clock=lambda: now[0],
                           sleep=lambda s: now.__setitem__(0, now[0] + s))


def test_wait_returns_when_port_frees():
    port = free_port()
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", port))
    listener.listen()
    calls = []

    def sleep(seconds):
        calls.append(seconds)
        listener.close()

    wait_port_free("127.0.0.1", port, timeout=30, sleep=sleep)
    assert calls == [1.0]
