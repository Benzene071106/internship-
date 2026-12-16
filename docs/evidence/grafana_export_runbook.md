# Grafana Cloud predictive alert evidence runbook

Run from the repository root in PowerShell on the laptop. Use the existing project virtual environment. The Grafana Cloud input is the **MEASURED** DGX host and read-only NVML stream. The alert replay output is **MODELED** because it evaluates recorded samples offline. The DGX telemetry record covers the node and NVML exporters. Missing serving series are not evidence of a quiet vLLM workload. [DGX telemetry](real_telemetry.md) · [Exporter](../../scripts/export_gc_metrics.py) · [Replay evaluator](../../scripts/eval_predictive_alerts.py)

## Export in a private PowerShell session

Run the block below. The prompts take the HTTPS Prometheus API base URL, the optional metrics instance user for Basic authentication, and the read token. Type the token yourself at its masked prompt. Enter the base URL without credentials, query parameters or the query-range endpoint. Leave the instance user blank for Bearer authentication. Use the default export window for this backtest. The credentials stay in the current process environment during the export and are cleared afterward.

```powershell
function Read-MaskedValue([string]$Prompt) {
    $value = Read-Host $Prompt -AsSecureString
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($value)
    try {
        [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
        $value.Dispose()
    }
}

$py = '.\.venv\Scripts\python.exe'
$dir = 'out/grafana-export'
New-Item -ItemType Directory -Path $dir -ErrorAction Stop | Out-Null
try {
    $env:GC_URL = Read-MaskedValue 'Grafana Cloud HTTPS Prometheus base URL'
    $env:GC_USER = Read-MaskedValue 'Metrics instance user for Basic auth, or Enter for Bearer'
    $env:GC_READ_TOKEN = Read-MaskedValue 'Grafana Cloud metrics read token'
    & $py scripts/export_gc_metrics.py --out "$dir/dgx_metrics.csv"
    if ($LASTEXITCODE -ne 0) { throw 'Metric export failed' }
} finally {
    Remove-Item Env:GC_URL, Env:GC_USER, Env:GC_READ_TOKEN -ErrorAction SilentlyContinue
    Remove-Item Function:Read-MaskedValue -ErrorAction SilentlyContinue
}
```

The exporter produces `out/grafana-export/dgx_metrics.csv`. Use a fresh directory for a retry. Keep the raw export local while reviewing the series labels and publication scope.

## Replay without credentials

```powershell
$report = & $py scripts/eval_predictive_alerts.py "$dir/dgx_metrics.csv"
if ($LASTEXITCODE -ne 0) { throw 'Predictive replay failed' }
$report | Set-Content -Encoding utf8 "$dir/predictive_replay.json"
Get-Content -Raw -Encoding utf8 "$dir/predictive_replay.json" | ConvertFrom-Json
```

The evaluator produces `out/grafana-export/predictive_replay.json`. Before adding `docs/evidence/predictive_real.md`, check that the CSV actually includes the expected DGX host and NVML series. Record the UTC range, CSV sampling step and evaluated rule revision. Copy `hours_covered`, eligible series-hours per rule, the number of firing transitions, `false_alarms`, and `unknown_outcomes` from the replay. List each firing's rule, time and outcome with only publishable labels. State the input as MEASURED and the replay as MODELED. Report unusable rule coverage and failures alongside successes. [Replay output definition](../../scripts/eval_predictive_alerts.py)

## Update the submission only after review

The current sentence under Proactive operations in [RESULTS.md](../RESULTS.md#proactive-operations) is “The lead times below come from synthetic series tested by promtool.” Keep that sentence and its table labeled SYNTHETIC because they describe the original fixture test. If the backtest passes, expand that sentence in place to read:

```markdown
The lead times below come from SYNTHETIC series tested by promtool. A separate MODELED backtest used MEASURED DGX host and NVML telemetry. [Real telemetry replay](evidence/predictive_real.md)
```

A passing host replay claim requires eligible disk and memory coverage and at least one confirmed firing of each rule with complete follow-up. An export error, missing required host or NVML inputs, empty eligible coverage, no assessable firing, an unknown follow-up, or a false alarm blocks that pass claim. Publish the negative or inconclusive replay findings separately if supported by the export. The exporter also queries the vLLM KV gauge when it exists. The scoped host claim does not require it, and absent KV data leaves that rule unverified.
