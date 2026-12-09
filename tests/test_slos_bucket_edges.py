import yaml

def test_slo_targets_are_bucket_edges():
    with open("configs/gateway.yaml") as f:
        gateway = yaml.safe_load(f)

    with open("configs/slos.yaml") as f:
        slos = yaml.safe_load(f)

    ttft_buckets = set(gateway["buckets"]["ttft"])

    for _, target in slos["targets"].items():
        assert target["ttft_p95_s"] in ttft_buckets
