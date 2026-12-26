# NotifierPageUndelivered and NotifierMessageUndelivered

**Meaning:** the notifier knows of an incident, and at least one channel has not taken its last message. It tries again every minute (`retry_seconds`) for as long as it runs, and a restart does not make it forget. The page is about channels that only pages go to, so **somebody may be asleep who should not be**. The ticket is about the rest.

1. What is open? `GET /incidents` on the notifier, or the Console. Call the person on call yourself if a page is among them: `GET /oncall` says who.
2. Which channel? `incident_delivery_failures_total` by `channel`: the number is its place in the `channels` list of the notifier YAML. The log of the notifier has the kind of error, never the address.
3. Is the service itself down? Look at its status page. If so, wait. The last message about each incident arrives by itself.
4. HTTP 401, 403 or 404 means that a webhook, a topic or a token was replaced or has expired. Put the new one in place and restart the notifier.
5. For Jira, check also that the project and the issue type still exist, and that no new field is required.
6. It resolves when every channel has the last message about every incident. Run `python -m incidents.notify --config <file> --test` afterwards.
