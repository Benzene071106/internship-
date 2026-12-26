"""Does one Gateway stay healthy for eight hours in front of real vLLM? Plan and pass marks: docs/evidence/long_soak_prereg.md.

    python -m stress.long_soak --base http://127.0.0.1:8000 --model NAME --pid PID --out DIR   # up to 8 hours, 512 slots
    python -m stress.long_soak --score DIR                                                     # reads every attempt in DIR
    python -m stress.long_soak --rehearse --minutes 5 --hour 60 --out /tmp/soak                # a stand-in, judges nothing

It uses a vLLM that somebody else started, and stops only its own Gateway. SIGTERM ends it within seconds. Whatever was measured
until then is in DIR/attempt-*/report.json. DIR/result.json exists once memory can be judged, or when the time is over.
Exit code: 0 pass, 1 fail, 2 stopped too early to judge memory.
"""
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import random
import signal
from statistics import median
import sys
from time import monotonic, time
from uuid import uuid4

import aiohttp
import yaml

from stress.fair_queue_gpu import ROOT, alive, finish, gateway, new_folder, options, p95, raise_file_limit, ready, server
from stress.gateway_stress import resources
from stress.scorecard_gpu import descendants

# team: (requests per second, prompt tokens, output tokens, streamed, share of clients that hang up after the first piece)
TEAMS = {"chat": (6, 286, 128, True, 0.05), "long-prompts": (0.3, 3030, 64, True, 0), "long-answers": (1, 46, 600, True, 0),
         "whole-answers": (1, 286, 64, False, 0), "capped": (2, 46, 64, True, 0)}
SETTINGS = {"group_limits": {"capped": 1}, "fair_queue": {"max_pending_tokens": 16384}}  # "capped" is refused now and then.
POLICY = {"daily_token_budget": {"chat": 10 ** 9}, "tokens_per_minute": {"chat": 10 ** 7}}  # Counted, and never reached.
WAIT_S, SAMPLE_S, LOST_S = 120, 15, 30
LATEST_END = 1798596000  # 30 December 2026, 07:30 IST. The runner can give an earlier end in END_BY.

# Pass marks, fixed before the run.
GROWTH_MIB = 1.0       # Memory per hour, between the first and the last third of what follows the first hour.
JUDGED_AFTER_H = 4     # Before that, one step of Python's allocator looks like a leak.
FILES = 20             # More files open in the last third than in the first.
FAILED = 1 / 10_000    # Requests that neither got their whole answer, nor were refused by the limit of their own team.


async def ask(client, url, model, team, trace):
    """One request. Returns its outcome and the seconds to the first piece."""
    _, prompt, output, stream, hang_ups = TEAMS[team]
    body = {"model": model, "prompt": [random.randrange(1000, 30000) for _ in range(prompt)], "max_tokens": output, "min_tokens": output,
            "ignore_eos": True, "temperature": 0, "stream": stream}
    began, first = monotonic(), None
    try:
        async with client.post(url + "/v1/completions", json=body, headers={"X-Group": team, "X-Trace-Id": trace}) as reply:
            if reply.status != 200:
                return ("refused" if reply.status == 429 and team == "capped" else f"status {reply.status}"), None
            if not stream:
                return ("ok" if (await reply.json())["usage"]["completion_tokens"] == output else "wrong answer"), None
            tail = b""
            async for piece in reply.content.iter_any():
                if first is None:
                    first = monotonic() - began
                    if random.random() < hang_ups:
                        reply.close()
                        return "hung_up", first
                tail = (tail + piece)[-64:]
            return "ok" if b"data: [DONE]" in tail else "cut_off", first
    except (aiohttp.ClientError, TimeoutError):
        return "no answer" if first is None else "cut_off", first


