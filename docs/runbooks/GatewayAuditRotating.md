# GatewayAuditRotating

**Meaning:** the audit log filled and rotated more than three times in a day. Only a few old files are kept (`OPS_AUDIT_KEEP`, 5 by default), so real events may soon be pushed out. The usual cause is a client that keeps sending a bad key.

1. **Copy the rotated files off the host first**, before the oldest is deleted.
2. Find the cause: `sum by (reason) (rate(gateway_auth_rejected_total[1h]))`, then the client's address in the proxy or the network. Confirm off-host delivery is keeping up.
3. Investigate changes in rejection volume and the configured segment size and retained-file count.
4. Reduce the source of abusive traffic and verify continuity from the exported head of each preceding file.
