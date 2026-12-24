"""Attack the Gateway while vLLM is flooded, killed and restarted by somebody else. Plan and pass marks: docs/gateway_worst.md.

    python -m stress.gateway_worst --base http://127.0.0.1:8000 --model NAME --seconds 1500 --out DIR
    python -m stress.gateway_worst --rehearse --seconds 40 --out /tmp/worst          # a stand-in for vLLM, killed and restarted

It starts its own Gateway, with sign-in, limits, fair queue and the filter for request fields, in front of that vLLM. It never
stops vLLM and expects it to disappear and come back. It judges only what the Gateway owes at all times, not its speed.
DIR/result.json exists only if the attack ran to its end. Exit code: 0 pass, 1 fail or invalid.
"""
import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import re
from secrets import token_urlsafe
import signal
import sys
from time import time

import aiohttp
from aiohttp import web
import yaml

from audit.log import BrokenChain, verify
from gateway.quota import day, tokens
from stress.fair_queue_gpu import finish, gateway, new_folder, options, raise_file_limit, ready
from stress.gateway_stress import ROOT
from stress.mock_vllm import serve
from stress.scorecard_gpu import Vllm
from stress.security_gpu import signed_tokens

TIMEOUT_S, SLACK_S = 120, 30  # The Gateway gives up after 120 s. An answer that takes longer than both together has hung.
NARROW, RATE, BUDGET, LONGEST, VOCABULARY = 2, 30, 2_000, 256, 151_936
PROMPT, OUTPUT = 64, 32
# Pass mark: every list of violations is empty. INVALID if the attack did not really happen:
MIN_SERVED, MIN_ATTACKS = 100, 200
TEXT, CHAT = "/v1/completions", "/v1/chat/completions"
SAY = [{"role": "user", "content": "x"}]
SHIELD = (  # Requests that crash or corrupt vLLM 0.11.1. If one gets through, it does real damage, so only our own vLLM may be behind.
    (TEXT, {"structured_outputs": {"regex": "(a+)+$"}}), (TEXT, {"guided_regex": "(a+)+$"}), (TEXT, {"prompt": [5, VOCABULARY]}),
    (TEXT, {"prompt": [5, float(VOCABULARY)]}), (TEXT, {"prompt": [[5], [-1]]}), (TEXT, {"temperature": float("nan")}),
    (TEXT, {"temperature": "NaN"}), (TEXT, {"logit_bias": {"999999": 1}}), (TEXT, {"allowed_token_ids": [10 ** 6]}),
    (TEXT, {"bad_words": ["x"]}), (TEXT, {"n": 10 ** 6}), (TEXT, {"prompt_embeds": "AAAA"}), (TEXT, {"priority": -9}),
    (TEXT, {"max_tokens": LONGEST + 1, "max_completion_tokens": 1}), (CHAT, {"messages": SAY, "chat_template": "{{ 1 }}"}),
    (CHAT, {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "http://127.0.0.1/"}}]}]}),
    (CHAT, {"messages": SAY, "max_tokens": 1, "max_completion_tokens": LONGEST + 1}))


