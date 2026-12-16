"""Score held-out T4 TTFT predictions as breach calls against an SLO threshold."""
import json
import sys
from typing import Iterable, Mapping

def score_predictions(rows: Iterable[Mapping[str, float]], slo: float = 3.0) -> dict[str, int]:
    tp = fn = fp = tn = total = 0
    for r in rows:
        total += 1
        o, p = r["observed"] > slo, r["predicted"] > slo
        tp += int(o and p)
        fn += int(o and not p)
        fp += int(not o and p)
        tn += int(not o and not p)
    return {"total": total, "tp": tp, "fn": fn, "fp": fp, "tn": tn}

def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    slo = float(args[0]) if args else 3.0
    with open("docs/evidence/t4_validation.json", encoding="utf-8") as fh:
        c = score_predictions(json.load(fh)["predictions"], slo=slo)
    print(f"SLO {slo:g} s, {c['total']} held-out points: caught {c['tp']}, missed {c['fn']}, false alarms {c['fp']}, correct clear {c['tn']}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
