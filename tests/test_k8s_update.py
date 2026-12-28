"""deploy/k8s/update.py against a pretended cluster. The real thing runs in deploy/k8s/smoke.py."""
import copy
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("k8s_update", Path(__file__).resolve().parents[1] / "deploy/k8s/update.py")
update = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(update)


class Pretended:
    """One StatefulSet with two pods. As in Kubernetes, a pod that did not become ready is never replaced by itself."""
    def __init__(self, works):
        self.works, self.template, self.pods, self.log = works, "old", ["old", "old"], []

    def settle(self):
        for number in (1, 0):
            if self.pods[number] != self.template:
                if self.pods[number] and not self.works(self.pods[number]):
                    return
                self.pods[number] = self.template
            if not self.works(self.pods[number]):
                return

    def programs(self):
        self.settle()
        return {"statefulset/gateway": copy.deepcopy({
            "metadata": {"generation": 1}, "spec": {"replicas": 2, "template": self.template},
            "status": {"observedGeneration": 1, "replicas": 2, "readyReplicas": sum(map(self.works, self.pods)),
                       "updatedReplicas": self.pods.count(self.template), "updateRevision": self.template}})}

    def items(self, *_):
        return [{"metadata": {"name": str(n), "labels": {"controller-revision-hash": pod}}, "status": {"conditions": [{"type": "Ready", "status": str(self.works(pod))}]}}
                for n, pod in enumerate(self.pods)]

    def run(self, action, *rest):
        self.log.append(action)
        if action == "apply":
            self.template = "new"
        elif action == "patch":
            self.template = "old"
        elif action == "delete":
            self.pods[int(rest[1])] = None


@pytest.mark.parametrize("works, code, pods, log", [
    (lambda pod: True, 0, ["new", "new"], ["apply"]),
    (lambda pod: pod == "old", 1, ["old", "old"], ["apply", "patch", "delete"]),
    (lambda pod: False, 2, ["old", "old"], []),
])
def test_an_update_ends_with_one_version_everywhere(monkeypatch, works, code, pods, log):
    cluster = Pretended(works)
    monkeypatch.setattr(update, "Cluster", lambda context: cluster)
    monkeypatch.setattr(update, "sleep", lambda seconds: None)
    assert update.main(["overlay", "--timeout", "0.1"]) == code
    assert (cluster.pods, cluster.log) == (pods, log)


def test_undo_spares_a_pod_of_the_old_template_that_is_not_ready_yet():
    """On GitHub on 28 December the controller had already made the old pod again, and the undo deleted it while it started."""
    cluster = Pretended(lambda pod: pod == "old")
    cluster.run("apply")
    cluster.settle()
    cluster.run("patch")
    pods = [{"metadata": {"name": "0", "labels": {"controller-revision-hash": "old"}}, "status": {"conditions": [{"type": "Ready", "status": "False"}]}},
            {"metadata": {"name": "1", "labels": {"controller-revision-hash": "new"}}, "status": {"conditions": [{"type": "Ready", "status": "False"}]}}]
    cluster.items = lambda *_: pods
    before = {"statefulset/gateway": {"spec": {"template": "old"}}}
    cluster.template = "new"
    update.sleep = lambda seconds: None
    update.undo(cluster, before)
    assert cluster.log.count("delete") == 1 and cluster.pods[0] == "old" and cluster.pods[1] is None
