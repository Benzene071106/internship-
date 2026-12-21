# GatewayAuthReloadFailed

The gateway's tenant credential reload failed. It retains the last valid credentials and retries on its next poll.

1. Check the affected gateway's generic reload error and verify the mounted directory and file permissions.
2. Validate the credential file privately. Keep plaintext keys and credential digests out of logs and incident notes.
3. Restore a valid file with an atomic replacement. Watch the reload failure counter stop increasing and verify a test credential.
4. If a key had to be revoked, confirm that it is rejected after the replacement takes effect.
