# T7 rolling drift metrics

`twinloop/drift.py` and `twinloop/config.yaml` track rolling median and p90 APE, knee APE, coverage, and interval width independently for in-distribution and OOD samples. Zero observations are excluded from percentage errors and still count toward interval coverage when bounds are present. Activation and clearing each require consecutive evaluable windows. The median APE placeholder is 30%. Other score thresholds remain unset.

Files: `twinloop/drift.py`, `twinloop/config.yaml`, `tests/test_twinloop_drift.py`. Seven synthetic cases each ran 20 times: `140 passed in 0.16s`. Windows full suite: `158 passed, 1 skipped in 12.41s`. G11 and G14 local evidence only. No GPU replay, model refit or Linux verification.