class Books:
    """What the clients saw, compared with what the Gateway wrote down. It forgets what matched."""

    def __init__(self, path, count_prompt):
        self.path, self.count_prompt, self.read = path, count_prompt, 0
        self.asking, self.seen, self.rows = {}, {}, {}  # by trace
        self.outcomes, self.wrong, self.examples = Counter(), Counter({"lost": 0, "differs": 0, "twice or unknown": 0, "missing numbers": 0}), []
        self.last = 0

    def note(self, what, trace, detail):
        self.wrong[what] += 1
        if len(self.examples) < 50:
            self.examples.append([what, trace, detail])

    def settle(self, trace, row):
        team, outcome, _ = self.seen.pop(trace)
        self.outcomes[outcome] += 1
        if row is None:
            if outcome != "no answer":  # Perhaps it never reached the Gateway. It counts as a failed request.
                self.note("lost", trace, outcome)
            return
        _, prompt, output, *_ = TEAMS[team]
        right = {"ok": row["status"] == "ok" and row["output_tokens"] == output and row["prompt_tokens"] in ((prompt,) if self.count_prompt else (prompt, 8)),
                 "refused": row["http_code"] == 429}
        if row["group"] != team or not right.get(outcome, True):
            self.note("differs", trace, f"{outcome}, but the row says {row['status']}, {row['http_code']}, {row['prompt_tokens']} + {row['output_tokens']}")

    def compare(self, now):
        with self.path.open("rb") as stream:
            stream.seek(self.read)
            data = stream.read()
        data = data[:data.rfind(b"\n") + 1]
        self.read += len(data)
        for line in data.splitlines():
            row = json.loads(line)
            if row["seq"] != self.last + 1:  # The Gateway numbers its rows, also those that it could not write.
                self.note("missing numbers", row["trace_id"], f"{row['seq']} after {self.last}")
            self.last = row["seq"]
            if row["trace_id"] in self.rows or not (row["trace_id"] in self.asking or row["trace_id"] in self.seen):
                self.note("twice or unknown", row["trace_id"], row["status"])
            else:
                self.rows[row["trace_id"]] = row
        for trace, (_, _, ended) in list(self.seen.items()):
            if trace in self.rows:
                self.settle(trace, self.rows.pop(trace))
            elif now - ended > LOST_S:
                self.settle(trace, None)

    def close(self, now, cutoff):
        """Requests that ended after `cutoff` do not count: the Gateway was being stopped while they ran."""
        for trace in [trace for trace, (_, _, ended) in self.seen.items() if ended > cutoff]:
            self.asking[trace] = self.seen.pop(trace)[0]
        self.compare(now + LOST_S + 1)


