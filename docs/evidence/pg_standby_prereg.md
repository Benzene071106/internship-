# PostgreSQL standby drill pass marks

Record these checks before executing the Kubernetes failover drill. The drill runs in the existing kind smoke test with real PostgreSQL and mock model servers. The nodes are containers on one machine.

## Standby loss under load

Pass mark: kill the STANDBY under load; Gateway admissions and database writes continue with no request failing because of it.

1. The original primary and standby run on different nodes. The primary reports one streaming asynchronous sender named `ops_standby`, and the standby is in recovery. The primary's `synchronous_standby_names` is empty.
2. Start capped traffic and observe fresh Gateway token usage. SIGKILL the standby under load, then scale it to zero to keep it down. With the standby pod gone and no sender named `ops_standby`, issue a capped request for a separate tenant. Require HTTP 200 with a complete response and fresh shared quota usage on the original primary. Both Gateway pods must report a healthy shared store and keep their UIDs. Within a 30-second SQL statement timeout, an explicit locally durable write must also commit while the standby is absent.
3. The continuous clients receive at least 50 complete responses with only complete HTTP 200 responses and expected HTTP 429 refusals. Restart the standby and confirm streaming resumes. Fail if any mark is missed.

## Primary loss under load and promotion

1. While capped traffic commits fresh usage, record the live tenant's observed count and write an immutable token-count marker to `gateway_tenants` with a locally durable commit. Record a flushed WAL position that covers the marker and the observed count. Before killing the old primary, require the standby's replay position to reach that watermark. There is no intentional traffic pause after the watermark.
2. SIGKILL the old primary. Keep it fenced and exercise local-share admissions during the outage. Promote the standby and switch the stable `postgres` Service. Require the promoted pod to be writable, the replicated marker to match, and the live tenant counter to be at least the previously observed count. This verifies only data covered by the pre-fault replay watermark. Later acknowledged writes can be lost under asynchronous replication.
3. Both original Gateway pods reconnect within 60 seconds after promotion and report `gateway_shared_limits_up 1.0`. Their UIDs are unchanged. A fresh capped request completes and advances the token count on the promoted primary. After load drains, 12 simultaneous capped requests again yield four completions and eight quota refusals.
4. Continuous clients receive at least 50 complete responses and only complete HTTP 200 responses or expected HTTP 429 refusals. Fail on interrupted streams, HTTP 5xx or exhausted connection retries.

The test measures two separate PostgreSQL process crashes using kind. It establishes survival of the replayed prefix and availability during standby loss. Asynchronous replication has no guaranteed zero-loss failover.
