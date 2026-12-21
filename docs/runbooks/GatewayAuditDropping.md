# GatewayAuditDropping

Check whether the drops or rotation-failure counter increased and inspect the generic gateway error.
Confirm free disk space, write access to the private audit directory, and that rotated files are shipping off the host.
Correct the storage or permissions issue. Verify that the next write succeeds and that counters stop rising.
If storage was unwritable, check for missing audit records against the off-host copy.
