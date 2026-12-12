# Operator app (Person C)

Plain HTML + CSS + JavaScript. No Streamlit, no build step, no dependencies. Laptop only.

## Run it (one command, from the repo root)

    python -m http.server 8000

Open http://localhost:8000/app/ . To demo with the labelled sample data instead of
`live/metrics.jsonl`: http://localhost:8000/app/?src=../tests/fixtures/sample_metrics.jsonl

The app must be served over HTTP (not opened as `file://`) because it re-reads the JSONL with `fetch`.

## Architecture

- `app/core.js`: pure functions. JSONL parser, formatters, and the HTML for each screen.
  No DOM access, so Node can test it.
- `app/app.js`: fetches the file, keeps the latest record, handles tabs and the change.json form.
- `app/index.html`, `app/style.css`: shell and styling.

## Data sources

Every number shown comes from one of:

1. `live/metrics.jsonl` (replay stream, default; override with `?src=`).
2. A `change.json` the operator loads in the pre-flight form.
3. `tests/fixtures/*`, which are marked `"sample": true`. The app shows a red
   **SAMPLE DATA** label whenever the latest record carries that flag.

Nothing is computed or invented in the browser. The latest valid line is what is displayed.
Any missing or non-numeric field renders as **not available yet**.
Every screen, and the page header, shows **REPLAY — not live GPU traffic**.

## JSONL parsing

One JSON object per line, schema as in the task brief (`t, source, speedup, window_s, groups, alerts, gate, blame, trend`).
Blank lines are ignored. Lines that are not valid JSON, or not JSON objects, are counted as skipped (shown in the status bar) and never crash the app.
An empty file gives "not available yet" everywhere.

## Refresh

`setInterval` every 5 s calls `fetch(src, {cache: 'no-store'})` and re-parses the whole file.
On the pre-flight screen only the stream card is refreshed, so a chosen file and its result are not wiped.

## Screens

1. **Live**: per-group req/s, TTFT p95, ITL p95, KV use; active alerts (`[]` shows "No active alerts", a missing key shows "not available yet").
2. **Pre-flight**: last F2 verdict and reason from `gate`; a form to load a `change.json` (or the sample file).
   The app displays the `verdict`/`reason` found in the file. It does **not** compute a verdict.
3. **Blame + forecast**: F3 blame bars per group (from `blame`); F4 breach ETA, low/high interval and confidence (from `trend`).
   `slo_breach_eta_s: null` is shown as "no breach forecast", or "insufficient history" when confidence is `INSUFFICIENT_DATA`, never as a number.

## Tests

    python -m pytest tests/test_operator_app.py -q

The tests call `app/core.js` through Node.js (skipped automatically if `node` is not installed).

## Limitations / unfinished

- `live/metrics.jsonl` and saved F3/F4 result files are **not on upstream main yet** (the writer lives on unmerged codex branches). Until then the app shows "not available yet" or the sample fixture.
- The F2 CLI is not called. A browser cannot run it directly; this needs a small local wrapper once P2 is merged. Until then the form only reads a verdict already present in the loaded file.
- Real F2 verdict strings can include `SAFE`, `SAFE (provisional)`, `INVALID`, `FAIL`; all are displayed as given and coloured by prefix.
- Real F3 output (`shares_s`) is signed seconds of TTFT excess, not 0-1 fractions. The bars accept any number (negative shown in amber); a converter is not part of this app.
- Only the latest record is shown; there are no history charts.