# Tests over the holiday weekend, 25 to 28 December 2026

`~/holiday_slot.sh` waits on the DGX behind all earlier jobs. It starts [`scripts/holiday.sh`](../scripts/holiday.sh) once the tag `holiday-approved` is on the newest commit of main. That script runs the tests of [`configs/holiday_tests.txt`](../configs/holiday_tests.txt) one after the other.

- **Approval.** Before every start it checks that the tag is on the newest main, and it runs exactly that version. If main moves without the tag, it waits.
- **Quiet GPU.** A test starts after 5 quiet minutes, on an empty GPU or beside the known 15,324 MiB of another tenant ([rule](evidence/shared_gpu_amendment.md)).
- **Visitors go first.** If the memory moves by more than 400 MiB, the test stops within seconds, and our vLLM with it. It goes on in the next quiet window. A visitor costs no start.
- **No choosing by result.** A test that was measured to the end has a `result.json` and is never run again. Nothing is scored here. A test that breaks by itself gets three starts per version.
- **To stop everything:** `touch ~/holiday.stop`.

Results are in `~/sweeps/holiday-<name>/`. A test gets `--out <folder>`, from its second start on also `--resume`, and `--base --model --pid --vllm-log` if the runner starts vLLM for it.