def growth(samples, name, hour):
    """How much a value rises in an hour, and its rise in all, between the thirds of what follows the first hour. None if too short."""
    if not samples or samples[-1]["at_s"] < JUDGED_AFTER_H * hour:
        return None
    late = [row for row in samples if row["at_s"] >= hour]
    first, last = late[:len(late) // 3], late[-(len(late) // 3):]
    rise = median(row[name] for row in last) - median(row[name] for row in first)
    return rise / ((median(row["at_s"] for row in last) - median(row["at_s"] for row in first)) / hour), rise


def judge(reports):
    """Requests and rows of all attempts together, memory and files of the longest one."""
    outcomes, rows = Counter(), Counter()
    for report in reports:
        outcomes.update(report["outcomes"])
        rows.update(report["rows"])
    total = sum(outcomes.values())
    failed = total - outcomes["ok"] - outcomes["hung_up"] - outcomes["refused"]
    longest = max(reports, key=lambda report: report["minutes"], default={})
    values = [("failed requests, share of all", failed / total if total else None, FAILED), *((f"log rows: {name}", rows[name], 0) for name in sorted(rows)),
              ("requests left over in a Gateway that has nothing to do", sum(report["left_over"] or 0 for report in reports), 0),
              ("memory of the Gateway, MiB per hour", longest.get("memory_mib_per_hour"), GROWTH_MIB), ("open files, rise", longest.get("files_rise"), FILES)]
    checks = [{"check": name, "value": value, "limit": limit, "passed": None if value is None else value <= limit} for name, value, limit in values]
    passed = [row["passed"] for row in checks]
    return {"verdict": "FAIL" if False in passed else "NOT COMPLETE" if None in passed else "PASS", "requests": total, "failed": failed, "checks": checks,
            "hours": sum(report["minutes"] for report in reports) / 60}


async def attempt(args, out, until):
    """Measure until `until`, or until somebody stops it. Returns the report."""
    stop, loop = asyncio.Event(), asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, stop.set)
    (out / "policy.yaml").write_text(yaml.safe_dump(POLICY), encoding="utf-8")
    first, late, samples, sample_s = {}, 0.0, [], max(1.0, SAMPLE_S * args.hour / 3600)

    async with server(args, out, {"FAKE_READ_PER_TICK": "1000"}) as base, aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(limit=0), timeout=aiohttp.ClientTimeout(total=WAIT_S)) as client:
        program = gateway(out, "gateway", base, auth="off", policy_path=str(out / "policy.yaml"), **SETTINGS)
        await program.start()
        tasks, url = set(), f"http://{program.address}"
        try:
            await ready(client, program)
            books, began = Books(out / "gateway.jsonl", not args.rehearse), monotonic()

            async def request(team):
                trace = str(uuid4())
                books.asking[trace] = team
                outcome, ttft = await ask(client, url, args.model, team, trace)
                del books.asking[trace]
                books.seen[trace] = (team, outcome, monotonic())
                if ttft is not None and team == "chat":
                    first.setdefault(int((monotonic() - began) / args.hour), []).append(ttft)

            async def send(team):
                nonlocal late
                due = began
                while True:
                    due += random.expovariate(TEAMS[team][0] * args.load)
                    await asyncio.sleep(max(0, due - monotonic()))
                    late = max(late, monotonic() - due)
                    task = asyncio.create_task(request(team))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)

            async def text():
                async with client.get(url + "/metrics") as reply:
                    return await reply.text()

            def report(ended, left_over=None):
                memory, files = (growth(samples, name, args.hour) for name in ("rss_mib", "fds"))
                found = {"attempt": out.name, "rehearsal": args.rehearse, "minutes": round((monotonic() - began) / 60, 2), "ended": ended, "outcomes": dict(books.outcomes),
                         "rows": dict(books.wrong), "examples": books.examples, "left_over": left_over,
                         "memory_mib_per_hour": memory and round(memory[0], 3), "files_rise": files and files[1],
                         "memory_mib": [round(row["rss_mib"], 1) for row in samples[::max(1, len(samples) // 60)]], "last_sample": samples[-1] if samples else None,
                         "chat_ttft_p95_s_by_hour": [round(p95(values), 3) for _, values in sorted(first.items())], "client_late_s": round(late, 2),
                         "vllm_log": args.vllm_log}
                (out / "report.tmp").write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")
                (out / "report.tmp").replace(out / "report.json")
                return found

            senders = [asyncio.create_task(send(team)) for team in TEAMS]
            ended = "time"
            with (out / "samples.jsonl").open("w", encoding="utf-8") as stream:
                while time() < until:
                    try:
                        await asyncio.wait_for(stop.wait(), min(sample_s, max(0.1, until - time())))
                        ended = "stopped"
                        break
                    except TimeoutError:
                        pass
                    for task in senders:
                        if task.done():
                            task.result()  # Raises what went wrong in the test itself.
                    if (args.pid and not alive(args.pid)) or program.child.returncode is not None:
                        ended = "vLLM is gone" if program.child.returncode is None else "the Gateway is gone"
                        break
                    books.compare(monotonic())
                    row = {"at_s": monotonic() - began, **resources(program.child.pid), "metric_lines": (await text()).count("\n"), "asking": len(books.asking)}
                    if args.pid:
                        row["vllm_rss_mib"] = sum((resources(pid) or {}).get("rss_mib", 0) for pid in (args.pid, *descendants(args.pid)))
                    samples.append(row)
                    stream.write(json.dumps(row) + "\n")
                    stream.flush()
                    if len(samples) % 20 == 0:
                        found = report("still running")
                        print(json.dumps({key: found[key] for key in ("minutes", "outcomes", "rows", "last_sample")}), flush=True)
            for task in senders:
                task.cancel()
            left_over = None
            if ended == "time":
                await asyncio.gather(*tasks)
                await asyncio.sleep(2)
                left_over = sum(float(line.split()[-1]) for line in (await text()).splitlines() if line.startswith("gateway_inflight{"))
                cutoff = monotonic()
            else:
                cutoff = monotonic() - (sample_s + 5 if ended != "stopped" else 5)
                for task in list(tasks):
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            await program.stop(kill=stop.is_set())
        books.close(monotonic(), cutoff)
        return report(ended, left_over)


async def main(args):
    raise_file_limit()
    until = min(time() + args.minutes * 60, float(os.environ.get("END_BY", f"@{LATEST_END}").lstrip("@")) if not args.rehearse else float("inf"))
    if until - time() < 1200 and not args.rehearse:
        print("less than 20 minutes are left, so it does not start")
        return 2
    report = await attempt(args, new_folder(args.out), until)
    print(json.dumps({key: value for key, value in report.items() if key not in ("memory_mib", "examples")}, indent=1))
    if report["ended"] != "time" and report["memory_mib_per_hour"] is None:
        print(f"{report['ended']} after {report['minutes']} minutes: too early to judge memory. What was measured is in {report['attempt']}/report.json")
        return 2
    return finish(args.out, {"reasons": [], **judge([report]), "report": report}, args.rehearse)


def score(folder):
    reports = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(folder.glob("attempt-*/report.json"))]
    result = judge([report for report in reports if not report["rehearsal"]])
    result["attempts"] = [{key: report[key] for key in ("attempt", "minutes", "ended", "outcomes", "chat_ttft_p95_s_by_hour", "examples")} for report in reports]
    print(json.dumps(result, indent=1))
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--score"]:
        sys.exit(score(Path(sys.argv[2]).expanduser()))
    parser = options(__doc__)
    parser.add_argument("--minutes", type=float, default=480)
    parser.add_argument("--hour", type=float, default=3600, help="with --rehearse: seconds that count as an hour")
    parser.add_argument("--load", type=float, default=1, help="with --rehearse: times the requests per second")
    chosen = parser.parse_args()
    if chosen.rehearse == bool(chosen.base):
        parser.error("give --base or --rehearse")
    if not chosen.rehearse and (chosen.hour != 3600 or chosen.load != 1):
        parser.error("--hour and --load are for rehearsals; the plan is fixed")
    os.chdir(ROOT)
    sys.exit(asyncio.run(main(chosen)))
