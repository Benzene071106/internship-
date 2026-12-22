# GatewayTTFTBurn, GatewayTTFTSlow and GatewayITLSlow

**GatewayTTFTSlow** pages when more than half of a tenant's requests miss the first-token target over 10 minutes and over the last minute, with at least 10 requests. It means users wait now. **GatewayTTFTBurn** measures the error budget: it catches smaller problems that last. While the first is open, Alertmanager holds back the page of the second for the same tenant. **GatewayITLSlow** is the same check for the time between tokens. It is a ticket, because [those targets are provisional](../itl_slo_rationale.md). Causes to rule out first: GPU clocks lowered by heat or power (`nvidia-smi -q -d PERFORMANCE`), and too many requests at once.

1. Acknowledge the incident and record the affected group and severity.
2. Check the group’s TTFT histogram and request volume for both alert windows.
3. Check gateway errors, vLLM queue metrics, and GPU load over the same interval.
4. Record observed changes and assign the owner who can verify them.
5. Verify recovery before resolving and record what the evidence showed.
