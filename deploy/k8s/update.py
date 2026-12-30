"""Apply an overlay, wait until every program runs, and undo the update when one does not. Needs kubectl.

Usage: python deploy/k8s/update.py OVERLAY [--timeout SECONDS] [--context NAME]

What is undone: the image, command and configuration of each program. What is not: Services, network policies, secrets and the
data. Kubernetes replaces one pod at a time and stops at the first that is not ready, so the old ones go on serving meanwhile.
"""
import argparse
import json
import subprocess
import sys
from time import monotonic, sleep

NAMESPACE = "ops-preflight"
KINDS = "statefulsets,deployments"


class Cluster:
    def __init__(self, context=None):
        self.command = ["kubectl", *(["--context", context] if context else []), "--namespace", NAMESPACE]

    def run(self, *arguments):
        subprocess.run([*self.command, *arguments], check=True)

    def items(self, *arguments):
        out = subprocess.run([*self.command, "get", *arguments, "-o", "json"], check=True, stdout=subprocess.PIPE, text=True).stdout
        return json.loads(out)["items"]

    def programs(self):
        """Name -> what each program runs now."""
        return {f"{item['kind'].lower()}/{item['metadata']['name']}": item for item in self.items(KINDS)}


def ready(item):
    status, wanted = item.get("status", {}), item["spec"]["replicas"]
    if status.get("observedGeneration", 0) < item["metadata"]["generation"]:
        return False
    # After an undo a StatefulSet may leave currentRevision behind, so count the updated pods instead.
    return status.get("updatedReplicas", 0) == status.get("readyReplicas", 0) == status.get("replicas", 0) == wanted


def wait(cluster, seconds):
    """Return the programs that are not ready in time."""
    end = monotonic() + seconds
    while late := [name for name, item in cluster.programs().items() if not ready(item)]:
        if monotonic() > end:
            return late
        sleep(2)
    return []


def undo(cluster, before):
    """Go back to the templates of before the update."""
    changed = []
    for name, item in cluster.programs().items():
        if name in before and item["spec"]["template"] != before[name]["spec"]["template"]:
            patch = [{"op": "replace", "path": "/spec/template", "value": before[name]["spec"]["template"]}]
            cluster.run("patch", name, "--type=json", "--patch", json.dumps(patch))
            changed.append(name)
        elif name not in before:
            print(f"{name} is new. It stays, because there is nothing to go back to.", flush=True)
    sleep(2)
    # Kubernetes never replaces a StatefulSet's pod that did not become ready, not even with a template that works.
    # Only pods of the failed template go: one that the controller has just made from the old one may not be ready yet.
    for name in changed:
        if name.startswith("statefulset/"):
            revision = cluster.programs()[name]["status"].get("updateRevision")
            for pod in cluster.items("pods", "-l", f"app={name.partition('/')[2]}"):
                ready = any(c["type"] == "Ready" and c["status"] == "True" for c in pod["status"].get("conditions", []))
                if not ready and pod["metadata"].get("labels", {}).get("controller-revision-hash") != revision:
                    cluster.run("delete", "pod", pod["metadata"]["name"], "--wait=false")
    return changed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("overlay")
    parser.add_argument("--timeout", type=float, default=1800, help="for all programs together (a Gateway may drain for 11 minutes)")
    parser.add_argument("--context")
    args = parser.parse_args(argv)
    cluster = Cluster(args.context)
    before = cluster.programs()
    if late := wait(cluster, 0):
        print(f"Not started: {', '.join(late)} is not ready even before the update.", file=sys.stderr)
        return 2
    try:
        cluster.run("apply", "-k", args.overlay)
        late = wait(cluster, args.timeout)
    except subprocess.CalledProcessError:
        late = ["kubectl apply"]
    if not late:
        print("Updated.")
        return 0
    print(f"The update failed at: {', '.join(late)}. Undoing it.", file=sys.stderr, flush=True)
    undo(cluster, before)
    still = wait(cluster, args.timeout)
    print(f"Undone, but not ready: {', '.join(still)}" if still else "Undone. The old version runs everywhere.", file=sys.stderr)
    return 3 if still else 1


if __name__ == "__main__":
    raise SystemExit(main())
