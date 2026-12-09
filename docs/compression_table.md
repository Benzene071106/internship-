cat > docs/compression_table.md << 'EOF'
# Compression Table

## Week 1 (FIT, 0–604800s)

| Compression | Mean req/min | P95 req/min | Max req/min | >80% Capacity | >100% Capacity |
|------------|-------------:|------------:|------------:|--------------:|---------------:|
| 30 | 53.21 | 144 | 294 | 0.00% | 0.00% |
| 60 | 106.41 | 284 | 460 | 0.00% | 0.00% |
| 90 | 159.62 | 412 | 597 | 0.00% | 0.00% |
| 120 | 212.82 | 524 | 684 | 0.00% | 0.00% |

## Group Shares

- ChatGPT-API log: 1.55%
- ChatGPT-Conversation log: 65.34%
- GPT-4-API log: 0.18%
- GPT-4-Conversation log: 32.94%

## Capacity Reference

Observed B200 closed-loop reference:
- Lower range: ~14 req/s
- Upper range: ~37 req/s

## Recommendation

Recommend 120x compression for further evaluation because it produces the highest replay pressure while still showing 0% time above closed-loop capacity in the tested planner output.

## Notes

Week-4 stability measurements still need to be added before final submission.
EOF
