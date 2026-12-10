# Codex log

- 2026-12-09 IST | v2 handoff | source main 364b708 | master prompt byte-for-byte copy verified | live DGX verification pending.
- 2026-12-09 IST | T1/T2 merged | 364b708 | Windows: 1 failed, 124 passed, 1 skipped in 29.51s | known replay timing failure.
- 2026-12-09 IST | T4 review branch | f038c12 | 50 consecutive passes; full Windows: 125 passed, 1 skipped in 24.69s | Harshit review pending.
- 2026-12-09 IST | T3 | 96b4121 | ASCII formatter test 20/20; combined Windows pytest 126 passed, 1 skipped in 13.98s | review and Linux pending.
- 2026-12-09 IST | Audit 1 | Phase 0 candidate includes 96b4121 and f038c12 | G1-G15 reviewed | hardware gaps logged in DGX_REQUESTS.md.
- 2026-12-09 IST | Benchmark comparison | 115e04d | Windows: 131 passed, 1 skipped in 12.88s; 20 repeats per new case, 100 passed | needs a DGX crosscheck.
- 2026-12-09 IST | Acceptance gate alignment | codex/acceptance-gate | Windows: 131 passed, 1 skipped in 15.18s; repeated verdict tests 40/40 | live control evidence pending.
- 2026-12-09 IST | Benchmark provenance | a6157c1 | Windows: 132 passed, 1 skipped in 12.08s; table test 20/20 | Linux and hardware verification pending.
- 2026-12-09 IST | T10 | d8e0cac4c42edeace6a652d000a326cb70aa301f | Windows pytest: 149 passed, 1 skipped in 13.38s. Repeated scorer cases: 240 passed in 1.04s | synthetic only; incident receiver and Linux verification pending.
- 2026-12-09 IST | T5 | 4e6a1b416a01b936343f87250af6febc2ac9758d | Windows pytest: 146 passed, 1 skipped in 16.92s. Repeated cases: 180 passed in 0.30s | Linux unverified.
- 2026-12-09 IST | T6 | 56d82226592829e4be3a8f609ac6175f45a998e5 | Windows pytest: 151 passed, 1 skipped in 16.12s. Repeated cases: 100 passed in 2.46s | Linux unverified.
- 2026-12-09 IST | T7 | 8becd124a6d6e029316fbe0bbb4423a11a95a175 | Windows pytest: 158 passed, 1 skipped in 12.41s. Repeated cases: 140 passed in 0.16s | Linux unverified.
- 2026-12-09 IST | T8 | cb7af753ea3d1d42d9270d9ac790768eafeee435 | Windows pytest: 164 passed, 1 skipped in 16.22s. Repeated cases: 120 passed in 6.49s | Linux unverified.
- 2026-12-09 IST | T9 | c8bef2d2b88516055ee58e9b5369a904827cc014 | Windows pytest: 175 passed, 1 skipped in 12.63s. Repeated workflow: 220 passed in 7.39s | synthetic only; Linux unverified.
- 2026-12-09 IST | C1 | 8eb9c93 | 9 Bash blocks valid; 8 mocked idle-gate cases passed | live launch pending.
- 2026-12-09 IST | C2 | 36ed9dc | verified four cited throughputs against the published CSV | no new measurements; follow clean-repeat exclusions.
- 2026-12-09 IST | C3 | fec54ea | 143 passed, 1 skipped in 16.75s; repeated suite 221 passed | optional, frozen and unmerged.
- 2026-12-09 IST | T11 | 160e2a6 | 148 passed, 2 skipped in 11.30s; 220 repeated passes, 1 skip | native validation pending.
- 2026-12-09 IST | T14 | d213adb | 157 passed, 1 skipped in 11.29s; 160 repeated passes | mocks only.
- 2026-12-09 IST | T15 | 4fd9505 | 141 passed, 1 skipped in 12.77s; 80 repeated passes | BurstGPT SLOs missing.
- 2026-12-09 IST | T16 | ba91660 | 146 passed, 1 skipped in 13.58s; 180 repeated passes | frozen and unmerged.
- 2026-12-09 IST | T12 | 77bbb1b | integrated 210 passed, 2 skipped in 15.34s | hardware and diagram mapping pending.
- 2026-12-09 IST | T13 | Friday handoff candidate | integrated 210 passed, 2 skipped in 12.94s | amtool/promtool, Linux and live gates outstanding.
- 2026-12-09 IST | Cross-platform handoff | 920385e | Windows 217 passed, 2 skipped in 14.39s; WSL Linux 217 passed, 2 skipped in 37.57s | amtool/promtool and hardware pending.


## 2026-12-10 IST - adversarial laptop validation

Review branch `codex/adversarial-validation` assembles the existing F1, non-frozen handoff, and queue-candidate review branches; main remains unchanged. Fix/test commit `2a5fb09`: seven reproduced defects corrected in replay validity/capacity handling, drift evidence completeness, recalibration fixed 30% gate, and probe-free goodput. Three gateway defects remain frozen with strict expected-failure reproductions. Full Windows: 486 passed, 2 skipped, 3 xfailed in 19.83s; local WSL Linux: 486 passed, 2 skipped, 3 xfailed in 57.19s. New regression/stress suite: 230 passed x20. Native promtool/amtool unavailable. No DGX, no held-out traffic, no new hardware benchmark, no threshold relaxation or frozen runtime edits. Full evidence and integration dependencies: `docs/reviews/adversarial-validation.md`.

## 2026-12-10 IST - replay interruption recovery

Review branch `codex/replay-interruption-recovery`, stacked on `46b3c60`. Finalize cancelled/failed replay runs before propagating errors, shield child cleanup from repeated cancellation, and account for admitted tasks exactly once. Windows: 493 passed, 2 skipped, 3 xfailed in 20.67s; local WSL Linux: 493 passed, 2 skipped, 3 xfailed in 52.88s. Seven new regression cases repeated 20 times: 140 passed. No new dependencies, frozen runtime edits, DGX access or benchmark claim. Evidence: `docs/reviews/replay-interruption-recovery.md`.
