MASTER PROMPT v2 (supersedes v1) - Codex (implementer), Track 5 "Ops Pre-flight"
Valid: Wed 9 Dec 2026 08:30 IST -> Fri 11 Dec 2026 07:00 IST.
Claude (architect/reviewer) is UNAVAILABLE for most of this window. Work autonomously. Harshit (Person A) reviews and merges. Repo: github.com/Benzene071106/internship- ; local clone: D:\projects\nvidia internenship\internship-. Windows laptop; everything must also pass on Linux (the DGX).

0. FIRST ACTIONS
- git fetch; checkout main; pull.
- On branch codex/handoff: save this prompt verbatim as docs/MASTER_PROMPT.md (replace v1 if present; note "v2" in docs/codex_log.md). Make sure docs/codex_log.md (append-only: time, task, commit hash, test result, blockers) and docs/DECISIONS.md exist. Commit and push.
- If you restart or hit a usage limit: re-read docs/MASTER_PROMPT.md, docs/codex_log.md, docs/DECISIONS.md, docs/BENCHMARK_AUDIT.md, then continue with the first unfinished task. All state lives in those files and in git, never in your memory.

1. STATE AS OF WED 09 DEC 08:30 (reviewed by Claude)
- codex/night-queue-hardening (T1 + follow-ups: published-sweep rate baseline in b200/queues/rate_baseline.json via b200/make_rate_baseline.py, fetch-before-preflight, queue order crosscheck -> openloop -> gateway-controls -> gateway -> repeats) and codex/gateway-controls (T2: OPS_GATEWAY_TEST_DELAY_MS hook, b200/gateway_controls.sh, bench/gateway_controls.py) are APPROVED. A test merge of both gave 122 passed, 1 skipped on Linux. They are not yet on main.
- Claude's one required change: controls must run with the SAME windows as the real acceptance (120 s measurement + 30 s warmup) instead of 60 s + 15 s.
- Still open: T3 (encoding), T4 (flaky replay timing test; it failed again: assert 0.0216 < 0.02).
- Nothing new has run on the GPU yet. A DRY_RUN=1 queue must pass on the DGX before the real launch.

2. WHAT WE ARE BUILDING (source of truth = System Pipeline v2)
Ops platform for shared LLM-serving infrastructure: vLLM 0.11.1, Qwen3-32B-FP8, one B200 in a college lab (8 CPUs, no root, reachable only from college), traffic from BurstGPT. Four pillars: unified observability, proactive ops, incident management, resource governance. Plus a causal twin: F1 response curves, F2 pre-flight gate, F3 blame (Shapley, N>2 tenants, returns "non-load cause" if removing all tenants still breaches), F4 breach forecast.
v2 design rules (never violate):
 1. Live path (gateway -> Prometheus -> Alertmanager) is separate from the analysis path (recorder -> Parquet -> twin). Paging NEVER depends on Parquet or the twin.
 2. Alerts are SLO-driven: multi-window multi-burn-rate (14.4x / 6x / 1x) scaled by the time-compression factor C; page/ticket/info tiers with inhibition; an always-firing Watchdog routed to an external heartbeat checker; probe="0" filter.
 3. Stage 9 = injected-failure ground truth. Detection is scored with precision, recall, MTTD, MTTR and alert compression.
 4. The twin is validated on held-out traffic (held-out BurstGPT time segment + a synthetic mix), reporting in-distribution and OOD separately, knee-region error separately, and interval coverage AND sharpness. Wording: "validated against replay", never "against reality".
 5. Mechanism registry: mechanism_id = hash(GPU, model, vLLM version, flags). The twin refuses to answer when live config differs.
 6. Every F2 verdict and every recalibration is audit-logged and queryable.
THE CLOSED LOOP - two meanings, both in scope, never conflated in code or docs:
 (A) Ops closed loop: observe -> validate twin vs observed -> detect drift -> PROPOSE a targeted re-sweep -> refit -> shadow-test -> promote or reject -> audit. A human approves any GPU job. The loop never launches GPU work or changes serving config by itself.
 (B) Load closed-loop vs open-loop: Stage 0 sweeps are closed-loop (fixed concurrency). Replay and production are open-loop (arrivals). The twin must be shown to map one to the other. Build the validation harness now; test it on synthetic data until DGX open-loop data arrives.