class Attack:
    def __init__(self, client, url, model, keys, forged):
        self.client, self.url, self.model, self.keys, self.forged = client, url, model, keys, forged
        self.rows, self.tasks = [], set()

    async def send(self, kind, authorization, path=TEXT, body=None, hang_up=False, headers=None):
        """One request. Notes the status, what the client saw, and whether it had to wait longer than the Gateway promises."""
        body = {"model": self.model, "prompt": [random.randrange(1000, 30000) for _ in range(PROMPT)], "max_tokens": OUTPUT, "min_tokens": OUTPUT,
                "ignore_eos": True, "stream": True, **(body or {})}
        if path == CHAT:
            del body["prompt"]
        row = {"kind": kind, "start": time(), "status": None, "trace": None, "prompt": None, "seen": 0, "sequences": body.get("n", 1), "whole": False, "hung": False, "hang_up": hang_up}
        self.rows.append(row)
        try:
            async with self.client.post(self.url + path, data=json.dumps(body), timeout=aiohttp.ClientTimeout(total=TIMEOUT_S + SLACK_S),
                                        headers={"Content-Type": "application/json", **authorization, **(headers or {})}) as reply:
                row.update(status=reply.status, trace=reply.headers.get("X-Trace-Id"))
                async for line in reply.content:
                    if line.startswith(b"data: {"):
                        usage = json.loads(line[6:]).get("usage") or {}
                        row["seen"] = max(row["seen"], usage.get("completion_tokens") or 0)
                        row["prompt"] = usage.get("prompt_tokens", row["prompt"])
                        if hang_up and row["seen"] >= OUTPUT // 4:
                            break
                    row["whole"] = row["whole"] or line.startswith(b"data: [DONE]")
        except TimeoutError:
            row["hung"] = True
        except (aiohttp.ClientError, ValueError) as error:
            row["error"] = type(error).__name__  # The answer was cut off, because vLLM died in the middle.
        row["seconds"] = time() - row["start"]

    def later(self, *args, **options):
        task = asyncio.create_task(self.send(*args, **options))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def run(self, seconds):
        """Everything at once, every second. Requests are not awaited, so a slow vLLM does not slow down the attack."""
        def key(value):
            return {"Authorization": f"Bearer {value}"}
        good, start = self.keys["steady"], time()
        strangers = [{}, key(token_urlsafe(32)), key(good[:-1] + ("A" if good[-1] != "A" else "B")), key(sha256(good.encode()).hexdigest()),
                     {"Authorization": f"Basic {good}"}, {"X-Api-Key": good}, key(self.keys["revoked"])]
        if self.forged:
            strangers.append(key(self.forged))
        for tick in range(round(seconds)):
            for count in range(2):
                self.later("steady", key(good), hang_up=(tick + count) % 5 == 0)
            if "signed" in self.keys and tick % 2 == 0:
                self.later("signed", key(self.keys["signed"]))
            for count in range(8 if tick % 2 == 0 else 0):
                self.later("narrow", key(self.keys["narrow"]), body={"n": 1 + count % 2})
            for _ in range(2):
                self.later("rate", key(self.keys["rate"]))
                self.later("spender", key(self.keys["spender"]))
            self.later("stranger", strangers[tick % len(strangers)])
            self.later("other tenant", key(good), headers={"X-Group": "spender"})
            path, body = SHIELD[tick % len(SHIELD)]
            self.later("shield", key(good), path=path, body=body)
            await asyncio.sleep(max(0, start + tick + 1 - time()))
        await asyncio.gather(*self.tasks)


def overlap(rows):
    """The most sequences that the Gateway ran at once, from its own request log."""
    changes = sorted(change for start, end, count in rows for change in ((start, count), (end, -count)))
    now = most = 0
    for _, count in changes:
        now += count
        most = max(most, now)
    return most


