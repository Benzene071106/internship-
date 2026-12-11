import unittest
import yaml


def test_slo_targets_are_bucket_edges():
    with open("configs/gateway.yaml", encoding="utf-8") as f:
        gateway = yaml.safe_load(f)

    with open("configs/slos.yaml", encoding="utf-8") as f:
        slos = yaml.safe_load(f)

    ttft_buckets = set(gateway["buckets"]["ttft"])
    itl_buckets = set(gateway["buckets"]["itl"])

    for _, target in slos["targets"].items():
        assert target["ttft_p95_s"] in ttft_buckets
        assert target["itl_p95_s"] in itl_buckets


class SloBucketEdgeTests(unittest.TestCase):
    def test_targets_match_gateway_buckets(self):
        test_slo_targets_are_bucket_edges()


if __name__ == "__main__":
    unittest.main()