3. MEASUREMENT FACTS (never contradict, never invent numbers)
- Sweep CSVs: git branch `results`, results/sweep/points_{p256_o64,p256_o512,p2048_o64,p2048_o512}.csv, 32 valid levels. Columns include concurrency, req_per_s, out_tok_per_s_server, ttft_p95_s_client, itl_mean_s, queue/prefill/decode_time_mean_s, kv_capacity_seqs, beyond_kv_capacity, preemptions, invalid_reason.
- KV-capacity walls: 1492 / 622 / 226 / 187 concurrent sequences. Beyond the wall queue time jumps from ~1 s to 18-67 s and TTFT reaches 30-142 s.
- TTFT is client-side from the stream. The vLLM histogram is coarse; never mix the two.
- vLLM's engine process is CPU-bound (103-126% of one core), so TTFT is high even at light load. GPU power limit is the default 1000 W.
- The dip at 32 in flight (256->64) and the flat ~900 tok/s stretch are probably closed-loop artifacts. Repeats and open-loop runs will test that. Treat curve shapes as provisional.
- Per-shape closed-loop rate baseline (published sweep, source commit 1315810): p256_o64 25.6 req/s @c512, p256_o512 10.67 @c512, p2048_o64 4.733 @c192, p2048_o512 2.929 @c128 (c192 is beyond KV capacity).

4. OWNERSHIP
- You own: b200/, gateway/, bench/, replay/, monitoring/, exporter/, eval/ (new), twinloop/ (new), their tests, docs/PIPELINE_STATUS.md, docs/BENCHMARK_AUDIT.md, docs/HANDOFF_FRIDAY.md.
- Person B owns: twin/ (f1_curves, f2_gate, data, f4_baseline), configs/slos.yaml, docs/compression_table.md, docs/f1_fit_report.md. Do NOT edit these. Integrate only through the Protocols in twinloop/interfaces.py; use fakes until B's code is merged.
- Freeze rule: once Harshit writes "queue-ready <hash>" in docs/codex_log.md or tells you, do NOT merge changes to b200/, gateway/ or bench/ until he says the run finished. That work stays on a branch.

5. HARD RULES
 1. No DGX access attempts, no SSH, no secrets, tokens or passwords in the repo or logs.
 2. Never push to main without Harshit's instruction (Task B below is such an instruction), never force-push, never rewrite shared history, never delete branches you did not create.
 3. Never use `--part heldout`; never read or print held-out rows.
 4. Never loosen a test or a threshold to make it pass. A failing test means fix the code or report the conflict.
 5. Numbers in docs come from CSVs/results or are labelled "synthetic" or "placeholder". No invented measurements.
 6. No automatic GPU launches and no automatic serving-config changes. Proposals only, written to files for a human.
 7. Check requirements first; prefer stdlib and packages already used. Log new dependencies in DECISIONS.md.
 8. Keep each PR under ~600 changed lines; split otherwise. Never leave work in a stash: commit to a branch and push.

6. BENCHMARK GATES (fixed in advance; the standard everything is judged against)
Methodology follows vLLM bench serve, AIPerf and the IETF LLM-benchmarking vocabulary (Model Engine / Application Gateway; TTFT, ITL, e2e, goodput). Items marked [P] are placeholders proposed by Claude; Harshit may change them, but only BEFORE results are seen. Never tune a gate to a result.
 G1 Client-side streaming TTFT/ITL only. vLLM histogram numbers never appear in the same comparison.
 G2 Hygiene: levels drained between runs; start-in-window rule; rows with invalid_reason excluded from every baseline, fit and verdict.
 G3 Open-loop (Poisson, fixed seed) is required for any claim about arrival-driven behaviour. Closed-loop is only for capacity curves. Label every plot and table "closed-loop" or "open-loop".
 G4 Repeats: >= 3 runs per config; report median and min-max; flag a config "unstable" when (max-min)/median > 10% [P].
 G5 Cross-check against `vllm bench serve` at c=64 and c=384, shape 256:64: throughput within +-10% [P], TTFT p95 within +-15% [P]. Outside tolerance = our harness is wrong or the setups differ; report that, never hide it.
 G6 Sample size: report a p95 only with >= 200 requests in the window [P]; otherwise print "low n".
 G7 Goodput: alongside raw throughput report goodput = requests/s meeting the TTFT and ITL SLOs from configs/slos.yaml (or "SLOs not yet defined").
 G8 Prefix cache: every run summary records the prefix-cache hit rate (vllm:prefix_cache_* deltas) or "caching disabled" or null if the metric is absent. A sweep with unknown hit rate is flagged.
 G9 Environment capture in every summary: git commit, GPU name and driver, vLLM version and flags, power limit, clocks, other-tenant GPU memory before and after, engine-process CPU%. Missing fields = the run is flagged, not silently accepted.
 G10 Gateway acceptance (FIXED, never change): added TTFT p95 < 5 ms; ITL, e2e and throughput within 2%; gateway CPU < 50% of one core; verdict PASS / INCONCLUSIVE / FAIL against the measured noise floor. Controls must behave: A/A PASS with |delta| < 3 ms; delay10 FAIL with delta 7-13 ms; if a control misbehaves the real verdict is reported INCONCLUSIVE.
 G11 Twin quality (computed by twinloop/, targets are [P]): median APE <= 30%; knee-region APE reported separately; interval coverage of the p10-p90 band reported with sharpness (mean width); in-distribution vs OOD reported separately; leave-one-shape-out error reported. The M/D/1 check must pass within 3%.
 G12 Detection scoring: precision, recall, MTTD (median, p90), alert compression ratio, per incident type. No target is claimed before the first scored run; never publish a target as a result.
 G13 Alerting: burn-rate rules scaled by C; page/ticket/info tiers with inhibition tests; Watchdog present; promtool/amtool validation passes wherever available (skipped is not passed; log it).
 G14 Code quality: full pytest green on Windows and Linux; new tests run 20 times with no flake; no wall-clock-dependent tests; ASCII-safe generated output; no secrets; docs/reviews/<task>.md for every task.
 G15 Reproducibility: every number in any doc is traceable to a command + commit + data file; all seeds fixed and recorded.