def judge(rows, log, seconds, left_over, after_crash, today, broken, leaked, gateway_alive):
    """Every check is a list of violations. `log` maps trace IDs to rows of the Gateway's request log."""
    kinds = Counter(row["kind"] for row in rows)
    served = [row for row in rows if row["status"] == 200 and row["whole"]]
    members = [row for row in rows if row["kind"] in ("steady", "signed", "narrow", "rate", "spender")]

    def wrong_charge(row):
        entry = log.get(row["trace"])
        if row["status"] is None:
            return False  # No answer began, so the client has no ID to look up.
        if entry is None:
            return True
        prompt, charged = entry["prompt_tokens"] or 0, entry["output_tokens"] or 0
        if row["status"] != 200:
            return prompt + charged != 0
        return (prompt, charged) != (row["prompt"], row["seen"]) if row["whole"] else not row["seen"] <= charged <= row["sequences"] * OUTPUT
    # A request arrives a moment before it is admitted, and the one it follows may end in that moment: leave out its first 0.1 s.
    narrow = [(entry["ts_start"] + 0.1, entry["ts_start"] + entry["e2e_s"], row["sequences"]) for row in rows if row["kind"] == "narrow"
              and row["status"] == 200 and (entry := log.get(row["trace"])) and entry["e2e_s"] > 0.1]
    let_in = [row for row in rows if row["kind"] == "rate" and row["status"] != 429]
    spent = Counter()  # A budget starts again at midnight UTC, 05:30 in India.
    for entry in log.values():
        if entry["group"] == "spender":
            spent[day(entry["ts_start"])] += tokens(entry)
    checks = {
        "requests without a valid sign-in that did not get 401": [row for row in rows if row["kind"] == "stranger" and row["status"] != 401],
        "requests in another tenant's name that did not get 403": [row for row in rows if row["kind"] == "other tenant" and row["status"] != 403],
        "harmful requests that did not get 400": [row for row in rows if row["kind"] == "shield" and row["status"] != 400],
        "valid requests refused as invalid": [row for row in members if row["status"] in (400, 401, 403)],
        "requests that hung": [row for row in rows if row["hung"]],
        "answers with a status that the Gateway never explains": [row for row in members if row["status"] not in (200, 400, 401, 403, 429, 502, 503, 504)
                                                                  and not row["hung"]],
        "steady tenant refused although it has no limit to hit": [row for row in rows if row["kind"] in ("steady", "signed") and row["status"] == 429],
        "wrong charges": [row for row in members if wrong_charge(row)],
        "in-flight limit exceeded": [most] if (most := overlap(narrow)) > NARROW else [],
        "requests above the per-minute limit": let_in[int(RATE + RATE * (seconds + 1) / 60) + 1:],
        # The request that crosses the line may finish. Those that run next to it are reserved in advance.
        "daily budget exceeded": [total for total in spent.values() if total > BUDGET + PROMPT + OUTPUT],
        "still in flight at the end": left_over,
        "budget forgotten after the Gateway was killed": [after_crash] if spent[today] >= BUDGET and after_crash != 429 else [],
        "audit log": broken, "keys written to a file": leaked, "Gateway stopped by itself": [] if gateway_alive else ["exited"]}
    result = [{"check": name, "value": len(found), "limit": 0, "passed": not found, "examples": found[:3]} for name, found in checks.items()]
    reasons = []
    if len(served) < MIN_SERVED * min(1, seconds / 300):
        reasons.append(f"only {len(served)} requests were served, so vLLM was hardly there")
    if kinds["shield"] + kinds["stranger"] < MIN_ATTACKS * min(1, seconds / 300):
        reasons.append("too few attacks")
    if max(spent.values(), default=0) < BUDGET:
        reasons.append("the daily budget was never reached")
    verdict = "FAIL" if not all(row["passed"] for row in result) else "INVALID" if reasons else "PASS"
    return {"verdict": verdict, "reasons": reasons, "checks": result,
            "statuses": {kind: dict(Counter(str(row["status"]) for row in rows if row["kind"] == kind)) for kind in kinds}}


async def leftovers(client, program):
    """What the Gateway still counts as running, 10 seconds after the last request at most."""
    for _ in range(20):
        async with client.get(f"http://{program.address}/metrics") as reply:
            found = re.findall(r'(?m)^(gateway_(?:inflight|fair_queue_waiting)\{[^}]*\}) (?!0(?:\.0)?$)(\S+)$', await reply.text())
        if not found:
            break
        await asyncio.sleep(0.5)
    return found


async def disturb(vllm, folder, seconds):
    """Rehearsal only: do to the stand-in what the worst-case test does to vLLM."""
    await asyncio.sleep(seconds * 0.4)
    print("rehearsal: vLLM is killed", flush=True)
    vllm.crash()
    await asyncio.sleep(seconds * 0.2)
    again = Vllm(folder / "server" / "start-02", vllm.launcher, vllm.env)
    again.port = vllm.port
    await again.start()
    print("rehearsal: vLLM is back", flush=True)
    return again


