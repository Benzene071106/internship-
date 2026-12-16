# Five-minute reviewer walkthrough

## First minute · Observe serving

Open the Fleet dashboard and Ops Console. Point to host, accelerator and gateway metrics, then open a gateway trace. The laptop demo sends **synthetic traffic** through the real gateway to a **CPU mock backend**. Optional traces carry the request through gateway and upstream spans. [Console walkthrough](console.md) · [OTLP verification](evidence/submission_checks.md) · [Demo setup](../monitoring/demo/README.md)

If the reviewer asks where real hardware appears, show the committed read-only DGX telemetry record. Prometheus remote-wrote host and NVML counters to Grafana Cloud, and the observed GPU load belonged to a neighbouring workload. [DGX telemetry evidence](evidence/real_telemetry.md)

## Second minute · Detect and resolve an incident

Show the incident list and explain that an acknowledgement records who is handling it. Open the drill table and point to the original hang miss, then to the re-drill where the production availability rules detected it. The drill timings were measured with a **CPU mock backend** and injected faults. [Incident lifecycle](incident_lifecycle.md) · [Drill evidence](evidence/drills.md) · [Raw drill timestamps](evidence/drills.json)

## Third minute · Protect a tenant

Show the fairness report's baseline and burst-cap rows. In the **CPU mock experiment**, the real gateway enforced the CSE cap, AIML's tail latency fell, and CSE saw rejections. Point to the tenant usage report for the grouped accounting. [Fairness evidence](evidence/fairness.md) · [Usage evidence](evidence/usage.md)

## Fourth minute · Ask the twin what would happen

Show the historical B200 response curves and the locked candidate status. Open the risky proposal evidence and explain that the pre-flight gate compares a **MODELED** upper TTFT bound with the service target. The backtest also recorded false alarms, so present the gate as an advisory control. [F1 fit report](f1_fit_report.md) · [F1 gate state](../configs/f1_gate_state.json) · [Rejected proposal evidence](evidence/submission_checks.md) · [F2 backtest](evidence/f2_backtest.md)

## Fifth minute · Explain the evidence limits

Show the **synthetic, MODELED** attribution check. The original scenario had no modeled SLO excess. The preregistered breach scenario ranked the flooding tenant first, with a split close to the request-count baseline. [F3 known-answer evidence at the reviewed revision](https://github.com/Benzene071106/internship-/blob/d77663fa60aefe4389a0d3af649417ac97b0e545/docs/evidence/f3_known_answer.md)

Close with the forecasting negative result. Its onset labels came from formula-generated TTFT on the BurstGPT FIT partition, and the validation procedure found no alarm rule. The submission's hardware evidence consists of the historical sweep and the separate read-only telemetry record. [F4 evaluation evidence](f4_v2_results.md) · [Submission results](RESULTS.md)
