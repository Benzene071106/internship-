"""Score held-out T4 TTFT predictions as breach calls against an SLO threshold."""
import json
import sys

d = json.load(open("docs/evidence/t4_validation.json"))
slo = float(sys.argv[1]) if len(sys.argv) > 1 else 3.0
rows = d["predictions"]
tp = sum(r["observed"] > slo and r["predicted"] > slo for r in rows)
fn = sum(r["observed"] > slo and r["predicted"] <= slo for r in rows)
fp = sum(r["observed"] <= slo and r["predicted"] > slo for r in rows)
tn = len(rows) - tp - fn - fp
print(f"SLO {slo:g} s, {len(rows)} held-out points: caught {tp}, missed {fn}, false alarms {fp}, correct clear {tn}")
