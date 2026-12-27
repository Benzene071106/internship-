"""A throw-away PostgreSQL server for tests and drills that kill it. Needs the PostgreSQL programs of a Debian or Ubuntu package,
or their folder in POSTGRES_BIN."""
from glob import glob
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess

PROGRAMS = [os.environ["POSTGRES_BIN"]] if "POSTGRES_BIN" in os.environ else sorted(glob("/usr/lib/postgresql/*/bin"))


class Postgres:
    def __init__(self, folder):
        self.folder, self.data = folder, folder / "data"
        self.user = "nobody" if os.geteuid() == 0 else None  # PostgreSQL refuses to run as root.
        if self.user:
            shutil.chown(folder, self.user)
            for parent in folder.parents:
                if parent.stat().st_uid == 0 and parent != Path("/") and not parent.stat().st_mode & 0o001:
                    parent.chmod(parent.stat().st_mode | 0o011)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"postgresql://ops@127.0.0.1:{self.port}/postgres"

    def create(self):
        self.run("initdb", "-D", self.data, "-U", "ops", "-A", "trust", "--no-sync")

    def program(self, name):
        return f"{PROGRAMS[-1]}/{name}"

    def command(self, *command):
        return subprocess.run([*map(str, command)], check=True, user=self.user, cwd=self.folder, stdout=subprocess.PIPE, text=True).stdout

    def run(self, name, *arguments):
        self.command(self.program(name), *arguments)

    def query(self, sql):
        return self.command(self.program("psql"), self.url, "-XAtc", sql).strip()

    def start(self, options=""):
        self.run("pg_ctl", "-D", self.data, "-w", "-l", self.folder / "log", "-o",
                 f"-p {self.port} -k {self.folder} -c listen_addresses=127.0.0.1 {options}", "start")

    def kill(self):
        """As when the server loses power: no clean shutdown."""
        self.run("pg_ctl", "-D", self.data, "-m", "immediate", "-w", "stop")

    def signal(self, number):
        """SIGSTOP leaves connections open and unanswered, like a network that drops packets."""
        pid = int((self.data / "postmaster.pid").read_text().split()[0])
        group = subprocess.run(["ps", "-o", "pid=", "--ppid", str(pid)], capture_output=True, text=True).stdout.split()
        for process in (pid, *map(int, group)):
            os.kill(process, number)
