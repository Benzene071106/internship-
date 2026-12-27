# GatewayErrorsOverBudget

**Meaning:** a tenant's requests fail with a 5xx more often than the target of 99.5% served allows, and it has lasted. The rate is too low for the [GatewayServerErrors](GatewayServerErrors.md) page, or that page has already ended. The ticket opens when more than 3% failed over 6 hours or more than 0.5% over 3 days, it still goes on, and at least 10 requests failed. 429 rejections and clients that hang up are not counted.

1. Which code? `sum by (group, code) (increase(gateway_server_errors_total{probe="0"}[6h]))`. 502 means that vLLM refused or broke the connection, 504 that it was too slow, 500 that vLLM reported an error.
2. Steady or in bursts? Plot the same query with `rate(...[5m])` over a day. Bursts at the same time as restarts point to deployments. A steady trickle points to one kind of request.
3. One tenant? Look for its failed requests in the request log (`"status": "error"`) and compare their prompt sizes with those that worked.
4. How much is left? See **Error budget left** on the Fleet dashboard. At zero or below, stop risky changes for that tenant's service until the cause is fixed.
5. The ticket resolves when the last 30 minutes, or the last 6 hours for the slow kind, are back within the target.
