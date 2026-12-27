# GPUClockThrottled

**Meaning:** for 5 minutes the GPU has run at lower clocks because of heat or a hardware power limit. Tokens come more slowly for everyone, with no error.

1. Which reason? `nvidia-smi -q -d PERFORMANCE,TEMPERATURE,POWER`, or `nvml_clocks_event_reason` by `reason`.
2. Heat (`sw_thermal_slowdown`, `hw_thermal_slowdown`): tell the lab's administrator. The cause is cooling, not our software. Less load helps until it is fixed.
3. Power (`hw_power_brake_slowdown`) or `hw_slowdown` alone: also for the administrator. It points to the power supply or the board.
4. Are users affected? Check first-token and inter-token times against their targets.
5. Mark any measured run that overlaps as invalid, because the GPU was not at full speed.
