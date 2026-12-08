#!/usr/bin/env python3
"""Will a model fit on this GPU? Estimate before downloading the weights.

Reads only config.json and the file list from Hugging Face, then prints
weight size, KV cache per token, and how many requests fit at once.

  pip install huggingface_hub
  python fit_check.py Qwen/Qwen3-32B-FP8 Qwen/Qwen3-14B --vram-gb 180
"""
import argparse
import json

from huggingface_hub import HfApi, hf_hub_download


def kv_bytes_per_token(cfg, kv_dtype_bytes=2):
    """K and V, every layer, every KV head: 2 x layers x kv_heads x head_dim x bytes."""
    layers = cfg["num_hidden_layers"]
    kv_heads = cfg.get("num_key_value_heads", cfg["num_attention_heads"])
    head_dim = cfg.get("head_dim") or cfg["hidden_size"] // cfg["num_attention_heads"]
    return 2 * layers * kv_heads * head_dim * kv_dtype_bytes, layers, kv_heads, head_dim


def check(model, vram_gb, util, overhead_gb, prompt_len, out_len, max_len):
    api = HfApi()
    info = api.model_info(model, files_metadata=True)
    weights = sum(s.size or 0 for s in info.siblings
                  if s.rfilename.endswith((".safetensors", ".bin")))
    cfg = json.load(open(hf_hub_download(model, "config.json")))
    per_tok, layers, kv_heads, head_dim = kv_bytes_per_token(cfg)
    moe = any(k in cfg for k in ("num_experts", "num_local_experts", "n_routed_experts"))

    budget = vram_gb * 1e9 * util
    kv_space = budget - weights - overhead_gb * 1e9
    req_tokens = prompt_len + out_len
    print(f"\n{model}")
    print(f"  architecture     : {'MoE (curves behave differently)' if moe else 'dense'}; "
          f"{layers} layers, {kv_heads} KV heads, head_dim {head_dim}")
    print(f"  weights on disk  : {weights / 1e9:.1f} GB  (~ system RAM pressure while loading)")
    print(f"  vLLM budget      : {budget / 1e9:.1f} GB  ({util:.0%} of {vram_gb} GB)")
    if kv_space <= 0:
        print("  RESULT           : does NOT fit (no room left for KV cache)")
        return
    tokens = kv_space / per_tok
    print(f"  KV per token     : {per_tok / 1024:.0f} KiB  (BF16 KV cache)")
    print(f"  KV cache space   : {kv_space / 1e9:.1f} GB  -> ~{tokens:,.0f} tokens")
    print(f"  requests at once : ~{tokens / req_tokens:,.0f} of {req_tokens} tokens each "
          f"(~{tokens / max_len:,.0f} at full {max_len}-token context)")
    print("  RESULT           : fits. KV cache limits concurrency at the number above; "
          "the real knee may come earlier if the GPU runs out of compute first.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--vram-gb", type=float, default=180)
    ap.add_argument("--util", type=float, default=0.85, help="--gpu-memory-utilization")
    ap.add_argument("--overhead-gb", type=float, default=6, help="activations, CUDA graphs")
    ap.add_argument("--prompt-len", type=int, default=512)
    ap.add_argument("--out-len", type=int, default=128)
    ap.add_argument("--max-len", type=int, default=4096)
    a = ap.parse_args()
    for m in a.models:
        try:
            check(m, a.vram_gb, a.util, a.overhead_gb, a.prompt_len, a.out_len, a.max_len)
        except Exception as e:
            print(f"\n{m}\n  could not check: {e}")
