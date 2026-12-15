# HostMemoryWillExhaustIn1h

**Meaning:** available memory is under 20% and its 30-minute trend reaches zero within 1 hour.

1. Top consumers: `ps -eo pid,rss,etime,args --sort=-rss | head`.
2. Check for a leak: the same PID's RSS rising steadily over the alert window.
3. Stop or restart only the process you own, by PID; for shared services, page the owner.
4. If a batch job is the cause, reschedule it outside serving hours.
5. Resolve when available memory is above 20% or the trend is flat.
