# Benchmark provenance review

- G1/G6: `b200/loadtest.py` shows client streaming p95s only and prints low n below 200 samples. Raw metrics remain in result artifacts for diagnostics.
- G3/G15: load-test CSV and JSON record mode, arrival rate and seed. Gateway reports declare open-loop mode. Native commands specify their seed.
- Code commit `a6157c1`. Files: `b200/loadtest.py`, `b200/night_queue.py`, `bench/b200_gateway_results.py`, `tests/test_b200.py`.
- Windows `pytest -q`: `132 passed, 1 skipped in 12.08s`. Repeated table test: `20 passed, 50 deselected in 1.64s`.
- Sufficient evidence to review the code. It does not establish a valid GPU measurement or close the remaining gates.
