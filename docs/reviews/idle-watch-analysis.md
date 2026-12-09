# Idle-watch analysis review

Run `python -m eval.idle_watch` for the default local path, or pass the path of Harshit's pasted CSV log. The output reports first-to-last sample spans after three consecutive readings below 954 MiB and 5%. Busy samples or gaps longer than six seconds break an interval. Override that gap only if the capture cadence is known. A time-only log uses relative day numbers across UTC midnight. These are sampled idle spans, with no inference of continuous exclusivity between samples.

Three fixture cases each passed 20 times: `60 passed in 0.37s`. Full Windows suite: `140 passed, 1 skipped in 24.54s`. No DGX log was read. Operator evidence is pending.
