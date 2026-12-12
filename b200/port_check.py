"""Wait until a local TCP port can be bound by a new listener.

The gateway (aiohttp) binds with SO_REUSEADDR, so connections left in
TIME_WAIT after the previous gateway shut down do not stop it from starting.
The old pre-start probe bound WITHOUT SO_REUSEADDR and therefore failed on
those TIME_WAIT sockets (night run 2026-12-12, gateway c20-direct_2,
"OSError [Errno 98] Address already in use"). This probe binds the same way
the gateway does, so it still fails when a real process is listening.
"""
import errno
import socket
import subprocess
import time


def port_free(host, port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return False
            raise
    return True


def listener_info(port):
    try:
        out = subprocess.run(["ss", "-ltnp", f"sport = :{port}"], capture_output=True,
                             text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown (ss unavailable)"
    lines = out.splitlines()[1:]
    return "; ".join(lines) or "no listener shown by ss"


def wait_port_free(host, port, timeout=30.0, interval=1.0, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + timeout
    while not port_free(host, port):
        if clock() >= deadline:
            raise RuntimeError(f"port {port} still in use after {timeout:.0f} s: {listener_info(port)}")
        sleep(interval)