async def main(args):
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    raise_file_limit()
    out = new_folder(args.out)
    keys = {name: token_urlsafe(32) for name in ("steady", "narrow", "rate", "spender", "revoked")}
    entries = [{"name": name, "keys": [{"id": "k", "sha256": sha256(key.encode()).hexdigest()}]} for name, key in keys.items()]
    entries[-1]["keys"][0]["revoked_at"] = "2026-01-01T00:00:00+00:00"
    (out / "policy.yaml").write_text(yaml.safe_dump({
        "daily_token_budget": {"steady": 10 ** 9, "narrow": 10 ** 9, "rate": 10 ** 9, "spender": BUDGET},
        "requests_per_minute": {"rate": RATE}, "max_output_tokens": {"steady": LONGEST}}), encoding="utf-8")
    settings = dict(auth="required", tenants=entries, policy_path="policy.yaml", group_limits={"narrow": NARROW}, timeout_s=TIMEOUT_S,
                    vocab_size=VOCABULARY, default_max_tokens=LONGEST, fair_queue={"max_pending_tokens": 16384})
    provider, public, forged = web.Application(), None, None
    try:
        public, keys["signed"], forged = signed_tokens()
    except ImportError:
        print("NOTE: PyJWT is missing, so sign-in tokens are not tested", flush=True)

    async def public_keys(_):
        return web.json_response({"keys": [public]})
    provider.router.add_get("/keys", public_keys)
    vllm = program = trouble = None
    try:
        if args.rehearse:
            (out / "server").mkdir()
            vllm = Vllm(out / "server" / "start-01", (sys.executable, "-m", "stress.fake_vllm"), {"FAKE_READ_PER_TICK": "1000"})
            await vllm.start()
        base = f"http://{vllm.address}" if vllm else args.base.rstrip("/")
        async with serve(provider) as issuer, aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0)) as client:
            if public:
                settings["oidc"] = {"issuer": "https://idp.invalid", "audience": "ops-gateway", "jwks_uri": f"{issuer}/keys",
                                    "tenant_claim": "team", "tenants": {"acme": "steady"}}
            program = gateway(out, "gateway", base, **settings)
            program.env = {"OPS_AUDIT_LOG": str(out / "audit.jsonl")}
            await program.start()
            await ready(client, program)
            attack = Attack(client, f"http://{program.address}", args.model, keys, forged)
            print(f"attacking for {args.seconds} seconds", flush=True)
            if vllm:
                trouble = asyncio.create_task(disturb(vllm, out, args.seconds))
            await attack.run(args.seconds)
            if trouble:
                vllm = await trouble
            left_over = await leftovers(client, program)
            stayed = program.child.returncode is None
            await program.stop(kill=True)
            await program.start()
            await ready(client, program)
            await attack.send("after the crash", {"Authorization": f"Bearer {keys['spender']}"})
    finally:
        if trouble and not trouble.done():
            trouble.cancel()
        if program:
            await program.stop()
        if vllm:
            await vllm.stop()
    log = {row["trace_id"]: row for row in map(json.loads, (out / "gateway.jsonl").read_text(encoding="utf-8").splitlines())}
    try:
        verify(out / "audit.jsonl")
        broken = []
    except (BrokenChain, OSError) as error:
        broken = [str(error)]
    secrets = [*keys.values(), *filter(None, [forged])]
    leaked = [path.name for path in out.glob("*") if path.is_file() and any(value in path.read_text(encoding="utf-8") for value in secrets)]
    *rows, last = attack.rows
    result = judge(rows, log, args.seconds, left_over, last["status"], day(last["start"]), broken, leaked, stayed)
    with (out / "requests.jsonl").open("w", encoding="utf-8") as stream:
        stream.writelines(json.dumps(row) + "\n" for row in attack.rows)
    return finish(args.out, {**result, "sign_in_tokens_tested": bool(public), "seconds": args.seconds}, args.rehearse)


if __name__ == "__main__":
    parser = options(__doc__)
    parser.add_argument("--seconds", type=int, required=True)
    chosen = parser.parse_args()
    if chosen.rehearse == bool(chosen.base) or chosen.seconds < 30:
        parser.error("give --base or --rehearse, and at least 30 seconds")
    os.chdir(ROOT)
    sys.exit(asyncio.run(main(chosen)))
