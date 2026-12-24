# GatewayAuditDropping

**Meaning:** in the last 5 minutes the Gateway, the Console or the incident notifier lost an audit record, or could not rotate its audit log. The metric's first word says which. Requests are served as usual, but sign-in rejections and key changes may be missing from the record.

1. Which one? `gateway_audit_dropped_total` or `gateway_audit_rotation_failures_total`. The Gateway's log has one general error line for it.
2. Confirm free disk space, write access to the private audit directory, and that rotated files are shipping off the host.
3. Correct the storage or permissions issue. Verify that the next write succeeds and that counters stop rising.
4. If storage was unwritable, check for missing audit records against the off-host copy.
