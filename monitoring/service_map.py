"""Draw what depends on what, from what Prometheus sees now. Nobody keeps this drawing up to date by hand.

    python -m monitoring.service_map [--url http://127.0.0.1:9090] [--hours 1] > map.md

Prints a Mermaid diagram, which GitHub and Grafana's text panel can show, and what is used but not watched. Team names are in it.
"""
import argparse
import json
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen


def prometheus(url, path, **params):
    with urlopen(f"{url.rstrip('/')}/api/v1/{path}?{urlencode(params)}", timeout=10) as response:
        return json.load(response)["data"]


def discover(ask, hours=1.0):
    """Return (nodes: name -> up or None if nobody watches it, edges, warnings). `ask` runs one instant query."""
    def rows(query):
        return [(row["metric"], float(row["value"][1])) for row in ask(query)]
    nodes, edges, warnings = {}, set(), []
    for labels, value in rows("up"):
        nodes[labels["job"], labels["instance"]] = value == 1
    # Series of the last hours, so that a Gateway that is down now keeps its place.
    span = f"{max(1, round(hours * 60))}m"
    watched = {instance for job, instance in nodes if job == "vllm"}
    for labels, _ in rows(f"count by (instance, replica) (count_over_time(gateway_replica_up[{span}]))"):
        name = labels["replica"]
        if name not in watched:
            warnings.append(f"the Gateway sends requests to {name}, and no target of the job vllm has that address")
            nodes.setdefault(("vllm", name), None)
        edges.add((("gateway", labels["instance"]), ("vllm", name)))
    for name in sorted(watched - {end for _, (job, end) in edges if job == "vllm"}):
        warnings.append(f"Prometheus reads vLLM on {name}, and no Gateway has it as a replica")
    for labels, _ in rows(f'count by (instance, group) (increase(gateway_requests_total{{probe="0"}}[{span}]) > 0)'):
        nodes.setdefault(("team", labels["group"]), True)
        edges.add((("team", labels["group"]), ("gateway", labels["instance"])))
    for labels, value in rows("gateway_shared_limits_up"):
        nodes["database", "shared limits"] = nodes.get(("database", "shared limits"), False) or value == 1
        edges.add((("gateway", labels["instance"]), ("database", "shared limits")))
    kinds = {job: [node for node in nodes if node[0] == job] for job in ("prometheus", "alertmanager", "notifier")}
    edges |= {(a, b) for a in kinds["prometheus"] for b in kinds["alertmanager"]}
    edges |= {(a, b) for a in kinds["alertmanager"] for b in kinds["notifier"]}
    for job in ("gateway", "vllm", "notifier", "alertmanager"):
        if not any(node[0] == job for node in nodes):
            warnings.append(f"Prometheus reads no {job}, so nothing here can say whether it works")
    return nodes, sorted(edges), warnings


def mermaid(nodes, edges):
    ids = {node: f"n{i}" for i, node in enumerate(sorted(nodes))}

    def text(value):
        return "".join(c if c.isalnum() or c in " .:_-/" else "_" for c in value)
    lines = ["flowchart LR"]
    for node, up in sorted(nodes.items()):
        state = {True: "", False: "<br/>DOWN", None: "<br/>not watched"}[up]
        lines.append(f'  {ids[node]}["{text(node[0])}<br/>{text(node[1])}{state}"]' + {True: "", False: ":::down", None: ":::blind"}[up])
    lines += [f"  {ids[a]} --> {ids[b]}" for a, b in edges if a in ids and b in ids]
    return "\n".join([*lines, "  classDef down fill:#c62828,color:#fff", "  classDef blind fill:#f9a825,color:#000"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="http://127.0.0.1:9090", help="Prometheus")
    parser.add_argument("--hours", type=float, default=1.0, help="teams that sent requests in this time")
    args = parser.parse_args(argv)
    try:
        nodes, edges, warnings = discover(lambda query: prometheus(args.url, "query", query=query)["result"], args.hours)
    except (URLError, TimeoutError, ValueError, KeyError) as error:
        parser.error(f"Prometheus at {args.url} does not answer as expected ({type(error).__name__})")
    print("```mermaid\n" + mermaid(nodes, edges) + "\n```\n")
    print("\n".join(f"- {warning}" for warning in warnings) or "Everything that the Gateway uses is watched.")


if __name__ == "__main__":
    main()
