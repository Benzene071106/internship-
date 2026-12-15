# GatewayServerErrors

**Meaning:** more than 5% of a group's requests failed with HTTP 5xx over 2 minutes (502 upstream failure, 504 timeout, 500 from vLLM). 429 rejections from caps and quotas are not counted.

1. Which code? `sum by (code) (rate(gateway_server_errors_total[5m]))`: 502 = upstream refused or broke the stream; 504 = upstream timed out; 500 = vLLM error.
2. Is vLLM up? `curl -s 127.0.0.1:8000/health`; check its log tail for OOM or CUDA errors.
3. One group or all? All groups → backend problem; one group → that group's request shapes (check prompt sizes on the Fleet dashboard).
4. Restart only a process you own, by PID. Record the action on the incident (`POST /incidents/{id}/ack`).
5. Resolves automatically when the 5xx ratio falls below 5%.
