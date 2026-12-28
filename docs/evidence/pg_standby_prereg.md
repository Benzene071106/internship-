# PostgreSQL standby drill pass marks

Record these checks before executing the Kubernetes failover drill. The drill runs in the existing kind smoke test with real PostgreSQL and mock model servers. The nodes are containers on one machine.

1. The original primary and standby run on different Kubernetes nodes. The primary reports exactly one streaming synchronous sender named `ops_standby`, and the standby is in recovery.
2. During a continuous capped-client load, the primary's Gateway-written `gateway_tenants.used` increases. Insert a separate immutable token-count marker into `gateway_tenants` using a normal synchronous commit and record the live tenant's last observed count. Both observations must precede SIGKILL of the old PostgreSQL container.
3. The operator script removes the old primary from service, scales it down, waits for its pod to disappear, promotes the standby and switches the stable `postgres` Service. The new pod reports that it is writable. Its marker is identical and its live tenant count is at least the previously observed value.
4. Both original Gateway pods reconnect to the shared store within 60 seconds after promotion and show `gateway_shared_limits_up 1.0`. Their pod UIDs are unchanged. A fresh capped request succeeds and the shared token count advances on the new primary. Once load has drained, 12 simultaneous capped requests again yield exactly four completions and eight quota refusals.
5. The continuous clients receive at least 50 complete responses and see only complete HTTP 200 responses and expected quota HTTP 429 responses. No interrupted streams, HTTP 5xx responses or exhausted connection retries. The smoke job fails if any mark is missed.

The test covers one PostgreSQL process crash followed by manual, fenced promotion. It measures acknowledged database commits on the synchronous pair. Kind cannot establish physical host or storage independence.