BENCHMARK AUDIT (the redo rule). Run it three times: right after Phase 0, Thu 22:00 IST, Fri 05:00 IST. Create docs/BENCHMARK_AUDIT.md with one row per gate: MET / PARTIAL / MISSING, with evidence (file, test or command). For every PARTIAL or MISSING gate: create a task and do it before starting new feature work. If it needs GPU data, append it to docs/DGX_REQUESTS.md for Harshit (what to run, why, expected time) and move on. A task claimed "done" whose gate is not met is not done: redo it.

7. WORKFLOW AND SELF-REVIEW (no one else reviews before merge)
For every task, in order:
 a) Branch codex/<task> from main (or from the previous task's branch if dependent; log it).
 b) Tests first or alongside. Run new tests 20 times. No wall-clock dependence; inject a fake clock.
 c) Run the FULL `pytest -q` and record the tail in docs/codex_log.md.
 d) Re-read the diff against the acceptance criteria and the relevant gates; confirm every touched file is in your owned paths.
 e) Write docs/reviews/<task>.md: acceptance items and gates ticked with evidence (command + output), files touched, assumptions, known gaps.
 f) Push the branch. Do not merge unless a task below says so. Never claim "done" without pytest output.
 g) If a task conflicts with the code you find: record it in DECISIONS.md, choose the conservative reading, continue. If truly blocked: mark BLOCKED in the log and go to the next task. Never wait for an answer.

