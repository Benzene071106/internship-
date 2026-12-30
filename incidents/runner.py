"""Run approved remedies on the host where their commands work. See docs/remediation.md.

    python -m incidents.runner --url http://127.0.0.1:8010 --key-file ~/.ops-runner-key --catalog configs/remedies.yaml

The key needs the scope "runner": it can fetch, start and finish what is approved, and can approve nothing. The runner has its
own copy of the catalog and refuses whatever is not in it, so a broken or stolen notifier cannot make it run anything else.
Commands run without a shell, one remedy at a time. A remedy starts at most once: after a crash nothing is repeated.
"""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
import signal
import sys

import aiohttp

from incidents.remedies import MAX_OUTPUT, check_params, digest, fill, read_catalog

POLL_S, CHECK_EVERY_S = 2, 2
KEPT = ("PATH", "HOME", "LANG", "SYSTEMROOT", "TEMP", "TMP", "KUBECONFIG", "XDG_RUNTIME_DIR")  # No secrets of this process.


async def command(argv, timeout_s):
    """Return (worked, what it printed). A command that takes too long is ended with everything that it started."""
    try:
        process = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            env={name: os.environ[name] for name in KEPT if name in os.environ}, start_new_session=True)
    except OSError as error:
        return False, f"could not start ({type(error).__name__})"
    printed, late = bytearray(), False

    async def read():
        while chunk := await process.stdout.read(4096):
            printed.extend(chunk)
            del printed[:-MAX_OUTPUT]  # The end says more than the beginning.
        await process.wait()
    try:
        await asyncio.wait_for(read(), timeout_s)
        worked, why = process.returncode == 0, "" if process.returncode == 0 else f"exit status {process.returncode}"
    except asyncio.TimeoutError:
        worked, why, late = False, f"stopped after {timeout_s} s", True
    finally:
        if late or process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGKILL) if hasattr(os, "killpg") else process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
    text = "".join(c if c.isprintable() or c == "\n" else " " for c in printed.decode("utf-8", "replace")).strip()
    return worked, "\n".join(filter(None, (text, why)))


async def carry_out(item, values):
    """Run, check, and undo what did not help. Return (state, output)."""
    timeout_s, log = item["timeout_seconds"], []

    async def all_of(name):
        for argv in item[name]:
            worked, output = await command(fill(argv, values), timeout_s)
            log.append(f"$ {' '.join(fill(argv, values))}\n{output}".strip())
            if not worked:
                return False
        return True

    async def recovered():
        if not item["check"]:
            return True
        end = asyncio.get_running_loop().time() + item["check_seconds"]
        while True:
            worked, output = await command(fill(item["check"], values), timeout_s)
            if worked or asyncio.get_running_loop().time() >= end:
                log.append(f"check: {'passed' if worked else 'did not pass'} {output}".strip())
                return worked
            await asyncio.sleep(CHECK_EVERY_S)
    if await all_of("run") and await recovered():
        state = "DONE"
    elif item["undo"]:
        log.append("undoing it")
        state = "UNDONE" if await all_of("undo") else "FAILED"
    else:
        state = "FAILED"
    text = "\n".join(log)
    return state, text if len(text) <= MAX_OUTPUT else "... " + text[-(MAX_OUTPUT - 4):]


class Runner:
    def __init__(self, url, key, catalog):
        self.url, self.catalog = url.rstrip("/"), catalog
        self.headers = {"Authorization": f"Bearer {key}"}
        self.refused = set()

    async def post(self, session, entry, step, body=None):
        async with session.post(f"{self.url}/incidents/{entry['incident']}/remedies/{entry['id']}/{step}", json=body or {}) as reply:
            return reply.status

    def values(self, entry):
        """What this copy of the catalog says about an entry of the notifier. Raises ValueError if the two do not agree."""
        item = self.catalog.get(entry["name"])
        if item is None or digest(item, check_params(item, entry["params"])) != entry["digest"]:
            raise ValueError("this runner's catalog does not have it, or has it differently")
        if item["changes"] and len(set(entry["approvals"])) < item["approvals"]:
            raise ValueError("it does not have enough approvals")
        values = {**entry["params"], "incident": entry["incident"], "group": entry["group"], "approver": (entry["approvals"] or [""])[-1]}
        if any(value.startswith("-") for name, value in values.items() if (name, value) != ("group", "-")):
            raise ValueError("a value looks like an option")
        return item, values

    async def once(self, session):
        """Do what waits now. Return how many remedies ran."""
        async with session.get(self.url + "/remedies") as reply:
            reply.raise_for_status()
            waiting = (await reply.json())["waiting"]
        for entry in waiting:
            name = entry["incident"], entry["id"]
            try:
                item, values = self.values(entry)
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                if name not in self.refused:
                    print(f"runner: refused {entry.get('name')} ({error})", file=sys.stderr, flush=True)
                self.refused.add(name)
                continue
            if await self.post(session, entry, "start") != 200:
                continue
            state, output = await carry_out(item, values)
            print(f"runner: {entry['name']} for {entry['incident']}: {state}", flush=True)
            while True:  # The commands have run, so the notifier has to hear of it, also after an outage.
                try:
                    status = await self.post(session, entry, "finish", {"state": state, "output": output})
                    if status < 500 and status not in (401, 403):
                        break
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    pass
                await asyncio.sleep(POLL_S)
            return 1  # Ask again: what was allowed before this one may not be allowed any more.
        return 0

    async def run(self):
        away = False
        async with aiohttp.ClientSession(headers=self.headers, timeout=aiohttp.ClientTimeout(total=10)) as session:
            while True:
                try:
                    if await self.once(session):
                        continue
                    away = False
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError) as error:
                    if not away:
                        print(f"runner: the notifier does not answer ({type(error).__name__})", file=sys.stderr, flush=True)
                    away = True
                await asyncio.sleep(POLL_S)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="http://127.0.0.1:8010")
    parser.add_argument("--key-file", required=True, type=Path)
    parser.add_argument("--catalog", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        runner = Runner(args.url, args.key_file.read_text(encoding="utf-8").strip(), read_catalog(args.catalog))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    try:
        asyncio.run(runner.run())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
