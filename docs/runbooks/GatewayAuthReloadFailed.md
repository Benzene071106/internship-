# GatewayAuthReloadFailed

**Meaning:** a changed tenant key file could not be loaded in the last 5 minutes. The Gateway keeps the last valid keys and tries again every 5 seconds. **A key that you just revoked still works until this is fixed.**

1. Check the affected gateway's generic reload error and verify the mounted directory and file permissions.
2. Validate the credential file privately. Keep plaintext keys and credential digests out of logs and incident notes.
3. Restore a valid file with an atomic replacement. Watch the reload failure counter stop increasing and verify a test credential.
4. If a key had to be revoked, confirm that it is rejected after the replacement takes effect.