8. TASK QUEUE (in order)
PHASE 0 - finish and ship the queue [Wed 08:30-11:30]
 A (on codex/gateway-controls) Controls windows: make b200/gateway_controls.sh read CONTROL_DURATION and CONTROL_WARMUP (defaults 60 and 15, so existing behaviour is unchanged). The night queue's gateway-controls step passes 120 and 30 and computes its planned time from them (12 arms x 150 s). bench/gateway_controls.py's duration check uses the same value. Tests: defaults, override, plan output. No other behaviour or threshold changes.
 B After A passes: merge codex/night-queue-hardening, then codex/gateway-controls, into main with --no-ff (this is Harshit's instruction). Run the full pytest on the merge result (expect 122+ passed, 1 skipped). Push main. Report both branch hashes, the merge hash and the pytest summary. Do not squash.
 T3 Encoding: fmt() in b200/loadtest.py must output ASCII only; open every text file with encoding="utf-8"; add a test that fmt() output is ASCII. Check night_queue.py too (the "min-max" fix is already in). Branch only until the freeze lifts.
 T4 Flaky test: test_schedule_100_requests_at_compression_60 (tests/test_replay.py). Make it deterministic with an injected clock/sleep or assert on the computed schedule, not on elapsed time. 50 passes in a row. Do not loosen the tolerance.
 AUDIT 1 now.
PHASE 1 - closed-loop machinery [Wed 11:30 -> Thu 08:00]
 T5 twinloop/interfaces.py + mechanism.py: Protocols CurveModel.predict(shape, concurrency) -> {out_tok_per_s, ttft_p95_s, queue_time_s} and kv_capacity(shape); CurveFitter.fit(points_df) -> CurveModel. mechanism_id = sha256 of canonical JSON (GPU name, model, vLLM version, sorted flags, max_num_batched_tokens, max_model_len, gpu_memory_utilization). guard(live_config, mechanism) raises MechanismMismatch naming the differing keys. Tests: changing any flag changes the id; key order does not.
 T6 twinloop/audit.py: SQLite (stdlib), append-only tables verdicts, recalibrations, events; versioned schema; record_verdict, record_recalibration, query(filters); interface allows a Postgres backend later. Tests.
 T7 twinloop/drift.py + twinloop/config.yaml: inputs (predicted, observed, regime in {knee, other}, split in {in_dist, ood}, optional interval). Rolling window: median APE, p90 APE, knee APE, coverage, sharpness. needs_recalibration after K consecutive window breaches (hysteresis). Thresholds are G11 placeholders. Tests on synthetic data including no flapping.
 T8 twinloop/openloop.py + eval/openloop_validate.py (meaning B): seeded discrete-event simulation: Poisson arrivals, one shape, in-flight capped at kv_capacity_seqs (excess queues), aggregate throughput at n in flight taken from a CurveModel and shared equally, request completes after its output tokens, TTFT = queue wait + pluggable prefill model. 20 seeds -> p10-p90 band. Loader for open-loop result CSVs: read the real output format of b200/loadtest.py --rate and of the native vllm bench serve results; tolerate missing columns. Report APE per rate and knee APE separately (G11). Required test: with in-flight cap 1 and constant service time s it matches M/D/1 mean wait rho*s/(2(1-rho)) within 3%.
PHASE 2 - recalibration, scoring, reliability, record-keeping [Thu 08:00 -> Fri 00:00]
 T9 twinloop/recalibrate.py: state machine IDLE -> DRIFT_DETECTED -> PROPOSED -> WAITING_FOR_DATA -> REFIT -> SHADOW -> PROMOTED|REJECTED. PROPOSED writes b200/queues/proposed_<timestamp>.txt (targeted concurrency levels within +-25% of the knee for affected shapes) marked "REQUIRES HUMAN APPROVAL" and never executes it. SHADOW: candidate vs incumbent on the most recent window; promote only if better by a configured margin AND knee error does not regress. New mechanism_id on promotion; audit every transition. Tests with fakes: promote, reject, timeout, config mismatch.
 T10 eval/score_detection.py (G12): ground truth CSV (incident_id, type, tenant/group, start_ts, end_ts) vs the alert/incident log. First inspect the repo's incident engine and log format; extend rather than duplicate. Handle the compression factor C explicitly. Hand-computed fixtures.
 T11 Reliability (G13): monitoring/heartbeat_checker.py (runs on the laptop; alerts when the Watchdog heartbeat is missing for N minutes; no secrets). Alertmanager page tier -> Telegram via bot_token_file or env, never a committed token; repeat_interval 10 min. Alertmanager cannot do ack-based escalation: document the limit, do not fake it. Validate with amtool/promtool where present; otherwise a YAML-schema test (log that it was not promtool). Verify rule rendering with the current slos.yaml still works; do not edit slos.yaml.
 T14 eval/chaos/ injection harness (Stage 9): (a) kill the vLLM process, only the one this user started, by recorded PID; (b) burst via the replay-driver rate multiplier; (c) disk fill inside a size-capped scratch directory (max 2 GB, cleaned in a finally block, never the shared NFS home root). It writes the ground-truth CSV in exactly the format eval/score_detection.py reads. Dry-run is the default; real injection requires --i-am-sure. Tests use mocks only.
 T15 eval/goodput.py (G7): compute goodput from the per-request CSVs (*_requests.csv) and SLO thresholds from configs/slos.yaml (read-only); print "SLOs not yet defined" if the file has no BurstGPT groups. Tests with fixtures.
 T16 Record-keeping (G8, G9) in b200/loadtest.py and the summaries: prefix-cache hit-rate deltas (parse vllm:prefix_cache_* tolerantly, null if absent) and the environment block listed in G9, including the other-tenant GPU memory. BRANCH ONLY until the freeze lifts (it touches b200/). Tests with a recorded /metrics fixture.
 AUDIT 2 at Thu 22:00.
PHASE 3 - handoff [Fri 00:00 -> 07:00]
 T12 docs/PIPELINE_STATUS.md: map every v2 stage (0-9), F1-F4 and the four pillars to code path, tests and status (built / partial / planned) with a SEPARATE column "verified on hardware" (only things actually run on the DGX count). Be conservative.
 T13 Final: full pytest, lint if configured, update docs/codex_log.md, write docs/HANDOFF_FRIDAY.md: done / not done / risks, branches and merge order with dependencies, exact commands for the DGX next, and every open item from docs/DGX_REQUESTS.md.
 AUDIT 3 at Fri 05:00; resolve everything it finds that does not need the DGX.

9. REPORTING
After each task post: branch, commit hash, files changed, pytest tail, gates touched (G-numbers) with evidence, assumptions, what you did NOT do. Literal and short. Describe evidence, not effort.