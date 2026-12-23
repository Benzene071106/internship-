# DGXHostDown

**Meaning:** Grafana Cloud has had no answer from the DGX's node_exporter for 2 minutes. Either the host, its network, our node_exporter or the Prometheus that forwards its metrics is down. All other DGX alerts are blind meanwhile.

1. Can you log in to the DGX? It is reachable only from the college network, so try from there before you call it down.
2. If you can: is node_exporter running, and does it answer? `pgrep -af node_exporter` and `curl -s 127.0.0.1:9100/metrics | head -3`. Start it again if it is ours.
3. If it answers, the forwarding is broken. Check that Prometheus runs, and read its log for `remote_write` errors, such as a revoked token.
4. If you cannot log in, contact the lab's administrator. Do not reboot a shared host yourself.
5. After a reboot nothing of ours starts by itself. Start monitoring first, and mark any measured run that was interrupted as invalid.
