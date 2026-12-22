# Watchdog

This alert fires all the time on purpose. If the outside service calls, the monitoring itself is down. [Setup](../paging.md#3-an-alarm-for-when-the-monitoring-dies)

1. Verify Prometheus is evaluating the Watchdog rule.
2. Verify the Prometheus target for Alertmanager is reachable.
3. Check Alertmanager routing and receiver delivery status.
4. Record the last successful heartbeat and the first recovered heartbeat.
5. Escalate an ongoing monitoring gap through the usual on-call channel.
