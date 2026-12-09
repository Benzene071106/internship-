from twin.f1_curves import evaluate_shapes, fit_shape_rows


def test_fixed_kv_breakpoint_and_loso():
    rows = [
        {"concurrency": "1", "kv_capacity_seqs": "100.0", "beyond_kv_capacity": "False", "out_tok_per_s_server": "100.0", "ttft_p95_s_client": "0.2", "invalid_reason": ""},
        {"concurrency": "2", "kv_capacity_seqs": "100.0", "beyond_kv_capacity": "False", "out_tok_per_s_server": "180.0", "ttft_p95_s_client": "0.4", "invalid_reason": ""},
        {"concurrency": "4", "kv_capacity_seqs": "100.0", "beyond_kv_capacity": "False", "out_tok_per_s_server": "240.0", "ttft_p95_s_client": "0.8", "invalid_reason": ""},
        {"concurrency": "200", "kv_capacity_seqs": "100.0", "beyond_kv_capacity": "True", "out_tok_per_s_server": "150.0", "ttft_p95_s_client": "12.0", "invalid_reason": ""},
    ]
    fit = fit_shape_rows(rows, "s1")
    assert fit["kv_capacity_seqs"] == 100.0
    assert fit["n_beyond"] == 1
    res = evaluate_shapes({"s1": rows, "s2": rows})
    assert "s1" in res["per_shape"] and "s1" in res["loso"]
